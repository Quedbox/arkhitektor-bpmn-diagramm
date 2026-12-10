// Real Chromium acceptance for every curated diagram; no API/inference calls.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { build } from 'esbuild';
import { readFile, writeFile, mkdir, readdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const here=dirname(fileURLToPath(import.meta.url));
const directory=resolve(process.argv[2]);
const edited=resolve(directory,'browser-edited');
await mkdir(edited,{recursive:true});
const bundle=await build({entryPoints:[resolve(here,'../node_modules/bpmn-js/lib/Modeler.js')],bundle:true,write:false,platform:'browser',format:'iife',globalName:'CorpusBpmn'});
const files=(await readdir(directory)).filter(name=>name.endsWith('.bpmn')).sort();
assert.ok(files.length,'Empty BPMN corpus');
const browser=await chromium.launch({headless:true});
try {
 const page=await browser.newPage({viewport:{width:1440,height:1000}});
 const errors=[],requests=[];
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/*',route=>{requests.push(route.request().url());return route.abort();});
 await page.setContent('<div id="canvas" style="height:900px;width:1400px"></div>');
 await page.addStyleTag({content:await readFile(resolve(here,'../node_modules/bpmn-js/dist/assets/diagram-js.css'),'utf8')});
 await page.addScriptTag({content:bundle.outputFiles[0].text});
 for (const name of files) {
  const xml=await readFile(resolve(directory,name),'utf8');
  const saved=await page.evaluate(async ({xml,name})=>{
   const modeler=new CorpusBpmn.default({container:'#canvas'});
   try {
    const first=await modeler.importXML(xml);
    if (first.warnings.length) throw new Error(JSON.stringify(first.warnings));
    const task=modeler.get('elementRegistry').getAll().find(el=>['bpmn:Task','bpmn:UserTask','bpmn:ScriptTask'].includes(el.type));
    if (!task || !modeler.get('elementRegistry').getGraphics(task).getBBox().width) throw new Error('Task did not render');
    modeler.get('canvas').zoom('fit-viewport');
    const label='Edited corpus: '+name;
    modeler.get('modeling').updateProperties(task,{name:label});
    const saved=await modeler.saveXML({format:true});
    if (!saved.xml.includes(label)) throw new Error('Current edit was not exported');
    if ((xml.match(/terminateEventDefinition\b/g)||[]).length !== (saved.xml.match(/terminateEventDefinition\b/g)||[]).length) throw new Error('Termination semantics changed');
    const second=await modeler.importXML(saved.xml);
    if (second.warnings.length || !modeler.get('elementRegistry').getAll().some(el=>el.businessObject?.name===label)) throw new Error('Edited XML re-import failed');
    return saved.xml;
   } finally {modeler.destroy();}
  },{xml,name});
  await writeFile(resolve(edited,name),saved);
  console.log(`Chromium ${name}: render → edit → export → re-import PASS`);
 }
 assert.deepEqual(errors,[]);assert.deepEqual(requests,[],'Unexpected external browser requests');
} finally {await browser.close();}
