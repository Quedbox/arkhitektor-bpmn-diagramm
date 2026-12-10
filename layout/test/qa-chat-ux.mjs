// UI regression from the manual QA campaign. Transport only; no model/account writes.
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {mkdir,readFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {productMock} from '../scripts/product-mock.mjs';

const url=process.env.UI_URL||'http://127.0.0.1:15173';
const browser=await chromium.launch({headless:true});
const page=await browser.newPage({viewport:{width:1450,height:1000}});
const errors=[];page.on('pageerror',e=>errors.push(e.message));
const id='qa-chat-ux',q={id:'chat_0',question:'Кто выполняет проверку?',options:['Контролёр','Оператор']};
const legacy='Сотрудник создаёт заявку и отправляет её специалисту.';
let finished=false,submitted;
let c={id,title:'Проверка чата',status:'collecting_context',active_job_id:null,current_version_id:null,
  current_version:null,versions:[],updated_at:Date.now()/1000,messages:[
    {id:'legacy',role:'user',content:'Как начинается процесс? Ответ: '+legacy+'\n'+legacy,metadata:{}},
    {id:'question',role:'assistant',content:'Уточните исполнителя.',metadata:{questions:[q]}}]};
await page.addInitScript(id=>sessionStorage.setItem('bpmn.conversation.qa-user',id),id);
await page.route('**/api/v1/auth/me',r=>r.fulfill({json:{id:'qa-user',username:'qa-ui',role:'user'}}));
await page.route('**/api/health',r=>r.fulfill({json:{provider:'qa-transport'}}));
await page.route('**/api/v1/conversations',r=>r.fulfill({json:[c]}));
await page.route('**/api/v1/conversations/'+id,async r=>{
  if(r.request().method()==='PATCH')c.title=r.request().postDataJSON().title;
  if(c.active_job_id&&finished){c.active_job_id=null;c.messages.push({id:'done',role:'assistant',content:'Исполнитель сохранён.',metadata:{}});}
  await r.fulfill({json:c});
});
await page.route('**/api/v1/conversations/'+id+'/turns',async r=>{
  submitted=r.request().postDataJSON();c.active_job_id='qa-job';
  c.messages.push({id:'answer',role:'user',content:submitted.content,
    metadata:{answers:[{id:q.id,question:q.question,answer:submitted.answers[q.id]}]}});
  await r.fulfill({status:202,json:{id:'qa-job',status:'queued'}});
});
await page.route('**/api/v1/jobs/qa-job',r=>r.fulfill({json:{stage:'outline',status:'running'}}));
try{
  await page.goto(url);
  await page.getByRole('heading',{name:'Проверка чата',exact:true}).waitFor();
  assert.equal(await page.locator('#chat-message').inputValue(),'');
  assert.equal(await page.locator('.composer-hint').innerText(),'Ctrl/⌘ + Enter — отправить · Enter — новая строка');
  assert.equal(await page.locator('.message.user').innerText(),'ВЫ\nКак начинается процесс?\n'+legacy);
  await page.getByRole('heading',{name:'Проверка чата',exact:true}).dblclick();
  await page.getByLabel('Название диалога').fill('Переименовано из заголовка');
  await page.getByRole('button',{name:'Сохранить название',exact:true}).click();
  await page.getByRole('heading',{name:'Переименовано из заголовка',exact:true}).waitFor();
  await page.locator('.history-item').dblclick();
  await page.getByLabel('Название диалога').fill('Переименовано из истории');
  await page.getByRole('button',{name:'Сохранить название',exact:true}).click();
  await page.getByRole('heading',{name:'Переименовано из истории',exact:true}).waitFor();
  await page.getByRole('button',{name:'Контролёр',exact:true}).click();
  assert.equal(await page.locator('#chat-message').inputValue(),'');
  await page.locator('.chat-questions').getByRole('button',{name:'Ответить',exact:true}).click();
  await page.locator('.generation-pulse').waitFor();
  assert.deepEqual(submitted.answers,{chat_0:'Контролёр'});
  assert.equal(submitted.content,'');
  assert.equal(await page.locator('.generation-pulse').evaluate(el=>getComputedStyle(el).animationName),'generation-pulse');
  await page.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await page.locator('.generation-pulse').evaluate(el=>getComputedStyle(el).animationName),'none');
  const out=resolve(process.env.BPMN_BROWSER_OUTPUT||'../examples/generated/browser');await mkdir(out,{recursive:true});
  await page.screenshot({path:resolve(out,'qa-chat-generating.png')});
  finished=true;
  await page.getByText('Исполнитель сохранён.',{exact:true}).waitFor();
  assert.equal(await page.locator('.generation-pulse').count(),0);
  assert.equal(await page.locator('.message.user').last().innerText(),'ВЫ\nКто выполняет проверку?\nКонтролёр');
  assert.equal(await page.locator('.chat-questions').count(),0);
  await page.screenshot({path:resolve(out,'qa-chat-completed.png')});
  const literal="<img src=x onerror=alert('BPMN_TEST')>";
  const xml=(await readFile(new URL('../../examples/generated/fixture.bpmn',import.meta.url),'utf8'))
    .replace('Подать заявку',literal.replaceAll('<','&lt;').replaceAll('>','&gt;'));
  const editorPage=await browser.newPage({viewport:{width:1600,height:1000}});
  editorPage.on('pageerror',e=>errors.push(e.message));
  editorPage.on('dialog',async dialog=>{errors.push('Unexpected dialog: '+dialog.message());await dialog.dismiss();});
  await productMock(editorPage,{xml,id:'qa-literal-label'});
  await editorPage.goto(url);
  const label=editorPage.locator('[data-element-id="userTask_1"] .djs-label');
  await label.waitFor();assert.equal(await label.textContent(),literal);
  assert.equal(await editorPage.locator('.canvas img').count(),0);
  assert.deepEqual(errors,[]);
  console.log('PASS: legacy/structured answers, answer-only poll submit, double-click rename, generation pulse, reduced motion, literal HTML label');
}finally{await browser.close();}
