import http from 'node:http';
import { layoutXml } from './layout.js';
import { renderPng, closeRenderer } from './renderer.js';

const server = http.createServer(async (req, res) => {
  res.setHeader('content-type', 'application/json; charset=utf-8');
  if (req.method === 'GET' && req.url === '/health') { res.end(JSON.stringify({ status: 'ok' })); return; }
  if (req.method !== 'POST' || !['/layout', '/render'].includes(req.url)) { res.writeHead(404); res.end('{}'); return; }
  try {
    const chunks = []; let bytes = 0;
    for await (const chunk of req) {
      bytes += chunk.length;
      if (bytes > 3 * 1024 * 1024) throw new Error('XML_TOO_LARGE');
      chunks.push(chunk);
    }
    const { xml, scale = 2 } = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (typeof xml !== 'string' || Buffer.byteLength(xml) > 2 * 1024 * 1024) throw new Error('XML_TOO_LARGE');
    if (/<!DOCTYPE|<!ENTITY/i.test(xml)) throw new Error('XML_UNSAFE');
    if (req.url === '/render') {
      if (typeof scale !== 'number' || scale < .5 || scale > 3) throw new Error('SCALE_INVALID');
      const png = await renderPng(xml, scale);
      res.writeHead(200, { 'content-type': 'image/png' }); res.end(png); return;
    }
    const result = await layoutXml(xml);
    res.end(JSON.stringify(result));
  } catch (error) {
    const code = String(error?.message || '').includes('IMAGE_TOO_LARGE') ? 'IMAGE_TOO_LARGE' : ['XML_TOO_LARGE','XML_UNSAFE','SCALE_INVALID','RENDER_QUEUE_FULL'].includes(error?.message) ? error.message : 'BPMN_RENDER_FAILED';
    res.writeHead(code.includes('TOO_LARGE') ? 413 : code === 'RENDER_QUEUE_FULL' ? 429 : 422);
    res.end(JSON.stringify({ code }));
  }
});
server.requestTimeout = 60000;
server.listen(Number(process.env.PORT || 3001), process.env.HOST || '127.0.0.1', () => console.log('BPMN layout/render ready'));
process.on('SIGTERM', () => { server.close(); void closeRenderer(); });
