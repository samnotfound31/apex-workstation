import {initializeResearch} from '/ai.js';
import {ASSETS, validTicker} from '/assets.js';
const $=id=>document.getElementById(id);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const format=x=>Number.isFinite(x)?x.toLocaleString('en-US',{maximumFractionDigits:x<1?5:x<10?3:2,minimumFractionDigits:2}):'—';
function formatQuote(sym,val){return format(val)+(Number.isFinite(val)&&ASSETS[sym]?.unit==='%'?'%':'');}
const sign=x=>Number.isFinite(x)?(x>=0?'+':'')+x.toFixed(2)+'%':'—';
const color=x=>!Number.isFinite(x)?'neutral':x>=0?'positive':'negative';
const asTime=x=>x?new Date(x).toLocaleString():'—';
const isBenchmark=s=>ASSETS[s]?.dataKind==='monthly_benchmark';
const asMonth=x=>x?new Date(x).toISOString().slice(0,7):'—';
const fredAccess=d=>d?.providerAccess==='official_api'?'Official FRED API':d?.providerAccess==='official_api_cache'?'Owner-refreshed FRED cache':d?.providerAccess==='public_csv'?'Public CSV':d?.providerAccess==='public_table'?'Public data table':d?.bundledSnapshot?'Verified snapshot':'Waiting for data';
let saved=[];
try {
 const stored=JSON.parse(localStorage.getItem('apex-watchlist-v1')||'[]');
 saved=stored.filter(validTicker);
} catch {}
const newsBySymbol=new Map();
const state={view:'browse',watchMode:'loading',watchPending:false,newsMeta:null,activeSymbol:'NVDA',category:'equities',search:'',timeframe:'1d',graphMode:'candle',candles:[],observations:[],ema9:[],rsi14:[],hoverIndex:null,newsMarkers:[],articles:[],saved,quotes:{},history:null};
let historySeq=0,newsSeq=0;
async function get(path,params={}){const r=await fetch('/api/v1/'+path+'?'+new URLSearchParams(params),{cache:'no-store'});const d=await r.json();if(!r.ok)throw Error(d.error||'Request failed');return d;}
async function searchInstruments(query) {
 const response=await get('instruments',{q:query});
 for(const asset of response.instruments) {
  if(!Object.hasOwn(ASSETS,asset.symbol)) ASSETS[asset.symbol]=asset;
 }
 return response;
}
async function restoreSaved(symbols) {
 const unknown=symbols.filter(symbol=>!Object.hasOwn(ASSETS,symbol));
 for(let i=0;i<unknown.length;i+=6) {
  await Promise.allSettled(unknown.slice(i,i+6).map(searchInstruments));
 }
}
function showToast(msg){$('toastText').textContent=msg;$('toastBanner').classList.remove('hidden');clearTimeout(window._toast);window._toast=setTimeout(()=>$('toastBanner').classList.add('hidden'),3500);}
function quoteRow(a){const q=state.quotes[a.symbol];return '<div class="quote-right"><strong>'+formatQuote(a.symbol,q?.price)+'</strong><small class="'+color(q?.changePct)+'">'+(!a.providerSymbol?(a.alternativeSymbol?'Futures unavailable':'No feed'):q?.error&&!Number.isFinite(q?.price)?'Unavailable':q?.cache==='stale'?(isBenchmark(a.symbol)?'Snapshot · '+sign(q.changePct)+' MoM':'Cached · '+sign(q.changePct)):sign(q?.changePct)+(isBenchmark(a.symbol)&&Number.isFinite(q?.changePct)?' MoM':''))+'</small></div>';}
function visibleInstruments(search,personal,category,saved){
 const q=search.trim().toLowerCase();
 return Object.values(ASSETS).filter(a=>(personal?saved.includes(a.symbol):!a.browseHidden&&(q||a.category===category))&&(!q||[a.symbol,a.name,a.exchange].some(v=>v.toLowerCase().includes(q))));
}
function renderWatchlist(){
 const q=state.search.trim().toLowerCase(),personal=state.view==='saved';
 const items=visibleInstruments(q,personal,state.category,state.saved);
 if(!personal && q && state.matches?.query===q){
  const results=state.matches.instruments;
  items.splice(0,items.length,...new Map([...results,...items].map(a=>[a.symbol,a])).values());
 }
 $('watchlistHeaderLabel').textContent=(personal?'Personal watchlist':q?'Search matches':state.category)+' · '+items.length;
 $('watchlistSearchInput').placeholder=personal?'Filter saved instruments…':'Filter ticker, exchange, or name…';
 $('watchlistBody').innerHTML=items.map(a=>{const isSaved=state.saved.includes(a.symbol);return '<div class="instrument '+(a.symbol===state.activeSymbol?'selected':'')+'"><button class="instrument-main" data-symbol="'+esc(a.symbol)+'"><span><strong>'+esc(a.symbol)+'</strong> <small>'+esc(a.exchange)+'</small><small class="instrument-name">'+esc(a.name)+'</small></span>'+quoteRow(a)+'</button><button class="watch-star '+(isSaved?'starred':'')+'" data-star="'+esc(a.symbol)+'" aria-label="'+(isSaved?'Remove ':'Save ')+esc(a.symbol)+(isSaved?' from':' to')+' watchlist" aria-pressed="'+isSaved+'" title="'+(isSaved?'Remove from watchlist':'Add to watchlist')+'" '+(state.watchPending||state.watchMode==='loading'?'disabled':'')+'>'+(isSaved?'★':'☆')+'</button></div>';}).join('')||'<div class="empty">'+(personal&&!q?(state.watchMode==='loading'?'Loading your watchlist…':state.watchMode==='error'?'Watchlist sync unavailable. Retry below.':'No saved instruments yet. Use the star beside any market symbol. <button class="watch-link" id="browseFromSaved">Browse markets</button>'):'No matching instruments.')+'</div>';
 if(!personal && q && state.searchNotice){
  const notice=document.createElement('div');
  notice.className='empty';
  notice.textContent=state.searchNotice;
  if(!items.length)$('watchlistBody').replaceChildren();
  $('watchlistBody').append(notice);
 }
 $('watchlistBody').querySelectorAll('[data-symbol]').forEach(el=>el.onclick=()=>selectAsset(el.dataset.symbol));
 $('watchlistBody').querySelectorAll('[data-star]').forEach(el=>el.onclick=()=>toggleSaved(el.dataset.star));
 if($('browseFromSaved'))$('browseFromSaved').onclick=()=>switchCategory(state.category);
}
function showPersonal(){state.view='saved';state.search='';$('watchlistSearchInput').value='';syncTabs();renderWatchlist();refreshQuotes(state.saved);}
const defs=[['commodities','COMMODITIES','XAU'],['equities','COMPANIES','NVDA'],['indices','WORLD INDICES','NIFTY'],['crypto','CRYPTO','BTC'],['forex','FOREX & BONDS','EUR/USD']];
function renderSummaryCards(){
 $('summaryCardsStrip').innerHTML=defs.map(([c,label,s])=>{const q=state.quotes[s];return '<button data-category="'+c+'" class="summary-card '+(state.category===c?'selected':'')+'"><small>'+label+'</small><strong class="'+color(q?.changePct)+'">'+sign(q?.changePct)+'</strong><small>'+esc(s)+' · '+(q?.error?'Unavailable':formatQuote(s,q?.price))+'</small></button>';}).join('');
 $('summaryCardsStrip').querySelectorAll('button').forEach(el=>el.onclick=()=>switchCategory(el.dataset.category));
}
function renderGlobalFeeds(){
 const keys=['NVDA','AAPL','RELIANCE.NS','TCS.NS','NIFTY','SENSEX','XAU','WTI','BTC','ETH','EUR/USD','USD/JPY'];
 $('globalFeedsMarquee').innerHTML=keys.map(s=>'<button data-symbol="'+s+'"><b>'+s+'</b> '+formatQuote(s,state.quotes[s]?.price)+' <span class="'+color(state.quotes[s]?.changePct)+'">'+sign(state.quotes[s]?.changePct)+'</span></button>').join('');
 $('globalFeedsMarquee').querySelectorAll('button').forEach(el=>el.onclick=()=>selectAsset(el.dataset.symbol));
}
function syncHeader(){
 const a=ASSETS[state.activeSymbol],q=state.quotes[a.symbol]?.symbol===a.symbol?state.quotes[a.symbol]:null, h=state.history?.symbol===a.symbol?state.history:null;
 $('activeAssetTitle').textContent=a.name;
 const alternative=$('benchmarkAlternative');alternative.hidden=!a.alternativeSymbol;if(a.alternativeSymbol){alternative.textContent='View free '+ASSETS[a.alternativeSymbol].name;alternative.onclick=()=>selectAsset(a.alternativeSymbol);}
 $('activeAssetPrice').textContent=formatQuote(a.symbol,q?.price??h?.price)+(Number.isFinite(q?.price??h?.price)?((q?.currency||h?.currency)&& (q?.currency||h?.currency)!=='%'?' '+(q?.currency||h?.currency):''):'');
 $('activeAssetExchange').textContent=a.exchange;
 $('activeAssetChange').textContent=sign(q?.changePct)+(isBenchmark(a.symbol)&&Number.isFinite(q?.changePct)?' MoM':'');$('activeAssetChange').className=color(q?.changePct)+' font-bold text-xs';
 $('saveAsset').textContent=state.saved.includes(a.symbol)?'★ Remove from watchlist':'☆ Save to watchlist';$('saveAsset').disabled=state.watchPending||state.watchMode==='loading';
 const benchmark=isBenchmark(a.symbol);
 const rows=[['Source',q?.source||h?.source||'—'],['Provider instrument',q?.providerSymbol||h?.providerSymbol||a.providerSymbol||'Not mapped'],...(benchmark?[['Feed access',fredAccess(q?.providerAccess?q:h)]]:[]),[benchmark?'Observation month':'Quote time',benchmark?asMonth(q?.asOf||h?.asOf):asTime(q?.asOf||h?.asOf)],['Status',!a.providerSymbol?'No verified market feed':q?.error?(q.price!=null?'Cached · refresh failed':'Unavailable'):q?.providerAccess==='official_api_cache'?'Owner-refreshed · '+asTime(q.retrievedAt):q?.bundledSnapshot?'Verified snapshot '+q.retrievedAt:q?.cache==='stale'?'Cached · refresh failed':q?.price!=null?(benchmark?'Latest monthly average (not a futures quote)':'Latest provider snapshot'):'Waiting for quote'],[benchmark?'Previous month':'Previous close',formatQuote(a.symbol,q?.previousClose)],...(benchmark?[]:[['Day open',formatQuote(a.symbol,q?.open)],['Day high',formatQuote(a.symbol,q?.high)],['Day low',formatQuote(a.symbol,q?.low)],['Session volume',Number.isFinite(q?.volume)?q.volume.toLocaleString():'—']]),['Currency / unit',q?.currency||h?.currency||'—']];
 $('quoteDetails').innerHTML=rows.map(([k,v])=>'<div><small>'+esc(k)+'</small><strong>'+esc(v)+'</strong></div>').join('');
}
function renderSaved(){
 $('watchTabCount').textContent=state.saved.length;
 $('watchSyncState').textContent=state.watchMode==='account'?'Synced to your account':state.watchMode==='loading'?'Connecting…':state.watchMode==='error'?'Sync unavailable':state.localSessionOnly?'Session only':'Saved on this device';
 $('watchRetry').classList.toggle('hidden',state.watchMode!=='error');
 $('savedList').innerHTML=state.saved.map(s=>'<div class="saved-row"><button data-jump="'+esc(s)+'"><b>'+esc(s)+'</b><small>'+esc(ASSETS[s]?.name || 'Listing unavailable')+'</small></button>'+(ASSETS[s]?quoteRow(ASSETS[s]):'')+'<button data-remove="'+esc(s)+'" class="remove-btn" aria-label="Remove '+esc(s)+'" '+(state.watchPending||state.watchMode==='loading'?'disabled':'')+'>Remove</button></div>').join('')||'<p class="empty">'+(state.watchMode==='loading'?'Loading your watchlist…':state.watchMode==='error'?'Could not sync your watchlist. Retry to reconnect.':'No saved instruments. Add a star in the market list or save the selected symbol.')+'</p>';
 $('savedList').querySelectorAll('[data-jump]').forEach(e=>e.onclick=()=>selectAsset(e.dataset.jump));$('savedList').querySelectorAll('[data-remove]').forEach(e=>e.onclick=()=>changeSaved(e.dataset.remove,'remove'));
}
function updateWatchUI(){
 renderSaved();renderWatchlist();syncHeader();
 document.dispatchEvent(new Event('watchlistchange'));
}
async function watchRequest(body){const r=await fetch('/api/v1/watchlist',body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),cache:'no-store'}:{cache:'no-store'});const d=await r.json();if(!r.ok)throw Error(d.error||'Watchlist unavailable');return d;}
let legacy=[...saved];
async function initializeWatchlist(){
 if(state.watchPending)return;
 state.watchMode='loading';updateWatchUI();
 try {
  let response=await watchRequest();
  if(response.mode==='account'){
   if(legacy.length){
    response=await watchRequest({action:'import',symbols:[...new Set(legacy)]});
    try{localStorage.removeItem('apex-watchlist-v1');}catch{}
    legacy=[];
   }
   state.saved=response.symbols;
  }
  await restoreSaved(state.saved);
  state.watchMode=response.mode;
  updateWatchUI();
  refreshQuotes(state.saved);
 }
 catch(e){state.watchMode='error';updateWatchUI();showToast(e.message);}
}
async function changeSaved(s,action){
 if((!ASSETS[s]&&action!=='remove')||state.watchPending||state.watchMode==='loading')return;
 if(state.watchMode==='error'){showToast('Reconnecting to your watchlist. Please retry the action.');await initializeWatchlist();return;}
 state.watchPending=true;updateWatchUI();
 try{if(state.watchMode==='account'){const d=await watchRequest({action,symbol:s});state.saved=d.symbols;}
 else{state.saved=action==='remove'?state.saved.filter(x=>x!==s):[...new Set([...state.saved,s])];try{localStorage.setItem('apex-watchlist-v1',JSON.stringify(state.saved));}catch{state.localSessionOnly=true;}}
 showToast((action==='add'?'Added ':'Removed ')+s+(action==='add'?' to watchlist':' from watchlist'));if(action==='add')refreshQuotes([s]);}
 catch(e){state.watchMode='error';showToast(e.message);}
 finally{state.watchPending=false;updateWatchUI();}
}
function toggleSaved(s=state.activeSymbol){return changeSaved(s,state.saved.includes(s)?'remove':'add');}
async function refreshQuotes(symbols){
 const keys=[...new Set(symbols)].filter(s=>ASSETS[s]?.providerSymbol);if(!keys.length)return;
 await Promise.all(Array.from({length:Math.ceil(keys.length/6)},(_,i)=>keys.slice(i*6,i*6+6)).map(async part=>{
  try{const d=await get('market/quotes',{symbols:part.join(',')});for(const q of d.quotes){if(!part.includes(q.symbol))continue;const old=state.quotes[q.symbol];state.quotes[q.symbol]=q.error&&old?.price!=null?{...old,error:q.error,cache:'stale'}:q;}}catch(e){for(const s of part)state.quotes[s]={...state.quotes[s],symbol:s,error:e.message,cache:'stale'};}
 }));
 const loaded=Object.values(state.quotes).filter(q=>Number.isFinite(q.price)).length;
 $('quoteCount').textContent=loaded+' instruments';
 $('feedStatus').textContent=loaded?'Provider data · may be delayed':'Provider unavailable · retrying';
 $('lastRefresh').textContent=new Date().toLocaleTimeString();
 renderWatchlist();renderSummaryCards();renderGlobalFeeds();renderSaved();syncHeader();
}
function refreshCategory(){const keys=Object.values(ASSETS).filter(a=>!a.dynamic&&a.category===state.category).map(a=>a.symbol);return refreshQuotes([...keys,state.activeSymbol,...defs.map(d=>d[2]),...state.saved]);}
function setChartStatus(text){$('chartStatus').textContent=text;$('chartStatus').classList.toggle('hidden',!text);}
function clearHistory(){state.history=null;state.candles=[];state.observations=[];state.ema9=[];state.rsi14=[];state.newsMarkers=[];state.hoverIndex=null;for(const id of ['readO','readH','readL','readC','readEMA','readRSI'])$(id).textContent='—';renderChartCanvas();}
function markers(){state.newsMarkers=[];if(!state.candles.length)return;const duration={'1m':60000,'5m':300000,'15m':900000,'1h':3600000,'4h':14400000,'1d':86400000}[state.timeframe];for(const n of state.articles){const t=Date.parse(n.time);const i=state.candles.findIndex(c=>t>=c.time&&t<c.time+duration);if(i>=0)state.newsMarkers.push({...n,index:i});}}
async function loadHistory(sym=state.activeSymbol,interval=state.timeframe,keep=false){
 const seq=++historySeq;keep=keep&&state.history?.symbol===sym&&state.history?.interval===interval;if(!keep){clearHistory();$('chartSource').textContent='Waiting for market data';syncHeader();setChartStatus('Loading historical market data…');}
 if(!ASSETS[sym]?.providerSymbol){setChartStatus(ASSETS[sym]?.alternativeSymbol?'Exact futures feed unavailable. Use the free monthly benchmark above.':'No verified market data feed for this instrument. A compatible provider is required.');$('chartSource').textContent='No configured market feed';return;}
 try{const d=await get('market/history',{symbol:sym,interval});if(seq!==historySeq||sym!==state.activeSymbol||interval!==state.timeframe)return;const benchmark=isBenchmark(sym);if(d.symbol!==sym||d.interval!==interval||(benchmark?d.dataKind!=='monthly_benchmark'||!Array.isArray(d.observations)||!d.observations.length:!Array.isArray(d.candles)||!d.candles.length))throw Error('Provider returned invalid or mismatched history');state.history=d;state.candles=d.candles||[];state.observations=d.observations||[];state.ema9=d.ema9||[];state.rsi14=d.rsi14||[];state.hoverIndex=null;markers();setChartStatus('');$('chartSource').textContent=d.source+' · '+(benchmark?'Monthly average · '+fredAccess(d)+' · ':' '+interval+' OHLC · ')+(d.providerAccess==='official_api_cache'?'retrieved '+asTime(d.retrievedAt)+' · ':d.bundledSnapshot?'verified snapshot '+d.retrievedAt+' · ':d.cache==='stale'?'cached; refresh failed · ':'')+(benchmark?asMonth(d.asOf):asTime(d.asOf));renderChartCanvas();syncHeader();}
 catch(e){if(seq!==historySeq||sym!==state.activeSymbol||interval!==state.timeframe)return;if(!state.candles.length&&!state.observations.length){setChartStatus('Market history unavailable. '+e.message+' — try another symbol or refresh.');$('chartSource').textContent='No market data received';}else{$('chartSource').textContent='Cached chart · refresh failed';}syncHeader();}
}
function renderNews(){
 const items=state.articles,meta=state.newsMeta;
 $('newsPulseBadge').textContent=items.length;$('newsAlertTicker').textContent=state.activeSymbol;
 $('newsAlertText').textContent=(meta?.cache==='stale'?'Cached news · ':'')+(items[0]?.headline||'No related headlines loaded');
 $('newsFeedStatus').textContent=meta?(meta.cache==='stale'?'Last successful snapshot · ':'')+meta.source+' · Retrieved '+asTime(meta.retrievedAt):'Waiting for news provider…';
 const bench=isBenchmark(state.activeSymbol);$('newsSearchLink').href=bench?'https://fred.stlouisfed.org/series/'+ASSETS[state.activeSymbol].providerSymbol:'https://finance.yahoo.com/quote/'+encodeURIComponent(ASSETS[state.activeSymbol].providerSymbol||state.activeSymbol)+'/news/';$('newsSearchLink').textContent=bench?'Open FRED data source ↗':'Open Yahoo Finance news ↗';
 $('newsWireList').innerHTML=items.map(a=>'<article class="news-article"><small>'+esc(a.source)+' · '+esc(asTime(a.time))+'</small><a href="'+esc(a.url)+'" target="_blank" rel="noopener noreferrer">'+esc(a.headline)+'</a></article>').join('')||'<p class="empty">No related articles returned.</p>';markers();renderChartCanvas();
}
async function loadNews(sym=state.activeSymbol){
 const seq=++newsSeq,prior=newsBySymbol.get(sym);state.articles=prior?.articles||[];state.newsMeta=prior||null;renderNews();
 $('newsFeedStatus').textContent=prior?'Refreshing · '+prior.source:'Loading financial news…';
 if(!prior){$('newsAlertText').textContent='Loading related news…';$('newsWireList').innerHTML='<p class="empty">Loading financial news…</p>';}
 try{const d=await get('news',{symbol:sym});if(seq!==newsSeq)return;newsBySymbol.set(sym,d);state.articles=d.articles;state.newsMeta=d;renderNews();}
 catch(e){if(seq!==newsSeq)return;state.newsMeta=prior?{...prior,cache:'stale'}:null;renderNews();if(!prior){$('newsAlertText').textContent='News temporarily unavailable · retry in news drawer';$('newsWireList').innerHTML='<p class="empty">News feeds temporarily unavailable. Retry or open the external news page above.</p>';$('newsFeedStatus').textContent='All news feeds unavailable';}else{$('newsFeedStatus').textContent='Refresh failed · '+$('newsFeedStatus').textContent;}}
}
function syncTabs(){document.querySelectorAll('.cat-tab').forEach(b=>b.classList.toggle('is-active',state.view==='browse'&&b.dataset.cat===state.category));$('personalWatchTab').classList.toggle('is-active',state.view==='saved');$('personalWatchTab').setAttribute('aria-pressed',String(state.view==='saved'));const benchmark=isBenchmark(state.activeSymbol);document.querySelectorAll('.tf-btn').forEach(b=>{b.classList.toggle('hidden',benchmark?b.dataset.tf!=='1mo':b.dataset.tf==='1mo');b.classList.toggle('is-active',b.dataset.tf===state.timeframe);});document.querySelectorAll('.gmode-btn').forEach(b=>{b.classList.toggle('hidden',benchmark&&b.dataset.gmode!=='line');b.classList.toggle('is-active',b.dataset.gmode===state.graphMode);});$('ohlcReadout').classList.toggle('hidden',benchmark);$('benchmarkSource').classList.toggle('hidden',!benchmark);$('fredTerms').classList.toggle('hidden',!benchmark);$('fredSignIn').classList.toggle('hidden',!benchmark);if(benchmark)$('benchmarkSource').href='https://fred.stlouisfed.org/series/'+ASSETS[state.activeSymbol].providerSymbol;}
function selectAsset(sym){if(!ASSETS[sym])return;queueMicrotask(()=>document.dispatchEvent(new Event('instrumentchange')));const changed=ASSETS[sym].category!==state.category;state.activeSymbol=sym;if(isBenchmark(sym)){state.timeframe='1mo';state.graphMode='line';}else if(state.timeframe==='1mo'){state.timeframe='1d';state.graphMode='candle';}clearHistory();$('chartSource').textContent='Waiting for market data';state.category=ASSETS[sym].category;state.articles=[];state.newsMeta=null;state.hoverIndex=null;$('pinnedNewsTooltip').classList.add('hidden');syncTabs();syncHeader();renderWatchlist();renderSummaryCards();loadHistory(sym);loadNews(sym);refreshQuotes([sym]);if(changed)refreshCategory();}
function switchCategory(cat){const def=defs.find(d=>d[0]===cat);if(!def)return;state.view='browse';state.search='';$('watchlistSearchInput').value='';selectAsset(def[2]);}
function toggleNewsDrawer(){$('newsWireDrawer').classList.toggle('translate-x-full');$('drawerBackdrop').classList.toggle('hidden',$('newsWireDrawer').classList.contains('translate-x-full'));}
function closeAllDrawers(){$('newsWireDrawer').classList.add('translate-x-full');$('drawerBackdrop').classList.add('hidden');}
function toggleThemeMode(){const d=document.documentElement.classList.toggle('dark');$('themeLabel').textContent=d?'Light mode':'Dark mode';renderChartCanvas();}
function refreshActive(){refreshQuotes([state.activeSymbol]);loadHistory(state.activeSymbol,state.timeframe,true);loadNews();}
Object.assign(window,{state,selectAsset,switchCategory,toggleSaved,toggleNewsDrawer,closeAllDrawers,toggleThemeMode,refreshActive,loadNews});
document.querySelectorAll('.cat-tab').forEach(b=>b.onclick=()=>switchCategory(b.dataset.cat));
$('personalWatchTab').onclick=showPersonal;$('watchRetry').onclick=initializeWatchlist;
document.querySelectorAll('.tf-btn').forEach(b=>b.onclick=()=>{state.timeframe=b.dataset.tf;syncTabs();loadHistory();});
document.querySelectorAll('.gmode-btn').forEach(b=>b.onclick=()=>{state.graphMode=b.dataset.gmode;syncTabs();renderChartCanvas();});
let discoveryTimer;
$('watchlistSearchInput').addEventListener('input',event=>{
 clearTimeout(discoveryTimer);
 state.search=event.target.value;
 const query=state.search.trim().toLowerCase();
 const search=state.view==='browse' && query.length>0;
 state.searchNotice=search?'Searching global listings…':'';
 state.matches=null;
 renderWatchlist();
 if(!search)return;
 discoveryTimer=setTimeout(async()=>{
  const current=()=>state.view==='browse' && query===state.search.trim().toLowerCase();
  try {
   const {instruments,warning}=await searchInstruments(query);
   if(!current())return;
   state.matches={query,instruments};
   state.searchNotice=warning || '';
   refreshQuotes(instruments.slice(0,6).map(asset=>asset.symbol));
  } catch(error) {
   if(!current())return;
   state.searchNotice=error.message;
  }
  renderWatchlist();
 },350);
});
$('marketChartCanvas').addEventListener('mousemove',e=>{if(!state.candles.length)return;const r=e.target.getBoundingClientRect();state.hoverIndex=Math.max(0,Math.min(state.candles.length-1,Math.floor((e.clientX-r.left-12)/Math.max(1,r.width-84)*state.candles.length)));renderChartCanvas();});
$('marketChartCanvas').addEventListener('mouseleave',()=>{state.hoverIndex=null;renderChartCanvas();});
$('marketChartCanvas').addEventListener('click',()=>{const n=state.newsMarkers.find(m=>Math.abs(m.index-state.hoverIndex)<=1);if(n){$('pinTipBadge').textContent='RELATED ARTICLE';$('pinTipHeadline').textContent=n.headline;$('pinTipTime').textContent=asTime(n.time);$('pinnedNewsTooltip').classList.remove('hidden');}});
window.addEventListener('resize',renderChartCanvas);
document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeAllDrawers();$('pinnedNewsTooltip').classList.add('hidden');}if(e.key==='/'&&$('researchDialog').hidden&&document.activeElement.tagName!=='INPUT'){e.preventDefault();$('watchlistSearchInput').focus();}});
function clock(){$('utcClock').textContent=new Date().toISOString().slice(11,19)+' UTC';}clock();setInterval(clock,1000);
renderWatchlist();renderSummaryCards();renderGlobalFeeds();renderSaved();selectAsset('NVDA');refreshCategory();initializeWatchlist();
setInterval(()=>{if(!document.hidden){refreshCategory();loadHistory(state.activeSymbol,state.timeframe,true);}},120000);
setInterval(()=>{if(!document.hidden)loadNews();},300000);
    function renderChartCanvas() {
      const canvas = document.getElementById("marketChartCanvas");
      if (!canvas) return; if(state.observations.length){renderBenchmark(canvas);return;} if (!state.candles.length) { canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height); return; }

      const isDark = document.documentElement.classList.contains("dark");
      const rect = canvas.parentElement.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      canvas.width = rect.width * dpr;
      canvas.height = rect.height * dpr;
      const ctx = canvas.getContext("2d");
      ctx.scale(dpr, dpr);

      const W = rect.width;
      const H = rect.height;
      const padL = 12;
      const padR = 72;
      const padT = 18;
      const padB = 22;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;

      const asset = ASSETS[state.activeSymbol];

      // Convert to Heikin Ashi if selected
      let series = state.candles;
      if (state.graphMode === "heikin") {
        series = [];
        state.candles.forEach((c, i) => {
          const haClose = (c.open + c.high + c.low + c.close) / 4;
          const haOpen = i === 0 ? (c.open + c.close) / 2 : (series[i - 1].open + series[i - 1].close) / 2;
          series.push({
            open: haOpen,
            close: haClose,
            high: Math.max(c.high, haOpen, haClose),
            low: Math.min(c.low, haOpen, haClose),
            time: c.time
          });
        });
      }

      let minP = Infinity, maxP = -Infinity;
      series.forEach((c, i) => {
        minP = Math.min(minP, c.low, state.ema9[i] || c.low);
        maxP = Math.max(maxP, c.high, state.ema9[i] || c.high);
      });
      const padVal = (maxP - minP) * 0.12 || Math.max(Math.abs(maxP)*0.001, 0.00001);
      minP -= padVal;
      maxP += padVal;

      const xAt = i => padL + (i + 0.5) * (plotW / series.length);
      const yAt = v => padT + plotH - ((v - minP) / (maxP - minP)) * plotH;

      // Grid & Right Y-Axis Price Scale
      ctx.strokeStyle = isDark ? "#162033" : "#F1F5F9";
      ctx.lineWidth = 1;
      ctx.font = '10px "JetBrains Mono", monospace';
      ctx.fillStyle = isDark ? "#64748B" : "#94A3B8";
      ctx.textAlign = "left";

      for (let s = 0; s <= 5; s++) {
        const y = padT + (s / 5) * plotH;
        const val = maxP - (s / 5) * (maxP - minP);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(W - padR, y);
        ctx.stroke();
        ctx.fillText(formatQuote(asset.symbol, val), W - padR + 6, y + 3.5);
      }

      const barW = Math.max(1, (plotW / series.length) * 0.62);
      const mode = state.graphMode;

      // Render Graph Mode
      if (mode === "area" || mode === "mountain") {
        const isUp = series[series.length - 1].close >= series[0].close;
        const strokeCol = mode === "mountain" ? "#4F46E5" : (isUp ? "#10B981" : "#F43F5E");

        ctx.beginPath();
        series.forEach((c, i) => {
          if (i === 0) ctx.moveTo(xAt(i), yAt(c.close));
          else ctx.lineTo(xAt(i), yAt(c.close));
        });
        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = 2.2;
        ctx.stroke();

        const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
        if (mode === "mountain") {
          grad.addColorStop(0, "rgba(79, 70, 229, 0.30)");
          grad.addColorStop(1, "rgba(79, 70, 229, 0.0)");
        } else {
          grad.addColorStop(0, isUp ? "rgba(16, 185, 129, 0.25)" : "rgba(244, 63, 94, 0.25)");
          grad.addColorStop(1, "rgba(16, 185, 129, 0.0)");
        }
        ctx.lineTo(xAt(series.length - 1), padT + plotH);
        ctx.lineTo(xAt(0), padT + plotH);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();
      } else if (mode === "line") {
        ctx.beginPath();
        series.forEach((c, i) => {
          if (i === 0) ctx.moveTo(xAt(i), yAt(c.close));
          else ctx.lineTo(xAt(i), yAt(c.close));
        });
        ctx.strokeStyle = "#4F46E5";
        ctx.lineWidth = 2.2;
        ctx.stroke();
      } else if (mode === "baseline") {
        const ref = series[0].close;
        const refY = yAt(ref);
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#94A3B8";
        ctx.beginPath();
        ctx.moveTo(padL, refY);
        ctx.lineTo(W - padR, refY);
        ctx.stroke();
        ctx.restore();

        for (let i = 1; i < series.length; i++) {
          const x1 = xAt(i - 1), y1 = yAt(series[i - 1].close);
          const x2 = xAt(i), y2 = yAt(series[i].close);
          const above = series[i].close >= ref;
          ctx.strokeStyle = above ? "#10B981" : "#F43F5E";
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
          ctx.stroke();

          ctx.fillStyle = above ? "rgba(16, 185, 129, 0.14)" : "rgba(244, 63, 94, 0.14)";
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
          ctx.lineTo(x2, refY);
          ctx.lineTo(x1, refY);
          ctx.closePath();
          ctx.fill();
        }
      } else {
        // Candle, Heikin Ashi, or OHLC Bars
        series.forEach((c, i) => {
          const x = xAt(i);
          const up = c.close >= c.open;
          const col = up ? "#10B981" : "#F43F5E";
          ctx.strokeStyle = col;
          ctx.fillStyle = col;
          ctx.lineWidth = 1.3;

          ctx.beginPath();
          ctx.moveTo(x, yAt(c.high));
          ctx.lineTo(x, yAt(c.low));
          ctx.stroke();

          if (mode === "bars") {
            ctx.beginPath();
            ctx.moveTo(x - barW / 2, yAt(c.open));
            ctx.lineTo(x, yAt(c.open));
            ctx.moveTo(x, yAt(c.close));
            ctx.lineTo(x + barW / 2, yAt(c.close));
            ctx.stroke();
          } else {
            const top = Math.min(yAt(c.open), yAt(c.close));
            const h = Math.max(2, Math.abs(yAt(c.close) - yAt(c.open)));
            ctx.fillRect(x - barW / 2, top, barW, h);
          }
        });
      }

      // EMA(9) Smooth Curve
      ctx.strokeStyle = "#F59E0B";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      state.ema9.forEach((v, i) => {
        if (i === 0) ctx.moveTo(xAt(i), yAt(v));
        else ctx.lineTo(xAt(i), yAt(v));
      });
      ctx.stroke();

      // News Impact Markers (N Pins plotted directly on the chart timeline)
      state.newsMarkers.forEach(m => {
        if (m.index < 0 || m.index >= series.length) return;
        const bar = series[m.index];
        const nx = xAt(m.index);
        const ny = yAt(bar.high) - 14;
        const clampedY = Math.max(padT + 10, Math.min(padT + plotH - 10, ny));

        ctx.fillStyle = "#6366f1";
        ctx.beginPath();
        ctx.arc(nx, clampedY, 7.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = "#FFFFFF";
        ctx.font = 'bold 9px "Inter", sans-serif';
        ctx.textAlign = "center";
        ctx.fillText("N", nx, clampedY + 3);
      });

      // Live Last Price Dashed Line & Right-Axis Pill
      const last = series[series.length - 1];
      const liveY = Math.max(padT + 10, Math.min(padT + plotH - 10, yAt(last.close)));
      const liveUp = last.close >= last.open;
      const badgeCol = liveUp ? "#10B981" : "#F43F5E";

      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = badgeCol;
      ctx.beginPath();
      ctx.moveTo(padL, liveY);
      ctx.lineTo(W - padR, liveY);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = badgeCol;
      ctx.beginPath();
      ctx.roundRect(W - padR + 4, liveY - 9, padR - 8, 18, 4);
      ctx.fill();
      ctx.fillStyle = "#FFFFFF";
      ctx.font = 'bold 10px "JetBrains Mono", monospace';
      ctx.textAlign = "left";
      ctx.fillText(formatQuote(asset.symbol, last.close), W - padR + 7, liveY + 3.5);

      // X-Axis Time Labels
      ctx.fillStyle = isDark ? "#64748B" : "#94A3B8";
      ctx.font = '10px "JetBrains Mono", monospace';
      ctx.textAlign = "center";
      const stepX = Math.max(1, Math.floor(series.length / 6));
      for (let i = 0; i < series.length; i += stepX) {
        const d = new Date(series[i].time);
        const lbl = state.timeframe === "1d" || state.timeframe === "4h" || state.timeframe === "1h" ? d.toLocaleDateString([], {month:"short",day:"numeric"}) : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        ctx.fillText(lbl, Math.max(26, Math.min(W-padR-26,xAt(i))), H - 6);
      }

      // INTERACTIVE HOVER CALLOUT BOX ('Signal (illustrative) · 65% conf', 'BULLISH / ACCUMULATE', 'Target +17.56', 'Stop -11.70')
      const activeIdx = state.hoverIndex !== null ? state.hoverIndex : series.length - 1;
      const activeBar = state.candles[activeIdx];

      if (state.hoverIndex !== null && activeBar) {
        const hx = xAt(state.hoverIndex);
        const hy = yAt(activeBar.close);

        // Crosshair lines
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = isDark ? "rgba(148, 163, 184, 0.5)" : "rgba(100, 116, 139, 0.5)";
        ctx.beginPath();
        ctx.moveTo(hx, padT);
        ctx.lineTo(hx, padT + plotH);
        ctx.moveTo(padL, hy);
        ctx.lineTo(W - padR, hy);
        ctx.stroke();
        ctx.restore();

        // Hover Y-axis price pill
        ctx.fillStyle = isDark ? "#1E293B" : "#334155";
        ctx.beginPath();
        ctx.roundRect(W - padR + 4, hy - 9, padR - 8, 18, 4);
        ctx.fill();
        ctx.fillStyle = "#FFFFFF";
        ctx.font = 'bold 10px "JetBrains Mono", monospace';
        ctx.textAlign = "left";
        ctx.fillText(formatQuote(asset.symbol, activeBar.close), W - padR + 7, hy + 3.5);

        const label = new Date(activeBar.time).toLocaleString() + " · " + formatQuote(asset.symbol, activeBar.close);
        ctx.fillStyle = isDark ? "#cbd5e1" : "#334155";
        ctx.textAlign = "left";
        ctx.fillText(label, 16, 13);
      }

      // Sync OHLC + EMA + RSI Telemetry Bar
      if (activeBar) {
        document.getElementById("readO").textContent = formatQuote(asset.symbol, activeBar.open);
        document.getElementById("readH").textContent = formatQuote(asset.symbol, activeBar.high);
        document.getElementById("readL").textContent = formatQuote(asset.symbol, activeBar.low);
        document.getElementById("readC").textContent = formatQuote(asset.symbol, activeBar.close);
        document.getElementById("readEMA").textContent = formatQuote(asset.symbol, state.ema9[activeIdx]);
        document.getElementById("readRSI").textContent = Number.isFinite(state.rsi14[activeIdx]) ? state.rsi14[activeIdx].toFixed(1) : "—";
      }
    }


function renderBenchmark(canvas){
 const rect=canvas.parentElement.getBoundingClientRect(),dpr=window.devicePixelRatio||1;
 canvas.width=rect.width*dpr;canvas.height=rect.height*dpr;
 const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
 const data=state.observations,w=rect.width,h=rect.height,left=16,right=80,top=22,bottom=34;
 const min=Math.min(...data.map(v=>v.value)),max=Math.max(...data.map(v=>v.value)),pad=(max-min)*.12||1;
 const lo=min-pad,hi=max+pad,first=data[0].time,last=data.at(-1).time;
 const x=t=>left+(last===first ? .5 :(t-first)/(last-first))*(w-left-right);
 const y=v=>top+(hi-v)/(hi-lo)*(h-top-bottom);
 const dark=document.documentElement.classList.contains('dark');
 ctx.font='11px monospace';ctx.fillStyle=dark?'#94A3B8':'#64748B';ctx.strokeStyle=dark?'#253044':'#e2e8f0';
 for(let i=0;i<=5;i++){const v=hi-(hi-lo)*i/5,py=y(v);ctx.beginPath();ctx.moveTo(left,py);ctx.lineTo(w-right,py);ctx.stroke();ctx.fillText(format(v),w-right+5,py+4);}
 ctx.strokeStyle='#6366f1';ctx.lineWidth=2;ctx.beginPath();
 let prev=null;
 for(const p of data){if(!prev||p.time-prev.time>32*86400000)ctx.moveTo(x(p.time),y(p.value));else ctx.lineTo(x(p.time),y(p.value));prev=p;}
 ctx.stroke();ctx.fillStyle='#6366f1';for(const p of data){ctx.beginPath();ctx.arc(x(p.time),y(p.value),2,0,Math.PI*2);ctx.fill();}
 ctx.fillStyle=dark?'#94A3B8':'#64748B';for(let i=0;i<5;i++){const p=data[Math.round(i*(data.length-1)/4)];ctx.fillText(asMonth(p.time),Math.max(0,Math.min(w-65,x(p.time)-18)),h-10);}
 ctx.fillStyle=dark?'#e2e8f0':'#334155';ctx.fillText('USD / metric ton · monthly average',left,12);
}

initializeResearch(() => ({symbol: state.activeSymbol, watchMode: state.watchMode, saved: [...state.saved]}), searchInstruments);
