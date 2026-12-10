import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {readFile} from 'node:fs/promises';
const xml=await readFile(new URL('../../examples/generated/fixture.bpmn',import.meta.url),'utf8');
const browser=await chromium.launch({headless:true});
try{
 const page=await browser.newPage({viewport:{width:1500,height:1000}});let retried=false,deleted=0;
 const conversation=()=>({id:'recovery',title:'Recovery process',status:'needs_review',active_job_id:null,current_version_id:retried?'v2':'v1',updated_at:Date.now()/1000,
  current_version:{id:retried?'v2':'v1',bpmn:retried?xml.replace('Подать заявку','Повторный этап сохранён'):xml,review_status:'draft',validation:{valid:true,issues:[]}},
  messages:[{id:'m1',role:'assistant',content:retried?'Этап повторён.':'Сервис модели не ответил. Прогресс сохранён.',metadata:retried?{}:{error:{retryable:true},job_id:'retry-job'}}],
  versions:[{id:'v1',version_number:1,source:'ai'}]});
 await page.route('**/api/v1/auth/me',route=>route.fulfill({json:{id:'smoke',username:'smoke',role:'user',is_active:true}}));
 await page.route('**/api/health',route=>route.fulfill({json:{provider:'fixture:test'}}));
 await page.route('**/api/v1/conversations',route=>route.fulfill({json:[conversation()]}));
 await page.route('**/api/v1/conversations/recovery',route=>route.fulfill({json:conversation()}));
 await page.route('**/api/v1/jobs/retry-job/retry',route=>{assert.equal(route.request().method(),'POST');retried=true;return route.fulfill({status:202,json:{job_id:'retry-job'}});});
 await page.route('**/api/v1/jobs/retry-job',route=>{if(route.request().method()==='DELETE')deleted++;return route.fulfill({json:{job_id:'retry-job',status:'completed'}});});
 await page.goto(process.env.UI_URL||'http://127.0.0.1:15173');await page.getByRole('button',{name:'Recovery process',exact:true}).click();
 await page.getByRole('button',{name:'Повторить попытку генерации',exact:true}).waitFor();assert.equal(deleted,0);
 await page.reload();await page.getByRole('button',{name:'Повторить попытку генерации',exact:true}).waitFor();
 await page.getByRole('button',{name:'Повторить попытку генерации',exact:true}).click();
 await page.getByText('Этап повторён.',{exact:true}).waitFor();
 await page.locator('[data-element-id="userTask_1"] .djs-label').filter({hasText:'Повторный этап сохранён'}).waitFor();
 assert.equal(deleted,0);console.log('PASS: persisted retryable assistant failure, diagram retained, reload, explicit checkpoint retry, refreshed diagram, history independent of ack');
}finally{await browser.close();}
