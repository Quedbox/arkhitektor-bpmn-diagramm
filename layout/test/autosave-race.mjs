// The editor locks during a save; the next edit uses the newly saved version.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {chromium} from 'playwright';

const browser=await chromium.launch({headless:true});
const page=await browser.newPage({viewport:{width:1450,height:1000}});
const url=process.env.UI_URL||'http://127.0.0.1:15173';
const xml=await readFile(new URL('../../examples/generated/fixture.bpmn',import.meta.url),'utf8');
const requests=[],errors=[];
page.on('pageerror',error=>errors.push(error.message));
let conversation={id:'autosave-race',title:'Сохранение правок',status:'draft',active_job_id:null,
 current_version_id:'v1',current_version:{id:'v1',bpmn:xml,review_status:'draft',validation:{valid:true,issues:[]}},
 versions:[{id:'v1',version_number:1,source:'ai'}],messages:[],updated_at:Date.now()/1000};
let announceFirst,releaseFirst;
const firstSeen=new Promise(resolve=>announceFirst=resolve);
const release=new Promise(resolve=>releaseFirst=resolve);
await page.addInitScript(()=>{sessionStorage.setItem('bpmn.conversation.race-user','autosave-race');delete window.showSaveFilePicker;delete Window.prototype.showSaveFilePicker;});
await page.route('**/api/**',async route=>{
 const path=new URL(route.request().url()).pathname;
 let result;
 if(path==='/api/v1/auth/me')result={id:'race-user',username:'race',role:'user'};
 else if(path==='/api/health')result={provider:'fixture:race'};
 else if(path==='/api/v1/conversations')result=[conversation];
 else if(path==='/api/v1/conversations/autosave-race')result=conversation;
 else if(path==='/api/v1/bpmn/export'){await route.fulfill({body:route.request().postDataJSON().bpmn,contentType:'application/bpmn20-xml'});return;}
 else if(path==='/api/v1/bpmn/validate')result={valid:true,level:'structural',issues:[]};
 else if(path==='/api/v1/conversations/autosave-race/editor'){
  const body=route.request().postDataJSON();requests.push(body);
  if(requests.length===1){announceFirst();await release;}
  const number=conversation.versions.length+1,id='v'+number;
  conversation={...conversation,current_version_id:id,
   current_version:{...conversation.current_version,id,bpmn:body.bpmn},
   versions:[{id,version_number:number,source:'manual'},...conversation.versions]};
  result=conversation;
 }else throw new Error('Unexpected request: '+path);
 await route.fulfill({json:result});
});
async function rename(text){
 await page.locator('[data-element-id="userTask_1"] .djs-hit').first().dblclick();
 await page.locator('.djs-direct-editing-content').fill(text);
 await page.keyboard.press('Control+Enter');
}
try{
 await page.goto(url);await page.getByRole('button',{name:'Экспорт XML',exact:true}).waitFor();
 await rename('Первая ручная правка');await firstSeen;
 await page.locator('.canvas[inert]').waitFor();
 releaseFirst();
 await page.getByRole('button',{name:'Версии (2)',exact:true}).waitFor();
 await rename('Вторая ручная правка');
 await page.getByRole('button',{name:'Версии (3)',exact:true}).waitFor();
 assert.equal(requests.length,2);
 assert.equal(requests[0].base_version_id,'v1');
 assert.equal(requests[1].base_version_id,'v2');
 assert.match(requests[1].bpmn,/Вторая ручная правка/);
 await page.reload();await page.getByRole('button',{name:'Версии (3)',exact:true}).waitFor();
 const downloading=page.waitForEvent('download');
 await page.getByRole('button',{name:'Экспорт XML',exact:true}).click();
 await page.locator('dialog.export-dialog').getByRole('button',{name:'Сохранить',exact:true}).click();
 assert.match(await readFile(await (await downloading).path(),'utf8'),/Вторая ручная правка/);
 assert.deepEqual(errors,[]);
 console.log('PASS: editor locking and sequential autosaves preserve the latest version after reload');
}finally{releaseFirst();await browser.close();}
