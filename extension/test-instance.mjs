import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const code=built.outputFiles[0].text;
const drain=async()=>{for(let i=0;i<40;i++)await Promise.resolve();};
function fixture(crypto) {
  const sent=[],writes=[],intervals=new Map();let receiver;
  const context={
    eda:{sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(key,value){writes.push({key,value});return true;}},
      sys_WebSocket:{register(id,url,receive,onOpen){receiver=receive;void onOpen();},send(id,json){sent.push(JSON.parse(json));},close(){}},
      sys_Timer:{setIntervalTimer(id,ms,fn){intervals.set(id,fn);},clearIntervalTimer:id=>intervals.delete(id),setTimeoutTimer(){},clearTimeoutTimer(){}},
      dmt_SelectControl:{async getCurrentDocumentInfo(){return undefined;}},
    },
  };
  if(crypto)context.crypto=crypto;
  vm.createContext(context);
  return {sent,writes,async load(){vm.runInContext(code,context);context.runtime.activate();await drain();await receiver({data:JSON.stringify({type:'welcome', authorized:true})});for(const tick of intervals.values())tick();await drain();return context.runtime;}};
}
const first=fixture();let runtime=await first.load();
const originalId=first.sent.find(item=>item.type==='hello').instance_id;
assert.equal(typeof originalId,'string');assert(originalId.length>10);
assert.equal(first.sent.find(item=>item.type==='heartbeat').instance_id,originalId);
runtime.deactivate();runtime=await first.load();
assert.equal(first.sent.filter(item=>item.type==='hello').at(-1).instance_id,originalId,'Hot reload in the same global must retain identity');
assert(first.writes.every(item=>item.key==='otool.connection.status.v1'),'Host identity must not be saved in shared user configuration');
const second=fixture();const otherRuntime=await second.load();
assert.notEqual(second.sent.find(item=>item.type==='hello').instance_id,originalId,'Independent EDA globals must have independent identity');
let uuidCalls=0;
const native=fixture({randomUUID(){uuidCalls++;return '00000000-0000-4000-8000-000000000001';}});
let nativeRuntime=await native.load();nativeRuntime.deactivate();nativeRuntime=await native.load();
assert.equal(native.sent[0].instance_id,'00000000-0000-4000-8000-000000000001');
assert.equal(uuidCalls,1,'Prefer crypto.randomUUID and reuse it across runtime reloads');
runtime.deactivate();otherRuntime.deactivate();nativeRuntime.deactivate();
console.log('PASS: hello and heartbeat identity, same-global hot reload stability, independent-host separation, native UUID preference, no shared-config persistence.');
