// Product interface checks with mocked transport: never sends a model request.
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {mkdir,readFile} from 'node:fs/promises';
import {resolve} from 'node:path';

const url=process.env.UI_URL||'http://127.0.0.1:15173';
const browser=await chromium.launch({headless:true});
const page=await browser.newPage({viewport:{width:1450,height:1000}});
const errors=[],unexpected=[],requests=[];
const output=resolve(process.env.BPMN_BROWSER_OUTPUT||'../examples/generated/browser');await mkdir(output,{recursive:true});
page.on('pageerror',error=>errors.push(error.message));
const xml=await readFile(new URL('../../examples/generated/fixture.bpmn',import.meta.url),'utf8');
const version=(number,bpmn=xml)=>({id:'v'+number,version_number:number,source:'ai',bpmn,review_status:'draft',validation:{valid:true,issues:[]},semantic_issues:[{kind:'missing_evidence',explanation:'Шум проверки',element_ids:['userTask_1']} ]});
const first={id:'steps',question:'Какие два действия уже известны?',options:['Создание заявки','Проверка заявки','Выдача пропуска'],selection_mode:'multiple'};
const second={id:'next',question:'Что происходит после проверки?',options:['Выдача пропуска','Возврат заявки']};
let main={id:'panels',title:'Выдача пропуска',status:'draft',active_job_id:null,current_version_id:'v2',current_version:version(2,xml.replace('Подать заявку','Создать заявку')),versions:[version(2),version(1)],updated_at:Date.now()/1000,messages:[{id:'questions',role:'assistant',content:'Начнём с первого шага. Уточните: 1) '+first.question+' 2) '+second.question,metadata:{questions:[first,second]}}]};
let other={id:'other',title:'Другой процесс',status:'collecting_context',active_job_id:null,current_version_id:null,current_version:null,versions:[],updated_at:Date.now()/1000,messages:[]};
await page.addInitScript(()=>sessionStorage.setItem('bpmn.conversation.panel-user','panels'));
await page.route('**/api/**',async route=>{
  const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
  let result;
  if(path==='/api/v1/auth/me')result={id:'panel-user',username:'panel-test',role:'user'};
  else if(path==='/api/health')result={provider:'openai/gpt-oss-120b:deepinfra',default_model:'gpt-oss',model_options:[{id:'gpt-oss',label:'gpt-oss-120b'},{id:'qwen',label:'Qwen3.6 35B-A3B'}]};
  else if(path==='/api/v1/conversations')result=[main,...(other?[other]:[])];
  else if(path==='/api/v1/conversations/panels')result=main;
  else if(path==='/api/v1/conversations/other'){
    if(method==='PATCH')other.title=request.postDataJSON().title;
    if(method==='DELETE'){other=null;await route.fulfill({status:204});return;}
    result=other;
  }else if(path==='/api/v1/conversations/panels/versions/v1/restore'){
    requests.push({path,body:request.postDataJSON()});
    main={...main,current_version_id:'v1',current_version:main.versions.find(v=>v.id==='v1')};result=main;
  }else if(path==='/api/v1/conversations/panels/editor'){
    const body=request.postDataJSON();requests.push({path,body});
    const manual={...version(3,body.bpmn),source:'manual'};
    main={...main,current_version_id:'v3',current_version:manual,versions:[manual,...main.versions]};result=main;
  }else if(path==='/api/v1/conversations/panels/turns'){
    const body=request.postDataJSON();requests.push({path,body});
    const question=main.messages.at(-1)?.metadata?.questions?.[0];
    const answer=body.answers[question?.id]||body.content;
    main={...main,messages:[...main.messages,{id:'answer-'+requests.length,role:'user',content:body.content===answer?'':body.content,metadata:{answers:question?[{id:question.id,question:question.question,answer}]:[]}},question?.id===first.id?{id:'second',role:'assistant',content:'Спасибо. Следующий шаг?',metadata:{questions:[second]}}:{id:'finished',role:'assistant',content:'Ответы сохранены.',metadata:{}}]};
    result={id:'offline-job',status:'completed'};
  }else if(path==='/api/v1/bpmn/validate')result={valid:true,level:'structural',issues:[]};
  else{unexpected.push(method+' '+path);await route.abort();return;}
  await route.fulfill({json:result});
});
async function width(selector){return page.locator(selector).evaluate(element=>element.getBoundingClientRect().width);}
async function drag(handle,delta){const box=await handle.boundingBox();await page.mouse.move(box.x+box.width/2,box.y+box.height/2);await page.mouse.down();await page.mouse.move(box.x+box.width/2+delta,box.y+box.height/2,{steps:5});await page.mouse.up();}
try{
  await page.goto(url);await page.getByRole('heading',{name:'Выдача пропуска',exact:true}).waitFor();
  await page.locator('[data-element-id="userTask_1"] .djs-label').waitFor();
  const toggle=page.locator('.sidebar-toggle');
  const bounds=await toggle.boundingBox();assert.ok(bounds.x<=24&&bounds.y<=28,'history toggle stays in the upper left');
  assert.equal(await toggle.getAttribute('title'),'Закрыть историю');
  assert.equal(await page.getByLabel('Модель',{exact:true}).inputValue(),'gpt-oss');
  await page.getByLabel('Модель',{exact:true}).selectOption('qwen');
  assert.equal(await page.locator('.draft-warning').count(),0,'evidence warnings stay hidden');
  assert.equal(await page.locator('.chat-questions').count(),1,'only the first question is presented');
  assert.equal(await page.getByText(second.question,{exact:true}).count(),0,'future question is not leaked in assistant text');
  await page.screenshot({path:resolve(output,'chat-poll-desktop.png')});
  await page.getByRole('button',{name:'Создание заявки',exact:true}).click();
  await page.getByRole('button',{name:'Проверка заявки',exact:true}).click();
  await page.getByLabel('Свой ответ',{exact:true}).fill('Затем согласование');
  await page.locator('.chat-questions').getByRole('button',{name:'Ответить',exact:true}).click();
  await page.getByRole('heading',{name:second.question,exact:true}).waitFor();
  assert.equal(await page.locator('.chat-questions').count(),1);
  assert.deepEqual(requests.at(-1).body.answers,{steps:'Создание заявки; Проверка заявки; Затем согласование'});
  assert.equal(requests.at(-1).body.content,'');
  assert.equal(requests.at(-1).body.model,'qwen','poll answers use the selected model');
  await page.getByLabel('Сообщение',{exact:true}).fill('После проверки HR получает результат');
  await page.getByLabel('Сообщение',{exact:true}).press('Control+Enter');
  await page.getByText('Ответы сохранены.',{exact:true}).waitFor();
  assert.equal(requests.at(-1).body.content,'После проверки HR получает результат');
  assert.deepEqual(requests.at(-1).body.answers,{});
  assert.equal(await page.locator('.chat-questions').count(),0);

  const historyHandle=page.getByRole('separator',{name:'Ширина истории',exact:true});
  await historyHandle.focus();await historyHandle.press('Home');assert.equal(await width('.history-sidebar'),180);
  await historyHandle.press('End');assert.equal(await width('.history-sidebar'),380);
  await drag(historyHandle,-100);assert.ok(Math.abs(await width('.history-sidebar')-280)<2);
  const chatHandle=page.getByRole('separator',{name:'Ширина чата и диаграммы',exact:true});
  const before=await width('.chat-panel');await drag(chatHandle,90);assert.ok(Math.abs(await width('.chat-panel')-before-90)<2);
  await chatHandle.focus();await chatHandle.press('ArrowLeft');assert.ok(Math.abs(await width('.chat-panel')-before-74)<2);
  await page.getByRole('button',{name:'Закрыть историю',exact:true}).last().click();
  assert.equal(await page.locator('.history-sidebar').count(),0);
  assert.equal(await toggle.getAttribute('title'),'Открыть историю');
  await page.reload();await page.getByRole('button',{name:'Открыть историю',exact:true}).waitFor();
  assert.equal(await page.locator('.history-sidebar').count(),0,'collapsed sidebar persists');
  assert.equal(await page.getByLabel('Модель',{exact:true}).inputValue(),'qwen','model preference survives reload');
  await page.getByRole('button',{name:'Открыть историю',exact:true}).click();
  assert.equal(await width('.history-sidebar'),280,'chosen sidebar width persists');
  assert.ok(Math.abs(await width('.chat-panel')-before-74)<2,'chosen chat width persists');

  const menuButton=page.getByRole('button',{name:'Действия чата «Другой процесс»',exact:true});
  await page.locator('.history-row').last().hover();assert.equal(await menuButton.evaluate(e=>getComputedStyle(e).opacity),'1');
  await menuButton.focus();await menuButton.press('Enter');
  assert.equal(await page.locator('[role="menuitem"]').count(),3);
  assert.equal(await page.evaluate(()=>document.activeElement.textContent),'Переименовать');
  await page.keyboard.press('ArrowDown');assert.equal(await page.evaluate(()=>document.activeElement.textContent),'Скачать диалог');
  await page.keyboard.press('End');assert.equal(await page.evaluate(()=>document.activeElement.textContent),'Удалить');
  await page.keyboard.press('Escape');assert.equal(await page.locator('[role="menu"]').count(),0);
  assert.equal(await menuButton.evaluate(e=>e===document.activeElement),true,'Escape restores trigger focus');
  await menuButton.click();await page.getByRole('menuitem',{name:'Переименовать',exact:true}).click();
  await page.getByLabel('Название диалога').fill('Переименованный процесс');
  await page.getByRole('button',{name:'Сохранить название',exact:true}).click();
  await page.getByRole('heading',{name:'Переименованный процесс',exact:true}).waitFor();
  await page.getByRole('button',{name:'Действия диалога',exact:true}).click();
  const download=page.waitForEvent('download');await page.getByRole('menuitem',{name:'Скачать диалог',exact:true}).click();
  assert.equal((await download).suggestedFilename(),'Переименованный процесс.json');
  await page.getByRole('button',{name:'Действия диалога',exact:true}).click();
  page.once('dialog',dialog=>dialog.accept());await page.getByRole('menuitem',{name:'Удалить',exact:true}).click();
  await page.getByRole('heading',{name:'Над каким процессом работаем сегодня?',exact:true}).waitFor();
  assert.equal(await page.locator('.history-item').count(),1);
  await page.locator('.history-item').click();await page.getByRole('button',{name:'Версии (2)',exact:true}).waitFor();
  await page.getByRole('button',{name:'Версии (2)',exact:true}).click();
  await page.getByRole('button',{name:'Открыть v1',exact:true}).click();
  await page.getByRole('button',{name:'Версии (2)',exact:true}).waitFor();
  assert.equal(main.versions.length,2,'opening an older version creates no version');
  assert.equal(main.current_version_id,'v1');
  assert.equal(requests.at(-1).body.base_version_id,'v2');
  await page.locator('[data-element-id="userTask_1"] .djs-hit').first().dblclick();
  await page.locator('.djs-direct-editing-content').fill('Изменённая заявка');await page.keyboard.press('Control+Enter');
  await page.getByRole('button',{name:'Версии (3)',exact:true}).waitFor();
  assert.equal(requests.at(-1).body.base_version_id,'v1','editing an opened version uses it as the base');

  await page.screenshot({path:resolve(output,'chat-panels-desktop.png')});
  await page.setViewportSize({width:860,height:900});
  await page.waitForFunction(()=>document.querySelector('.diagram-panel').getBoundingClientRect().width>=319);
  assert.ok(await width('.diagram-panel')>=319,'diagram keeps useful width near mobile breakpoint');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:resolve(output,'chat-panels-narrow.png')});
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'Закрыть историю',exact:true}).click();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'mobile does not overflow');
  await page.getByRole('button',{name:'Открыть историю',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'Закрыть историю',exact:true}).isVisible(),true);
  await page.locator('.sidebar-backdrop').click({position:{x:380,y:400}});
  assert.equal(await page.locator('.history-sidebar').count(),0);
  await page.screenshot({path:resolve(output,'chat-panels-mobile.png'),fullPage:true});
  assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[]);
  console.log('PASS: sequential polls, multiple/free/composer answers, sidebar/splitter resize and persistence, keyboard chat menus, rename/download/delete, historical version/edit, hidden evidence warnings, desktop/narrow/mobile layout');
}finally{await browser.close();}
