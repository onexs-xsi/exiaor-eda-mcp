import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const initial={uuid:'alpha-page1',tabId:'alpha-page1@alpha',documentType:1,parentProjectUuid:'alpha'};
let current={...initial},receiver;
let deferClosedTabFocus=false, pendingClosedTabFocus=false;
const cold={enabled:false,opened:false,accept:true};
const sent=[], calls=[],documentWaits=[],timers=new Map(),tabs=[
  {tabId:'home',data:{doctype:-1}},
  {tabId:'alpha-page1@alpha',title:'P1.Main',data:{doctype:1,pid:'alpha',schematicName:'Main','data-schematic-uuid':'alpha-sch'},isUnSaved:false},
  {tabId:'beta-page1@beta',title:'P1.Other',data:{doctype:1,pid:'beta',schematicName:'Other','data-schematic-uuid':'beta-sch'},isUnSaved:false},
];
const alpha={uuid:'alpha',friendlyName:'Project Alpha',teamUuid:'team',data:[
  {itemType:'Board',name:'Board1',schematic:{itemType:'Schematic',uuid:'alpha-sch',name:'Main',parentProjectUuid:'alpha',page:[
    {itemType:'Schematic Page',uuid:'alpha-page1',name:'P1',parentSchematicUuid:'alpha-sch'},
    {itemType:'Schematic Page',uuid:'alpha-page2',name:'P2',parentSchematicUuid:'alpha-sch'},
  ]},pcb:{itemType:'PCB',uuid:'alpha-pcb',name:'PCB1',parentProjectUuid:'alpha'}},
  {itemType:'Schematic',uuid:'alpha-sch2',name:'Power',page:[{itemType:'Schematic Page',uuid:'power-page',name:'Power page'}]},
  {itemType:'Panel',uuid:'alpha-panel',name:'Panel1'},
]};
const beta={uuid:'beta',friendlyName:'Project Beta',teamUuid:'team',data:[{itemType:'Schematic',uuid:'beta-sch',name:'Other',page:[{itemType:'Schematic Page',uuid:'beta-page1',name:'P1'}]}]};
const eda={
  sys_Environment:{getEditorCurrentVersion(){return '3.2.149';}},
  sch_Document:{async save(){calls.push(['save']);const tab=tabs.find(item=>item.tabId===current.tabId);if(tab)tab.isUnSaved=false;return true;}},
  pcb_Document:{async save(){calls.push(['pcb-save']);return true;}},
  sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
  sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);if(ms===100)queueMicrotask(fn);},clearTimeoutTimer:id=>timers.delete(id),setIntervalTimer(){},clearIntervalTimer(){}},
  sys_WebSocket:{register(id,url,receive,onOpen){receiver=receive;void onOpen();},send(id,payload){sent.push(JSON.parse(payload));},close(){}},
  dmt_SelectControl:{async getCurrentDocumentInfo(){return {...current};}},
  dmt_Project:{async waitForReady(){return true;},async getReadyState(){return 'ready';},async getCurrentProjectInfo(){if(cold.enabled&&!cold.opened)return undefined;return current.parentProjectUuid==='alpha'?alpha:beta;},
    async getAllProjectsUuid(team){assert.equal(team,'team','V3 needs the explicit current team');return ['alpha','beta','closed-project'];},
    async getProjectInfo(id){return {uuid:id,friendlyName:id==='beta'?'Project Beta':'Closed Project',teamUuid:'team'};},
    async openProject(id){assert.equal(cold.enabled,true,'Normal routing must never openProject');calls.push(['project',id]);if(!cold.accept)return false;cold.opened=true;current.parentProjectUuid=id;return true;}},
  dmt_Panel:{async modifyPanelName(uuid,name){
    calls.push(['rename-panel',uuid,name]);
    assert.equal(current.uuid,uuid);
    assert.equal(current.documentType,26);
    alpha.data.find(item=>item.uuid===uuid).name=name;
    return true;
  }},
  dmt_EditorControl:{async waitForDocumentReady(tabId){documentWaits.push(tabId);return true;},async getDocumentReadyState(){return 'ready';},async getSplitScreenTree(){
      if(pendingClosedTabFocus){pendingClosedTabFocus=false;current={uuid:'home',tabId:'home',documentType:-1,parentProjectUuid:null};}
      return {id:'root',children:[{id:'left',tabs:tabs.slice(0,2)},{id:'right',tabs:tabs.slice(2)}]};},
    async activateDocument(tabId){calls.push(['activate',tabId]);const tab=tabs.find(item=>item.tabId===tabId);if(!tab)return false;
      current={uuid:tabId.split('@')[0],tabId,documentType:tab.data?.doctype??tab.documentType,parentProjectUuid:tab.data?.pid??tab.parentProjectUuid};return true;},
    async openDocument(id){calls.push(['open',id]);const tabId=`${id}@${current.parentProjectUuid}`;
      const panel=alpha.data.some(item=>item.itemType==='Panel'&&item.uuid===id);
      tabs.push({tabId,title:id,data:{doctype:panel?26:1,pid:current.parentProjectUuid},isUnSaved:false});return tabId;},
    async closeDocument(tabId){calls.push(['close',tabId]);const index=tabs.findIndex(item=>item.tabId===tabId);if(index<0)return false;
      tabs.splice(index,1);if(current.tabId===tabId){
        if(deferClosedTabFocus)pendingClosedTabFocus=true;
        else current={uuid:'home',tabId:'home',documentType:-1,parentProjectUuid:null};
      }return true;},
  },
};
const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const context={eda};vm.createContext(context);vm.runInContext(built.outputFiles[0].text,context);
context.runtime.activate();for(let i=0;i<40;i++)await Promise.resolve();
await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
let count=0;
async function execute(action,parameters={}){
  const id=String(++count);await receiver({data:JSON.stringify({type:'execute',id,action,parameters})});
  return sent.find(item=>item.type==='result'&&item.id===id);
}
let response=await execute('documents.list');assert.equal(response.ok,true,response.error);
const listing=response.result;
const originalIds=eda.dmt_Project.getAllProjectsUuid;
eda.dmt_Project.getAllProjectsUuid=async()=>Array.from({length:123}, (_,i)=> 'id-'+i);
let page={end:0}, distinct=new Set();
for(const end of [50,100,123]){
  const next=await execute('documents.list',{project_offset:page.end,project_anchor:page.anchor});
  assert.equal(next.ok,true,next.error);
  page=next.result.project_page;
  assert.equal(page.end,end);
  for(const p of next.result.projects) if(p.id.startsWith('id-'))distinct.add(p.id);
  assert.equal(distinct.size,end);
}
assert.equal((await execute('documents.list',{project_offset:50,project_anchor:'changed'})).ok,false);
eda.dmt_Project.getAllProjectsUuid=originalIds;
assert.equal(calls.length,0,'Listing is read-only and never changes focus');
assert.equal(listing.current.id,'alpha-page1');
assert.equal(listing.projects.find(item=>item.id==='alpha').documents.length,5);
assert.equal(listing.projects.find(item=>item.id==='beta').name,'Project Beta');
assert.equal(listing.projects.find(item=>item.id==='beta').documents_complete,false);
assert.equal(listing.projects.find(item=>item.id==='closed-project').documents.length,0);
const first=listing.projects[0].documents.find(item=>item.id==='alpha-page1');
assert.equal(first.schematic_id,'alpha-sch');assert.equal(first.opened,true);assert.equal(first.active,true);
assert.equal(listing.tabs.find(item=>item.document_id==='beta-page1').project_id,'beta');

response=await execute('documents.activate',{document_id:'beta-page1',project_id:'beta'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.project_id,'beta');
assert.deepEqual(calls,[['activate','beta-page1@beta']]);
response=await execute('documents.activate',{document_id:'alpha-page1',project_id:'wrong-project'});
assert.equal(response.ok,false);assert.equal(calls.length,1,'Wrong project must fail before focusing anything');
response=await execute('documents.activate',{document_id:'alpha-page1',project_id:'alpha'});
assert.equal(response.ok,true,response.error);
response=await execute('documents.activate',{document_id:'alpha-page2',project_id:'alpha'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.id,'alpha-page2');
assert.deepEqual(calls.slice(-2),[['open','alpha-page2'],['activate','alpha-page2@alpha']]);

const panelTarget={project_id:'alpha',document_id:'alpha-panel'};
const panelRename={...panelTarget,path:'dmt_Panel.modifyPanelName',args:['alpha-panel','PanelRestored']};
assert.equal(listing.projects[0].documents.find(item=>item.id==='alpha-panel').opened,false);
response=await execute('api.call',panelRename);
assert.equal(response.ok,false,'The scoped rename must refuse an inactive Panel');
assert.equal(calls.some(([operation])=>operation==='rename-panel'),false);
response=await execute('documents.activate',panelTarget);
assert.equal(response.ok,true,response.error);
assert.equal(response.result.type,26);
assert.equal(response.result.tab_id,'alpha-panel@alpha');
assert.equal(response.result.readiness.document_state,'ready');
assert.equal(documentWaits.at(-1),'alpha-panel@alpha');
assert.deepEqual(calls.slice(-2),[['open','alpha-panel'],['activate','alpha-panel@alpha']]);
response=await execute('api.call',panelRename);
assert.equal(response.ok,true,response.error);
assert.deepEqual(calls.at(-1),['rename-panel','alpha-panel','PanelRestored']);
assert.equal(alpha.data.find(item=>item.uuid==='alpha-panel').name,'PanelRestored');

response=await execute('documents.activate',{document_id:'not-open',project_id:'closed-project'});
assert.equal(response.ok,false);assert.match(response.error,/请先在 EDA 打开/);

// A newer host may expose the documented documentType and explicit project UUID.
tabs.push({tabId:'new-page@beta',title:'New host tab',documentType:1,parentProjectUuid:'beta',uuid:'new-page'});
response=await execute('workspace.list',{include_projects:false});assert.equal(response.ok,true,response.error);
assert.equal(response.result.tabs.find(item=>item.document_id==='new-page').project_id,'beta');
response=await execute('documents.activate',{document_id:'new-page',project_id:'beta'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.id,'new-page');
const closes=()=>calls.filter(call=>call[0]==='close').length;
response=await execute('documents.close',{document_id:'alpha-page1',project_id:'wrong-project'});
assert.equal(response.ok,false);assert.equal(closes(),0,'Wrong project must not close a tab');
response=await execute('documents.close',{document_id:'beta-page1',project_id:'beta'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.state,'closed');
assert.equal(response.result.saved,false);assert.equal(closes(),1);
response=await execute('documents.close',{document_id:'beta-page1',project_id:'beta'});
assert.equal(response.ok,false);assert.equal(closes(),1,'Already-closed tab must not be reopened or closed twice');
tabs.find(tab=>tab.tabId==='alpha-page1@alpha').isUnSaved=true;
response=await execute('documents.close',{document_id:'alpha-page1',project_id:'alpha',save_before_close:false});
assert.equal(response.ok,false);assert.equal(closes(),1,'Dirty tab cannot be discarded');
tabs.find(tab=>tab.tabId==='alpha-page2@alpha').isUnSaved=true;
response=await execute('documents.close',{document_id:'alpha-page1',project_id:'alpha'});
assert.equal(response.ok,false);assert.equal(closes(),1,'Save All must not save another dirty page');
tabs.find(tab=>tab.tabId==='alpha-page2@alpha').isUnSaved=false;
response=await execute('documents.close',{document_id:'alpha-page1',project_id:'alpha'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.saved,true);
assert.deepEqual(calls.slice(-3),[['activate','alpha-page1@alpha'],['save'],['close','alpha-page1@alpha']]);
// The real host may move focus only while the first post-close inventory is
// being read. A successful close must be observed without a second mutation.
response=await execute('documents.activate',{document_id:'alpha-page2',project_id:'alpha'});
assert.equal(response.ok,true,response.error);
deferClosedTabFocus=true;
const closesBeforeRace=closes();
response=await execute('documents.close',{document_id:'alpha-page2',project_id:'alpha'});
assert.equal(response.ok,true,response.error);assert.equal(response.result.state,'closed');
assert.equal(closes(),closesBeforeRace+1,'Focus-race recovery retries reads only, never the native close');
deferClosedTabFocus=false;
current={uuid:'home',tabId:'home',documentType:-1,parentProjectUuid:null};cold.enabled=true;tabs.splice(0,tabs.length,{tabId:'home',data:{doctype:-1}},{tabId:'unsaved-symbol',data:{doctype:2},isUnSaved:true});
const projectOpens=()=>calls.filter(v=>v[0]==='project').length;
response=await execute('documents.activate',{document_id:'alpha-page1',project_id:'alpha'});assert.equal(response.ok,false);assert.equal(projectOpens(),0,'A library tab prevents cold-start project opening');
tabs.splice(1);response=await execute('documents.activate',{document_id:'alpha-page1',project_id:'alpha'});assert.equal(response.ok,true,response.error);assert.equal(projectOpens(),1);assert.equal(response.result.project_id,'alpha');assert.equal(response.result.id,'alpha-page1');
current={uuid:'home',tabId:'home',documentType:-1,parentProjectUuid:null};cold.opened=false;cold.accept=false;tabs.splice(0,tabs.length,{tabId:'home',data:{doctype:-1}});
response=await execute('documents.activate',{document_id:'alpha-page1',project_id:'alpha'});assert.equal(response.ok,false);assert.equal(projectOpens(),2,'A rejected native project open is attempted once');
context.runtime.deactivate();
console.log('PASS: V3 tab shapes, read-only listing, exact project routing, unopened Panel readiness and scoped rename, empty-start-page-only project recovery, library-tab protection and no native-open replay.');
