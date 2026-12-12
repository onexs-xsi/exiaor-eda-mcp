/* EXIAOR's host adapter lifecycle, transport, delivery queue, and action-router shell.
 * Domain adapters live in ./runtime/*.ts and bundle into the hot-replaceable runtime. */
import { CONFIG_KEY, STATUS_KEY, SETTINGS_SOCKET } from './connection-config';
import type { Bridge } from './update-contract';
import { startNativeShellCoordinator } from './shell-maintenance';
import {
  Data,
  Host,
  LibraryCopySource,
  Request,
  RuntimeContext,
  decodeValue,
  encodeValue,
} from './runtime/context';
import { createNativeInvoker, dispatchAction, isReadOnlyRequest } from './runtime/action-router';

declare const __OTOOL_RUNTIME_VERSION__: string;
export const VERSION = typeof __OTOOL_RUNTIME_VERSION__ === 'undefined' ? '0.1.5' : __OTOOL_RUNTIME_VERSION__;

let bridge: Bridge | undefined;
let running = false;
let generation = 0;
let unsettled = 0;
let queued = 0;
let menuOperations = 0;

export function setBridge(value: Bridge): void { bridge = value; }
export function idle(): boolean { return unsettled === 0 && queued === 0 && menuOperations === 0 && pendingResultCount() === 0; }

const host = eda as unknown as Host;
const INSTANCE_KEY = '__otool_c6c84daaf76a43428bd91fe1f30462ab_instance_v1';
const instanceScope = globalThis as unknown as Data;

function hostInstanceId(): string {
  const existing = instanceScope[INSTANCE_KEY];
  if (typeof existing === 'string' && existing.length > 0) return existing;
  let id: string | undefined;
  try { id = globalThis.crypto?.randomUUID?.(); } catch { /* Some EDA hosts omit crypto. */ }
  id ||= `eda-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
  // Runtime updates share this JS global; separate EDA processes do not.
  // Never persist the ID in extension config, which may be shared by hosts.
  instanceScope[INSTANCE_KEY] = id;
  return id;
}

const INSTANCE_ID = hostInstanceId();
const SOCKET = 'otool-eda-link';
const TIMER = 'otool-eda-watch';
const CONFIG = CONFIG_KEY;
const DEFAULT_PORT = 18767;
const discoverySockets = new Map<string, () => void>();
let lastDiscovery = 0;
let discovering = false;
let pairing = false;
let connected = false;
let lastReply = 0;
let lastAttempt = 0;
let busy = false;
const registeredSockets = new Set<string>();
const timeouts = new Map<string, () => void>();
const statusWrites = new Set<Promise<unknown>>();
let connectionIdentity = '';
let lastError = '';
let publishedStatus = '';
let cachedDocument: Data | null = null;
let readingDocument = false;
let serial = Promise.resolve();
const activeReads = new Set<Promise<unknown>>();

const handles = new Map<string, object>();
const libraryEditors = new Map<string, string>();
const createdLibraryAssets = new Set<string>();
const libraryCopySources = new Map<string, LibraryCopySource>();
const libraryDeriveAttempts = new Set<string>();
const pcbLocalGraphicAttempts = new Set<string>();
let handleNumber = 0;

let resultAcks = false;
const RESULT_LIMIT = 64, RESULT_CHAR_LIMIT = 32 * 1024 * 1024;
type ResultEntry = { raw: string; receipt: string; lastSend: number };
type DeliveryBucket = { results: Map<string, ResultEntry>; seen: Map<string, string> };
const DELIVERY_KEY = '__otool_c6c84daaf76a43428bd91fe1f30462ab_results_v1';
// Only data survives a runtime replacement. No old event handlers or closures.
const deliveries = (instanceScope[DELIVERY_KEY] ??= new Map<string, DeliveryBucket>()) as Map<string, DeliveryBucket>;
const capacityWaiters = new Set<{ resolve(): void; reject(error: Error): void }>();
const foregroundCleanup = new Set<() => void>();

function bucket(identity = connectionIdentity): DeliveryBucket {
  let value = deliveries.get(identity);
  if (!value) { value = { results: new Map(), seen: new Map() }; deliveries.set(identity, value); }
  return value;
}

function pendingResultCount(): number {
  return [...deliveries.values()].reduce((sum, value) => sum + value.results.size, 0);
}

function deliveryInfo(): Data {
  let edaVersion: string | undefined;
  try {
    edaVersion = String(eda.sys_Environment?.getEditorCurrentVersion?.() ?? '').match(/\d+\.\d+\.\d+/)?.[0];
  } catch { /* Host metadata must never interrupt pairing or delivery. */ }
  return { delivery_protocol: 1, pending_results: pendingResultCount(), foreground_events: foregroundCleanup.size, eda_version: edaVersion };
}

function hasResultCapacity(value: DeliveryBucket): boolean {
  return value.results.size < RESULT_LIMIT
    && [...value.results.values()].reduce((sum, entry) => sum + entry.raw.length, 0) < RESULT_CHAR_LIMIT;
}

function sendRaw(raw: string): boolean {
  if (!running) return false;
  try {
    if ((eda.sys_WebSocket.send(SOCKET, raw) as unknown) === false) throw new Error('EDA socket did not send the frame');
    return true;
  } catch (error) { connected = false; lastError = String(error); return false; }
}

function send(value: unknown): void {
  sendRaw(JSON.stringify(value));
}

function flushResults(force = false): void {
  if (!running || !connected || !resultAcks) return;
  for (const entry of bucket().results.values()) {
    if (!force && entry.lastSend && Date.now() - entry.lastSend < 3000) continue;
    if (!sendRaw(entry.raw)) break;
    entry.lastSend = Date.now();
  }
}

function deliverResult(value: Data, identity: string, reliable: boolean): void {
  if (!reliable) { send(value); return; }
  const receipt = `result-${INSTANCE_ID}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  const envelope = { ...value, receipt_id: receipt, instance_id: INSTANCE_ID };
  let raw: string;
  try { raw = JSON.stringify(envelope); }
  catch (error) {
    raw = JSON.stringify({
      type: 'result', id: value.id, ok: false, receipt_id: receipt, instance_id: INSTANCE_ID,
      error: `Native call settled but its result could not be serialized: ${String(error)}. No operation was retried.`,
    });
  }
  bucket(identity).results.set(String(value.id), { raw, receipt, lastSend: 0 });
  if (identity === connectionIdentity) flushResults();
}

function installForegroundRecovery(): void {
  const epoch = generation;
  const wake = (): void => {
    if (!running || epoch !== generation || globalThis.document?.visibilityState === 'hidden') return;
    lastAttempt = 0;
    void tick();
  };
  const listen = (target: EventTarget | undefined, event: string): void => {
    if (typeof target?.addEventListener !== 'function') return;
    target.addEventListener(event, wake);
    foregroundCleanup.add(() => { target.removeEventListener(event, wake); });
  };
  listen(globalThis.document, 'visibilitychange');
  listen(typeof globalThis.addEventListener === 'function' ? globalThis : undefined, 'focus');
}

function publishStatus(): void {
  if (!running) return;
  const epoch = generation;
  const message = connected ? '已连接 EXIAOR EDA 后台' : (lastError || '在 EXIAOR EDA 工作台的“连接设置”中点击“开启配对并复制”，然后在插件中粘贴短码。');
  const value = { connected, message, version: VERSION, pending_results: pendingResultCount(), ...bridge?.info() };
  const identity = JSON.stringify(value);
  if (identity === publishedStatus) return;
  publishedStatus = identity;
  const work = eda.sys_Storage.setExtensionUserConfig(STATUS_KEY, value).catch(() => {
    if (running && epoch === generation) publishedStatus = '';
  });
  statusWrites.add(work);
  void work.finally(() => statusWrites.delete(work));
}

function closeNativeSocket(id: string): void {
  try { eda.sys_WebSocket.close(id); }
  catch (error) {
    // V4.1.105 removes some registrations before cleanup, including an unused settings socket.
    if (!/^(?:(?:Error|错误)\s*[:：]\s*)*不存在已注册的\s*WebSocket\s*连接[!！。.]?$/iu.test(String(error).trim())) throw error;
  }
}

function closeRegisteredSocket(id: string): void {
  if (!registeredSockets.has(id)) return;
  closeNativeSocket(id);
  // Keep failed resources registered so another stop can retry cleanup.
  registeredSockets.delete(id);
}

function closeSocket(): void { closeRegisteredSocket(SOCKET); }

function clearRuntimeTimeout(id: string): void {
  eda.sys_Timer.clearTimeoutTimer(id);
  timeouts.delete(id);
}

function runtimeTimeout(id: string, ms: number, callback: () => void, cancel: () => void): void {
  const epoch = generation;
  timeouts.set(id, cancel);
  try {
    if (eda.sys_Timer.setTimeoutTimer(id, ms, () => {
      timeouts.delete(id);
      if (running && epoch === generation) callback(); else cancel();
    }) === false) throw new Error('EDA 未注册计时器');
  } catch (error) { timeouts.delete(id); throw error; }
}

async function currentDocument(): Promise<Data | null> {
  const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  return info ? { id: info.uuid, tab_id: info.tabId, type: info.documentType, project_id: info.parentProjectUuid ?? null } : null;
}

async function refreshDocument(): Promise<void> {
  if (readingDocument || !running) return;
  const epoch = generation;
  readingDocument = true;
  try {
    const document = await currentDocument();
    if (running && epoch === generation) {
      const changed = JSON.stringify(cachedDocument) !== JSON.stringify(document);
      cachedDocument = document;
      // A reconnect can finish before the native document read. Publish the
      // fresh identity on completion instead of waiting for a throttled tick.
      if (changed && connected) {
        send({ type: 'heartbeat', instance_id: INSTANCE_ID, document: cachedDocument, version: VERSION, ...deliveryInfo(), ...bridge?.info() });
      }
    }
  }
  catch { /* Keep the last reported document; commands still check their exact target. */ }
  finally { if (epoch === generation) readingDocument = false; }
}

function deadline<T>(work: Promise<T>, milliseconds: number, label: string): Promise<T> {
  const id = `otool-deadline-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return new Promise<T>((resolve, reject) => {
    runtimeTimeout(id, milliseconds,
      () => reject(new Error(`${label} 超过 ${milliseconds / 1000} 秒仍未返回；没有自动重试。`)),
      () => reject(new Error('EXIAOR 已停止。')));
    void work.then(resolve, reject).then(() => clearRuntimeTimeout(id)).catch(() => {
      // Failed timer cleanup stays tracked for prepareUninstall().
    });
  });
}

function track<T>(work: Promise<T>): Promise<T> {
  unsettled++;
  return work.finally(() => { unsettled--; });
}

async function assertDocument(id: unknown): Promise<Data | null> {
  const doc = await currentDocument();
  if (id && doc?.id !== id) throw new Error('Target document is no longer active; read sessions again');
  return doc;
}

// Pair only with an explicitly opened, short-lived window in the desktop app.
// Discovery never receives a token and never changes an existing connection.
function pairingExchange(payload: Data, port = DEFAULT_PORT): Promise<Data> {
  const id = `otool-pairing-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return new Promise<Data>((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error, value?: Data): void => {
      if (settled) return;
      settled = true;
      discoverySockets.delete(id);
      try { clearRuntimeTimeout(id); } catch { /* Retry tracked cleanup when stopping. */ }
      try { closeRegisteredSocket(id); } catch { /* Retry tracked cleanup when stopping. */ }
      if (error) reject(error); else resolve(value!);
    };
    discoverySockets.set(id, () => finish(new Error('插件正在重新加载，请重试。')));
    try {
      runtimeTimeout(id, 4500,
        () => finish(new Error('未找到本机 EXIAOR 服务。请启动主程序，并为本扩展开启“允许外部交互”。')),
        () => finish(new Error('EXIAOR 已停止。')));
      registeredSockets.add(id);
      eda.sys_WebSocket.register(id, `ws://127.0.0.1:${port}/pairing`, event => {
        if (settled) return;
        try {
          const value = JSON.parse(String(event.data)) as Data;
          if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('配对服务返回了无效结果。');
          if (value.type === 'error' || value.ok === false) throw new Error(typeof value.error === 'string' ? value.error : '短码无效或配对窗口已关闭。');
          finish(undefined, value);
        } catch (error) { finish(error instanceof Error ? error : new Error(String(error))); }
      }, () => {
        if (settled) return;
        try { eda.sys_WebSocket.send(id, JSON.stringify(payload)); }
        catch (error) { finish(new Error(String(error))); }
      });
    } catch (error) { finish(new Error(String(error))); }
  });
}

async function discoverService(): Promise<void> {
  if (discovering || pairing || Date.now() - lastDiscovery < 15000) return;
  discovering = true;
  const epoch = generation;
  lastDiscovery = Date.now();
  try {
    const value = await pairingExchange({ type: 'discover', protocol: 1 });
    if (value.type !== 'discovery' || value.service !== 'otool-jlceda' || value.protocol !== 1) return;
    const config = eda.sys_Storage.getExtensionUserConfig(CONFIG) as { token?: string } | undefined;
    if (!running || epoch !== generation || config?.token) return;
    lastError = value.pairing_open
      ? '已找到本机 EXIAOR，配对窗口已开启。请在“连接设置”中输入主程序显示的六位短码。'
      : '已找到本机 EXIAOR。请在工作台的“连接设置”中点击“开启配对并复制”，再到插件中粘贴短码。';
  } catch { /* Missing service is normal before the desktop program starts. */ }
  finally {
    if (epoch === generation) { discovering = false; if (running) publishStatus(); }
  }
}

const runtimeContext: RuntimeContext = {
  host,
  version: VERSION,
  handles,
  libraryEditors,
  createdLibraryAssets,
  libraryCopySources,
  libraryDeriveAttempts,
  pcbLocalGraphicAttempts,
  nextHandle: () => String(++handleNumber),
  clearHandles: () => { handles.clear(); },
  isRunning: () => running,
  getGeneration: () => generation,
  isQuiet: (epoch: number) => running && epoch === generation && unsettled === 1
    && queued === 1 && activeReads.size <= 1 && menuOperations === 0,
  setCachedDocument: (doc: Data | null) => { cachedDocument = doc; },
  sendProgress: (id: string, payload: Data) => { send({ type: 'progress', id, ...payload }); },
  runtimeTimeout,
  currentDocument,
  assertDocument,
  encode: (value, seen, depth) => encodeValue(runtimeContext, value, seen, depth),
  decode: value => decodeValue(runtimeContext, value),
  invoke: async () => { throw new Error('Native invoker not initialized'); },
};
runtimeContext.invoke = createNativeInvoker(runtimeContext);

function execute(request: Request): Promise<unknown> {
  return dispatchAction(runtimeContext, request);
}

async function receive(event: MessageEvent): Promise<void> {
  if (!running) return;
  const message = JSON.parse(String(event.data));
  lastReply = Date.now();
  if (message.type === 'authorization.revoked') {
    connected = false;
    cachedDocument = null;
    lastError = '工作台授权已撤回。';
    publishStatus();
    return;
  }
  if (message.type === 'welcome') {
    if (message.authorized !== true) {
      connected = false;
      lastError = '请先在新版工作台确认授权。';
      publishStatus();
      return;
    }
    connected = true; lastError = ''; bridge?.ready();
    const config = JSON.parse(connectionIdentity);
    startNativeShellCoordinator(config, INSTANCE_ID);
    void refreshDocument();
    resultAcks = message.features?.result_ack === 1;
    // Background Chromium tabs can throttle the 3s timer to 60s. Confirm readiness
    // on the socket event, so service update barriers do not wait for that timer.
    send({ type: 'heartbeat', instance_id: INSTANCE_ID, document: cachedDocument, version: VERSION, ...deliveryInfo(), ...bridge?.info() });
    publishStatus(); return;
  }
  if (!connected) return;
  if (message.type === 'heartbeat_ack') { releaseHint(message.github); flushResults(); return; }
  if (message.type === 'result_ack') {
    const value = bucket(), entry = value.results.get(message.id);
    if (message.instance_id === INSTANCE_ID && entry?.receipt === message.receipt_id) {
      value.results.delete(message.id);
      if (hasResultCapacity(value)) for (const waiter of capacityWaiters) waiter.resolve();
      // Background Chromium timers can be 60s apart. Publish the drained
      // delivery state on the ACK event, including after backend recovery.
      send({ type: 'heartbeat', instance_id: INSTANCE_ID, document: cachedDocument, version: VERSION, ...deliveryInfo(), ...bridge?.info() });
      publishStatus();
    }
    return;
  }
  if (message.type === 'runtime.update') {
    if (!bridge || !idle()) {
      send({ type: 'runtime.update_result', ok: false, deferred: true, error: 'EDA runtime still has active operations' });
      return;
    }
    try { await bridge.update(message.release); }
    catch (error) { send({ type: 'runtime.update_result', ok: false, error: String(error) }); }
    return;
  }
  if (message.type !== 'execute') return;
  const identity = connectionIdentity, reliable = resultAcks, delivery = bucket(identity);
  if (reliable && delivery.seen.has(message.id)) {
    // Even a duplicated execute envelope cannot invoke a native writer twice.
    flushResults(true); return;
  }
  if (reliable) {
    delivery.seen.set(message.id, 'pending');
    for (const key of delivery.seen.keys()) {
      if (delivery.seen.size <= 256) break;
      if (!delivery.results.has(key) && delivery.seen.get(key) === 'settled') delivery.seen.delete(key);
    }
  }
  const epoch = generation;
  queued++;
  serial = serial.then(async () => {
    const readOnly = isReadOnlyRequest(message);
    try {
      if (!running || epoch !== generation) throw new Error('EXIAOR 已停止，未执行排队操作。');
      if (reliable && !hasResultCapacity(delivery)) {
        lastError = '执行结果仍在等待后台确认，已暂停新的工程操作。';
        await new Promise<void>((resolve, reject) => {
          const waiter = {
            resolve: (): void => { capacityWaiters.delete(waiter); resolve(); },
            reject: (error: Error): void => { capacityWaiters.delete(waiter); reject(error); },
          };
          capacityWaiters.add(waiter);
        });
        throw new Error('Result delivery was full; this native action was not started. Refresh and inspect before submitting again.');
      }
      if (!readOnly && activeReads.size) {
        send({ type: 'progress', id: message.id, stage: 'waiting_for_reads', pending: activeReads.size });
        await Promise.allSettled([...activeReads]);
      }
      if (!running || epoch !== generation) throw new Error('EXIAOR 已停止，未执行排队操作。');
      const operation = track(execute(message));
      if (readOnly) {
        activeReads.add(operation);
        void operation.then(() => activeReads.delete(operation), () => activeReads.delete(operation));
      }
      // Read-only calls can release the queue on timeout. Mutations are never replayed or abandoned in the queue.
      // A timed-out read still blocks later writes and runtime updates until it settles.
      const result = await (readOnly ? deadline(operation, 25000, String(message.parameters.path ?? message.action)) : operation);
      deliverResult({ type: 'result', id: message.id, ok: true, result }, identity, reliable);
    }
    catch (error) { deliverResult({ type: 'result', id: message.id, ok: false, error: String(error) }, identity, reliable); }
    finally { if (reliable) delivery.seen.set(message.id, 'settled'); queued--; }
  }).catch(() => { connected = false; });
  await serial;
}

async function tick(): Promise<void> {
  if (busy || !running) return;
  busy = true;
  try {
    const config = eda.sys_Storage.getExtensionUserConfig(CONFIG) as { url: string; token: string } | undefined;
    if (!config?.token) {
      if (!lastError) lastError = '请启动 EXIAOR EDA 工作台，在“连接设置”中点击“开启配对并复制”，然后在插件中粘贴短码。';
      void discoverService();
      return;
    }
    if (!/^ws:\/\/127\.0\.0\.1:\d+\/extension$/.test(config.url)) throw new Error('Use a local EXIAOR extension URL');
    const identity = JSON.stringify(config);
    if (identity !== connectionIdentity) {
      connectionIdentity = identity;
      connected = false;
      lastAttempt = 0;
      lastError = '';
      closeSocket();
    }
    const probe = connected && Date.now() - lastReply < 150000;
    if (!probe && Date.now() - lastAttempt <= 6000) return;
    if (!probe) {
      connected = false;
      lastAttempt = Date.now();
      closeSocket();
      handles.clear();
      lastError = '正在连接 Python 服务；请确认服务运行且 EDA 允许本扩展外部交互。';
    }
    const epoch = generation;
    let registering = true, healthy = false;
    registeredSockets.add(SOCKET);
    // Current V4 register() synchronously calls onOpen for an existing OPEN
    // socket, leaves CONNECTING alone and replaces a CLOSED socket. Probe that
    // native state each tick instead of waiting for the half-open deadline.
    eda.sys_WebSocket.register(SOCKET, config.url, event => {
      if (running && epoch === generation) return receive(event);
    }, () => {
      if (!running || epoch !== generation) return;
      if (probe && registering) { healthy = true; return; }
      connected = false;
      handles.clear();
      send({ type: 'hello', protocol: 1, release_channel: 1, instance_id: INSTANCE_ID, token: config.token, version: VERSION, document: null, ...deliveryInfo(), ...bridge?.info() });
    });
    registering = false;
    if (probe && healthy) {
      send({ type: 'heartbeat', instance_id: INSTANCE_ID, document: cachedDocument, version: VERSION, ...deliveryInfo(), ...bridge?.info() });
      void refreshDocument();
    } else if (probe) {
      connected = false;
      lastAttempt = Date.now();
      lastError = '连接已断开，正在自动重连 Python 服务。';
    }
  } catch (error) { connected = false; lastError = String(error); }
  finally { busy = false; publishStatus(); }
}

export function activate(): void {
  if (running) return;
  if (unsettled || queued || menuOperations) throw new Error('旧操作仍在结束中，暂时不能恢复连接。');
  generation++;
  running = true;
  lastAttempt = 0;
  lastDiscovery = 0;
  discovering = readingDocument = false;
  publishedStatus = '';
  try {
    installForegroundRecovery();
    const epoch = generation;
    if (eda.sys_Timer.setIntervalTimer(TIMER, 3000, () => {
      if (epoch === generation) void tick();
    }) === false) throw new Error('EDA 未注册连接计时器');
  } catch (error) {
    try { deactivate(); } catch { /* Preserve the activation error; stop can retry cleanup. */ }
    throw error;
  }
  void tick();
}

export function deactivate(): void {
  running = false;
  generation++;
  const errors: string[] = [];
  const clean = (name: string, operation: () => void): void => {
    try { operation(); } catch (error) { errors.push(`${name}: ${String(error)}`); }
  };
  clean(TIMER, () => { eda.sys_Timer.clearIntervalTimer(TIMER); });
  for (const remove of [...foregroundCleanup]) clean('foreground recovery', () => { remove(); foregroundCleanup.delete(remove); });
  for (const waiter of [...capacityWaiters]) waiter.reject(new Error('EXIAOR stopped before starting the queued native action.'));
  for (const cancel of [...discoverySockets.values()]) clean('配对发现', cancel);
  for (const [id, cancel] of [...timeouts]) {
    clean(id, () => clearRuntimeTimeout(id));
    clean(`${id} cancel`, cancel);
  }
  for (const id of [...registeredSockets]) clean(id, () => closeRegisteredSocket(id));
  connected = false;
  cachedDocument = null;
  lastError = '连接已停止。需要使用时，请选择“EXIAOR → 恢复连接”。';
  handles.clear();
  if (errors.length) throw new Error(`部分资源尚未释放，请重试“准备卸载”：${errors.join('; ')}`);
}

export async function prepareUninstall(): Promise<void> {
  if (!idle()) throw new Error('仍有工程操作、原生读取或执行结果回执未完成，请等待完成后再准备卸载。');
  let failure: unknown;
  try { deactivate(); } catch (error) { failure = error; }
  // The settings IFrame shares the extension UUID but has its own JS context.
  try { closeNativeSocket(SETTINGS_SOCKET); } catch (error) { failure ??= error; }
  await Promise.allSettled([...statusWrites]);
  if (failure) throw failure;
}

export function configure(): void {
  // The host's native dialog callback bridge can fail before closing the modal.
  // Keep the entire pairing interaction in one extension-owned page instead.
  const epoch = generation;
  menuOperations++;
  void eda.sys_IFrame.openIFrame('/iframe/settings.html', 700, 620, 'otool-settings', { title: 'EXIAOR · 输入短码连接' }).catch((error) => {
    if (running && epoch === generation) eda.sys_Dialog.showInformationMessage(`无法打开连接设置：${String(error)}`, 'EXIAOR');
  }).finally(() => { menuOperations--; });
}

const LINK_CAPTION = 'EXIAOR EDA Link · by onexs';
let releaseStatus = '等待后台检查';
let notified = '';
function releaseHint(info?: {state: string; version?: string}): void {
  if (!info) return;
  const value = info.version ?? '';
  if (!/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(value) || !['current','available'].includes(info.state)) {
    releaseStatus = info.state === 'unavailable' ? '暂不可用，请在工作台检查权限' : '等待后台检查';
    return;
  }
  const installed = VERSION.split('.').map(Number);
  const difference = value.split('.').map((part,i)=>Number(part)-installed[i]).find(v=>v!==0) ?? 0;
  releaseStatus = 'GitHub v' + value + (difference > 0 ? '，请在工作台更新中心升级' : '，无需升级');
  if (difference > 0 && notified !== value) {
    notified = value;
    eda.sys_Dialog?.showInformationMessage?.(releaseStatus, LINK_CAPTION);
  }
}

export function status(): void {
  const info = bridge?.info();
  eda.sys_Dialog.showInformationMessage(`${connected ? '已连接 EXIAOR EDA 后台' : (lastError || '尚未连接。请启动 EXIAOR EDA 工作台并在连接设置输入短码。')}\n外壳版本：${info?.shell_version ?? VERSION}\n运行版本：${VERSION}\n正式版本：${releaseStatus}\n自动更新：${info?.update_state ?? '不可用'}${info?.update_error ? '\n' + info.update_error : ''}`, LINK_CAPTION);
}

export async function selfCheck(): Promise<void> {
  if (!connected) {
    eda.sys_Dialog.showInformationMessage('请先在工作台授权并连接后台。', LINK_CAPTION);
    return;
  }
  const epoch = generation;
  menuOperations++;
  let stage = '读取文档信息';
  try {
    const doc = await deadline(track(currentDocument()), 8000, stage);
    if (!running || epoch !== generation) return;
    if (!doc) throw new Error('请先打开原理图或 PCB 文档。');
    stage = '读取当前文档源数据';
    const source = await deadline(track(eda.sys_FileManager.getDocumentSource()), 15000, stage);
    if (!running || epoch !== generation) return;
    eda.sys_Dialog.showInformationMessage(`文档信息正常；源数据读取完成，长度 ${source?.length ?? 0}。\n外壳 ${bridge?.info().shell_version ?? VERSION} · 运行 ${VERSION}`, 'EXIAOR 只读自检');
  } catch (error) {
    if (running && epoch === generation) eda.sys_Dialog.showInformationMessage(`${stage}：${String(error)}`, 'EXIAOR 只读自检');
  } finally { menuOperations--; }
}
