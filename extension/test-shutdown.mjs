import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { createHash } from 'node:crypto';
import vm from 'node:vm';

const PAUSED = 'otool.connection.paused.v1', STATUS = 'otool.connection.status.v1', CACHE = 'otool.runtime.cache.v1';
const GLOBAL = '__otool_c6c84daaf76a43428bd91fe1f30462ab_bootstrap_v1';
const drain = async () => { for (let i = 0; i < 100; i++) await Promise.resolve(); };
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const runtimeBundle = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'OToolRuntime', write: false,
  define: { __OTOOL_RUNTIME_VERSION__: '"0.1.20"' } });
const runtimeCode = runtimeBundle.outputFiles[0].text;
const builtin = { version: '0.1.20', code: runtimeCode, sha256: createHash('sha256').update(runtimeCode).digest('hex'),
  bytes: Buffer.byteLength(runtimeCode), updater_protocol: 1, min_shell_version: '0.1.20' };
const entryBundle = await build({ entryPoints: ['src/bootstrap.ts'], bundle: true, format: 'iife', globalName: 'entry', write: false,
  define: { __OTOOL_RUNTIME_VERSION__: '"0.1.20"', __OTOOL_SHELL_VERSION__: '"0.1.20"', __OTOOL_BUILTIN__: JSON.stringify(builtin) } });

function fixture({ cache = new Map(), paired = true } = {}) {
  if (paired) cache.set('otool.connection.v1', { url: 'ws://127.0.0.1:18767/extension', token: 'test-only' });
  const intervals = new Map(), timers = new Map(), sockets = new Map(), callbacks = [], sent = [], dialogs = [], writes = [];
  const state = { opens: 0, reads: 0, frames: 0, clearFailure: false, pauseFailure: false, writeGate: null, writeGateKey: '', docGate: null };
  const eda = {
    sys_Storage: {
      getExtensionUserConfig: key => cache.get(key),
      async setExtensionUserConfig(key, value) {
        writes.push({ key, value });
        if (state.writeGate && key === state.writeGateKey) await state.writeGate.promise;
        if (key === PAUSED && state.pauseFailure) return false;
        cache.set(key, value); return true;
      },
    },
    sys_Timer: {
      setIntervalTimer(id, ms, fn) { intervals.set(id, fn); return true; },
      clearIntervalTimer(id) { if (state.clearFailure) throw new Error('fixture timer cleanup failed'); return intervals.delete(id); },
      setTimeoutTimer(id, ms, fn) { timers.set(id, fn); return true; },
      clearTimeoutTimer(id) { return timers.delete(id); },
    },
    sys_WebSocket: {
      register(id, url, receive, open) { state.opens++; const value = { id, receive, open }; sockets.set(id, value); callbacks.push(value); open?.(); },
      send(id, data) { sent.push(JSON.parse(data)); },
      close(id) {
        if (state.closeFailure === id) throw new Error('fixture socket close failed');
        if (!sockets.delete(id)) throw new Error('错误：不存在已注册的 WebSocket 连接！');
      },
    },
    sys_IFrame: { async openIFrame() { state.frames++; }, async closeIFrame() { state.frames = 0; return true; } },
    sys_Dialog: { showInformationMessage(message, title) { dialogs.push({ message, title }); } },
    dmt_SelectControl: { async getCurrentDocumentInfo() {
      state.reads++;
      if (state.docGate) await state.docGate.promise;
      return { uuid: 'sheet', tabId: 'tab', documentType: 1, parentProjectUuid: 'project' };
    } },
    sys_FileManager: { async getDocumentSource() { return 'source'; } },
  };
  const context = vm.createContext({ eda, TextEncoder, Uint8Array });
  const evaluate = () => vm.runInContext(entryBundle.outputFiles[0].text, context);
  evaluate();
  return { state, eda, cache, intervals, timers, sockets, callbacks, sent, dialogs, writes, context, evaluate,
    get shell() { return context[GLOBAL]; },
    async start() { context.entry.activate(); await drain(); },
    async welcome() { await sockets.get('otool-eda-link').receive({ data: JSON.stringify({ type: 'welcome', authorized:true }) }); await drain(); },
    async request(message) { await sockets.get('otool-eda-link').receive({ data: JSON.stringify({ type: 'execute', ...message }) }); },
    async prepare() { await context.entry.prepareUninstall(); await drain(); },
  };
}

// Stop, persistent pause, ordinary menus, repeat entry, and explicit recovery.
{
  const f = fixture(); await f.start(); await f.welcome();
  const old = f.callbacks.at(-1), oldTick = [...f.intervals.values()][0];
  await f.prepare();
  assert.equal(f.cache.get(PAUSED), true);
  assert.equal(f.cache.get(STATUS).connected, false);
  assert.equal(f.intervals.size + f.timers.size + f.sockets.size, 0);
  assert.equal(f.dialogs.at(-1).title, 'EXIAOR · 已准备卸载');
  const before = [f.state.opens, f.state.reads, f.writes.length];
  await old.open(); await old.receive({ data: JSON.stringify({ type: 'welcome', authorized:true }) }); oldTick();
  f.evaluate(); await f.start();
  f.context.entry.configure(); f.context.entry.status(); f.context.entry.selfCheck(); await drain();
  assert.deepEqual([f.state.opens, f.state.reads, f.writes.length], before);
  assert.equal(f.state.frames, 0);
  await f.prepare(); assert.equal(f.intervals.size + f.timers.size + f.sockets.size, 0);
  const reboot = fixture({ cache: f.cache }); await reboot.start();
  assert.equal(reboot.state.opens, 0); assert.equal(reboot.state.reads, 0);
  await reboot.context.entry.resumeConnection(); await drain();
  assert.equal(reboot.state.opens, 1); assert.equal(reboot.cache.get(PAUSED), false);
  assert.equal(reboot.cache.get('otool.connection.v1').token, 'test-only');
  await f.context.entry.resumeConnection(); await drain();
  const count = f.sent.length;
  await old.open(); await old.receive({ data: JSON.stringify({ type: 'welcome', authorized:true }) }); oldTick(); await drain();
  assert.equal(f.sent.length, count, 'Callbacks from a previous connection cannot act on the resumed runtime');
}
console.log('PASS: persistent pause, no menu/restart reconnect, repeated cleanup, explicit resume, stale callback isolation.');

// A slow background document read cannot revive a stopped instance.
{
  const f = fixture(); f.state.docGate = deferred(); await f.start();
  await f.prepare(); const before = [f.state.opens, f.writes.length, f.dialogs.length];
  f.state.docGate.resolve(); await drain();
  assert.deepEqual([f.state.opens, f.writes.length, f.dialogs.length], before);
}

// Queued or already-started persistence must finish before the ready message.
for (const key of [STATUS, CACHE]) {
  const f = fixture(); await f.start();
  f.state.writeGateKey = key; f.state.writeGate = deferred(); await f.welcome();
  let done = false;
  const stop = f.prepare().then(() => { done = true; }); await drain();
  assert.equal(done, false); assert(!f.dialogs.some(d => d.title === 'EXIAOR · 已准备卸载'));
  assert.equal(f.intervals.size + f.timers.size + f.sockets.size, 0);
  f.state.writeGate.resolve(); await stop;
  assert.equal(f.cache.get(PAUSED), true); assert.equal(f.cache.get(STATUS).connected, false);
  const before = f.writes.length; await drain(); assert.equal(f.writes.length, before);
}
console.log('PASS: background read isolation and drain of in-flight status/runtime cache saves.');

// Timers and sockets are still attempted when one resource refuses cleanup.
{
  const f = fixture(); await f.start(); f.state.clearFailure = true;
  await f.prepare();
  assert.equal(f.sockets.size, 0); assert.equal(f.intervals.size, 1);
  assert.equal(f.cache.get(PAUSED), true);
  assert.match(f.dialogs.at(-1).message, /准备卸载未完成/);
  assert(!f.dialogs.some(d => d.title === 'EXIAOR · 已准备卸载'));
  f.state.clearFailure = false; await f.prepare();
  assert.equal(f.intervals.size, 0); assert.equal(f.dialogs.at(-1).title, 'EXIAOR · 已准备卸载');
}
{
  const f = fixture(); await f.start(); f.state.pauseFailure = true; await f.prepare();
  assert.match(f.dialogs.at(-1).message, /未保存暂停状态/);
  assert(!f.dialogs.some(d => d.title === 'EXIAOR · 已准备卸载'));
  const count = f.state.opens; await f.start(); assert.equal(f.state.opens, count);
  f.state.pauseFailure = false; await f.prepare(); assert.equal(f.cache.get(PAUSED), true);
}
console.log('PASS: cleanup failure continues other resources, explicit failure, retry, pause persistence failure.');

// A V4 socket may have already disappeared from the native registry.
{
  const f = fixture(); await f.start(); await f.welcome();
  f.sockets.delete('otool-eda-link');
  await f.prepare(); await f.prepare();
  assert.equal(f.dialogs.at(-1).title, 'EXIAOR · 已准备卸载');
  await f.context.entry.resumeConnection(); await drain(); await f.welcome();
  assert.equal(f.sockets.size, 1);
  f.state.closeFailure = 'otool-eda-link';
  await f.prepare();
  assert.match(f.dialogs.at(-1).message, /fixture socket close failed/);
  assert.equal(f.sockets.size, 1);
  f.state.closeFailure = null; await f.prepare();
  assert.equal(f.sockets.size, 0);
  assert.equal(f.dialogs.at(-1).title, 'EXIAOR · 已准备卸载');
}
console.log('PASS: absent native main/settings sockets, repeated teardown and resume, retry of an actual close failure.');

// Engineering operations cannot be interrupted by the preparation menu.
{
  const f = fixture(); const gate = deferred(); let writes = 0;
  f.eda.sch_PrimitiveWire = { async create() { writes++; await gate.promise; return true; } };
  await f.start(); await f.welcome();
  const operation = f.request({ id: 'busy', action: 'api.call', parameters: { path: 'sch_PrimitiveWire.create', args: [], document_id: 'sheet' } });
  await drain(); assert.equal(writes, 1); await f.prepare();
  assert.match(f.dialogs.at(-1).message, /仍有工程操作/);
  assert.equal(f.cache.has(PAUSED), false); assert.equal(f.sockets.size, 1);
  gate.resolve(); await operation; await f.prepare(); assert.equal(f.cache.get(PAUSED), true);
}

// Forced host deactivation drops queued writes rather than replaying them later.
{
  const f = fixture(); const gate = deferred(); let writes = 0;
  f.eda.sch_PrimitiveWire = { async create() { writes++; await gate.promise; return true; } };
  await f.start(); await f.welcome();
  const parameters = { path: 'sch_PrimitiveWire.create', args: [], document_id: 'sheet' };
  const first = f.request({ id: 'first', action: 'api.call', parameters }); await drain();
  const second = f.request({ id: 'queued', action: 'api.call', parameters }); await drain();
  f.context.entry.deactivate(); gate.resolve(); await Promise.all([first, second]);
  assert.equal(writes, 1); assert.equal(f.shell.runtime.idle(), true);
}
console.log('PASS: busy engineering guard and no execution of queued writes after host deactivation.');

// Discovery plus multiple deadline timers all settle on explicit deactivation.
{
  const f = fixture({ paired: false }); f.state.docGate = deferred(); await f.start();
  const checks = [f.shell.runtime.selfCheck(), f.shell.runtime.selfCheck()]; await drain();
  assert.equal(f.timers.size, 1, 'No document timers before authorization'); assert.equal(f.sockets.size, 1);
  f.context.entry.deactivate(); await Promise.all(checks); await drain();
  assert.equal(f.timers.size + f.intervals.size + f.sockets.size, 0);
  const count = f.dialogs.length; f.state.docGate.resolve(); await drain();
  assert.equal(f.dialogs.length, count, 'Late self checks must not reopen dialogs after stopping');
}
console.log('PASS: no self-check before authorization, and cleanup of discovery resources.');
