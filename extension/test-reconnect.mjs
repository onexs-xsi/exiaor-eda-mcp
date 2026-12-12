import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

// Model the installed V4 public SYS_WebSocket contract: an OPEN registration
// calls onOpen synchronously but preserves onMessage; CLOSED creates a socket
// whose open callback is asynchronous; CONNECTING registration is a no-op.
const compiled = await build({ entryPoints: ['src/index.ts'], bundle: true,
  format: 'iife', globalName: 'runtime', write: false });
const drain = async () => { for (let i = 0; i < 80; i++) await Promise.resolve(); };

async function fixture(modern = false) {
  const intervals = new Map(), timers = new Map(), messages = [];
  let now = 1000000, socket, creations = 0, closeCalls = 0, writeCalls = 0, finishWrite;
  let blockedRefresh = false;
  let sendFailure = false;
  const listeners = new Map();
  const page = { visibilityState: 'visible',
    addEventListener(name, fn) { listeners.set(name, fn); },
    removeEventListener(name, fn) { if (listeners.get(name) === fn) listeners.delete(name); } };
  const refreshResolvers = [];
  const doc = { uuid: 'page', tabId: 'page@project', documentType: 1, parentProjectUuid: 'project' };
  const config = { url: 'ws://127.0.0.1:18767/extension', token: 'test-token' };
  const eda = {
    sys_Storage: {
      getExtensionUserConfig() { return config; },
      async setExtensionUserConfig() { return true; },
    },
    sys_Timer: {
      setIntervalTimer(id, ms, fn) { intervals.set(id, fn); return true; },
      clearIntervalTimer(id) { intervals.delete(id); return true; },
      setTimeoutTimer(id, ms, fn) { timers.set(id, { ms, fn }); return true; },
      clearTimeoutTimer(id) { timers.delete(id); return true; },
    },
    sys_WebSocket: {
      register(id, url, onMessage, onOpen) {
        assert.equal(id, 'otool-eda-link');
        assert.equal(url, config.url);
        if (socket?.state === 'OPEN') { void onOpen(); return; }
        if (socket?.state === 'CONNECTING') return;
        socket = { state: 'CONNECTING', onMessage, onOpen };
        creations++;
      },
      send(id, data) {
        if (sendFailure) throw new Error('Injected transport send failure');
        if (socket?.state !== 'OPEN') return false;
        messages.push(JSON.parse(data)); return true;
      },
      close() {
        closeCalls++;
        if (!socket) throw new Error('错误：不存在已注册的 WebSocket 连接！');
        socket.state = 'CLOSED';
      },
    },
    dmt_SelectControl: { getCurrentDocumentInfo() {
      return blockedRefresh ? new Promise(resolve => { refreshResolvers.push(resolve); }) : Promise.resolve({ ...doc });
    } },
    sch_Document: { save() { writeCalls++; return new Promise(resolve => { finishWrite = resolve; }); } },
    sys_Environment: { async getEditorCurrentVersion() { return '4.1.71'; } },
  };
  class Clock extends Date { static now() { return now; } }
  const context = vm.createContext({ eda, Date: Clock, document: page,
    addEventListener: page.addEventListener, removeEventListener: page.removeEventListener });
  vm.runInContext(compiled.outputFiles[0].text, context);
  context.runtime.activate(); await drain();
  const receive = async value => { await socket.onMessage({ data: JSON.stringify(value) }); await drain(); };
  return { messages, doc, config, context,
    get creations() { return creations; }, get closeCalls() { return closeCalls; },
    get writeCalls() { return writeCalls; },
    async open() { const target = socket; target.state = 'OPEN'; await target.onOpen(); await drain(); },
    async welcome() { await receive({ type: 'welcome', authorized:true, features: modern ? { result_ack: 1 } : {} }); },
    async tick(ms = 3000) { now += ms; for (const fn of intervals.values()) fn(); await drain(); },
    closeFromServer() { socket.state = 'CLOSED'; },
    forgetRegistration() { socket = undefined; },
    failSend(value = true) { sendFailure = value; },
    async foreground() { listeners.get('visibilitychange')?.(); await drain(); },
    get listenerCount() { return listeners.size; },
    async ack(value) { await receive({ type: 'result_ack', id: value.id, receipt_id: value.receipt_id, instance_id: value.instance_id }); },
    blockRefresh() { blockedRefresh = true; },
    async finishRefresh() { blockedRefresh = false; for (const resolve of refreshResolvers.splice(0)) resolve({ ...doc }); await drain(); },
    finishWrite() { finishWrite?.(true); },
    receive,
    stop() { context.runtime.deactivate(); },
  };
}

const cases = [
  ['a forgotten native socket registration reconnects after silence', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    f.forgetRegistration(); await f.tick(150001);
    assert.equal(f.creations, 2);
    await f.open(); await f.welcome();
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 2);
    f.stop();
  }],
  ['closed socket reconnects on next foreground tick', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    f.closeFromServer(); await f.tick();
    assert.equal(f.creations, 2, 'Backend restart must not wait for the 150s half-open timeout');
    await f.open(); await f.welcome();
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 2);
    assert.equal(f.messages.filter(x => x.type === 'hello')[0].instance_id,
      f.messages.filter(x => x.type === 'hello')[1].instance_id);
    f.stop();
  }],
  ['background timer reconnects without foreground interaction', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    f.closeFromServer(); await f.tick(60000);
    assert.equal(f.creations, 2, 'A throttled background tick must detect CLOSED immediately');
    await f.open(); await f.welcome(); f.stop();
  }],
  ['healthy probes preserve one socket and do not duplicate hello', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    for (let i = 0; i < 4; i++) await f.tick();
    assert.equal(f.creations, 1); assert.equal(f.closeCalls, 0);
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 1);
    assert.equal(f.messages.filter(x => x.type === 'heartbeat').length, 6, 'Publish the first document only after authorization');
    f.stop();
  }],
  ['half-open connection is still replaced after bounded silence', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    await f.tick(150001); assert.equal(f.creations, 2);
    assert.equal(f.closeCalls, 1); await f.open(); f.stop();
  }],
  ['reconnecting never replays an unconfirmed native write', async () => {
    const f = await fixture(); await f.open(); await f.welcome();
    const work = f.receive({ type: 'execute', id: 'save-once', action: 'api.call',
      parameters: { path: 'sch_Document.save', args: [], document_id: 'page', project_id: 'project' } });
    await drain(); assert.equal(f.writeCalls, 1);
    f.closeFromServer(); await f.tick();
    assert.equal(f.creations, 2); await f.open(); await f.welcome();
    assert.equal(f.writeCalls, 1);
    f.finishWrite(); await work; assert.equal(f.writeCalls, 1); f.stop();
  }],
  ['blocked document refresh does not delay reconnect handshake or heartbeat', async () => {
    const f = await fixture(); await f.open(); await f.welcome(); f.blockRefresh();
    f.closeFromServer(); await f.tick(); assert.equal(f.creations, 2);
    await f.open(); await f.welcome(); await f.tick();
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 2);
    assert.equal(f.messages.filter(x => x.type === 'heartbeat').length, 4, 'First authorized refresh sends a second heartbeat'); f.stop();
  }],
  ['a delayed socket-open callback after stop sends no hello', async () => {
    const f = await fixture(); f.stop(); await f.open();
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 0);
  }],
  ['late native identity refresh publishes the new target immediately', async () => {
    const f = await fixture(); await f.open(); await f.welcome(); f.blockRefresh();
    f.closeFromServer(); await f.tick(); await f.open(); await f.welcome();
    Object.assign(f.doc, { uuid: 'new-page', tabId: 'new-page@new-project', parentProjectUuid: 'new-project' });
    await f.finishRefresh();
    const heartbeat = f.messages.filter(x => x.type === 'heartbeat').at(-1);
    assert.equal(heartbeat.document.id, 'new-page', 'Fresh native identity must not wait for the next throttled tick');
    assert.equal(heartbeat.document.project_id, 'new-project');
    assert.equal(f.messages.filter(x => x.type === 'hello').length, 2); f.stop();
  }],
];
cases.push(
  ['completed write survives a closed socket and is acknowledged after reconnect', async () => {
    const f = await fixture(true); await f.open(); await f.welcome();
    const work = f.receive({ type: 'execute', id: 'offline-save', action: 'api.call',
      parameters: { path: 'sch_Document.save', args: [], document_id: 'page', project_id: 'project' } });
    await drain(); f.closeFromServer(); f.finishWrite(); await work;
    assert.equal(f.context.runtime.idle(), false, 'Unacknowledged outcomes must prevent runtime replacement');
    await f.tick(); await f.open(); await f.welcome(); await f.receive({ type: 'heartbeat_ack' });
    const delivered = f.messages.find(x => x.type === 'result' && x.id === 'offline-save');
    assert.equal(delivered.ok, true); assert.ok(delivered.receipt_id);
    assert.equal(f.writeCalls, 1); await f.ack(delivered);
    assert.equal(f.context.runtime.idle(), true); f.stop();
  }],
  ['lost ACK resends the immutable result and rejects a foreign acknowledgement', async () => {
    const f = await fixture(true); await f.open(); await f.welcome();
    const work = f.receive({ type: 'execute', id: 'lost-ack', action: 'api.call',
      parameters: { path: 'sch_Document.save', args: [], document_id: 'page', project_id: 'project' } });
    await drain(); f.finishWrite(); await work;
    const original = f.messages.find(x => x.type === 'result');
    await f.ack({ ...original, instance_id: 'foreign-host' }); assert.equal(f.context.runtime.idle(), false);
    await f.tick(); await f.receive({ type: 'heartbeat_ack' });
    assert.deepEqual(f.messages.filter(x => x.type === 'result'), [original, original]);
    assert.equal(f.writeCalls, 1); await f.ack(original);
    assert.equal(f.messages.filter(x => x.type === 'heartbeat').at(-1).pending_results, 0,
      'ACK completion must publish its drained count without waiting for a throttled timer');
    assert.equal(f.context.runtime.idle(), true); f.stop();
  }],
  ['a throwing send preserves success and a duplicate execute never repeats the write', async () => {
    const f = await fixture(true); await f.open(); await f.welcome();
    const request = { type: 'execute', id: 'throwing-send', action: 'api.call',
      parameters: { path: 'sch_Document.save', args: [], document_id: 'page', project_id: 'project' } };
    const work = f.receive(request); await drain();
    await f.receive(request); assert.equal(f.writeCalls, 1);
    f.failSend(); f.finishWrite(); await work; f.failSend(false);
    await f.tick(7000); await f.open(); await f.welcome(); await f.receive({ type: 'heartbeat_ack' });
    const outcome = f.messages.find(x => x.type === 'result');
    assert.equal(outcome.ok, true, 'Transport failure must preserve the native success');
    await f.ack(outcome); await f.receive(request); assert.equal(f.writeCalls, 1); f.stop();
  }],
  ['stop/resume preserve results and foreground recovery cleans up listeners', async () => {
    const f = await fixture(true); await f.open(); await f.welcome();
    const work = f.receive({ type: 'execute', id: 'resume-save', action: 'api.call',
      parameters: { path: 'sch_Document.save', args: [], document_id: 'page', project_id: 'project' } });
    await drain(); f.finishWrite(); await work;
    const original = f.messages.find(x => x.type === 'result');
    f.stop(); assert.equal(f.listenerCount, 0);
    f.context.runtime.activate(); await drain(); assert.equal(f.listenerCount, 2);
    await f.open(); await f.welcome(); await f.receive({ type: 'heartbeat_ack' });
    assert.deepEqual(f.messages.filter(x => x.type === 'result').at(-1), original);
    await f.ack(original); f.closeFromServer(); await f.foreground();
    assert.equal(f.creations, 3, 'Foreground must not wait for the next timer');
    assert.equal(f.writeCalls, 1); f.stop(); assert.equal(f.listenerCount, 0);
    await f.foreground(); assert.equal(f.creations, 3);
  }],
);
let failures = 0;
for (const [name, test] of cases) {
  try { await test(); console.log(`PASS: ${name}`); }
  catch (error) { failures++; console.error(`FAIL: ${name}\n${error.stack}`); }
}
if (failures) process.exitCode = 1;
