import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import { renderPng, closeRenderer } from '../src/renderer.js';
const xml = await readFile(new URL('../../examples/generated/fixture.bpmn', import.meta.url), 'utf8');
after(closeRenderer);
test('renderer rejects unsafe XML and scale before launching a browser', async () => {
 for (const scale of [NaN,Infinity,0,4,'2']) await assert.rejects(renderPng(xml,scale),/SCALE_INVALID/);
 await assert.rejects(renderPng('<!DOCTYPE x>'+xml),/XML_UNSAFE/);
 await assert.rejects(renderPng('x'.repeat(2*1024*1024+1)),/XML_TOO_LARGE/);
});
test('real Chromium imports BPMN and renders a nonempty full-diagram PNG', async () => {
 const png = await renderPng(xml, 2);
 assert.equal(png.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
 assert.ok(png.length > 10000);
 assert.ok(png.readUInt32BE(16) > 500);
 assert.ok(png.readUInt32BE(16) * png.readUInt32BE(20) <= 16000000);
 await writeFile(new URL('../../examples/generated/connector-fixture.png', import.meta.url),png);
});
test('changes to the current XML change the rendered image', async () => {
 const changed = xml.replace('Подать заявку','Изменено: получить документ');
 assert.notEqual(changed, xml);
 const original = await renderPng(xml,1);
 const edited = await renderPng(changed,1);
 assert.notDeepEqual(original,edited);
 await writeFile(new URL('../../examples/generated/connector-edited.png', import.meta.url),edited);
});
