import http from 'node:http';
import {Readable} from 'node:stream';
import {pipeline} from 'node:stream/promises';
import worker from './dist/server/index.js';

const portFlag = process.argv.indexOf('--port');
const port = Number(portFlag >= 0 ? process.argv[portFlag + 1] : process.env.PORT || 8080);

http.createServer(async (req, res) => {
  const abort = new AbortController();
  res.once('close', () => {
    if (!res.writableEnded) abort.abort();
  });
  try {
    const headers = new Headers(req.headers);
    // Local Node has no trusted Site identity provider.
    headers.delete('oai-authenticated-user-id');
    const options = {method: req.method, headers, signal: abort.signal};
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      Object.assign(options, {body: Readable.toWeb(req), duplex: 'half'});
    }
    const request = new Request('http://localhost:' + port + req.url, options);
    const response = await worker.fetch(request, process.env);
    res.writeHead(response.status, Object.fromEntries(response.headers));
    if (response.body && req.method !== 'HEAD') {
      res.flushHeaders();
      await pipeline(Readable.fromWeb(response.body), res);
    } else {
      res.end();
    }
  } catch {
    if (abort.signal.aborted || res.destroyed) return;
    if (res.headersSent) {
      res.end();
    } else {
      res.writeHead(500).end('Internal server error');
    }
  }
}).listen(port, '127.0.0.1', () => console.log('APEX running at http://localhost:' + port));
