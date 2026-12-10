// Transport fixtures for editor UX checks; no model or real account writes.
export async function productMock(page, {xml=null,issues=[],id='editor-smoke'}={}) {
  let conversation={id,title:'Проверка редактора',status:'draft',active_job_id:null,current_version_id:xml?'v1':null,
    current_version:xml?{id:'v1',bpmn:xml,review_status:'draft',semantic_issues:issues,validation:{valid:true,issues:[]}}:null,
    messages:[],versions:xml?[{id:'v1',version_number:1,source:'ai'}]:[],updated_at:Date.now()/1000};
  await page.addInitScript(({id,active})=>{if(active)sessionStorage.setItem('bpmn.conversation.editor-user',id);},{id,active:!!xml});
  await page.route('**/api/v1/auth/me',route=>route.fulfill({json:{id:'editor-user',username:'editor-test',role:'user'}}));
  await page.route('**/api/health',route=>route.fulfill({json:{provider:'fixture:editor-test'}}));
  await page.route('**/api/v1/conversations',route=>route.fulfill({json:route.request().method()==='GET'?(xml?[conversation]:[]):conversation}));
  await page.route('**/api/v1/conversations/'+id,route=>route.fulfill({json:conversation}));
  await page.route('**/api/v1/conversations/'+id+'/editor',route=>{
    const body=route.request().postDataJSON();const vid='v'+(conversation.versions.length+1);
    conversation={...conversation,current_version_id:vid,current_version:{...conversation.current_version,id:vid,bpmn:body.bpmn,file_name:body.file_name,semantic_issues:[]},versions:[{id:vid,source:'manual',version_number:conversation.versions.length+1},...conversation.versions]};
    return route.fulfill({json:conversation});
  });
}
