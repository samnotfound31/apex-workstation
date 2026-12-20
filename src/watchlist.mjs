import {ASSETS, validTicker} from './assets.mjs';
const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'content-type':'application/json; charset=utf-8','cache-control':'private, no-store'}});
async function list(db,user){
 const r=await db.prepare('SELECT symbol FROM apex_watchlist WHERE user_id = ? ORDER BY added_at, symbol').bind(user).all();
 return (r.results||[]).map(x=>x.symbol).filter(validTicker);
}
export async function watchlist(request,env,resolve=symbol=>Object.hasOwn(ASSETS,symbol)) {
 // The dispatch layer injects and authenticates this ID; never accept an identity from the body.
 const db=env.DB,user=request.headers.get('oai-authenticated-user-id');
 if(!db)return user?json({error:'Account storage is temporarily unavailable'},503):request.method==='GET'?json({mode:'local',symbols:[]}):json({error:'Browser-only watchlist mode'},503);
 if(!user)return json({error:'Sign in to access your personal watchlist'},401);
 try{
  if(request.method==='GET')return json({mode:'account',symbols:await list(db,user)});
  if(request.method!=='POST')return json({error:'Method not allowed'},405);
  // The only legitimate caller is this origin's authenticated app. No cross-origin writes.
  const origin=request.headers.get('Origin');
  if(origin&&origin!==new URL(request.url).origin)return json({error:'Cross-origin write rejected'},403);
  if(!request.headers.get('content-type')?.includes('application/json'))return json({error:'JSON required'},415);
  let d;try{d=await request.json();}catch{return json({error:'Invalid JSON'},400);}
  if(!d||typeof d!=='object')return json({error:'Invalid action'},400);
  if(d.action==='add'||d.action==='remove'){
   if(!validTicker(d.symbol)||(d.action==='add'&&!await resolve(d.symbol)))return json({error:'Unknown instrument'},400);
   if(d.action==='add')await db.prepare('INSERT OR IGNORE INTO apex_watchlist (user_id,symbol,added_at) VALUES (?,?,?)').bind(user,d.symbol,Date.now()).run();
   else await db.prepare('DELETE FROM apex_watchlist WHERE user_id = ? AND symbol = ?').bind(user,d.symbol).run();
  }else if(d.action==='import'){
   if(!Array.isArray(d.symbols)||d.symbols.length>100||d.symbols.some(x=>!validTicker(x)))return json({error:'Invalid import'},400);
   const symbols=[...new Set(d.symbols)],now=Date.now();
   for(let i=0;i<symbols.length;i+=6){
    if(!(await Promise.all(symbols.slice(i,i+6).map(resolve))).every(Boolean))return json({error:'Unknown instrument'},400);
   }
   if(symbols.length)await db.batch(symbols.map((s,i)=>db.prepare('INSERT OR IGNORE INTO apex_watchlist (user_id,symbol,added_at) VALUES (?,?,?)').bind(user,s,now+i)));
  }else return json({error:'Unknown action'},400);
  return json({mode:'account',symbols:await list(db,user)});
 }catch{return json({error:'Watchlist storage could not be reached. Please retry.'},503);}
}
export async function storageHealth(env={}){
 if(!env.DB)return 'local-only';
 try{await env.DB.prepare('SELECT 1 FROM apex_watchlist LIMIT 1').first();await env.DB.prepare('SELECT 1 FROM apex_news_cache LIMIT 1').first();return 'available';}
 catch{return 'unavailable';}
}
