import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {createHash} from 'node:crypto';
import vm from 'node:vm';

const drain=async()=>{for(let i=0;i<60;i++)await Promise.resolve();};
const release = (version,code) => ({version,code,sha256:createHash('sha256').update(code).digest('hex'),
  bytes:Buffer.byteLength(code),updater_protocol:1,min_shell_version:'0.1.5'});
async function makeRelease(version) {
  const result=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'OToolRuntime',write:false,
    define:{__OTOOL_RUNTIME_VERSION__:JSON.stringify(version)}});
  return release(version,result.outputFiles[0].text);
}
const builtin=await makeRelease('0.1.5'), next=await makeRelease('0.1.6');
const output=await build({entryPoints:['src/bootstrap.ts'],bundle:true,format:'iife',globalName:'entry',write:false,
  define:{__OTOOL_RUNTIME_VERSION__:'"0.1.5"',__OTOOL_SHELL_VERSION__:'"0.1.5"',__OTOOL_BUILTIN__:JSON.stringify(builtin)}});
const code=output.outputFiles[0].text;

function fixture(cache=new Map(), dynamicCode=true) {
  const intervals=new Map(), timers=new Map(), sent=[], dialogs=[];
  let receiver, opens=0, closes=0,socketOpen=false;
  cache.set('otool.connection.v1',{url:'ws://127.0.0.1:18767/extension',token:'test-only'});
  const eda={
    sys_Storage:{getExtensionUserConfig(key){return cache.get(key);},async setExtensionUserConfig(key,value){cache.set(key,value);return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);},clearTimeoutTimer(id){timers.delete(id);},
      setIntervalTimer(id,ms,fn){intervals.set(id,fn);},clearIntervalTimer(id){intervals.delete(id);}},
    sys_WebSocket:{register(id,url,fn,open){
      if(socketOpen){void open();return;} // Current V4 OPEN probe keeps the registered socket/callback.
      receiver=fn;socketOpen=true;opens++;void open();
    },send(id,data){sent.push(JSON.parse(data));},close(){if(socketOpen){closes++;socketOpen=false;}}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return {uuid:'sheet',tabId:'tab',documentType:1,parentProjectUuid:'project'};}},
    sys_Dialog:{showInformationMessage(message){dialogs.push(message);}},
    sys_IFrame:{async openIFrame(){}},
  };
  // Current V4's extension scope masks these names; ordinary VM fixtures hid the loader bug.
  const context=vm.createContext({eda,TextEncoder,Uint8Array,Function:undefined,eval:undefined},
    {codeGeneration:{strings:dynamicCode,wasm:false}});
  const evaluate=()=>vm.runInContext(code,context);
  evaluate();
  return {cache,intervals,timers,sent,dialogs,context,eda,evaluate,
    get shell(){return context.__otool_c6c84daaf76a43428bd91fe1f30462ab_bootstrap_v1;},
    get opens(){return opens;},get closes(){return closes;},
    async receive(message){await receiver({data:JSON.stringify(message)});await drain();},
    async start(){context.entry.activate();await drain();},
    async welcome(){await this.receive({type:'welcome', authorized:true});},
    async tick(){for(const fn of intervals.values())fn();await drain();}};
}
const masked=fixture();
assert.throws(()=>vm.runInContext('new Function("return 1")',masked.context),/Function is not a constructor/);
assert.throws(()=>vm.runInContext('eval("1")',masked.context),/eval is not a function/);
assert.equal(await vm.runInContext('new (Object.getPrototypeOf(async () => {}).constructor)("return 7")()',masked.context),7);
const f=fixture(); await f.start();
assert.equal(f.opens,1); await f.welcome();
assert.equal(f.sent.find(x=>x.type==='hello').version,'0.1.5');
await f.receive({type:'runtime.update',release:next});
assert.equal(f.opens,2); assert.equal(f.closes,1);
assert.equal(f.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.6');
await f.welcome(); await f.tick();
assert.equal(f.cache.get('otool.runtime.cache.v1').active.version,'0.1.6');
assert.equal(f.sent.filter(x=>x.type==='heartbeat').at(-1).shell_version,'0.1.5');
f.evaluate();f.context.entry.activate();f.context.entry.status();await drain();
assert.equal(f.opens,2);assert.equal(f.intervals.size,1);
assert(f.dialogs.at(-1).includes('0.1.6'));

const tampered={...await makeRelease('0.1.7'),code:next.code};
await f.receive({type:'runtime.update',release:tampered});
assert.equal(f.opens,2);assert.equal(f.closes,1);
assert(f.sent.some(x=>x.type==='runtime.update_result'&&!x.ok));
await f.receive({type:'runtime.update',release:builtin});
assert.equal(f.opens,2); // Downgrade rejected before touching the active runtime.
const incompatible={...await makeRelease('0.1.8'),min_shell_version:'0.2.0'};
await f.receive({type:'runtime.update',release:incompatible});assert.equal(f.opens,2);

const candidate=await makeRelease('0.1.9');
const broken=release('0.1.9',candidate.code.replace('function activate() {','function activate() { throw new Error("activation fixture failure");'));
assert.notEqual(broken.sha256,candidate.sha256);
await f.receive({type:'runtime.update',release:broken});await f.welcome();
assert.equal(f.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.6');
assert.equal(f.cache.get('otool.runtime.cache.v1').failed_hash,broken.sha256);

const noWelcome=await makeRelease('0.1.10');
await f.receive({type:'runtime.update',release:noWelcome});
f.timers.get('otool-runtime-health')();await drain();await f.welcome();
assert.equal(f.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.6');
assert.equal(f.cache.get('otool.runtime.cache.v1').failed_hash,noWelcome.sha256);

const reboot=fixture(f.cache);await reboot.start();
assert.equal(reboot.sent.find(x=>x.type==='hello').version,'0.1.6');
const restricted=fixture(new Map(),false);await restricted.start();await restricted.welcome();
await restricted.receive({type:'runtime.update',release:next});
assert.equal(restricted.opens,1);assert.equal(restricted.closes,0); // Builtin works even when host rejects dynamic code.
console.log('PASS: runtime swap, shell/runtime versions, repeated entry, cache, integrity, downgrade, shell contract, activation/handshake rollback, restricted-host fallback.');

const reimport=fixture();await reimport.start();await reimport.welcome();
const imported=await makeRelease('0.1.18');
const importedBundle=await build({entryPoints:['src/bootstrap.ts'],bundle:true,format:'iife',globalName:'entry',write:false,
  define:{__OTOOL_RUNTIME_VERSION__:'"0.1.18"',__OTOOL_SHELL_VERSION__:'"0.1.18"',__OTOOL_BUILTIN__:JSON.stringify(imported)}});
vm.runInContext(importedBundle.outputFiles[0].text,reimport.context);
await reimport.start();
assert.equal(reimport.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.18');
assert.equal(reimport.closes,1);
assert.equal(reimport.intervals.size,1);
console.log('PASS: re-importing a newer shell replaces the old bootstrap in the same EDA global.');

const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
function gateCompilation(f) {
  const entered=deferred(),finish=deferred();
  f.eda.waitForCompile=()=>{entered.resolve();return finish.promise;};
  return {entered:entered.promise,finish};
}
const delayed=release('0.1.20',`await eda.waitForCompile();\n${(await makeRelease('0.1.20')).code}`);

// Removing the loading guard permits duplicate compilation and a late old-ready callback to unlock it.
const concurrent=fixture();await concurrent.start();await concurrent.welcome();
const concurrencyGate=gateCompilation(concurrent);
const first=concurrent.shell.update(delayed);await concurrencyGate.entered;
await concurrent.welcome(); // Old connection may still announce readiness during compilation.
await assert.rejects(concurrent.shell.update(next),/延后/);
assert.equal(concurrent.opens,1);assert.equal(concurrent.closes,0);
concurrencyGate.finish.resolve();await first;await concurrent.welcome();
assert.equal(concurrent.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.20');

// Stopping an in-flight compilation must prevent its continuation from reviving the extension.
const cancelled=fixture();await cancelled.start();await cancelled.welcome();
const cancelGate=gateCompilation(cancelled);
const cancelling=cancelled.shell.update(delayed);
const cancelResult=assert.rejects(cancelling,/取消|停止/);
await cancelGate.entered;cancelled.context.entry.deactivate();cancelGate.finish.resolve();await cancelResult;
assert.equal(cancelled.opens,1);assert.equal(cancelled.closes,1);
assert.equal(cancelled.shell.active.version,'0.1.5');assert.equal(cancelled.shell.failedHash,'');

// An actual native read can start while the next runtime is compiling; recheck idle after await.
const occupied=fixture();await occupied.start();await occupied.welcome();
const occupiedGate=gateCompilation(occupied),readGate=deferred();
const pending=occupied.shell.update(delayed),occupiedResult=assert.rejects(pending,/延后/);
await occupiedGate.entered;
occupied.eda.dmt_SelectControl.getCurrentDocumentInfo=()=>readGate.promise;
const nativeRead=occupied.receive({type:'execute',id:'busy-after-compile',action:'api.call',
  parameters:{path:'dmt_SelectControl.getCurrentDocumentInfo',args:[]}});
await drain();occupiedGate.finish.resolve();await occupiedResult;
assert.equal(occupied.opens,1);assert.equal(occupied.closes,0);assert.equal(occupied.shell.failedHash,'');
readGate.resolve({uuid:'sheet',tabId:'tab',documentType:1,parentProjectUuid:'project'});await nativeRead;

// A newer shell invalidates the old compiler continuation, even if the old object is still referenced.
const superseded=fixture();await superseded.start();await superseded.welcome();
const oldShell=superseded.shell,supersedeGate=gateCompilation(superseded);
const stale=oldShell.update(delayed),staleResult=assert.rejects(stale,/取消|停止/);
await supersedeGate.entered;
vm.runInContext(importedBundle.outputFiles[0].text,superseded.context);await superseded.start();
supersedeGate.finish.resolve();await staleResult;
assert.equal(superseded.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.18');
assert.equal(superseded.opens,2);assert.equal(oldShell.active.version,'0.1.5');

// Cached startup yields too: stop must invalidate it before it attaches or activates a runtime.
const startupCache=new Map([['otool.runtime.cache.v1',{active:delayed}]]);
const startup=fixture(startupCache),startupGate=gateCompilation(startup);
const startupTask=startup.start();await startupGate.entered;
startup.context.entry.deactivate();startupGate.finish.resolve();await startupTask;
assert.equal(startup.opens,0);

// A compile failure is recorded once, and this hash is never evaluated again, including after restart.
const rejected=fixture();await rejected.start();await rejected.welcome();
rejected.eda.waitForCompile=()=>Promise.reject(new Error('compile gate rejected'));
await assert.rejects(rejected.shell.update(delayed),/compile gate rejected/);await drain();
assert.equal(rejected.shell.failedHash,delayed.sha256);
await assert.rejects(rejected.shell.update(delayed),/先前失败/);
const failedReboot=fixture(new Map([['otool.runtime.cache.v1',{active:delayed,failed_hash:delayed.sha256}]]));
await failedReboot.start();assert.equal(failedReboot.sent.find(x=>x.type==='hello').version,'0.1.5');

// Unverified source must not execute; matching source hash still requires a matching exported version.
const unverified=fixture();await unverified.start();await unverified.welcome();
const effectful=release('0.1.30',`eda.unverifiedExecuted=true;\n${next.code}`);
await assert.rejects(unverified.shell.update({...effectful,sha256:'0'.repeat(64)}),/校验失败/);
assert.equal(unverified.eda.unverifiedExecuted,undefined);
await assert.rejects(unverified.shell.update(effectful),/版本不一致/);
assert.equal(unverified.opens,1);assert.equal(unverified.closes,0);
console.log('PASS: masked current-host globals, serialized asynchronous compile, stop/start/generation/idle races, verified source, failed-hash persistence.');

// Deactivation can partially fail before active points at the candidate: blacklist only that candidate.
const releaseFailure=fixture();await releaseFailure.start();await releaseFailure.welcome();
const close=releaseFailure.eda.sys_WebSocket.close;
let failClose=true;
releaseFailure.eda.sys_WebSocket.close=()=>{close();if(failClose){failClose=false;throw new Error('one close failure');}};
await assert.rejects(releaseFailure.shell.update(next),/one close failure/);await drain();
assert.equal(releaseFailure.shell.active.version,'0.1.5');
assert.equal(releaseFailure.shell.failedHash,next.sha256);
assert.equal(releaseFailure.cache.get('otool.runtime.cache.v1').failed_hash,next.sha256);

// A cancelled old compile must not roll back a new, healthy transition in the same shell object.
const restarted=fixture();await restarted.start();await restarted.welcome();
const restartGate=gateCompilation(restarted);
const stoppedUpdate=restarted.shell.update(delayed),stoppedResult=assert.rejects(stoppedUpdate,/取消|停止/);
await restartGate.entered;restarted.context.entry.deactivate();await restarted.start();await restarted.welcome();
await restarted.shell.update(next); // Keep the new transition waiting for its own welcome.
restartGate.finish.resolve();await stoppedResult;
assert.equal(restarted.shell.active.version,'0.1.6');assert.equal(restarted.shell.failedHash,'');
await restarted.welcome();

// Rollback recompilation may now be rejected. Reactivate the known idle instance and retain the failure hash.
const restore=fixture();await restore.start();await restore.welcome();
restore.eda.reloadPrevious=()=>Promise.resolve();
const previousRelease=release('0.1.21',`await eda.reloadPrevious();\n${(await makeRelease('0.1.21')).code}`);
await restore.shell.update(previousRelease);await restore.welcome();
restore.eda.reloadPrevious=()=>Promise.reject(new Error('previous compilation rejected'));
const restoreCandidate=await makeRelease('0.1.22');
await restore.shell.update(restoreCandidate);
restore.timers.get('otool-runtime-health')();await drain();
assert.equal(restore.shell.active.version,'0.1.21');
assert.equal(restore.sent.filter(x=>x.type==='hello').at(-1).version,'0.1.21');
assert.equal(restore.shell.failedHash,restoreCandidate.sha256);
assert.match(restore.shell.error,/previous compilation rejected/);
assert.equal(restore.cache.get('otool.runtime.cache.v1').failed_hash,restoreCandidate.sha256);

// Stop during an asynchronous rollback: no restored instance may activate after the stop.
const rollbackStop=fixture();await rollbackStop.start();await rollbackStop.welcome();
rollbackStop.eda.reloadPrevious=()=>Promise.resolve();
await rollbackStop.shell.update(previousRelease);await rollbackStop.welcome();
const previousGate=deferred(),previousEntered=deferred();
rollbackStop.eda.reloadPrevious=()=>{previousEntered.resolve();return previousGate.promise;};
await rollbackStop.shell.update(restoreCandidate);
const rollbackTask=rollbackStop.shell.rollback('test rollback');await previousEntered.promise;
const opensBeforeStop=rollbackStop.opens;rollbackStop.context.entry.deactivate();
previousGate.resolve();await rollbackTask;
assert.equal(rollbackStop.opens,opensBeforeStop);assert.equal(rollbackStop.shell.stopped,true);
await drain();
assert.equal(rollbackStop.cache.get('otool.runtime.cache.v1').active.version,'0.1.21');
assert.equal(rollbackStop.cache.get('otool.runtime.cache.v1').failed_hash,restoreCandidate.sha256);
console.log('PASS: partial-deactivation failure hash, stale compile isolation, rollback compile rejection fallback and stop race.');

const builtinForgery=fixture();await builtinForgery.start();await builtinForgery.welcome();
await assert.rejects(builtinForgery.shell.update({...builtin,version:'0.1.31'}),/版本不一致/);
assert.equal(builtinForgery.opens,1);assert.equal(builtinForgery.shell.active.version,'0.1.5');

const badCached=fixture(new Map([['otool.runtime.cache.v1',{active:delayed}]]));
badCached.eda.waitForCompile=()=>Promise.reject(new Error('invalid cached execution'));
await badCached.start();await badCached.welcome();
assert.equal(badCached.sent.find(x=>x.type==='hello').version,'0.1.5');
assert.equal(badCached.cache.get('otool.runtime.cache.v1').failed_hash,delayed.sha256);

// A rollback that cannot reactivate must stop and persist failure, not claim a successful restore.
const activateFailure=fixture();await activateFailure.start();await activateFailure.welcome();
const rollbackThrows=release('0.1.23',(await makeRelease('0.1.23')).code.replace('function activate() {',
  'function activate() { if (eda.rejectPreviousActivation) throw new Error("rollback activation rejected");'));
await activateFailure.shell.update(rollbackThrows);await activateFailure.welcome();
activateFailure.eda.rejectPreviousActivation=true;
const afterThrows=await makeRelease('0.1.24');await activateFailure.shell.update(afterThrows);
await assert.rejects(activateFailure.shell.rollback('activate failure fixture'),/rollback activation rejected/);
await drain();
assert.equal(activateFailure.shell.stopped,true);assert.match(activateFailure.shell.state,/回退失败/);
assert.equal(activateFailure.intervals.size,0);
assert.equal(activateFailure.cache.get('otool.runtime.cache.v1').failed_hash,afterThrows.sha256);
console.log('PASS: builtin manifest version integrity, failed cached hash retention, failed rollback activation stops safely.');

// A queued timer from an older, already healthy release cannot roll back a later transition.
const oldTimer=fixture();await oldTimer.start();await oldTimer.welcome();
await oldTimer.shell.update(next);const expiredCallback=oldTimer.timers.get('otool-runtime-health');await oldTimer.welcome();
await oldTimer.shell.update(restoreCandidate);expiredCallback();await drain();
assert.equal(oldTimer.shell.active.version,'0.1.22');assert.equal(oldTimer.shell.failedHash,'');
await oldTimer.welcome();

// Health rollback must wait for a native operation that started on the candidate to settle.
const busyRollback=fixture();await busyRollback.start();await busyRollback.welcome();
await busyRollback.shell.update(next);
// Exercise a lost health callback after the backend has authorized the candidate.
busyRollback.shell.runtime.setBridge({info:()=>busyRollback.shell.info(), ready:()=>{}});
await busyRollback.welcome();
const busyRead=deferred();busyRollback.eda.dmt_SelectControl.getCurrentDocumentInfo=()=>busyRead.promise;
const busyOperation=busyRollback.receive({type:'execute',id:'rollback-busy',action:'api.call',
  parameters:{path:'dmt_SelectControl.getCurrentDocumentInfo',args:[]}});
await drain();const closesBeforeRollback=busyRollback.closes;
busyRollback.timers.get('otool-runtime-health')();await drain();
assert.equal(busyRollback.closes,closesBeforeRollback);assert.equal(busyRollback.shell.active.version,'0.1.6');
busyRead.resolve({uuid:'sheet',tabId:'tab',documentType:1,parentProjectUuid:'project'});await busyOperation;
busyRollback.timers.get('otool-runtime-health')();await drain();
assert.equal(busyRollback.shell.active.version,'0.1.5');assert.equal(busyRollback.shell.failedHash,next.sha256);
console.log('PASS: stale health callback isolation; health rollback waits for native operation completion.');

const brokenCached=fixture(new Map([['otool.runtime.cache.v1',{active:broken}]]));
await brokenCached.start();assert.equal(brokenCached.opens,1);await brokenCached.welcome();
assert.equal(brokenCached.sent.find(x=>x.type==='hello')?.version,'0.1.5');
assert.equal(brokenCached.cache.get('otool.runtime.cache.v1').failed_hash,broken.sha256);
assert.equal(brokenCached.dialogs.length,0);
console.log('PASS: cached runtime activation failure falls back to builtin and records failed hash.');
