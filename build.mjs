import fs from 'node:fs/promises';
await fs.mkdir('dist/server',{recursive:true});
const files=await Promise.all(['index.html','style.css','app.js','assets.mjs','ai.js'].map(f=>fs.readFile('src/'+f,'utf8')));
const statics=Object.fromEntries(['/','/style.css','/app.js','/assets.js','/ai.js'].map((key,i)=>[key,files[i]]));
await fs.copyFile('src/market.mjs','dist/server/market.mjs');await fs.copyFile('src/assets.mjs','dist/server/assets.mjs');await fs.copyFile('src/watchlist.mjs','dist/server/watchlist.mjs');
await fs.copyFile('src/ai-proxy.mjs','dist/server/ai-proxy.mjs');
const content='import {api} from "./market.mjs";\nimport {isAIPath,proxyAI} from "./ai-proxy.mjs";\nconst statics='+JSON.stringify(statics)+';\nexport default {async fetch(req,env={}){const path=new URL(req.url).pathname;if(isAIPath(path))return proxyAI(req,env);if(path.startsWith("/api/"))return api(req,env);const key=path==="/index.html"?"/":path;const body=statics[key];if(body===undefined)return new Response("Not found",{status:404});return new Response(body,{headers:{"content-type":key==="/"? "text/html; charset=utf-8":key.endsWith(".css")?"text/css; charset=utf-8":"text/javascript; charset=utf-8","cache-control":"no-cache"}});}};\n';
await fs.writeFile('dist/server/index.js',content);

await fs.mkdir('dist/public', {recursive: true});
await Promise.all(Object.entries(statics).map(([path, body]) =>
  fs.writeFile('dist/public' + (path === '/' ? '/index.html' : path), body)
));
