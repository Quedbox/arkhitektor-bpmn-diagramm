// Offline layout: uses the same layoutProcess implementation as the service.
import { layoutXml } from '../src/layout.js';
import { readFile, writeFile, readdir } from 'node:fs/promises';
import { resolve } from 'node:path';
const directory=resolve(process.argv[2]);
const files=(await readdir(directory)).filter(name=>name.endsWith('.bpmn')).sort();
if (!files.length) throw new Error('Empty BPMN corpus');
for (const name of files) {
 const result=await layoutXml(await readFile(resolve(directory,name),'utf8'));
 await writeFile(resolve(directory,name),result.xml);
 if (result.warnings.length) console.log(`layout ${name}: ${JSON.stringify(result.warnings)}`);
 console.log(`layout ${name}: PASS`);
}
