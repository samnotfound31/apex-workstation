import {api} from '../../src/market.mjs';
import {isAIPath, proxyAI} from '../../src/ai-proxy.mjs';

export const config = {runtime: 'edge'};
export default function handler(request) {
  const pathname = new URL(request.url).pathname;
  // Hosted account headers are not trusted on this deployment.
  const env = {...process.env, APEX_AI_FORWARD_SITE_ACCOUNT: '0'};
  return isAIPath(pathname) ? proxyAI(request, env) : api(request, env);
}
