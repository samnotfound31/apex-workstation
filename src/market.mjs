import { ASSETS, validTicker } from './assets.mjs';
import { watchlist, storageHealth } from './watchlist.mjs';
const TIMEFRAMES = {'1m':['1m','1d',60], '5m':['5m','5d',300], '15m':['15m','5d',900], '1h':['60m','1mo',3600], '4h':['60m','3mo',3600], '1d':['1d','6mo',86400]};
const cache = new Map(), inflight = new Map();
const finite = x => typeof x === 'number' && Number.isFinite(x);
function num(x) { return x === null || x === undefined || x === '' || !Number.isFinite(Number(x)) ? null : Number(x); }
function valid(c) { return [c.time,c.open,c.high,c.low,c.close].every(finite) && c.high>=Math.max(c.open,c.close,c.low) && c.low<=Math.min(c.open,c.close); }
const iso=(ms)=>Number.isFinite(ms)&&ms>0?new Date(ms).toISOString():null;
async function fetchUpstream(url, kind='json', timeout=6500) {
  let r; try { r=await fetch(url,{headers:{accept:kind==='json'?'application/json':kind==='csv'?'text/csv, text/plain':kind==='html'?'text/html':'application/rss+xml, application/xml, text/xml', 'User-Agent':'APEX-Market-Research/1.0'},signal:AbortSignal.timeout(timeout)}); }
  catch { throw Error('Provider could not be reached'); }
  if(!r.ok) throw Error('Provider HTTP '+r.status);
  return kind==='json'?r.json():r.text();
}
async function cached(key,ttl,fn) {
  const prior=cache.get(key); if(prior && Date.now()-prior.at<ttl) return {...prior.data,cache:'fresh'};
  if(inflight.has(key)) return inflight.get(key);
  const p=(async()=>{try {
    const data=await fn(); cache.set(key,{at:Date.now(),data}); if(cache.size>350)cache.delete(cache.keys().next().value);
    return {...data,cache:'fresh'};
  }catch(e){if(prior&&Date.now()-prior.at<86400000)return {...prior.data,cache:'stale',warning:'Refresh failed: '+e.message};throw e;}finally{inflight.delete(key);}})();
  inflight.set(key,p);return p;
}
const registry = new Map();
const byProvider = new Map(Object.values(ASSETS).filter(a=>a.providerSymbol).map(a=>[a.providerSymbol,a]));
const categories = new Map([
  ['EQUITY','equities'], ['ETF','equities'], ['INDEX','indices'],
  ['FUTURE','commodities'], ['CRYPTOCURRENCY','crypto'], ['CURRENCY','forex']
]);
function registered(symbol) {
  if (Object.hasOwn(ASSETS,symbol)) return ASSETS[symbol];
  const entry = registry.get(symbol);
  if (entry && entry.expires > Date.now()) return entry.asset;
}

function catalog() {
  return [...Object.values(ASSETS), ...Array.from(registry.keys(),registered).filter(Boolean)];
}

function instrument(row) {
  const symbol = row?.symbol;
  const name = row?.longname || row?.shortname;
  const exchange = row?.exchDisp || row?.exchange;
  const category = categories.get(row?.quoteType);
  if (!validTicker(symbol) || !category || row.isYahooFinance === false ||
      ![name,exchange].every(v=>typeof v==='string' && v.trim() && v.length<=200)) return;
  // Preserve APEX aliases and never replace a curated mapping with a ticker collision.
  if (byProvider.has(symbol)) return byProvider.get(symbol);
  if (Object.hasOwn(ASSETS,symbol)) return;
  return {symbol,providerSymbol:symbol,category,name,exchange,dynamic:true,
    exchangeCode:typeof row.exchange==='string' ? row.exchange : undefined,
    industry:typeof row.industry==='string' ? row.industry.slice(0,150) : undefined};
}

async function providerSearch(query) {
  const params = new URLSearchParams({q:query,quotesCount:'20',newsCount:'0'});
  for (const host of ['query2','query1']) {
    try {
      const data = await fetchUpstream('https://'+host+'.finance.yahoo.com/v1/finance/search?'+params,'json',4000);
      if (!Array.isArray(data.quotes)) throw Error('Invalid search response');
      return {instruments:data.quotes.slice(0,20).map(instrument).filter(Boolean)};
    } catch (error) {
      if (host==='query1') throw error;
    }
  }
}

export async function discover(query,exchange='') {
  const term = query.trim().toLowerCase();
  const venue = exchange.trim().toLowerCase();
  const matches = new Map();
  function include(asset) {
    if (venue && ![asset.exchange,asset.exchangeCode].some(v=>v?.toLowerCase()===venue)) return;
    matches.set(asset.symbol,asset);
  }
  let warning;
  try {
    const result = await cached('search:'+term,3600000,()=>providerSearch(query.trim()));
    for (const asset of result.instruments) {
      if (asset.dynamic) {
        registry.set(asset.symbol,{asset,expires:Date.now()+3600000});
        if (registry.size>1000) registry.delete(registry.keys().next().value);
      }
      include(asset);
    }
    warning=result.warning;
  } catch {
    warning='Provider search unavailable. Showing registered matches.';
  }
  for (const asset of catalog()) {
    if (!asset.browseHidden && [asset.name,asset.symbol,asset.exchange,asset.exchangeCode,asset.providerSymbol]
      .some(field=>field?.toLowerCase().includes(term))) include(asset);
  }
  function rank(asset) {
    if (asset.symbol.toLowerCase()===term) return 0;
    if (asset.exchange.toLowerCase()===term || asset.exchangeCode?.toLowerCase()===term) return 1;
    if (asset.name.toLowerCase().startsWith(term) && asset.category==='equities') return 2;
    return 3;
  }
  return {instruments:[...matches.values()].sort((a,b)=>rank(a)-rank(b)).slice(0,20),warning};
}

async function resolve(symbol) {
  if (!validTicker(symbol)) return;
  const known = registered(symbol);
  if (known) return known;
  // A Vercel request may land on a different isolate from the original search.
  const {instruments} = await discover(symbol);
  return instruments.find(a=>a.symbol===symbol);
}

function aggregate4h(candles) {
 const out=[]; for(const c of candles){const time=Math.floor(c.time/14400000)*14400000; const p=out.at(-1);
 if(p?.time===time){p.high=Math.max(p.high,c.high);p.low=Math.min(p.low,c.low);p.close=c.close;p.volume=p.volume==null||c.volume==null?null:p.volume+c.volume;}
 else out.push({...c,time});}return out;
}
async function yahoo(asset,tf,quoteOnly=false) {
 if (!asset.providerSymbol) throw Error('No verified provider mapping for this instrument');
 const [interval,range]=quoteOnly?['1d','5d']:TIMEFRAMES[tf];
 let data;
 for(const host of ['query2.finance.yahoo.com','query1.finance.yahoo.com']){
   try {data=await fetchUpstream('https://'+host+'/v8/finance/chart/'+encodeURIComponent(asset.providerSymbol)+'?'+new URLSearchParams({interval,range,includePrePost:'false'})); if(data.chart?.result?.[0])break; throw Error('No chart returned');}catch(e){if(host.startsWith('query1'))throw e;}
 }
 const result=data.chart.result[0], meta=result.meta||{};
 if(meta.symbol&&meta.symbol.toUpperCase()!==asset.providerSymbol.toUpperCase())throw Error('Provider returned a different instrument');
 const q=result.indicators?.quote?.[0]||{};
 let candles=(result.timestamp||[]).map((t,i)=>({time:t*1000,open:num(q.open?.[i]),high:num(q.high?.[i]),low:num(q.low?.[i]),close:num(q.close?.[i]),volume:num(q.volume?.[i])})).filter(valid);
 if(tf==='4h'&&!quoteOnly)candles=aggregate4h(candles);
 if(!candles.length)throw Error('Provider returned no valid OHLC');
 const last=candles.at(-1), price=num(meta.regularMarketPrice)??last.close;
 let previousClose=num(meta.previousClose);
 if(quoteOnly) {
   // Compare against the previous daily session, not the first candle of a long chart.
   const tz=meta.exchangeTimezoneName||'UTC'; let day;
   try{day=t=>new Date(t).toLocaleDateString('en-CA',{timeZone:tz});day(last.time);}catch{day=t=>new Date(t).toISOString().slice(0,10);}
   const quoteTime=num(meta.regularMarketTime)*1000||last.time;
   const earlier=candles.filter(c=>day(c.time)<day(quoteTime));
   previousClose=num(meta.previousClose)??earlier.at(-1)?.close??null;
 }
 return {symbol:asset.symbol,providerSymbol:asset.providerSymbol,source:'Yahoo Finance (unofficial feed)',currency:asset.unit||meta.currency||null,
  asOf:iso(num(meta.regularMarketTime)*1000)||iso(last.time),retrievedAt:new Date().toISOString(),price,previousClose,
  changePct:previousClose&&quoteOnly?(price/previousClose-1)*100:null,marketTimeZone:meta.exchangeTimezoneName||null,
  open:quoteOnly?last.open:null,high:quoteOnly?(num(meta.regularMarketDayHigh)??last.high):null,low:quoteOnly?(num(meta.regularMarketDayLow)??last.low):null,volume:quoteOnly?(num(meta.regularMarketVolume)??last.volume):null,interval:tf,candles:quoteOnly?undefined:candles.slice(-150)};
}
function twelveMapping(a){
 if(a.dynamic)return null;
 if(a.category==='equities'){const exch={'NASDAQ':'NASDAQ','NSE':'NSE','BSE':'BSE','TSX':'TSX','LSE':'LSE','XETRA':'XETRA','EURONEXT':'Euronext','JPX':'JPX','TWSE':'TWSE','SSE':'SSE','SZSE':'SZSE'}[a.exchange];return {symbol:a.symbol.split('.')[0],...(exch?{exchange:exch}:{})};}
 if(a.category==='crypto')return {symbol:a.symbol+'/USD'};
 if(a.category==='forex'&&a.symbol.includes('/'))return {symbol:a.symbol};
 return null;
}
async function twelve(asset,tf,quoteOnly,key){
 const mapping=twelveMapping(asset);if(!mapping)throw Error('Instrument not configured for Twelve Data');
 const path=quoteOnly?'quote':'time_series';
 const interval={'1m':'1min','5m':'5min','15m':'15min','1h':'1h','4h':'4h','1d':'1day'}[tf];
 const params=new URLSearchParams({...mapping,apikey:key,...(!quoteOnly?{interval,outputsize:'150',timezone:'UTC'}:{})});
 const d=await fetchUpstream('https://api.twelvedata.com/'+path+'?'+params);
 if(d.status==='error')throw Error('Twelve Data: request unavailable or not entitled');
 const base={symbol:asset.symbol,providerSymbol:mapping.symbol,source:'Twelve Data',currency:d.currency||d.meta?.currency||null,retrievedAt:new Date().toISOString(),interval:tf};
 if(quoteOnly){
  const price=num(d.close),prev=num(d.previous_close);if(price==null)throw Error('Twelve Data quote missing');
  return {...base,price,previousClose:prev,changePct:prev?(price/prev-1)*100:null,asOf:iso(num(d.timestamp)*1000),open:num(d.open),high:num(d.high),low:num(d.low),volume:num(d.volume)};
 }
 const candles=(d.values||[]).map(c=>({time:Date.parse(c.datetime.replace(' ','T')+(c.datetime.length===10?'T00:00:00Z':'Z')),open:num(c.open),high:num(c.high),low:num(c.low),close:num(c.close),volume:num(c.volume)})).filter(valid).sort((a,b)=>a.time-b.time);
 if(!candles.length)throw Error('Twelve Data returned no valid OHLC');
 return {...base,candles,price:candles.at(-1).close,asOf:iso(candles.at(-1).time)};
}
async function coinbase(a,tf,quoteOnly){
 const product=a.symbol+'-USD';const gran=quoteOnly?86400:TIMEFRAMES[tf][2];
 const route='https://api.exchange.coinbase.com/products/'+encodeURIComponent(product);
 const data=await fetchUpstream(route+'/candles?granularity='+gran);
 let candles=(Array.isArray(data)?data:[]).map(c=>({time:c[0]*1000,low:num(c[1]),high:num(c[2]),open:num(c[3]),close:num(c[4]),volume:num(c[5])})).filter(valid).sort((a,b)=>a.time-b.time);
 if(tf==='4h'&&!quoteOnly)candles=aggregate4h(candles);
 if(!candles.length)throw Error('No Coinbase candles');
 const l=candles.at(-1),p=candles.at(-2);
 return {symbol:a.symbol,providerSymbol:product,source:'Coinbase Exchange (latest candle)',currency:'USD',asOf:iso(l.time),retrievedAt:new Date().toISOString(),price:l.close,previousClose:p?.close??null,changePct:p&&quoteOnly?(l.close/p.close-1)*100:null,open:l.open,high:l.high,low:l.low,volume:l.volume,interval:tf,candles:quoteOnly?undefined:candles.slice(-150)};
}
// FRED's public CSV download returns monthly IMF benchmark observations, not traded OHLC.
export function parseFredCsv(csv,series){
 const [header,...lines]=csv.trim().replace(/^\uFEFF/,'').split(/\r?\n/);
 const fields=header.split(',').map(x=>x.trim().replace(/^"|"$/g,''));
 if(!['DATE','observation_date'].includes(fields[0])||fields[1]!==series)throw Error('FRED returned a different or invalid series');
 const rows=new Map();
 for(const line of lines){
  const [date,value]=line.split(',').map(v=>v.trim().replace(/^"|"$/g,''));
  if(!/^\d{4}-\d{2}-01$/.test(date))continue;
  const time=Date.parse(date+'T00:00:00Z'),price=num(value);
  if(Number.isFinite(time)&&price!==null&&price>0)rows.set(time,{time,value:price});
 }
 const observations=[...rows.values()].sort((a,b)=>a.time-b.time).slice(-120);
 if(!observations.length)throw Error('FRED returned no benchmark observations');
 return observations;
}
// Verified source tables: https://fred.stlouisfed.org/data/PCOALAUUSDM and
// https://fred.stlouisfed.org/data/PIORECRUSDM; retrieved 2026-12-20.
// © IMF, Primary Commodity Prices, via FRED. This bundled fallback is NOT a live feed.
const FRED_FALLBACK = {"PCOALAUUSDM":[["2023-12-01","149.3622180000000"],["2024-01-01","140.8178571000000"],["2024-02-01","128.7005102000000"],["2024-03-01","137.7032143000000"],["2024-04-01","137.4953571000000"],["2024-05-01","148.0060714000000"],["2024-06-01","143.5092857000000"],["2024-07-01","141.9942857000000"],["2024-08-01","151.6350000000000"],["2024-09-01","148.7432143000000"],["2024-10-01","153.2175000000000"],["2024-11-01","150.5700000000000"],["2024-12-01","140.2242857000000"],["2025-01-01","125.3228571000000"],["2025-02-01","113.1739286000000"],["2025-03-01","104.7685714000000"],["2025-04-01","101.1428571000000"],["2025-05-01","104.0378571000000"],["2025-06-01","110.1385714000000"],["2025-07-01","116.2992857000000"],["2025-08-01","119.2135714000000"],["2025-09-01","112.5342857000000"],["2025-10-01","111.4982143000000"],["2025-11-01","115.4367857000000"],["2025-12-01","115.6842857000000"],["2026-01-01","115.8150000000000"],["2026-02-01","122.2092857000000"],["2026-03-01","140.0560714000000"],["2026-04-01","142.1100000000000"],["2026-05-01","141.4532143000000"],["2026-06-01","150.3621429000000"],["2026-07-01","140.3967857000000"],["2026-08-01","140.5082143000000"],["2026-09-01","153.8400000000000"],["2026-10-01","158.7953571000000"],["2026-11-01","157.6607143000000"]],"PIORECRUSDM":[["2023-12-01","137.54761904761900"],["2024-01-01","136.58695652173910"],["2024-02-01","125.92857142857140"],["2024-03-01","110.19047619047620"],["2024-04-01","112.22727272727270"],["2024-05-01","119.23913043478260"],["2024-06-01","108.10000000000000"],["2024-07-01","107.39130434782610"],["2024-08-01","100.90909090909090"],["2024-09-01","96.23809523809524"],["2024-10-01","106.60869565217390"],["2024-11-01","103.97619047619050"],["2024-12-01","105.34090909090910"],["2025-01-01","103.78260869565220"],["2025-02-01","108.20000000000000"],["2025-03-01","103.65238095238100"],["2025-04-01","100.90909090909090"],["2025-05-01","100.27272727272730"],["2025-06-01","96.16666666666667"],["2025-07-01","101.21739130434780"],["2025-08-01","103.28571428571430"],["2025-09-01","106.40909090909090"],["2025-10-01","106.86956521739130"],["2025-11-01","106.23000000000000"],["2025-12-01","107.58636363636360"],["2026-01-01","107.44545454545450"],["2026-02-01","100.96500000000000"],["2026-03-01","107.57727272727270"],["2026-04-01","109.38636363636360"],["2026-05-01","111.62857142857140"],["2026-06-01","103.79090909090910"],["2026-07-01","101.59565217391300"],["2026-08-01","99.61904761904762"],["2026-09-01","100.44090909090910"],["2026-10-01","94.31363636360000"],["2026-11-01","93.42380952380000"]]};
const FRED_SNAPSHOT_DATE='2026-12-20';
export function parseFredTable(html,series){
 // Only accept an exact series ID from the returned source metadata.
 const rows=[...html.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)].map(m=>[...m[1].matchAll(/<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/gi)].map(c=>c[1].replace(/<[^>]*>/g,'').trim()));
 if(!rows.some(r=>r[0]==='Series ID'&&r[1]===series))throw Error('FRED table has no matching series ID');
 const data=rows.filter(r=>/^\d{4}-\d{2}-01$/.test(r[0]||'')&&r.length===2).map(r=>r.join(','));
 return parseFredCsv(['observation_date,'+series,...data].join('\n'),series);
}
// Official authenticated FRED API. Never return the request URL or API key.
export function parseFredJson(payload,series){
 if(!payload||payload.error_code||!Array.isArray(payload.observations)||(payload.series_id&&payload.series_id!==series))throw Error('FRED API returned invalid observations');
 const rows=payload.observations.filter(r=>r&&typeof r.date==='string'&&/^\d{4}-\d{2}-01$/.test(r.date)&&num(r.value)!==null).map(r=>r.date+','+num(r.value));
 return parseFredCsv(['observation_date,'+series,...rows].join('\n'),series);
}
async function fredOfficial(a,key){
 const params=new URLSearchParams({series_id:a.providerSymbol,api_key:key,file_type:'json',sort_order:'desc',limit:'120'});
 const payload=await fetchUpstream('https://api.stlouisfed.org/fred/series/observations?'+params,'json',6500);
 return parseFredJson(payload,a.providerSymbol);
}
const FRED_TTL=3600000;
function fredOwner(request,env){
 const email=request.headers.get('oai-authenticated-user-email');
 return !!(request.headers.get('oai-authenticated-user-id')&&email&&env.FRED_OWNER_EMAIL&&email.trim().toLowerCase()===String(env.FRED_OWNER_EMAIL).trim().toLowerCase());
}
async function readFredSnapshot(env,a){
 try{
  const row=await env.DB?.prepare('SELECT retrieved_at,payload FROM apex_fred_cache WHERE symbol=?').bind(a.symbol).first();
  if(!row)return null;
  const d=JSON.parse(row.payload);
  if(d.symbol!==a.symbol||d.providerSymbol!==a.providerSymbol||d.providerAccess!=='official_api'||d.dataKind!=='monthly_benchmark'||d.interval!=='1mo'||!Array.isArray(d.observations)||!d.observations.length||!d.observations.every(o=>finite(o.time)&&finite(o.value)&&o.value>0)||d.asOf!==iso(d.observations.at(-1).time)||!finite(row.retrieved_at))return null;
  return {data:d,at:row.retrieved_at};
 }catch{return null;}
}
async function writeFredSnapshot(env,a,data){
 try{
  await env.DB?.prepare("INSERT INTO apex_fred_cache(symbol,retrieved_at,payload) VALUES(?,?,?) ON CONFLICT(symbol) DO UPDATE SET retrieved_at=excluded.retrieved_at,payload=excluded.payload WHERE excluded.retrieved_at>=apex_fred_cache.retrieved_at AND json_extract(excluded.payload,'$.asOf')>=json_extract(apex_fred_cache.payload,'$.asOf')").bind(a.symbol,Date.now(),JSON.stringify(data)).run();
 }catch{/* Storage outage must not expose credentials or invalidate a successful observation. */}
}
function quoteOrHistory(data,quoteOnly){
 if(quoteOnly){const {observations,...quote}=data;return quote;}
 return data;
}
async function fredBenchmark(a,tf,quoteOnly,env={}){
 if(!quoteOnly&&tf!=='1mo')throw Error('Monthly benchmark only; no OHLC or intraday data');
 const officialKey=typeof env.FRED_API_KEY==='string'&&env.FRED_API_KEY.trim();
 const stored=await readFredSnapshot(env,a);
 const storedFresh=stored&&Date.now()-stored.at<FRED_TTL;
 if(stored&&(!officialKey||storedFresh))return quoteOrHistory({...stored.data,providerAccess:'official_api_cache',officialApiState:officialKey?'connected':'owner_refresh_required',cache:storedFresh?'fresh':'stale',warning:storedFresh?undefined:'Showing previously owner-refreshed monthly observations'},quoteOnly);
 const cacheKey='fred:'+(officialKey?'official:':'public:')+a.providerSymbol;
 const data=await cached(cacheKey,FRED_TTL,async()=>{
  let observations, bundled=false,providerAccess,officialApiState=officialKey?'unavailable':'not_configured';
  if(officialKey){
   try{observations=await fredOfficial(a,officialKey);providerAccess='official_api';officialApiState='connected';}catch{/* Use public routes, without leaking key or provider request URL. */}
  }
  if(!observations&&stored)return {...stored.data,providerAccess:'official_api_cache',refreshFailed:true,officialApiState:'unavailable'};
  if(!observations){
   try{const csv=await fetchUpstream('https://fred.stlouisfed.org/graph/fredgraph.csv?'+new URLSearchParams({id:a.providerSymbol}),'csv',6500);observations=parseFredCsv(csv,a.providerSymbol);providerAccess='public_csv';}
   catch{try{const html=await fetchUpstream('https://fred.stlouisfed.org/data/'+a.providerSymbol,'html',6500);observations=parseFredTable(html,a.providerSymbol);providerAccess='public_table';}
   catch{observations=parseFredCsv(["observation_date,"+a.providerSymbol,...FRED_FALLBACK[a.providerSymbol].map(r=>r.join(","))].join("\n"),a.providerSymbol);bundled=true;providerAccess='bundled_snapshot';}}
  }
  // Never regress from a previously obtained newer observation to an older bundled snapshot.
  const priorData=stored?.data||cache.get(cacheKey)?.data;
  if(priorData&&!priorData.bundledSnapshot&&Date.parse(priorData.asOf)>observations.at(-1).time){
   return {...priorData,refreshFailed:true,officialApiState};
  }
  const latest=observations.at(-1),prior=observations.at(-2);
  const consecutive=prior&&new Date(latest.time).getUTCFullYear()*12+new Date(latest.time).getUTCMonth()===new Date(prior.time).getUTCFullYear()*12+new Date(prior.time).getUTCMonth()+1;
  const previousClose=consecutive?prior.value:null;
  const result={symbol:a.symbol,providerSymbol:a.providerSymbol,dataKind:a.dataKind,interval:'1mo',source:'International Monetary Fund, Primary Commodity Prices via FRED',sourceUrl:'https://fred.stlouisfed.org/series/'+a.providerSymbol,copyright:'© IMF; data accessed via FRED',currency:'USD/metric ton',asOf:iso(latest.time),retrievedAt:bundled?FRED_SNAPSHOT_DATE:new Date().toISOString(),bundledSnapshot:bundled,providerAccess,officialApiState,price:latest.value,previousClose,changePct:previousClose?(latest.value/previousClose-1)*100:null,changePeriod:'month',observations};
  if(providerAccess==='official_api')await writeFredSnapshot(env,a,result);
  return result;
 });
 const result=data.bundledSnapshot?{...data,cache:'stale',warning:'FRED refresh failed; showing verified source-table snapshot retrieved '+FRED_SNAPSHOT_DATE}:data.refreshFailed?{...data,cache:'stale',warning:'FRED refresh unavailable; retaining newer prior observations'}:data;
 return quoteOrHistory(result,quoteOnly);
}
export async function market(symbol,tf,quoteOnly,env={}){
 const a=await resolve(symbol);if(!a)throw Error('Unknown symbol');
 if(a.dataKind==='monthly_benchmark')return fredBenchmark(a,tf,quoteOnly,env);
 if(!TIMEFRAMES[tf])throw Error('Unsupported interval');
 return cached((env.TWELVE_DATA_API_KEY?'td:':'public:')+symbol+':'+tf+':'+quoteOnly,quoteOnly?120000:60000,async()=>{
  let err;
  if(env.TWELVE_DATA_API_KEY && twelveMapping(a)){try{return await twelve(a,tf,quoteOnly,env.TWELVE_DATA_API_KEY);}catch(e){err=e;}}
  try{return await yahoo(a,tf,quoteOnly);}catch(e){err=e;}
  if(a.category==='crypto'&&!a.dynamic)try{return await coinbase(a,tf,quoteOnly);}catch(e){err=e;}
  throw err;
 });
}
function unxml(t){return t.replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g,'$1').replace(/&(?:amp|lt|gt|quot|apos|#39|#\d+|#x[\da-f]+);/gi,m=>{const named={'&amp;':'&','&lt;':'<','&gt;':'>','&quot;':'"','&apos;':"'",'&#39;':"'"};if(named[m])return named[m];let n=m.startsWith('&#x')?parseInt(m.slice(3,-1),16):parseInt(m.slice(2,-1));return n>=0&&n<=0x10ffff?String.fromCodePoint(n):'';}).trim();}
const field=(item,key)=>unxml(item.match(new RegExp('<'+key+'(?:\\s[^>]*)?>([\\s\\S]*?)</'+key+'>','i'))?.[1]||'');
export function parseNews(xml,fallbackPublisher='Publisher not supplied'){
 return [...xml.matchAll(/<item(?:\s[^>]*)?>([\s\S]*?)<\/item>/gi)].map(m=>{const item=m[1],url=field(item,'link'),time=Date.parse(field(item,'pubDate'));
 return {headline:field(item,'title'),source:field(item,'source')||field(item,'News:Source')||fallbackPublisher,url,time:iso(time)};
 }).filter(x=>x.headline&&/^https?:\/\//i.test(x.url)&&x.time).sort((a,b)=>Date.parse(b.time)-Date.parse(a.time)).slice(0,15);
}
function dedupeArticles(items){
 const seen=new Set();return items.filter(a=>{const k=a.headline.toLowerCase().replace(/\s+/g,' ').trim();if(seen.has(k))return false;seen.add(k);return true;}).sort((a,b)=>Date.parse(b.time)-Date.parse(a.time)).slice(0,15);
}
export function parseYahooNews(data){
 return dedupeArticles((Array.isArray(data?.news)?data.news:[]).map(a=>({headline:typeof a.title==='string'?a.title.trim():'',source:a.publisher||'Yahoo Finance',url:a.link,time:iso(num(a.providerPublishTime)*1000)})).filter(a=>a.headline&&typeof a.url==='string'&&/^https?:\/\//i.test(a.url)&&a.time));
}
function newsQuery(a){return a.name.replace(/\s*\([^)]*\)/g,'')+' '+(a.category==='equities'?'stock':a.category==='crypto'?'crypto':'market');}
async function rssNews(url,source,publisher){
 const xml=await fetchUpstream(url,'xml',5000);
 if(!/<rss\b/i.test(xml))throw Error('Invalid RSS feed');
 const articles=dedupeArticles(parseNews(xml,publisher));if(!articles.length)throw Error('No matching articles');
 return {source,articles};
}
async function yahooNews(a){
 const q=a.dataKind==='monthly_benchmark'?newsQuery(a):a.providerSymbol||newsQuery(a);const d=await fetchUpstream('https://query2.finance.yahoo.com/v1/finance/search?'+new URLSearchParams({q,quotesCount:'0',newsCount:'15'}),'json',5000);
 const articles=parseYahooNews(d);if(!articles.length)throw Error('No matching articles');
 return {source:'Yahoo Finance news search',articles};
}
async function getNewsSnapshot(env,symbol){
 if(!env.DB)return null;
 try{const row=await env.DB.prepare('SELECT payload,retrieved_at FROM apex_news_cache WHERE symbol = ?').bind(symbol).first();
 if(!row||Date.now()-row.retrieved_at>86400000*3)return null;
 const d=JSON.parse(row.payload);return Array.isArray(d.articles)&&d.articles.length?{...d,cachedAt:row.retrieved_at}:null;
 }catch{return null;}
}
async function putNewsSnapshot(env,symbol,d){
 if(!env.DB)return;try{await env.DB.prepare('INSERT INTO apex_news_cache (symbol,retrieved_at,payload) VALUES (?,?,?) ON CONFLICT(symbol) DO UPDATE SET retrieved_at=excluded.retrieved_at,payload=excluded.payload').bind(symbol,Date.now(),JSON.stringify(d)).run();}catch{}
}
export async function news(symbol,env={}){
 const a=await resolve(symbol);if(!a)throw Error('Unknown symbol');
 const key='news-v2:'+symbol;
 // Persist successful, timestamped snapshots across worker isolates; don't store synthetic headlines.
 const prior=await getNewsSnapshot(env,symbol);
 if(prior&&Date.now()-prior.cachedAt<300000){const {cachedAt,...d}=prior;return {...d,cache:'fresh'};}
 try{return await cached(key,300000,async()=>{
   const q=newsQuery(a);
   const params=new URLSearchParams({q,hl:'en-US',gl:'US',ceid:'US:en'});
   let feed;try{feed=await yahooNews(a);}catch{
    const alternatives=[
     rssNews('https://www.bing.com/news/search?'+new URLSearchParams({q,format:'rss'}),'Bing News RSS','Bing News feed'),
     rssNews('https://news.google.com/rss/search?'+params,'Google News RSS','Google News feed')
    ];
    if(a.providerSymbol&&a.dataKind!=='monthly_benchmark')alternatives.unshift(rssNews('https://feeds.finance.yahoo.com/rss/2.0/headline?'+new URLSearchParams({s:a.providerSymbol,region:'US',lang:'en-US'}),'Yahoo Finance RSS','Yahoo Finance feed'));
    try{feed=await Promise.any(alternatives);}catch{throw Error('All configured news feeds are temporarily unavailable');}
   }
   const d={symbol,...feed,retrievedAt:new Date().toISOString()};
   await putNewsSnapshot(env,symbol,d);return d;
 });}catch(e){
  if(prior){const {cachedAt,...d}=prior;return {...d,cache:'stale',warning:'Live feeds unavailable; showing last successful news snapshot.'};}
  throw e;
 }
}
export function indicators(candles){
 let ema=[],rsi=Array(candles.length).fill(null),g=0,l=0;
 for(let i=0;i<candles.length;i++){
  let c=candles[i].close;ema.push(i?0.2*c+0.8*ema[i-1]:c);
  if(!i)continue;let delta=c-candles[i-1].close;
  if(i<=14){g+=Math.max(delta,0)/14;l+=Math.max(-delta,0)/14;}
  else{g=(g*13+Math.max(delta,0))/14;l=(l*13+Math.max(-delta,0))/14;}
  if(i>=14)rsi[i]=l===0?(g===0?50:100):100-100/(1+g/l);
 }
 return {ema9:ema,rsi14:rsi};
}
const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'content-type':'application/json; charset=utf-8','cache-control':'no-store'}});
export async function api(request,env={}){
 const u=new URL(request.url),parts=u.pathname.split('/').filter(Boolean);
 if(u.pathname==='/api/v1/watchlist')return watchlist(request,env,resolve);
 if(request.method!=='GET')return json({error:'Method not allowed'},405);
 const fredRefreshAuthorized=fredOwner(request,env);
 const marketEnv=fredRefreshAuthorized?env:{...env,FRED_API_KEY:undefined,FRED_OWNER_EMAIL:undefined};
 if(u.pathname==='/api/v1/health')return json({status:'ok',provider:env.TWELVE_DATA_API_KEY?'Twelve Data + public fallback':'Public feeds',fredApiConfigured:!!env.FRED_API_KEY,fredRefreshAuthorized,watchlistStorage:await storageHealth(env),note:'Health checks the application, not upstream availability.'});
 if(u.pathname==='/api/v1/instruments'){
  const query=u.searchParams.get('q')?.trim(), exchange=u.searchParams.get('exchange')?.trim() || '';
  if(query===undefined && !exchange)return json({instruments:catalog()});
  if((!query && !exchange) || query?.length>100 || exchange.length>60)return json({error:'Invalid search'},400);
  const result=await discover(query||exchange,exchange);
  return json(result,result.warning && !result.instruments.length ? 503 : 200);
 }
 if(u.pathname==='/api/v1/market/quotes'){
  const symbols=[...new Set((u.searchParams.get('symbols')||'').split(',').filter(Boolean))];
  if(!symbols.length||symbols.length>8||!(await Promise.all(symbols.map(resolve))).every(Boolean))return json({error:'Supply 1–8 supported symbols'},400);
  const quotes=await Promise.all(symbols.map(async symbol=>{try{return await market(symbol,'1d',true,marketEnv);}catch(e){return {symbol,error:e.message};}}));
  return json({quotes});
 }
 const kind=parts[2], symbol=u.searchParams.get('symbol')||'';
 const asset=await resolve(symbol);
 if(!asset)return json({error:'Unknown or missing symbol'},400);
 try{
  if(kind==='news')return json(await news(symbol,env));
  if(kind==='market'&&parts[3]==='quote')return json(await market(symbol,'1d',true,marketEnv));
  if(kind==='market'&&['history','indicators'].includes(parts[3])){
    const interval=u.searchParams.get('interval')||'1d';const monthly=asset.dataKind==='monthly_benchmark';
    if(monthly?interval!=='1mo':!TIMEFRAMES[interval])return json({error:monthly?'Monthly benchmark only (1mo); no OHLC data':'Invalid interval'},400);
    const data=await market(symbol,interval,false,marketEnv);
    if(monthly)return parts[3]==='indicators'?json({error:'OHLC indicators unavailable for monthly benchmark'},400):json(data);
    const ind=indicators(data.candles);
    return json(parts[3]==='indicators'?{symbol,interval,source:data.source,asOf:data.asOf,...ind}:{...data,...ind});
  }
  return json({error:'Not found'},404);
 }catch(e){return json({symbol,error:e.message},503);}
}
