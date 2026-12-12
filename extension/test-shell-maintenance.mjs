import assert from 'node:assert/strict';
import {webcrypto, createHash} from 'node:crypto';
import vm from 'node:vm';
import {build} from 'esbuild';

const result = await build({entryPoints:['src/shell-maintenance.ts'], bundle:true, format:'iife', globalName:'Shell', write:false});
const uuid = 'c6c84daaf76a43428bd91fe1f30462ab';
const bootstrap = '__otool_c6c84daaf76a43428bd91fe1f30462ab_bootstrap_v1';
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
let bytes = Buffer.from('old native package'), installedVersion = '0.1.169', imports = 0, stops = 0;
let idle = true, release, pendingImport = false, inspections = 0;
const timers = new Map(), sockets = [], configs = {'otool.connection.v1':{token:'secret-fixture'}};
const flags = {isEnable:true,isAllowExternalInteractions:true,isAutoUpdate:false,isOnlineSync:false,isShowAtHeaderMenu:true};
const rpc = async (topic, p) => {
  if (topic === 'extensionApi.getExtensionsIndex') {
    inspections++;
    return [{uuid,config:{name:'otool-eda-link',version:installedVersion},...flags}];
  }
  if (topic === 'extensionApi.getExtensionPackage') return {source:new File([bytes],'installed.eext')};
  if (topic === 'extensionApi.getExtensionUserConfig') return configs;
  if (topic === 'extensionApi.setExtensionStatus') {flags[p.statusName]=p.status;return true;}
  if (topic === 'extensionApi.importExtensionPackages') {
    imports++; assert.equal(p.action,'autoInstall'); assert.ok(p.files[0] instanceof File);
    if (pendingImport) await new Promise(resolve => {release=resolve;});
    bytes = Buffer.from(await p.files[0].arrayBuffer()); installedVersion='0.1.180';
    return true;
  }
  throw new Error(topic);
};
class Socket {
  readyState = 0; frames = [];
  constructor(url) {this.url=url;sockets.push(this);}
  send(raw) {this.frames.push(JSON.parse(raw));}
  close() {this.readyState=3;}
}
const context = vm.createContext({crypto:webcrypto,File,Uint8Array,TextEncoder,WebSocket:Socket,
  btoa:s=>Buffer.from(s,'binary').toString('base64'),atob:s=>Buffer.from(s,'base64').toString('binary'),
  setInterval:fn=>{const id=timers.size+1;timers.set(id,fn);return id;},clearInterval:id=>timers.delete(id),
  _MSG_BUS2_EXTAPI_:{rpcCall:rpc},eda:{sys_Environment:{getEditorCurrentVersion:async()=>'4.1.126'},
    sys_Storage:{setExtensionUserConfig:async(k,v)=>{configs[k]=v;return true;}}},
  [bootstrap]:{stop(){stops++;},runtime:{idle:()=>idle}}});
vm.runInContext(result.outputFiles[0].text,context);
const flush = async()=>{for(let i=0;i<15;i++)await new Promise(resolve=>setImmediate(resolve));};
const waitUntil = async predicate => {
  const deadline = Date.now() + 5000;
  while (!predicate()) {
    if (Date.now() >= deadline) throw new Error('Native coordinator did not finish the awaited operation');
    await new Promise(resolve=>setTimeout(resolve,1));
  }
};
context.Shell.startNativeShellCoordinator({url:'ws://127.0.0.1:18767/extension',token:'fixture'},'instance');
await waitUntil(()=>sockets.length>0);
assert.equal(sockets.length,1);assert.equal(timers.size,1);
let socket=sockets[0];socket.readyState=1;socket.onopen();
assert.equal(socket.url,'ws://127.0.0.1:18767/shell-maintenance');
assert.equal(socket.frames[0].instance_id,'instance');
context.Shell.startNativeShellCoordinator({url:'ws://127.0.0.1:18767/extension',token:'fixture'},'instance');
assert.equal(timers.size,1);
const frame = message => socket.onmessage({data:JSON.stringify(message)});
const blocked = async () => {
  const count = inspections;
  frame({type:'shell.command',id:'blocked',uuid,action:'backup'});
  await flush();
  assert.equal(inspections,count);
  assert.ok(!socket.frames.some(f=>f.id==='blocked'));
};
const reconnect = () => {
  const prior = socket;
  timers.values().next().value();
  socket=sockets.at(-1);
  assert.notEqual(socket,prior);
  socket.readyState=1;
  socket.onopen();
};
await blocked();
for (const welcome of [{protocol:1}, {protocol:1,authorized:'true'}, {protocol:2,authorized:true}]) {
  frame({type:'welcome',...welcome});
  assert.equal(socket.readyState,3);
  await blocked();
  reconnect();
}
const welcome = {type:'welcome',protocol:1,authorized:true};
frame(welcome);
let sequence=0;
async function command(action, parameters={}) {
  const id=String(++sequence);socket.onmessage({data:JSON.stringify({type:'shell.command',id,uuid,action,...parameters})});
  await waitUntil(()=>socket.frames.some(f=>f.id===id));
  return socket.frames.find(f=>f.id===id);
}
const backup=await command('backup');
assert.equal(backup.result.sha256,sha(bytes));assert.equal(backup.result.configs['otool.connection.v1'].token,'secret-fixture');
frame({type:'authorization.revoked'});
assert.equal(socket.readyState,3);
await blocked();
reconnect();
await blocked();
frame(welcome);
const initialHash=sha(bytes), next=Buffer.from('new native package');
const update={transaction:'a'.repeat(32),expected_sha256:initialHash,package_base64:next.toString('base64'),sha256:sha(next),bytes:next.length,name:'otool-eda-link',version:'0.1.180'};
let response=await command('install',{...update,uuid:'f'.repeat(32)});
assert.equal(response.ok,false);assert.equal(imports,0);
response=await command('install',{...update,sha256:'f'.repeat(64),transaction:'b'.repeat(32)});
assert.equal(response.result.state,'failed');assert.equal(stops,0);assert.equal(imports,0);
idle=false;
response=await command('install',{...update,transaction:'c'.repeat(32)});
assert.equal(response.result.state,'failed');assert.equal(imports,0);idle=true;
pendingImport=true;
socket.onmessage({data:JSON.stringify({type:'shell.command',id:'in-flight',uuid,action:'install',...update})});
await waitUntil(()=>imports>0);assert.equal(imports,1);assert.equal(stops,1);
// Native unload removes the extension's own resources/API binding. The coordinator remains alive.
delete context.eda;
assert.equal((await command('transaction',{transaction:update.transaction})).result.state,'running');
release();await waitUntil(()=>socket.frames.some(f=>f.id==='in-flight'));
assert.equal(socket.frames.find(f=>f.id==='in-flight').result.state,'completed');
response=await command('install',update);
assert.equal(response.result.state,'completed');assert.equal(imports,1);
response=await command('reload',{transaction:'d'.repeat(32),expected_sha256:sha(next)});
assert.equal(response.result.state,'completed');assert.equal(flags.isEnable,true);assert.equal(imports,1);
response=await command('install',{...update,transaction:'e'.repeat(32),expected_sha256:initialHash});
assert.equal(response.result.state,'failed');assert.equal(imports,1);
console.log('PASS: native coordinator survives extension unload, verifies hash/identity/idle state, preserves permissions, reloads and never replays a transaction.');
