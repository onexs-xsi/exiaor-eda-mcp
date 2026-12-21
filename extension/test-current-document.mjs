// Reproduce an unresponsive selection API without launching an editor.
import assert from 'node:assert/strict';
import {commandHost} from './test-host.mjs';

const key='d'.repeat(32);
function fixture({stalled=false, native, deadline=false}={}) {
  const state={calls:0, sources:0, writes:0, active:'A'};
  const page=id=>({uuid:id,itemType:'Schematic Page',parentSchematicUuid:'group',name:id});
  const group={uuid:'group',parentProjectUuid:'project',itemType:'Schematic',page:['A','B'].map(page)};
  const tab=id=>({tabId:id+'@project',documentType:1,data:{
    pid:'project','data-schematic-uuid':'group','data-model-sheet-uuid':id}});
  const tabs=['B','A'].map(tab);
  const tree={children:[{id:'one',tabs}]};
  const source=id=>'{"type":"DOCHEAD"}||'+JSON.stringify({docType:'SCH_PAGE',uuid:id})+'|\n';
  const eda={
    dmt_SelectControl:{getCurrentDocumentInfo(){
      state.calls++;
      return native ? native() : new Promise(()=>{});
    }},
    dmt_Project:{async getCurrentProjectInfo(){return {uuid:'project',data:[{itemType:'Board',schematic:group}]};}},
    dmt_Schematic:{async getCurrentSchematicPageInfo(){return page(state.active);},async getCurrentSchematicInfo(){return group;}},
    dmt_EditorControl:{async getSplitScreenTree(){return tree;},async getDocumentReadyState(){return 'ready';},
      async activateDocument(){state.writes++;return true;}},
    sys_FileManager:{async getDocumentSource(){state.sources++;return source(state.active);}},
  };
  const main={busy:true,scope:'b'.repeat(64),recent:new Set([key])};
  const client=commandHost(eda,{...(stalled?{__exiaor_cli_session_v1:main}:{}),
    setTimeout:(fn,ms)=>setTimeout(fn,ms===3200&&!deadline?100:1)});
  return {...client,eda,state,group,tabs,main,source};
}
const getter={path:'dmt_SelectControl.getCurrentDocumentInfo',args:[]};
{
  const f=fixture();
  const r=await f.request('documents.list');
  assert.equal(r.ok,true,r.error);
  assert.equal(r.result.current.tab_id,'A@project');
  assert.equal(r.result.tabs.find(t=>t.active).document_id,'A');
  f.state.active='B';
  const next=await f.request('api.call',getter);
  assert.equal(next.result.tabId,'B@project');
  assert.equal(f.state.calls,1,'never multiply unresolved getters or reuse a previous identity');
  const write=await f.request('documents.activate',{document_id:'A',project_id:'project'});
  assert.equal(write.ok,false);
  assert.match(write.error,/CURRENT_DOCUMENT_TIMEOUT/);
  assert.equal(f.state.writes,0);
}
for(const change of [
  f=>f.tabs.push({...f.tabs[1]}),
  f=>f.tabs[1].data.pid='other',
  f=>f.tabs[1].documentType=3,
  f=>f.group.page.splice(0,1),
  f=>f.group.parentProjectUuid='other',
  f=>f.eda.dmt_EditorControl.getDocumentReadyState=async()=>'loading',
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>f.source('B'),
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>{f.state.active='B';return f.source('A');},
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>f.source('A').replace('SCH_PAGE','PCB'),
  f=>f.eda.dmt_Schematic.getCurrentSchematicPageInfo=async()=>undefined,
  f=>f.eda.dmt_Project.getCurrentProjectInfo=()=>new Promise(()=>{}),
]){
  const f=fixture({deadline:true});
  change(f);
  const r=await f.request('documents.list');
  assert.equal(r.ok,false);
  assert.equal(r.document,null);
  assert.equal(f.state.writes,0);
}
{
  const f=fixture({native:async()=>undefined});
  const r=await f.request('documents.list');
  assert.equal(r.ok,true);
  assert.equal(r.document,null);
  assert.equal(f.state.sources,0,'native absence must not trigger reconstruction');
}
{
  const active={uuid:'A',parentProjectUuid:'project',tabId:'A@project',documentType:1};
  let resolve;
  const pending=new Promise(done=>{resolve=done;});
  const f=fixture({native:()=>pending});
  f.eda.sys_FileManager.getDocumentSource=async()=>{
    resolve({...active,uuid:'B',tabId:'B@project'});
    return f.source('A');
  };
  const r=await f.request('documents.list');
  assert.equal(r.ok,false,'a contradictory late receipt must invalidate the read');
  assert.equal((await f.request('api.call',getter)).result.uuid,'B');
}
{
  const f=fixture({stalled:true});
  for(const options of [{},{stalledRead:'e'.repeat(32)},{stalledRead:key,scope:f.main.scope}])
    await assert.rejects(f.request('documents.list',{},options),/still running/);
  const read=await f.request('documents.list',{}, {stalledRead:key});
  assert.equal(read.ok,true,read.error);
  assert.equal(read.document.id,'A');
  for(const [action,params] of [['documents.activate',{document_id:'B'}],['api.call',{path:'sch_ManufactureData.getNetlistFile'}],
                               ['api.call',{...getter,args:['arbitrary']}],['api.call',{path:'dmt_Project.getAllProjectsUuid'}]]){
    const denied=await f.request(action,params,{stalledRead:key});
    assert.equal(denied.ok,false);
  }
  assert.equal(f.state.writes,0);
  assert.equal(f.main.busy,true);
  assert.deepEqual([...f.main.recent],[key]);
}
function partialFixture() {
  const f=fixture();
  const pending=()=>{f.state.stalls++;return new Promise(()=>{});};
  f.state.stalls=0;
  f.eda.dmt_Project.getCurrentProjectInfo=pending;
  f.eda.dmt_Project.getProjectInfo=async uuid=>({uuid,friendlyName:'Example'});
  f.eda.dmt_Schematic.getCurrentSchematicPageInfo=pending;
  f.eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo=async()=>f.group.page;
  f.eda.dmt_EditorControl.getSplitScreenTree=pending;
  f.eda.dmt_EditorControl.getSplitScreenIdByTabId=async()=> 'one';
  f.eda.dmt_EditorControl.getTabsBySplitScreenId=async()=>f.tabs;
  return f;
}
{
  const f=partialFixture();
  for (const id of ['A','B']) {
    f.state.active=id;
    const r=await f.request('documents.list');
    assert.equal(r.ok,true,r.error);
    assert.equal(r.result.inventory_scope,'active_page');
    assert.equal(r.result.read_only,true);
    assert.equal(r.result.projects[0].documents_complete,false);
    assert.equal(r.result.projects[0].name,'Example');
    assert.deepEqual(r.result.projects[0].documents.map(d=>d.id),[id]);
    assert.deepEqual(r.result.tabs.map(t=>t.tab_id),[id+'@project']);
    assert.equal(r.document.id,id);
  }
  assert.equal(f.state.stalls,3);
  const blocked=await f.request('api.call',{path:'dmt_Project.getCurrentProjectInfo',args:[]});
  assert.equal(blocked.ok,false);
  assert.match(blocked.error,/CURRENT_PAGE_ONLY/);
  assert.equal(f.state.stalls,3);
  assert.equal((await f.request('documents.activate',{document_id:'A'})).ok,false);
  assert.equal(f.state.writes,0);
}
for (const change of [
  f=>f.tabs.push({...f.tabs[1]}),
  f=>f.tabs[1].data.pid='other',
  f=>f.eda.dmt_Project.getProjectInfo=async()=>({uuid:'other'}),
  f=>f.eda.dmt_Schematic.getCurrentSchematicPageInfo=async()=>f.group.page[1],
  f=>f.eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo=async()=>[],
  f=>f.eda.dmt_EditorControl.getSplitScreenTree=async()=>({tabs:[]}),
  f=>f.eda.dmt_EditorControl.getDocumentReadyState=async()=> 'loading',
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>f.source(++f.state.sources===1?'A':'B'),
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>f.source('A').replace('SCH_PAGE','PCB'),
]) {
  const f=partialFixture();
  change(f);
  const r=await f.request('documents.list');
  assert.equal(r.ok,false);
  assert.equal(r.document,null);
  assert.equal(f.state.writes,0);
}
// Some online renderers never resolve the generic selection getter even though
// the board, page, schematic, project and split all provide native focus.
function boardFixture() {
  const f=fixture();
  f.eda.dmt_Board={getCurrentBoardInfo:async()=>({
    uuid:'board',itemType:'Board',name:'Board 1',schematic:f.group})};
  f.eda.dmt_Project.getCurrentProjectInfo=async()=>({uuid:'project',data:[
    {name:'Board 1',itemType:'Board',schematic:f.group}]});
  f.eda.dmt_EditorControl.getSplitScreenIdByTabId=async()=> 'one';
  f.eda.dmt_EditorControl.getTabsBySplitScreenId=async()=> f.tabs;
  f.eda.sch_PrimitiveText={async modify(id){
    f.state.writes++;
    return {id};
  }};
  return f;
}
const changeText=f=>f.request('api.call',{document_id:'A',project_id:'project',
  path:'sch_PrimitiveText.modify',args:['text',{content:'checked'}]}, {tab:'A@project'});
{
  const f=boardFixture();
  const r=await changeText(f);
  assert.equal(r.ok,true,r.error);
  assert.equal(r.document.tab_id,'A@project');
  assert.equal(f.state.writes,1);
  assert.ok(f.state.sources>=4,'check the native source twice on both sides of the action');
  f.state.active='B';
  assert.equal((await changeText(f)).ok,false,'never reuse a previous focus');
  assert.equal(f.state.writes,1);
}
for (const change of [
  f=>f.eda.dmt_Board.getCurrentBoardInfo=async()=>undefined,
  f=>f.eda.dmt_Board.getCurrentBoardInfo=async()=>({uuid:'board',itemType:'Board',schematic:{...f.group,uuid:'other'}}),
  f=>f.eda.dmt_EditorControl.getTabsBySplitScreenId=async()=>[f.tabs[0]],
  f=>f.eda.dmt_EditorControl.getSplitScreenIdByTabId=async()=> 'other',
  f=>f.eda.dmt_EditorControl.getDocumentReadyState=async()=> 'loading',
  f=>f.tabs.push({...f.tabs[1]}),
  f=>f.tabs[1].isReadOnly=true,
  f=>f.tabs[1].data.pid='other',
  f=>f.eda.dmt_Project.getCurrentProjectInfo=async()=>({uuid:'other',data:[]}),
  f=>f.eda.dmt_Schematic.getCurrentSchematicPageInfo=async()=>undefined,
  f=>f.eda.sys_FileManager.getDocumentSource=async()=>f.source(++f.state.sources===1?'A':'B'),
  f=>f.eda.dmt_EditorControl.getTabsBySplitScreenId=async()=>{f.state.active='B';return f.tabs;},
  f=>{let reply; f.eda.dmt_SelectControl.getCurrentDocumentInfo=()=>new Promise(r=>{reply=r;});
      f.eda.dmt_Board.getCurrentBoardInfo=async()=>{reply({uuid:'B'});return {uuid:'board',name:'Board 1',itemType:'Board',schematic:f.group};};},
]){
  const f=boardFixture();
  change(f);
  const r=await changeText(f);
  assert.equal(r.ok,false,String(change));
  assert.equal(f.state.writes,0);
}
console.log('PASS: native board focus, scoped page identity, late conflicts, ambiguous tabs and write exclusion.');
