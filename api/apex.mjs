import {api} from '../src/market.mjs';
import {isAIPath, proxyAI} from '../src/ai-proxy.mjs';

export const config = {runtime: 'edge'};
export default function handler(request) {
  const url = new URL(request.url);
  const route = url.searchParams.get('__apex_route');
  if (url.pathname === '/api/apex' && route) {
    url.pathname = '/api/v1/' + route;
    url.searchParams.delete('__apex_route');
    request = new Request(url, request);
  }
  const pathname = url.pathname;
  // Hosted account headers are not trusted on this deployment.
  if (isAIPath(pathname)) {
    return proxyAI(request, {
      APEX_AI_URL: process.env.APEX_AI_URL,
      APEX_AI_GATEWAY_TOKEN: process.env.APEX_AI_GATEWAY_TOKEN,
      APEX_AI_FORWARD_SITE_ACCOUNT: '0',
    });
  }
  return api(request, process.env);
}
