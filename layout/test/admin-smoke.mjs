import assert from 'node:assert/strict';
import {chromium} from 'playwright';
const url=process.env.UI_URL||'http://127.0.0.1:15173';
const browser=await chromium.launch({headless:true});
const admin=await browser.newPage();const other=await browser.newPage();
const username='browser-smoke-'+Date.now().toString(36);const password='synthetic-browser-password';
const errors=[];for(const page of [admin,other])page.on('pageerror',e=>errors.push(e.message));
async function login(page,name,pass){await page.goto(url);await page.getByLabel('Логин',{exact:true}).fill(name);await page.getByLabel('Пароль',{exact:true}).fill(pass);await page.getByRole('button',{name:'Войти',exact:true}).click();await page.getByRole('button',{name:'+ Новый процесс',exact:true}).waitFor();}
async function revoked(){for(let i=0;i<50;i++){if((await other.request.get(new URL('/api/v1/auth/me',url).href)).status()===401)return;await new Promise(r=>setTimeout(r,50));}throw new Error('Session not revoked');}
try{
 const health=await (await admin.request.get(new URL('/api/health',url).href)).json();assert.ok(health.provider.startsWith('fixture:'),'Admin smoke must use isolated fixture');
 await login(admin,process.env.BPMN_SMOKE_USERNAME||'chat-smoke-admin',process.env.BPMN_SMOKE_PASSWORD||'offline-smoke-password');
 const own=await (await admin.request.post(new URL('/api/v1/conversations',url).href,{headers:{'X-BPMN-Client':'web'},data:{}})).json();
 await admin.getByRole('button',{name:'Пользователи',exact:true}).click();
 await admin.getByLabel('Логин',{exact:true}).fill(username);await admin.getByLabel('Пароль',{exact:true}).fill(password);await admin.getByRole('button',{name:'Создать',exact:true}).click();
 const row=admin.getByRole('row').filter({hasText:username});await row.waitFor();
 await login(other,username,password);assert.equal(await other.getByRole('button',{name:'Пользователи',exact:true}).count(),0);
 assert.equal((await other.request.get(new URL('/api/v1/conversations/'+own.id,url).href)).status(),404);
 assert.equal((await other.request.get(new URL('/api/v1/admin/users',url).href)).status(),403);
 await row.getByRole('button',{name:'Сбросить пароль',exact:true}).click();await admin.getByLabel('Новый пароль',{exact:true}).fill(password+'-reset');await admin.getByRole('button',{name:'Сохранить пароль',exact:true}).click();await revoked();
 await login(other,username,password+'-reset');await row.getByRole('button',{name:'Отключить',exact:true}).click();await row.getByText('Отключён',{exact:true}).waitFor();await revoked();
 const denied=await other.request.post(new URL('/api/v1/auth/login',url).href,{headers:{'X-BPMN-Client':'web'},data:{username,password:password+'-reset'}});assert.equal(denied.status(),401);
 assert.equal((await other.request.post(new URL('/api/v1/auth/register',url).href,{headers:{'X-BPMN-Client':'web'},data:{username:'new-user',password}})).status(),401);
 assert.deepEqual(errors,[]);console.log('PASS: admin creates user, ordinary login, owner isolation, admin rejection, password reset, session revocation, disabled login, no signup');
}finally{await browser.close();}
