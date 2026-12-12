/* Stable host entry. Releases arrive only over the runtime's paired local socket. */
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex, utf8ToBytes } from '@noble/hashes/utils.js';
import type { Release, Runtime, UpdateInfo } from './update-contract';
import * as builtinRuntime from './index';
import { PAUSED_KEY, STATUS_KEY } from './connection-config';

declare const __OTOOL_BUILTIN__: Release;
declare const __OTOOL_SHELL_VERSION__: string;
const BUILTIN = __OTOOL_BUILTIN__;
const SHELL = __OTOOL_SHELL_VERSION__;
const KEY = 'otool.runtime.cache.v1';
const GLOBAL = '__otool_c6c84daaf76a43428bd91fe1f30462ab_bootstrap_v1';
const HEALTH_TIMER = 'otool-runtime-health';
type Cache = { active?: Release; previous?: Release; failed_hash?: string };

function version(value: string): number[] {
  if (!/^\d+\.\d+\.\d+$/.test(value)) throw new Error('更新版本必须是 major.minor.patch');
  const result = value.split('.').map(Number);
  if (result.some(n => !Number.isSafeInteger(n))) throw new Error('更新版本超出范围');
  return result;
}
function compare(a: string, b: string): number {
  const av = version(a), bv = version(b);
  for (let i = 0; i < 3; i++) if (av[i] !== bv[i]) return av[i] > bv[i] ? 1 : -1;
  return 0;
}

async function compile(release: Release): Promise<Runtime> {
  if (!release || release.updater_protocol !== 1 || compare(release.min_shell_version, SHELL) > 0)
    throw new Error('该更新需要新版插件外壳，请查看 Python 更新状态');
  version(release.version);
  if (typeof release.code !== 'string' || release.code.length > 2 * 1024 * 1024) throw new Error('更新代码大小无效');
  const bytes = utf8ToBytes(release.code);
  if (bytes.length !== release.bytes || bytesToHex(sha256(bytes)) !== release.sha256) throw new Error('更新内容校验失败，继续使用旧版');
  if (release.sha256 === BUILTIN.sha256) {
    if (release.version !== BUILTIN.version) throw new Error('更新代码与清单版本不一致');
    return builtinRuntime;
  }
  // Current V4 masks Function/eval. This is the execution pattern used by the
  // official easyeda/eext-run-api-gateway; only verified local releases reach it.
  const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
  const runtime = await new AsyncFunction('eda', `${release.code}\nreturn OToolRuntime;`)(eda) as Runtime;
  for (const name of ['activate', 'deactivate', 'prepareUninstall', 'configure', 'status', 'selfCheck', 'setBridge', 'idle'] as const)
    if (typeof runtime?.[name] !== 'function') throw new Error(`更新缺少运行接口：${name}`);
  if (runtime.VERSION !== release.version) throw new Error('更新代码与清单版本不一致');
  return runtime;
}

class Bootstrap {
  runtime!: Runtime;
  active = BUILTIN;
  previous?: Release;
  failedHash = '';
  state = '正在启动';
  error = '';
  starting?: Promise<void>;
  switching = false;
  loading?: object;
  stopped = false;
  generation = 0;
  rollbackRelease?: Release;
  rollbackRuntime?: Runtime;
  rollbackHash = '';
  rollbackTask?: Promise<void>;
  persistence = Promise.resolve();
  paused = false;
  pauseLoaded = false;
  maintenance = false;

  loadPause(): void {
    if (this.pauseLoaded) return;
    this.paused = eda.sys_Storage.getExtensionUserConfig(PAUSED_KEY) === true;
    this.pauseLoaded = true;
    if (this.paused) this.state = '已暂停连接，等待卸载或手动恢复';
  }

  info(): UpdateInfo {
    return { shell_version: SHELL, runtime_hash: this.active.sha256, updater_protocol: 1,
      update_state: this.state, update_error: this.error, failed_hash: this.failedHash };
  }
  current(generation: number): boolean {
    return generation === this.generation && !this.stopped && !this.paused;
  }
  save(allowStopped = false, active = this.active): void {
    const generation = this.generation;
    const cache: Cache = { active, previous: this.previous, failed_hash: this.failedHash };
    this.persistence = this.persistence.then(async () => {
      if ((!allowStopped && this.stopped) || this.paused || generation !== this.generation) return;
      if (!await eda.sys_Storage.setExtensionUserConfig(KEY, cache)) throw new Error('EDA 未保存运行版本缓存');
    }).catch(error => { this.error = `当前运行正常，但离线缓存保存失败：${String(error)}`; });
  }
  start(): Promise<void> {
    this.loadPause();
    if (this.paused || this.maintenance) return Promise.resolve();
    if (this.starting) return this.starting;
    if (this.runtime && !this.runtime.idle()) return Promise.reject(new Error('旧操作仍未结束，请等待完成后恢复连接。'));
    this.stopped = false;
    const generation = ++this.generation;
    this.starting = (async () => {
      let chosen = BUILTIN;
      let runtime: Runtime | undefined;
      let cached: Release | undefined;
      try {
        const cache = eda.sys_Storage.getExtensionUserConfig(KEY) as Cache | undefined;
        this.failedHash = cache?.failed_hash ?? '';
        this.previous = cache?.previous;
        if (cache?.active && cache.active.sha256 !== this.failedHash && compare(cache.active.version, BUILTIN.version) >= 0) {
          cached = cache.active;
          runtime = await compile(cache.active);
          chosen = cache.active;
        }
      } catch (error) {
        if (!this.current(generation)) return;
        if (cached) this.failedHash = cached.sha256;
        this.error = `缓存不可用，使用包内版本：${String(error)}`;
      }
      runtime ??= await compile(BUILTIN);
      if (!this.current(generation)) return;
      if (this.runtime && !this.runtime.idle()) throw new Error('旧操作仍未结束，请等待完成后恢复连接。');
      this.active = chosen;
      this.runtime = runtime;
      this.attach(this.runtime, chosen);
      this.state = '等待配对连接';
      try { runtime.activate(); }
      catch (error) {
        if (chosen.sha256 === BUILTIN.sha256) throw error;
        const attachedGeneration = this.generation;
        try { runtime.deactivate(); } catch { /* Restore builtin after partial activation. */ }
        const fallback = await compile(BUILTIN);
        if (!this.current(attachedGeneration)) return;
        if (!runtime.idle()) throw error;
        this.failedHash = chosen.sha256;
        this.error = `缓存运行版本启动失败，使用包内版本：${String(error)}`;
        this.active = BUILTIN;
        this.runtime = fallback;
        this.attach(fallback, BUILTIN);
        fallback.activate();
      }
    })();
    return this.starting;
  }
  attach(runtime: Runtime, release: Release): void {
    const generation = ++this.generation;
    runtime.setBridge({ info: () => this.info(), update: value => this.update(value), ready: () => {
      if (generation !== this.generation || this.stopped) return;
      eda.sys_Timer.clearTimeoutTimer(HEALTH_TIMER);
      this.switching = false;
      this.rollbackRelease = undefined;
      this.rollbackRuntime = undefined;
      this.rollbackHash = '';
      this.state = '自动更新已启用';
      if (this.active.sha256 !== release.sha256) return;
      this.save();
    } });
  }
  async update(release: Release): Promise<void> {
    if (this.loading || this.switching || this.stopped || this.paused || !this.runtime?.idle())
      throw new Error('运行任务未结束，更新已延后');
    if (release.sha256 === this.failedHash) throw new Error('该更新先前失败，等待修复后的新版本');
    const loading = this.loading = {};
    const generation = this.generation;
    let recordFailure = true;
    let beganSwitch = false;
    try {
      if (compare(release.version, this.active.version) <= 0) throw new Error('拒绝同版本替换或降级');
      const next = await compile(release);
      if (!this.current(generation)) { recordFailure = false; throw new Error('更新已取消，连接已停止或外壳已替换'); }
      if (!this.runtime.idle()) { recordFailure = false; throw new Error('运行任务未结束，更新已延后'); }
      this.switching = true;
      beganSwitch = true;
      this.state = '正在切换运行版本';
      this.error = '';
      this.rollbackRelease = this.active;
      this.rollbackRuntime = this.runtime;
      this.rollbackHash = release.sha256;
      this.runtime.deactivate();
      this.previous = this.active;
      this.active = release;
      this.runtime = next;
      this.attach(next, release);
      const updateGeneration = this.generation;
      eda.sys_Timer.setTimeoutTimer(HEALTH_TIMER, 20000, () => {
        if (this.current(updateGeneration) && this.switching)
          void this.rollback('新运行版本未在 20 秒内重新完成配对').catch(report);
      });
      next.activate();
    } catch (error) {
      if (beganSwitch && this.switching && this.rollbackRelease) await this.rollback(String(error));
      else if (recordFailure && this.current(generation)) {
        this.failedHash = release.sha256; this.error = String(error); this.save();
      }
      throw error;
    } finally {
      if (this.loading === loading) this.loading = undefined;
    }
  }
  async rollback(reason: string): Promise<void> {
    if (this.rollbackTask) return this.rollbackTask;
    const previous = this.rollbackRelease;
    const previousRuntime = this.rollbackRuntime;
    if (!previous) return;
    if (!this.runtime.idle()) {
      const generation = this.generation;
      this.state = '回退等待运行任务结束';
      eda.sys_Timer.setTimeoutTimer(HEALTH_TIMER, 1000, () => {
        if (this.current(generation) && this.switching) void this.rollback(reason).catch(report);
      });
      return;
    }
    const generation = ++this.generation; // Ignore late ready callbacks from the failed runtime.
    eda.sys_Timer.clearTimeoutTimer(HEALTH_TIMER);
    this.failedHash = this.rollbackHash;
    this.error = `更新失败，正在回退：${reason}`;
    this.state = '正在回退运行版本';
    try { this.runtime.deactivate(); } catch { /* Still restore the known working release. */ }
    const task = (async () => {
      let runtime: Runtime;
      try { runtime = await compile(previous); }
      catch (error) {
        if (!this.current(generation)) return;
        // The old instance was already verified and idle before deactivation.
        // Keep that instance if the host now refuses to recompile its release.
        if (!previousRuntime) throw error;
        runtime = previousRuntime;
        this.error += `；回退代码重载失败，恢复已验证实例：${String(error)}`;
      }
      if (!this.current(generation)) return;
      this.active = previous;
      this.previous = undefined;
      this.rollbackRelease = undefined;
      this.rollbackRuntime = undefined;
      this.rollbackHash = '';
      this.runtime = runtime;
      this.attach(runtime, previous);
      try {
        runtime.activate();
        this.switching = false;
        this.state = '已回退，等待修复版本';
        this.save();
      } catch (error) {
        try { this.stop(); } catch { /* Preserve the activation failure. */ }
        this.state = '回退失败，连接已停止';
        this.error += `；回退激活失败：${String(error)}`;
        this.save(true);
        throw error;
      }
    })();
    this.rollbackTask = task;
    try { await task; }
    finally { if (this.rollbackTask === task) this.rollbackTask = undefined; }
  }
  stop(): void {
    const interruptedRollback = this.rollbackTask ? this.rollbackRelease : undefined;
    this.stopped = true;
    this.generation++;
    this.starting = undefined;
    this.switching = false;
    this.loading = undefined;
    this.rollbackRelease = undefined;
    this.rollbackRuntime = undefined;
    this.rollbackHash = '';
    this.rollbackTask = undefined;
    const errors: unknown[] = [];
    try { eda.sys_Timer.clearTimeoutTimer(HEALTH_TIMER); } catch (error) { errors.push(error); }
    try { this.runtime?.deactivate(); } catch (error) { errors.push(error); }
    // A stop cancels execution, not the verified recovery point or failed-hash record.
    if (interruptedRollback) this.save(true, interruptedRollback);
    if (errors.length) throw new Error(errors.map(String).join('; '));
  }

  async prepareUninstall(): Promise<void> {
    if (this.maintenance) throw new Error('正在处理连接状态，请等待当前操作完成。');
    if (this.loading || this.switching || (this.runtime && !this.runtime.idle()))
      throw new Error('仍有工程操作、原生读取或更新未结束，请等待完成后再准备卸载。');
    this.maintenance = true;
    this.paused = this.pauseLoaded = true;
    this.state = '正在停止连接并保存暂停状态';
    const errors: string[] = [];
    try {
      try { this.stop(); } catch (error) { errors.push(String(error)); }
      // Closing the settings page cancels its discovery socket and UI timers.
      try { await eda.sys_IFrame.closeIFrame('otool-settings'); } catch (error) { errors.push(`关闭连接设置：${String(error)}`); }
      try {
        if (this.runtime) await this.runtime.prepareUninstall();
      } catch (error) { errors.push(String(error)); }
      // Invalidate queued cache saves and wait for any already-started save.
      await this.persistence;
      try {
        if (!await eda.sys_Storage.setExtensionUserConfig(PAUSED_KEY, true)) throw new Error('EDA 未保存暂停状态');
      } catch (error) { errors.push(`保存暂停状态：${String(error)}`); }
      this.state = errors.length ? '已停止接收任务，但准备卸载未完成' : '已准备卸载，连接保持暂停';
      this.error = errors.join('; ');
      try {
        if (!await eda.sys_Storage.setExtensionUserConfig(STATUS_KEY, {
          connected: false, message: this.state, version: this.active.version, ...this.info(),
        })) throw new Error('EDA 未保存停止状态');
      } catch (error) { errors.push(`保存停止状态：${String(error)}`); }
      if (errors.length) {
        this.state = '已停止接收任务，但准备卸载未完成';
        this.error = errors.join('; ');
        throw new Error(`准备卸载未完成，请重试。${this.error}`);
      }
      eda.sys_Dialog.showInformationMessage('连接、计时器及待保存状态已清理，重开 EDA 也会保持暂停。\n现在可在扩展管理器卸载 EXIAOR EDA Link。\n继续使用请选择“EXIAOR → 恢复连接”。', 'EXIAOR · 已准备卸载');
    } finally { this.maintenance = false; }
  }

  async resumeConnection(): Promise<void> {
    if (this.maintenance) throw new Error('正在处理连接状态，请等待当前操作完成。');
    this.loadPause();
    if (!this.paused && !this.stopped) { await this.start(); return; }
    if (this.runtime && !this.runtime.idle()) throw new Error('旧操作仍未结束，请等待完成后恢复连接。');
    this.maintenance = true;
    try {
      this.stop();
      if (!await eda.sys_Storage.setExtensionUserConfig(PAUSED_KEY, false)) throw new Error('EDA 未保存恢复连接状态');
      this.paused = false;
      this.error = '';
    } finally { this.maintenance = false; }
    await this.start();
  }

  async menu(name: 'configure' | 'status' | 'selfCheck'): Promise<void> {
    await this.start();
    if (this.paused || this.maintenance) {
      eda.sys_Dialog.showInformationMessage(`${this.state}\n外壳版本：${SHELL}\n${this.error}\n需要使用时，请选择“EXIAOR → 恢复连接”。`, 'EXIAOR EDA Link');
      return;
    }
    await this.runtime[name]();
  }
}

const globals = globalThis as unknown as Record<string, Bootstrap>;
const installed = globals[GLOBAL];
// EDA may evaluate a re-imported package in the same global context. Reusing
// the old Bootstrap would retain its old BUILTIN and keep the broken menu.
if (installed && installed.info().shell_version !== SHELL) {
  if (!installed.stopped && installed.runtime && !installed.runtime.idle())
    throw new Error('旧插件仍有操作未结束，请结束操作后在扩展管理器重新加载 EXIAOR。');
  installed.stop();
  delete globals[GLOBAL];
}
const shell = globals[GLOBAL] ?? (globals[GLOBAL] = new Bootstrap());
function report(error: unknown): void {
  eda.sys_Dialog.showInformationMessage(`EXIAOR 操作未完成：${String(error)}`, 'EXIAOR EDA Link');
}
export function activate(): void { void shell.start().catch(report); }
export function deactivate(): void { shell.stop(); }
export function configure(): void { void shell.menu('configure').catch(report); }
export function status(): void { void shell.menu('status').catch(report); }
export function selfCheck(): void { void shell.menu('selfCheck').catch(report); }
export async function prepareUninstall(): Promise<void> { await shell.prepareUninstall().catch(report); }
export async function resumeConnection(): Promise<void> { await shell.resumeConnection().catch(report); }
