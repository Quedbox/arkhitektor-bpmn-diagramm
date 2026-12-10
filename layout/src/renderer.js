import { chromium } from 'playwright';
import { build } from 'esbuild';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
let browserPromise, resourcesPromise;
let active = 0;
const pending = [];
const root = fileURLToPath(new URL('..', import.meta.url));
async function resources() {
  if (!resourcesPromise) resourcesPromise = (async () => {
    const output = await build({ entryPoints: [resolve(root, 'src/render-client.js')], bundle: true, write: false, format: 'iife' });
    let css = '';
    for (const subset of ['latin', 'cyrillic']) {
      const font = await readFile(resolve(root, `node_modules/@fontsource/noto-sans/files/noto-sans-${subset}-400-normal.woff2`));
      css += `@font-face{font-family:Arial;font-style:normal;font-weight:400;src:url(data:font/woff2;base64,${font.toString('base64')}) format('woff2');}`;
    }
    return { script: output.outputFiles[0].text, css };
  })();
  return resourcesPromise;
}
async function browser() {
  if (!browserPromise) browserPromise = chromium.launch({ headless: true }).then(b => {
    b.on('disconnected', () => { browserPromise = undefined; }); return b;
  }).catch(error => { browserPromise = undefined; throw error; });
  return browserPromise;
}
export async function renderPng(xml, scale=2) {
  if (typeof scale !== 'number' || !Number.isFinite(scale) || scale<.5 || scale>3) throw new Error('SCALE_INVALID');
  if (typeof xml !== 'string' || Buffer.byteLength(xml)>2*1024*1024) throw new Error('XML_TOO_LARGE');
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) throw new Error('XML_UNSAFE');
  if (active >= Number(process.env.RENDER_CONCURRENCY || 2)) {
    if (pending.length >= 20) throw new Error('RENDER_QUEUE_FULL');
    await new Promise(resolve => pending.push(resolve));
  }
  else active++;
  let context;
  try {
    const assets = await resources();
    context = await (await browser()).newContext({ viewport: { width: 1200, height: 900 }, serviceWorkers: 'block' });
    await context.route('**/*', route => route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(30000);
    await page.setContent('<!doctype html><meta charset="UTF-8"><style>html,body{margin:0}#canvas{width:1200px;height:900px}</style><div id="canvas"></div>');
    await page.addStyleTag({ content: assets.css });
    await page.evaluate(css => { window.fontCss = css; }, assets.css);
    await page.addScriptTag({ content: assets.script });
    const data = await page.evaluate(({xml, scale}) => window.renderBpmn(xml, scale), { xml, scale });
    return Buffer.from(data, 'base64');
  } finally {
    try { if (context) await context.close(); }
    finally {
      // Release even if Chromium disconnected during context cleanup.
      if (pending.length) pending.shift()();
      else active--;
    }
  }
}
export async function closeRenderer() { if (browserPromise) await (await browserPromise).close(); }
