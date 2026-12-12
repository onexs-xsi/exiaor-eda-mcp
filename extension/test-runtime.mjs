import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const timers=new Map(),intervals=new Map(),sent=[];
const prompts=[];
const doc={uuid:'sheet',tabId:'sheet@project',documentType:1,parentProjectUuid:'project'};
let receiver,refreshBlocked=false;
const eda={
  sys_Dialog:{showInformationMessage(msg){prompts.push(msg);}},
  sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'test-token'};},async setExtensionUserConfig(){return true;}},
  sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);return true;},clearTimeoutTimer(id){timers.delete(id);return true;},
    setIntervalTimer(id,ms,fn){intervals.set(id,fn);return true;},clearIntervalTimer(id){intervals.delete(id);return true;}},
  sys_WebSocket:{register(id,url,onMessage,onOpen){receiver=onMessage;void onOpen();},send(id,data){sent.push(JSON.parse(data));},close(){}},
  dmt_SelectControl:{getCurrentDocumentInfo(){return refreshBlocked?new Promise(()=>{}):Promise.resolve(doc);}},
  sys_FileManager:{getDocumentSource(){return new Promise(()=>{});}},
  sys_Environment:{getEditorCurrentVersion(){return 'fixture-version';}},
};
const result=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'exportsForTest',write:false});
const context={eda};vm.createContext(context);vm.runInContext(result.outputFiles[0].text,context);
context.exportsForTest.activate();
const drain=async()=>{for(let i=0;i<35;i++)await Promise.resolve();};
await drain();
await receiver({data:JSON.stringify({type:'welcome', authorized:false})});
await receiver({data:JSON.stringify({type:'execute',id:'blocked',action:'api.call',parameters:{path:'sys_Environment.getEditorCurrentVersion',args:[]}})});
assert(!sent.some(m=>m.id==='blocked' || m.type==='heartbeat'));
await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
assert(sent.some(m=>m.type==='hello' && m.release_channel===1));
for(const version of ['0.0.1','invalid','1.0.1','1.0.1'])
  await receiver({data:JSON.stringify({type:'heartbeat_ack',github:{state:'available',version}})});
assert.equal(prompts.length,1);
assert.match(prompts[0],/1\.0\.1/);
const pending=receiver({data:JSON.stringify({type:'execute',id:'slow',action:'api.call',parameters:{path:'sys_FileManager.getDocumentSource',args:[],document_id:'sheet'}})});
await drain();
assert(sent.some(m=>m.id==='slow'&&m.stage==='calling_api'));
for(const callback of timers.values())callback();
await pending;
assert(sent.some(m=>m.id==='slow'&&m.type==='result'&&!m.ok));
assert.equal(context.exportsForTest.idle(),false,'A timed-out original API must still defer runtime updates');
await receiver({data:JSON.stringify({type:'execute',id:'next',action:'api.call',parameters:{path:'sys_Environment.getEditorCurrentVersion',args:[],document_id:'sheet'}})});
assert(sent.some(m=>m.id==='next'&&m.ok&&m.result==='fixture-version'));
refreshBlocked=true;
const before=sent.filter(m=>m.type==='heartbeat').length;
for(const callback of intervals.values())callback();
await drain();
assert.equal(sent.filter(m=>m.type==='heartbeat').length,before+1);
console.log('PASS: readonly timeout releases queue; next API completes; blocked document refresh does not block heartbeat.');


// Installed V4 netlist getters annotate identities and Save All: a pending one
// must retain the serial queue even when unrelated pure-read deadlines expire.
for (const path of ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile']) {
  const sent=[],timers=new Map(),intervals=new Map();
  let receiver,resolveNative,calls=0,saves=0;
  const native=()=>{calls++;return new Promise(resolve=>{resolveNative=resolve;});};
  const eda={
    sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'test'};},async setExtensionUserConfig(){return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);return true;},clearTimeoutTimer(id){timers.delete(id);return true;},
      setIntervalTimer(id,ms,fn){intervals.set(id,fn);return true;},clearIntervalTimer(){}},
    sys_WebSocket:{register(id,url,receive,open){receiver=receive;open();},send(id,data){sent.push(JSON.parse(data));},close(){}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return doc;}},
    sch_Netlist:{getNetlist:native},sch_ManufactureData:{getNetlistFile:native},
    sch_Document:{async waitForAllDocsConsistent(){return {ok:true};},async save(){saves++;return true;}},
  };
  const c=vm.createContext({eda});vm.runInContext(result.outputFiles[0].text,c);c.exportsForTest.activate();await drain();
  await receiver({data:JSON.stringify({type:'welcome',authorized:true})});
  const request=(id,p)=>receiver({data:JSON.stringify({type:'execute',id,action:'api.call',parameters:{path:p,args:[],document_id:'sheet',project_id:'project'}})});
  const first=request('native',path);await drain();
  for(const callback of [...timers.values()])callback();await drain();
  assert(!sent.some(m=>m.id==='native'&&m.type==='result'),'Side-effecting netlist must not return a pure-read deadline error');
  const second=request('second',path),save=request('save','sch_Document.save');await drain();
  assert.equal(calls,1);assert.equal(saves,0);assert.equal(c.exportsForTest.idle(),false);
  resolveNative({});await first;await drain();assert.equal(calls,2);assert.equal(saves,0);
  resolveNative({});await second;await save;assert.equal(saves,1);assert.equal(calls,2);c.exportsForTest.deactivate();
}
console.log('PASS: native netlist side effects retain queue until settlement; no deadline abandonment or replay.');
