import test from 'node:test';
import assert from 'node:assert/strict';
import {api,indicators,parseNews} from './src/market.mjs';
import worker from './dist/server/index.js';
const sample=Array.from({length:20},(_,i)=>({close:i+1}));
test('Wilder RSI warmup, trend and EMA',()=>{const r=indicators(sample);assert.equal(r.ema9[0],1);assert.equal(r.rsi14[13],null);assert.equal(r.rsi14[14],100);assert.equal(indicators(sample.map(()=>({close:4}))).rsi14[19],50);});
test('RSS parser normalizes publisher, HTML entities and timestamp',()=>{const r=parseNews('<rss><item><title>A &amp; B</title><link>https://example.com/story</link><source>Publisher</source><pubDate>Wed, 16 Dec 2026 09:00:00 GMT</pubDate></item></rss>');assert.equal(r[0].headline,'A & B');assert.equal(r[0].source,'Publisher');});
test('GET health, instruments, unknown symbol and unsupported interval',async()=>{for(const [p,status] of [['health',200],['instruments',200],['market/history?symbol=INVALID',400],['market/history?symbol=NVDA&interval=x',400],['market/quotes?symbols=NVDA,INVALID',400]]){const r=await api(new Request('http://localhost/api/v1/'+p));assert.equal(r.status,status);}});
test('Provider response normalized without fabricated candles, and failure marked unavailable',async()=>{
 const original=globalThis.fetch;
 try{
  const stamps=[1764547200,1764633600,1764720000];
  globalThis.fetch=async()=>new Response(JSON.stringify({chart:{result:[{timestamp:stamps,meta:{currency:'USD',regularMarketPrice:102,regularMarketTime:stamps[2]+2000,exchangeTimezoneName:'UTC'},indicators:{quote:[{open:[98,99,100],high:[101,102,103],low:[97,98,99],close:[99,100,102],volume:[100,200,300]}]}}]}}));
  const q=await api(new Request('http://x/api/v1/market/quote?symbol=NVDA'));const d=await q.json();assert.equal(d.price,102);assert.equal(d.previousClose,100);assert.ok(Math.abs(d.changePct-2)<1e-9);
  const h=await api(new Request('http://x/api/v1/market/history?symbol=NVDA&interval=1d'));const hd=await h.json();assert.equal(hd.candles.length,3);assert.equal(hd.candles[1].close,100);assert.equal(hd.rsi14[2],null);
  globalThis.fetch=async()=>new Response('rate limited',{status:429});
  const bad=await api(new Request('http://x/api/v1/market/history?symbol=AAPL'));assert.equal(bad.status,503);assert.equal((await bad.json()).price,undefined);
 }finally{globalThis.fetch=original;}
});
test('Worker serves UI and application assets',async()=>{for(const p of ['/','/app.js','/style.css','/assets.js','/api/v1/health']){const r=await worker.fetch(new Request('http://localhost'+p));assert.equal(r.status,200);assert.ok((await r.text()).length>20);}});

import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {news} from './src/market.mjs';
function database(){
 const sql=new DatabaseSync(':memory:');sql.exec(readFileSync('drizzle/0000_apex_state.sql','utf8'));sql.exec(readFileSync('drizzle/0001_fred_cache.sql','utf8'));
 const db={prepare(statement){const stmt=sql.prepare(statement);const wrap=(args=[])=>({bind(...values){return wrap(values)},async all(){return {results:stmt.all(...args)}},async first(){return stmt.get(...args)||null},async run(){return stmt.run(...args)}});return wrap()},async batch(queries){return Promise.all(queries.map(q=>q.run()))}};
 return {db,sql};
}
test('Personal watchlist persistence, import, removal and isolation',async()=>{
 const {db,sql}=database(),env={DB:db};
 async function req(user,body){const headers={'content-type':'application/json'};if(user)headers['oai-authenticated-user-id']=user;const r=await api(new Request('https://terminal.example/api/v1/watchlist',{method:body?'POST':'GET',headers,body:body?JSON.stringify(body):undefined}),env);return [r.status,await r.json()]}
 try{
  assert.equal((await req(null))[0],401);
  assert.deepEqual((await req('alpha'))[1].symbols,[]);
  assert.deepEqual((await req('alpha',{action:'add',symbol:'NVDA'}))[1].symbols,['NVDA']);
  assert.deepEqual((await req('alpha',{action:'import',symbols:['NVDA','AAPL','AAPL']}))[1].symbols.sort(),['AAPL','NVDA']);
  assert.deepEqual((await req('beta'))[1].symbols,[]);
  assert.equal((await req('alpha',{action:'add',symbol:'INVALID'}))[0],400);
  assert.deepEqual((await req('alpha',{action:'remove',symbol:'NVDA'}))[1].symbols,['AAPL']);
  assert.deepEqual((await req('alpha'))[1].symbols,['AAPL']);
  const health=await api(new Request('https://terminal.example/api/v1/health'),env);assert.equal((await health.json()).watchlistStorage,'available');
 }finally{sql.close()}
});
test('Local app has explicit browser watchlist mode',async()=>{const r=await api(new Request('http://localhost/api/v1/watchlist'));assert.deepEqual(await r.json(),{mode:'local',symbols:[]})});
test('News failover and persisted stale snapshot when all feeds fail',async()=>{
 const {db,sql}=database(),original=globalThis.fetch;
 try{
  let calls=[];
  globalThis.fetch=async(url)=>{calls.push(String(url));return String(url).includes('feeds.finance.yahoo.com')?new Response('<rss><channel><item><title>Provider headline</title><link>https://example.com/real</link><pubDate>Wed, 16 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>'):new Response('down',{status:503})};
  const d=await news('NVDA',{DB:db});assert.equal(d.source,'Yahoo Finance RSS');assert.equal(d.articles[0].headline,'Provider headline');assert.ok(calls.some(u=>u.includes('finance/search')));
  // Seed a previous-isolate snapshot for a distinct symbol and force its refresh.
  sql.prepare('INSERT INTO apex_news_cache VALUES (?,?,?)').run('AAPL',Date.now()-600000,JSON.stringify({...d,symbol:'AAPL'}));
  globalThis.fetch=async()=>new Response('down',{status:503});
  const stale=await news('AAPL',{DB:db});assert.equal(stale.cache,'stale');assert.equal(stale.articles[0].headline,'Provider headline');
  await assert.rejects(()=>news('BTC',{DB:db}),/unavailable/);
 }finally{globalThis.fetch=original;sql.close()}
});

test('AI gateway serves the dashboard module and reports unconfigured inference', async () => {
  const js = await worker.fetch(new Request('http://localhost/ai.js'));
  assert.equal(js.status, 200);
  assert.match(await js.text(), /initializeResearch/);
  const response = await worker.fetch(new Request('http://localhost/api/v1/ai/tools'));
  assert.equal(response.status, 503);
  assert.deepEqual(await response.json(), {detail: 'APEX AI is temporarily unavailable.'});
});

test('AI proxy forwards JSON and SSE while stripping caller-supplied identity headers', async () => {
  const {proxyAI} = await import('./src/ai-proxy.mjs');
  const env = {APEX_AI_URL:'http://127.0.0.1:8091', APEX_AI_GATEWAY_TOKEN:'gateway-only'};
  const response = await proxyAI(new Request('http://localhost/api/v1/ai/executions', {
    method:'POST', body:'{"message":"Research"}',
    headers:{'content-type':'application/json','X-APEX-Account':'forged','X-APEX-Gateway-Token':'wrong'},
  }), env, async (url, options) => {
    assert.equal(url.href, 'http://127.0.0.1:8091/api/v1/ai/executions');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers.get('x-apex-account'), null);
    assert.equal(options.headers.get('x-apex-gateway-token'), 'gateway-only');
    assert.deepEqual(await new Response(options.body).json(), {message:'Research'});
    return new Response('event: planning\ndata: {}\n\n', {
      headers:{'content-type':'text/event-stream','set-cookie':'apex_ai_session=example; HttpOnly'},
    });
  });
  assert.equal(response.headers.get('content-type'), 'text/event-stream');
  assert.match(response.headers.get('set-cookie'), /HttpOnly/);
  assert.match(await response.text(), /event: planning/);
});

import {ASSETS} from './src/assets.mjs';
import vm from 'node:vm';
test('Commodity catalog identifies distinct contracts; unsupported contracts never fetch substitutes',async()=>{
 assert.equal(ASSETS.ALI.providerSymbol,'ALI=F');
 assert.equal(ASSETS.HRC.providerSymbol,'HRC=F');
 assert.equal(ASSETS.IRON.providerSymbol,null);
 assert.equal(ASSETS.COAL.providerSymbol,null);
 const original=globalThis.fetch;let calls=0;
 try{globalThis.fetch=async()=>{calls++;throw Error('not expected')};for(const symbol of ['COAL','IRON']){const r=await api(new Request('http://x/api/v1/market/history?symbol='+symbol));assert.equal(r.status,503);assert.match((await r.json()).error,/verified provider mapping/);}assert.equal(calls,0);}finally{globalThis.fetch=original}
});
test('Commodity feed uses configured contract and rejects upstream symbol mismatch',async()=>{
 const original=globalThis.fetch;
 try{const seen=[];globalThis.fetch=async(url)=>{seen.push(String(url));return new Response(JSON.stringify({chart:{result:[{meta:{symbol:'ALI=F',currency:'USD'},timestamp:[1764547200],indicators:{quote:[{open:[100],high:[105],low:[95],close:[103],volume:[1]}]}}]}}))};
 const a=await api(new Request('http://x/api/v1/market/history?symbol=ALI'));assert.equal(a.status,200);assert.equal((await a.json()).providerSymbol,'ALI=F');assert.match(seen[0],/ALI%3DF/);
 const h=await api(new Request('http://x/api/v1/market/history?symbol=HRC'));assert.equal(h.status,503);assert.match((await h.json()).error,/different instrument/);
 }finally{globalThis.fetch=original}
});
test('Header never displays the previously selected instrument or its currency',()=>{
 const elements=new Map();const getElementById=id=>{if(!elements.has(id))elements.set(id,{});return elements.get(id)};
 const context=vm.createContext({ASSETS,document:{getElementById},localStorage:{getItem:()=>null}});
 const script=readFileSync('src/app.js','utf8').split('function renderSaved()')[0].replace(/^(?:import [^\n]*\n)+/,'');
 vm.runInContext(script+'\nstate.activeSymbol="COAL";state.history={symbol:"NVDA",price:141.22,currency:"USD"};syncHeader();',context);
 assert.equal(elements.get('activeAssetPrice').textContent,'—');assert.match(elements.get('quoteDetails').innerHTML,/No verified market feed/);
 vm.runInContext('state.activeSymbol="ALI";state.quotes.ALI={symbol:"ALI",price:2800,currency:"USD"};syncHeader();',context);
 assert.equal(elements.get('activeAssetPrice').textContent,'2,800.00 USD');
});

import {parseFredCsv} from './src/market.mjs';
test('FRED monthly benchmark parsing rejects wrong series and skips missing data without inventing OHLC',()=>{
 const rows=parseFredCsv('observation_date,PCOALAUUSDM\n2026-08-01,100\n2026-09-01,.\n2026-10-01,110','PCOALAUUSDM');
 assert.deepEqual(rows.map(r=>r.value),[100,110]);
 assert.throws(()=>parseFredCsv('observation_date,PIORECRUSDM\n2026-10-01,110','PCOALAUUSDM'),/different/);
});
test('Monthly commodity API shares one fetch for quote/history, rejects intraday and does not fabricate OHLC',async()=>{
 const orig=globalThis.fetch;let count=0;
 try{
  globalThis.fetch=async url=>{count++;const id=new URL(url).searchParams.get('id');return new Response('observation_date,'+id+'\n2026-09-01,100\n2026-10-01,110')};
  for(const symbol of ['COAL_AU','IRON_BENCH']){
   const q=await(await api(new Request('http://x/api/v1/market/quote?symbol='+symbol))).json();
   assert.equal(q.price,110);assert.equal(q.changePeriod,'month');assert.ok(Math.abs(q.changePct-10)<1e-8);assert.equal(q.open,undefined);
   const h=await(await api(new Request('http://x/api/v1/market/history?symbol='+symbol+'&interval=1mo'))).json();
   assert.equal(h.observations.length,2);assert.equal(h.candles,undefined);assert.equal(h.interval,'1mo');
   assert.equal((await api(new Request('http://x/api/v1/market/history?symbol='+symbol+'&interval=1d'))).status,400);
  }
  assert.equal(count,2);
 }finally{globalThis.fetch=orig}
});

test('Provider outage returns the verified, dated FRED snapshot, not invented or current values',async()=>{
 const {api:isolatedApi}=await import('./src/market.mjs?fred-fallback-test');
 const original=globalThis.fetch;
 try{
  globalThis.fetch=async()=>new Response('unavailable',{status:520});
  for(const [symbol,expected] of [['COAL_AU',157.6607143],['IRON_BENCH',93.4238095238]]){
   const d=await(await isolatedApi(new Request('http://x/api/v1/market/history?symbol='+symbol+'&interval=1mo'))).json();
   assert.equal(d.observations.length,36);assert.equal(d.price,expected);assert.equal(d.cache,'stale');
   assert.equal(d.retrievedAt,'2026-12-20');assert.equal(d.asOf,'2026-11-01T00:00:00.000Z');assert.equal(d.bundledSnapshot,true);
  }
 }finally{globalThis.fetch=original}
});

test('Browse and search list functional benchmarks, preserve explicitly saved legacy futures',()=>{
 const ctx=vm.createContext({ASSETS});
 const source=readFileSync('src/app.js','utf8').split('function visibleInstruments(')[1].split('function renderWatchlist(')[0];
 vm.runInContext('function visibleInstruments('+source,ctx);
 for(const search of ['','coal','iron']){
  const visible=vm.runInContext('visibleInstruments('+JSON.stringify(search)+',false,"commodities",[]).map(a=>a.symbol)',ctx);
  assert.ok(!visible.includes('COAL')&&!visible.includes('IRON'));
  if(search!=='iron')assert.ok(visible.includes('COAL_AU'));
  if(search!=='coal')assert.ok(visible.includes('IRON_BENCH'));
 }
 assert.equal(vm.runInContext('visibleInstruments("",true,"commodities",["COAL"])[0].alternativeSymbol',ctx),'COAL_AU');
});

test('Official FRED API uses server key, normalizes JSON, reuses cache and never exposes the key',async()=>{
 const {api:officialApi}=await import('./src/market.mjs?official-fred-test');
 const original=globalThis.fetch,key='test-only-not-a-real-key';let calls=0;
 try{
  globalThis.fetch=async(url)=>{calls++;const u=new URL(url);assert.equal(u.hostname,'api.stlouisfed.org');assert.equal(u.pathname,'/fred/series/observations');assert.equal(u.searchParams.get('api_key'),key);assert.equal(u.searchParams.get('series_id'),'PCOALAUUSDM');assert.equal(u.searchParams.get('file_type'),'json');return new Response(JSON.stringify({observations:[{date:'2026-11-01',value:'157.66'},{date:'2026-10-01',value:'158.80'},{date:'2026-09-01',value:'.'}]}))};
  const {db}=database();const env={DB:db,FRED_API_KEY:key,FRED_OWNER_EMAIL:'owner@example.test'};
  const owner={headers:{'oai-authenticated-user-id':'owner-id','oai-authenticated-user-email':'owner@example.test'}};
  const history=await(await officialApi(new Request('http://x/api/v1/market/history?symbol=COAL_AU&interval=1mo',owner),env)).json();
  assert.equal(history.providerAccess,'official_api');assert.equal(history.officialApiState,'connected');assert.equal(history.price,157.66);assert.equal(history.observations.length,2);assert.equal(history.candles,undefined);assert.ok(!JSON.stringify(history).includes(key));
  const q=await(await officialApi(new Request('http://x/api/v1/market/quote?symbol=COAL_AU'),env)).json();assert.equal(q.providerAccess,'official_api_cache');assert.equal(q.officialApiState,'owner_refresh_required');assert.equal(q.price,157.66);assert.ok(!JSON.stringify(q).includes(key));assert.equal(calls,1);
  const {api:restarted}=await import('./src/market.mjs?fresh-worker');
  const wrong={headers:{'oai-authenticated-user-id':'other-id','oai-authenticated-user-email':'other@example.test'}};
  const other=await(await restarted(new Request('http://x/api/v1/market/quote?symbol=COAL_AU',wrong),env)).json();assert.equal(other.providerAccess,'official_api_cache');assert.equal(other.price,157.66);assert.equal(calls,1);
  const health=await(await officialApi(new Request('http://x/api/v1/health'),env)).json();assert.equal(health.fredApiConfigured,true);assert.equal(health.fredRefreshAuthorized,false);assert.ok(!JSON.stringify(health).includes(key));
 }finally{globalThis.fetch=original}
});
test('Official API rejection falls back to public CSV and reports the access mode',async()=>{
 const {api:officialApi}=await import('./src/market.mjs?official-fred-fallback-test');
 const original=globalThis.fetch;
 try{
  globalThis.fetch=async url=>new URL(url).hostname==='api.stlouisfed.org'?new Response('bad key',{status:400}):new Response('observation_date,PIORECRUSDM\n2026-10-01,94.31\n2026-11-01,93.42');
  const q=await(await officialApi(new Request('http://x/api/v1/market/quote?symbol=IRON_BENCH',{headers:{'oai-authenticated-user-id':'owner','oai-authenticated-user-email':'owner@example.test'}}),{FRED_API_KEY:'test-key',FRED_OWNER_EMAIL:'owner@example.test'})).json();
  assert.equal(q.providerAccess,'public_csv');assert.equal(q.officialApiState,'unavailable');assert.equal(q.price,93.42);assert.ok(!JSON.stringify(q).includes('test-key'));
 }finally{globalThis.fetch=original}
});

test('Anonymous and other signed-in visitors cannot call the official FRED API even before first refresh',async()=>{
 const {api}=await import('./src/market.mjs?fred-owner-deny');
 const original=globalThis.fetch;let official=0;
 try{
  globalThis.fetch=async url=>{if(new URL(url).hostname==='api.stlouisfed.org')official++;return new Response('unavailable',{status:520})};
  const env={FRED_API_KEY:'not-a-real-key',FRED_OWNER_EMAIL:'owner@example.test'};
  for(const headers of [{},{'oai-authenticated-user-email':'owner@example.test'},{'oai-authenticated-user-id':'other','oai-authenticated-user-email':'other@example.test'}]){
   const q=await(await api(new Request('http://x/api/v1/market/quote?symbol=IRON_BENCH',{headers}),env)).json();
   assert.equal(q.providerAccess,'bundled_snapshot');
  }
  assert.equal(official,0);
 }finally{globalThis.fetch=original}
});

test('AI proxy refuses redirects without forwarding the gateway credential', async () => {
  const {proxyAI} = await import('./src/ai-proxy.mjs');
  let forwarded;
  const response = await proxyAI(new Request('https://apex.example/api/v1/ai/capabilities'), {
    APEX_AI_URL: 'https://backend.example',
    APEX_AI_GATEWAY_TOKEN: 'test-token',
  }, async (url, options) => {
    forwarded = {url, options};
    return Response.redirect('https://other.example/', 307);
  });
  assert.equal(forwarded.url.origin, 'https://backend.example');
  assert.equal(forwarded.options.redirect, 'manual');
  assert.equal(forwarded.options.headers.get('X-APEX-Gateway-Token'), 'test-token');
  assert.equal(response.status, 503);
  assert.equal(response.headers.get('location'), null);
});

test('AI research resolves gold and silver names without changing the submitted question', async () => {
  const {proxyAI} = await import('./src/ai-proxy.mjs');
  const original = 'compare recent returns of gold and silver';
  const response = await proxyAI(new Request('http://localhost/api/v1/ai/executions', {
    method: 'POST',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify({message: original, selected_symbol: 'NVDA'}),
  }), {APEX_AI_URL: 'http://127.0.0.1:8091'}, async (_url, options) => {
    const forwarded = await new Response(options.body).json();
    assert.equal(forwarded.message.split('\n')[0], original);
    assert.match(forwarded.message, /Gold futures = XAU/);
    assert.match(forwarded.message, /Silver futures = XAG/);
    assert.equal(forwarded.selected_symbol, 'NVDA');
    return Response.json({execution_id: 'example'});
  });
  assert.equal(response.status, 200);
});

test('Research trace retains concurrent tool calls and clears only the finished call', () => {
  const source = readFileSync('src/ai.js', 'utf8');
  const element = () => ({
    children: [],
    append(child) { this.children.push(child); },
    get firstChild() { return this.children[0]; },
    insertBefore(child, before) { this.children.splice(this.children.indexOf(before), 0, child); return child; },
  });
  const {traceEvent} = vm.runInNewContext(
    source.slice(0, source.indexOf('export function initializeResearch')) + '\n({traceEvent})',
    {document: {createElement: element}},
  );
  const agents = new Map();
  const container = element();
  function send(kind, fields) {
    traceEvent(container, agents, {agent_id: 'a', role: 'Risk analyst', kind,
      at: '2026-12-20T00:00:00Z', message: kind, ...fields});
  }
  send('agent_status', {status:'running'});
  send('tool_started', {call_id:'1', tool:'history'});
  send('tool_started', {call_id:'2', tool:'news'});
  send('tool_finished', {call_id:'1', tool:'history'});
  const summary = agents.get('a').panel.firstChild;
  assert.match(summary.textContent, /running · news/);
  assert.doesNotMatch(summary.textContent, /history/);
  send('agent_status', {status:'cancelled'});
  assert.equal(summary.textContent, 'Risk analyst · cancelled');
});

test('Discovery validates listings, caches requests and restores a saved ticker on a cold worker',async()=>{
  const {db,sql}=database();
  const original=globalThis.fetch;
  const searches=[];
  const listing={symbol:'SBUX',shortname:'Starbucks Corporation',exchDisp:'NASDAQ',exchange:'NMS',quoteType:'EQUITY'};
  globalThis.fetch=async url=>{
    const {pathname,searchParams}=new URL(url);
    if(pathname.includes('/chart/')){
      assert.equal(pathname,'/v8/finance/chart/SBUX');
      return Response.json({chart:{result:[{meta:{symbol:'SBUX',currency:'USD'},timestamp:[1764547200,1764633600],
        indicators:{quote:[{open:[100,101],high:[102,103],low:[99,100],close:[101,102]}]}}]}});
    }
    if(searchParams.get('newsCount')==='15') {
      assert.equal(searchParams.get('q'),'SBUX');
      return Response.json({news:[{title:'Coffee',publisher:'Wire',link:'https://example.test/news',providerPublishTime:1764633600}]});
    }
    searches.push(searchParams.get('q'));
    return Response.json({quotes:[listing,{...listing,symbol:'BAD?/'},{...listing,symbol:'NOEX',exchDisp:'',exchange:''},
      {...listing,symbol:'BOGUS',isYahooFinance:false},{...listing,symbol:'XAU'}]});
  };
  try {
    const {api:first}=await import('./src/market.mjs?discovery');
    const get=(worker,path)=>worker(new Request('https://example.test/api/v1/'+path));
    const [a,b]=await Promise.all([get(first,'instruments?q=Starbucks'),get(first,'instruments?q=starbucks&exchange=NASDAQ')]);
    for(const response of [a,b])assert.deepEqual((await response.json()).instruments.map(x=>x.symbol),['SBUX']);
    assert.equal(searches.length,1);
    assert.equal((await (await get(first,'instruments?q=SBUX&exchange=NYSE')).json()).instruments.length,0);
    assert.equal((await (await get(first,'market/quote?symbol=SBUX')).json()).price,102);
    assert.equal((await (await get(first,'market/history?symbol=SBUX')).json()).candles.length,2);
    assert.equal((await (await get(first,'news?symbol=SBUX')).json()).articles[0].headline,'Coffee');
    const watch=(worker,body)=>worker(new Request('https://example.test/api/v1/watchlist',{
      method:body?'POST':'GET',headers:{'content-type':'application/json','oai-authenticated-user-id':'owner'},
      body:body?JSON.stringify(body):undefined
    }),{DB:db});
    assert.deepEqual((await (await watch(first,{action:'add',symbol:'SBUX'})).json()).symbols,['SBUX']);
    const {api:cold}=await import('./src/market.mjs?cold');
    assert.deepEqual((await (await watch(cold)).json()).symbols,['SBUX']);
    assert.equal((await (await get(cold,'market/quotes?symbols=SBUX')).json()).quotes[0].price,102);
    assert.equal(searches.at(-1),'SBUX');
    assert.equal((await get(cold,'market/history?symbol=BOGUS')).status,400);
  } finally {
    globalThis.fetch=original;
    sql.close();
  }
});
