import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {readFile,mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
const url=process.env.UI_URL||'http://127.0.0.1:15173';
const browser=await chromium.launch({headless:true});
const page=await browser.newPage({viewport:{width:1600,height:1000}});
const errors=[];page.on('pageerror',e=>errors.push(e.message));
let cid;
page.on('request',request=>{if(request.url().endsWith('/turns'))cid=request.url().match(/conversations\/([^/]+)\/turns/)[1];});
await page.addInitScript(()=>{delete window.showSaveFilePicker;delete Window.prototype.showSaveFilePicker;});
async function send(text){await page.getByLabel('Сообщение',{exact:true}).fill(text);await page.getByRole('button',{name:'Отправить',exact:true}).click();await page.getByLabel('Сообщение',{exact:true}).toBeEnabled?.();}
async function current(){return (await page.request.get(new URL('/api/v1/conversations/'+cid,url).href)).json();}
async function waitVersion(number){for(let i=0;i<100;i++){const c=await current();if(!c.active_job_id&&c.versions.length>=number)return c;await new Promise(r=>setTimeout(r,100));}throw new Error('Version not saved');}
try{
 await page.goto(url);
 const health=await (await page.request.get(new URL('/api/health',url).href)).json();assert.ok(health.provider.startsWith('fixture:'),'Smoke must never call HF');
 await page.getByLabel('Логин',{exact:true}).fill(process.env.BPMN_SMOKE_USERNAME||'chat-smoke-admin');
 await page.getByLabel('Пароль',{exact:true}).fill(process.env.BPMN_SMOKE_PASSWORD||'offline-smoke-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await page.getByRole('button',{name:'+ Новый процесс',exact:true}).click();
 assert.equal(await page.locator('.canvas').count(),0);
 await send('Хочу описать процесс согласования командировки.');
 await page.getByRole('form',{name:'Уточняющий вопрос'}).waitFor();
 await page.reload();await page.getByRole('form',{name:'Уточняющий вопрос'}).waitFor();
 await send('Участвуют сотрудник и руководитель. Сотрудник создаёт заявку. Руководитель рассматривает её. Если согласен — утверждает, иначе указывает причину отказа.');
 await page.getByRole('button',{name:'Экспорт XML',exact:true}).waitFor();
 let c=await waitVersion(1);const v1=c.current_version_id;
 const task=page.locator('[data-element-id="UserTask_1"] .djs-hit').first();
 await task.dblclick();const direct=page.locator('.djs-direct-editing-content');await direct.fill('Ручная правка: зарегистрировать заявку');await page.keyboard.press('Control+Enter');
 await page.getByRole('button',{name:'Пользователи',exact:true}).click();await page.getByRole('heading',{name:'Создать аккаунт',exact:true}).waitFor();
 c=await waitVersion(2);assert.equal(c.versions[0].source,'manual');assert.match(c.current_version.bpmn,/Ручная правка/);
 await page.getByRole('button',{name:'К процессам',exact:true}).click();await page.getByRole('button',{name:'Экспорт XML',exact:true}).waitFor();
 await send('Теперь добавь после этого уведомление.');c=await waitVersion(3);assert.match(c.current_version.bpmn,/Ручная правка/);assert.match(c.current_version.bpmn,/Демонстрационное уведомление/);
 const messages=c.messages.length;await page.reload();await page.getByRole('button',{name:'Экспорт XML',exact:true}).waitFor();assert.equal((await current()).messages.length,messages);
 for(const format of ['XML','PNG']){
  const promise=page.waitForEvent('download');await page.getByRole('button',{name:'Экспорт '+format,exact:true}).click();await page.locator('dialog.export-dialog').getByRole('button',{name:'Сохранить',exact:true}).click();
  const download=await promise;const bytes=await readFile(await download.path());if(format==='PNG')assert.equal(bytes.subarray(0,8).toString('hex'),'89504e470d0a1a0a');else assert.match(bytes.toString(),/Ручная правка/);
 }
 await page.getByRole('button',{name:'Проверить диаграмму',exact:true}).click();
 for(let i=0;i<100;i++){c=await current();if(!c.active_job_id&&c.messages.at(-1).content.includes('проверена'))break;await new Promise(r=>setTimeout(r,100));}
 assert.equal(c.versions.length,3);
 await page.getByRole('button',{name:'Версии (3)',exact:true}).click();await page.getByRole('button',{name:'Открыть v1',exact:true}).click();for(let i=0;i<100;i++){c=await current();if(c.current_version_id===v1)break;await new Promise(r=>setTimeout(r,100));}assert.equal(c.current_version_id,v1,JSON.stringify(c.versions));assert.equal(c.versions.length,3);
 await page.getByRole('button',{name:'Выйти',exact:true}).click();await page.getByRole('button',{name:'Войти',exact:true}).waitFor();
 await page.getByLabel('Логин',{exact:true}).fill(process.env.BPMN_SMOKE_USERNAME||'chat-smoke-admin');await page.getByLabel('Пароль',{exact:true}).fill(process.env.BPMN_SMOKE_PASSWORD||'offline-smoke-password');await page.getByRole('button',{name:'Войти',exact:true}).click();await page.getByRole('button',{name:'Экспорт XML',exact:true}).waitFor();assert.equal((await current()).versions.length,3);
 await mkdir(resolve(process.env.BPMN_BROWSER_OUTPUT||'../examples/generated/browser'),{recursive:true});await page.screenshot({path:resolve(process.env.BPMN_BROWSER_OUTPUT||'../examples/generated/browser','chat-editor.png'),fullPage:true});
 assert.doesNotMatch(await page.locator('body').innerText(),/TypeError|root-0|Cannot read properties/);
 assert.deepEqual(errors,[]);console.log('PASS: login, chat-first, clarification/reload, progressive diagram, manual autosave, current-state AI edit, review, XML/PNG, restore, logout/login history');
}finally{await browser.close();}
