import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { basename, dirname, resolve } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

const dom = new JSDOM('<!doctype html><html><body><div id="canvas" style="width:1200px;height:700px"></div></body></html>', { pretendToBeVisual: true });
for (const key of ['window', 'document', 'navigator', 'HTMLElement', 'SVGElement', 'Element', 'Node', 'XMLSerializer']) {
  Object.defineProperty(globalThis, key, { configurable: true, value: dom.window[key] });
}
globalThis.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
globalThis.cancelAnimationFrame = dom.window.cancelAnimationFrame.bind(dom.window);
globalThis.CSS = { escape: value => String(value) };
dom.window.SVGElement.prototype.getBBox = () => ({ x: 0, y: 0, width: 100, height: 30 });
dom.window.SVGElement.prototype.getComputedTextLength = () => 40;
dom.window.HTMLCanvasElement.prototype.getContext = () => ({ font: '12px Arial', measureText: text => ({ width: String(text).length * 7, actualBoundingBoxAscent: 10, actualBoundingBoxDescent: 2 }) });
class Matrix { constructor() { Object.assign(this, { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }); } }
globalThis.SVGMatrix = Matrix;
const makeTransform = () => ({ matrix: new Matrix(), setTranslate(x, y) { this.matrix.e = x; this.matrix.f = y; }, setRotate() {}, setScale(x, y) { this.matrix.a = x; this.matrix.d = y; }, setMatrix(matrix) { this.matrix = matrix; } });
dom.window.SVGElement.prototype.createSVGMatrix = () => new Matrix();
dom.window.SVGElement.prototype.createSVGTransform = makeTransform;
dom.window.SVGElement.prototype.createSVGTransformFromMatrix = matrix => ({ ...makeTransform(), matrix });
Object.defineProperty(dom.window.SVGElement.prototype, 'transform', { get() {
  const items = [];
  return { baseVal: { clear() { items.length = 0; }, appendItem(item) { items.push(item); }, consolidate() { return { matrix: new Matrix() }; }, createSVGTransformFromMatrix: matrix => ({ ...makeTransform(), matrix }) } };
} });

const xmlPaths = process.argv.slice(2);
if (!xmlPaths.length) xmlPaths.push(resolve(dirname(fileURLToPath(import.meta.url)), '../../examples/generated/fixture.bpmn'));
// bpmn-js publishes extensionless ES module imports; bundle its public modeler
// entry with esbuild so the same Modeler.importXML code can run under jsdom.
const bundled = await build({
  entryPoints: [resolve(dirname(fileURLToPath(import.meta.url)), '../node_modules/bpmn-js/lib/Modeler.js')],
  bundle: true, platform: 'node', format: 'cjs', write: false,
});
const modelerModule = { exports: {} };
new Function('require', 'module', 'exports', bundled.outputFiles[0].text)(createRequire(import.meta.url), modelerModule, modelerModule.exports);
const Modeler = modelerModule.exports.default || modelerModule.exports;
try {
 for (const xmlPath of xmlPaths) {
 const xml = await readFile(xmlPath, 'utf8');
 const modeler = new Modeler({ container: document.querySelector('#canvas') });
 try {
  const imported = await modeler.importXML(xml);
  assert.equal(imported.warnings.length, 0, JSON.stringify(imported.warnings));
  const registry = modeler.get('elementRegistry');
  const elements = registry.getAll();
  assert.ok(elements.some(element => element.type === 'bpmn:Lane'), 'lane must have DI and render in bpmn-js');
  const task = elements.find(element => ['bpmn:Task', 'bpmn:UserTask'].includes(element.type));
  assert.ok(task, 'imported model must contain a task');
  modeler.get('modeling').updateProperties(task, { name: 'Review edited' });
  const saved = await modeler.saveXML({ format: true });
  assert.match(saved.xml, /Review edited/);
  assert.equal((saved.xml.match(/terminateEventDefinition\b/g)||[]).length,(xml.match(/terminateEventDefinition\b/g)||[]).length,'termination semantics must survive editing');
  const reimported = await modeler.importXML(saved.xml);
  assert.equal(reimported.warnings.length, 0, JSON.stringify(reimported.warnings));
  assert.ok(modeler.get('elementRegistry').getAll().some(element => element.businessObject?.name === 'Review edited'));
  if (process.env.BPMN_EDITED_DIR) {
    await mkdir(process.env.BPMN_EDITED_DIR, { recursive: true });
    await writeFile(resolve(process.env.BPMN_EDITED_DIR, basename(xmlPath)), saved.xml);
  }
  console.log(`bpmn-js ${basename(xmlPath)}: import → edit → export → re-import PASS`);
 } finally { modeler.destroy(); }
 }
} finally {
  dom.window.close();
}
