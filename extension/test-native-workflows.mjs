import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const bundle = await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const sent = [], calls = [];
let receive, version = '3.2.149', project = 'project', switchProject = false;
const doc = {uuid:'page',tabId:'page@project',documentType:1,parentProjectUuid:'project'};
const eda = {
  sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
  sys_Timer:{setTimeoutTimer(){},clearTimeoutTimer(){},setIntervalTimer(){},clearIntervalTimer(){}},
  sys_WebSocket:{register(id,url,onMessage,onOpen){receive=onMessage;void onOpen();},send(id,data){sent.push(JSON.parse(data));},close(){}},
  sys_Environment:{getEditorCurrentVersion(){return version;}},
  dmt_SelectControl:{async getCurrentDocumentInfo(){return {...doc};}},
  dmt_Project:{getCurrentProjectInfo(){return {uuid:project};}},
  dmt_Board:{createBoard(){calls.push('create');if(switchProject)project='foreign';return 'board';}},
  sch_Document:{async autoRouting(p){calls.push(p);},async autoLayout(){}},
  pcb_Document:{async autoRouting(){calls.push('pcb');return {routedNets:1};},async autoLayout(){calls.push('pcb-layout');}},
  sch_Net:{async getAllNets(){return [];}}
};
const context = {eda};vm.createContext(context);vm.runInContext(bundle.outputFiles[0].text,context);
context.runtime.activate();
await receive({data:JSON.stringify({type:'welcome',authorized:true})});
let count=0;
async function request(action,parameters){const id=String(++count);await receive({data:JSON.stringify({type:'execute',id,action,parameters})});return sent.find(v=>v.id===id&&v.type==='result');}
let response = await request('api.capabilities',{paths:['sch_Document.autoRouting','sch_Document.autoLayout','pcb_Document.autoRouting','sch_Net.getAllNets']});
assert.equal(response.ok,true,response.error);
assert.equal(response.result.host_version,'3.2.149');
assert.deepEqual(response.result.methods.map(m=>m.support),['callable-unverified','unsupported-stub','host-too-old','unsupported-stub']);
assert.equal(response.result.methods[2].minimum_host_version,'3.2.162');
assert.equal(calls.length,0,'Read-only capability discovery must not invoke any probed operation');
// V4.1.71 removes the global Function constructor from the extension sandbox.
// Method source inspection must still identify stubs and preserve version gates.
context.Function = undefined;
version='4.1.71';
response=await request('api.capabilities',{paths:['sch_Document.autoRouting','sch_Document.autoLayout','pcb_Document.autoRouting']});
assert.equal(response.ok,true,response.error);
assert.deepEqual(response.result.methods.map(m=>m.support),['callable-unverified','unsupported-stub','callable-unverified']);
assert.equal(calls.length,0,'V4 capability inspection must not execute automation');
version='3.2.162';
response=await request('api.capabilities',{paths:['pcb_Document.autoRouting']});
assert.equal(response.result.methods[0].available,true);
assert.equal(response.result.methods[0].support,'callable-unverified');

const target={document_id:'page',project_id:'project',path:'sch_Document.autoRouting'};
for (const args of [[],[{}],[{uuids:[]}],[{uuids:['c1']}],[{uuids:['page','other']}]] ) {
  response=await request('api.call',{...target,args});
  assert.equal(response.ok,false);assert.match(response.error,/uuids/);
}
assert.equal(calls.length,0,'Unscoped or cross-page native schematic calls must fail before mutation');
response=await request('api.call',{...target,project_id:'foreign',args:[{uuids:['page']}]});
assert.equal(response.ok,false);assert.equal(calls.length,0);
response=await request('api.call',{...target,args:[{uuids:['page']}]});
assert.equal(response.ok,true,response.error);assert.equal(response.result,null,'undefined from the official RPC remains evidence-free');
assert.deepEqual(Array.from(calls[0].uuids),['page']);

response=await request('api.call',{...target,path:'sch_Document.autoLayout',args:[{uuids:['page']}]});
assert.equal(response.ok,false);assert.match(response.error,/unsupported-stub/);
for(const project_id of [undefined,'foreign']) {
  response=await request('api.call',{document_id:'',project_id,path:'dmt_Board.createBoard',args:[]});
  assert.equal(response.ok,false);assert.equal(calls.length,1);
}
response=await request('api.call',{document_id:'',project_id:'project',path:'dmt_Board.createBoard',args:[]});
assert.equal(response.ok,true,response.error);assert.equal(calls.length,2);
switchProject=true;
response=await request('api.call',{document_id:'',project_id:'project',path:'dmt_Board.createBoard',args:[]});
assert.equal(response.ok,false);assert.match(response.error,/Active project differs/);assert.equal(calls.length,3,'A project switch after mutation fails without replay');
console.log('PASS: native/stub/minimum-version capability evidence; explicit single-page native automation; document management pre/post project guards.');
