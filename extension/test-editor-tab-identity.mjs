import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const projection='editor-tab-identity-v1';
const doc={uuid:'board',tabId:'board@project',documentType:3,parentProjectUuid:'project'};
let receiver,nativeCalls=0;
const sent=[],timers=new Map();
let hidden={};for(let i=0;i<30;i++)hidden={cache:hidden};
let tabs=[{tabId:'board@project',title:'PCB',documentType:3,uuid:'board',documentUuid:'board',
  parentProjectUuid:'project',isUnSaved:false,draggable:true,isAbleDelete:true,notUseI18n:false,
  data:{doctype:3,pid:'project',containerId:'main','data-model-sheet-uuid':'board',
    'data-schematic-uuid':null,owner:null,creator:null,pcbid:null,uiCache:hidden},renderCache:hidden}];
const eda={
  sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
  sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);},clearTimeoutTimer(id){timers.delete(id);},setIntervalTimer(){},clearIntervalTimer(){}},
  sys_WebSocket:{register(id,url,receive,open){receiver=receive;open();},send(id,value){sent.push(JSON.parse(value));},close(){}},
  dmt_SelectControl:{async getCurrentDocumentInfo(){return doc;}},
  dmt_EditorControl:{async getTabsBySplitScreenId(split){assert.equal(split,'main');nativeCalls++;return tabs;}},
  pcb_Document:{async save(){nativeCalls++;throw new Error('Must not dispatch a wrong-path projection');}},
};
const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const context=vm.createContext({eda});vm.runInContext(built.outputFiles[0].text,context);context.runtime.activate();
for(let i=0;i<40;i++)await Promise.resolve();
await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
let counter=0;
async function read(overrides={}){
  const id=String(++counter);
  await receiver({data:JSON.stringify({type:'execute',id,action:'api.call',parameters:{
    path:'dmt_EditorControl.getTabsBySplitScreenId',args:['main'],document_id:'board',project_id:'project',
    result_projection:projection,...overrides}})});
  return sent.find(item=>item.type==='result'&&item.id===id);
}
let response=await read();
assert.equal(response.ok,true,response.error);
assert.deepEqual(response.result,{projection,tabs:[{tabId:'board@project',title:'PCB',documentType:3,
  uuid:'board',documentUuid:'board',parentProjectUuid:'project',isUnSaved:false,draggable:true,isAbleDelete:true,
  notUseI18n:false,data:{doctype:3,pid:'project',containerId:'main','data-model-sheet-uuid':'board',
    'data-schematic-uuid':null,owner:null,creator:null,pcbid:null}}]});
assert.equal(nativeCalls,1,'Projection retains one independent native read');

// The opt-in projection must never traverse unrelated getters or deep UI state.
Object.defineProperty(tabs[0].data,'renderState',{enumerable:true,configurable:true,get(){throw new Error('UI payload traversed');}});
response=await read();assert.equal(response.ok,true,response.error);
delete tabs[0].data.renderState;
response=await read({result_projection:undefined});
assert.equal(response.ok,false);assert.match(response.error,/nesting exceeds/,'Ordinary raw API must not silently lose fields');

for(const overrides of [{result_projection:'unknown'}, {path:'pcb_Document.save',args:[]}, {args:[]}, {args:[{id:'main'}]}]){
  const count=nativeCalls;response=await read(overrides);
  assert.equal(response.ok,false);assert.match(response.error,/projection/i);assert.equal(nativeCalls,count);
}

const original=tabs;
for(const bad of [null,{},[null],[{tabId:'bad',data:[]}],
  [{tabId:{nested:hidden},data:{doctype:3}}],
  [{tabId:'bad',data:{doctype:3,pid:hidden}}],
  [{tabId:'bad',isUnSaved:'false',data:{doctype:3}}],
  Array.from({length:201},()=>original[0])]){
  tabs=bad;response=await read();assert.equal(response.ok,false);assert.match(response.error,/tab|metadata|identity|bound/i);
}
tabs=[{tabId:'view@library',data:{doctype:4,owner:'library',creator:'library',pid:null}}];
response=await read();assert.equal(response.ok,true,response.error);
assert.deepEqual(response.result,{projection,tabs:[{tabId:'view@library',data:{doctype:4,owner:'library',creator:'library',pid:null}}]},
  'Missing identity/dirty fields stay missing; null stays null');
tabs=[];response=await read();assert.equal(response.ok,true,response.error);assert.deepEqual(response.result,{projection,tabs:[]});
context.runtime.deactivate();
console.log('PASS: explicit native tab identity projection avoids deep UI payloads without changing raw API or identity evidence.');
