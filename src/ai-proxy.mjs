const aiPrefix = '/api/v1/ai/';
const requestHeaders = ['accept', 'content-type', 'last-event-id', 'sec-fetch-site'];
const responseHeaders = ['content-type', 'set-cookie', 'retry-after', 'x-accel-buffering'];

function unavailable() {
  return Response.json({detail: 'APEX AI is temporarily unavailable.'}, {
    status: 503, headers: {'cache-control': 'no-store'},
  });
}

export function isAIPath(path) {
  return path.startsWith(aiPrefix);
}

function addCommodityContext(body) {
  if (typeof body?.message !== 'string') return body;
  const contracts = [];
  if (/\bgold\b/i.test(body.message)) contracts.push('Gold futures = XAU');
  if (/\bsilver\b/i.test(body.message)) contracts.push('Silver futures = XAG');
  if (!contracts.length) return body;
  const message = body.message + '\n\nAPEX instrument context: ' + contracts.join(', ')
    + '. When the question refers to these metals, use these exact symbols for market tools. For recent returns without dates, compare the last 20 completed daily sessions using matching dates.';
  return message.length <= 8000 ? {...body, message} : body;
}

export async function proxyAI(request, env, fetchUpstream = fetch) {
  if (!env.APEX_AI_URL) return unavailable();
  const url = new URL(request.url);
  const headers = new Headers();
  for (const name of requestHeaders) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  const sessionCookies = (request.headers.get('cookie') || '').split(';')
    .map(cookie => cookie.trim())
    .filter(cookie => /^(?:__Host-)?apex_ai_session=/.test(cookie));
  if (sessionCookies.length) headers.set('cookie', sessionCookies.join('; '));
  if (env.APEX_AI_GATEWAY_TOKEN) headers.set('X-APEX-Gateway-Token', env.APEX_AI_GATEWAY_TOKEN);
  if (env.APEX_AI_FORWARD_SITE_ACCOUNT === '1' && env.APEX_AI_GATEWAY_TOKEN) {
    const account = request.headers.get('oai-authenticated-user-id');
    if (account) headers.set('X-APEX-Account', account);
  }
  try {
    const target = new URL(url.pathname + url.search, env.APEX_AI_URL);
    if (!['http:', 'https:'].includes(target.protocol)) return unavailable();
    const options = {method: request.method, headers, signal: request.signal, redirect: 'manual'};
    let body = request.body;
    if (request.method === 'POST' && url.pathname === aiPrefix + 'executions'
        && request.headers.get('content-type')?.includes('application/json')) {
      const raw = await request.text();
      try { body = JSON.stringify(addCommodityContext(JSON.parse(raw))); }
      catch { body = raw; } // Keep FastAPI's validation for malformed requests.
    }
    if (body) Object.assign(options, {body, duplex: 'half'});
    const upstream = await fetchUpstream(target, options);
    if (upstream.type === 'opaqueredirect' || [301, 302, 303, 307, 308].includes(upstream.status)) {
      return unavailable();
    }
    const output = new Headers({'cache-control': 'no-store, no-transform'});
    for (const name of responseHeaders) {
      if (upstream.headers.has(name)) output.set(name, upstream.headers.get(name));
    }
    return new Response(upstream.body, {status: upstream.status, headers: output});
  } catch {
    return unavailable();
  }
}
