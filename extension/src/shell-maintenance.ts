/* Native 4.1.126 extension-manager adapter, independently implemented from
 * observed RPC contracts. It deliberately outlives the extension being replaced. */
export function startNativeShellCoordinator(config: {url: string; token: string}, instanceId: string): void {
  const root = globalThis as unknown as Record<string, any>;
  const top = root.EDITOR_TOP || root;
  const key = '__otool_native_shell_coordinator_v1';
  const identity = `${config.url}|${config.token}`;
  if (top[key]?.identity === identity && top[key]?.revision === 4) return;
  // Changing credentials must not orphan an installation already in progress.
  if (top[key]?.busy) return;
  top[key]?.close();
  const bus = top._MSG_BUS2_EXTAPI_;
  const allowed = new Set(['c6c84daaf76a43428bd91fe1f30462ab', '7723fa85cce44aec846dbbd51f24da10']);
  const probe = '7723fa85cce44aec846dbbd51f24da10';
  const bootstrap = '__otool_c6c84daaf76a43428bd91fe1f30462ab_bootstrap_v1';
  if (!bus?.rpcCall || typeof root.WebSocket !== 'function' || typeof root.File !== 'function') return;
  let socket: WebSocket | undefined, closed = false, busy = false, hostVersion = '';
  const transactions = new Map<string, {state: string; result?: unknown; error?: string}>();
  const rpc = (topic: string, value?: unknown): Promise<any> => bus.rpcCall(`extensionApi.${topic}`, value);
  const storage = eda.sys_Storage; // A UUID-scoped API object, usable across native reload.
  const hash = async (bytes: Uint8Array): Promise<string> => {
    const digest = await root.crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(digest)).map(n => n.toString(16).padStart(2, '0')).join('');
  };
  const canonical = (value: any): any => Array.isArray(value) ? value.map(canonical)
    : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(k => [k, canonical(value[k])])) : value;
  const encode = (bytes: Uint8Array): string => {
    let result = '';
    for (let i = 0; i < bytes.length; i += 16384) result += String.fromCharCode(...bytes.subarray(i, i + 16384));
    return root.btoa(result);
  };
  async function inspect(uuid: string, backup = false): Promise<any> {
    const entries = await rpc('getExtensionsIndex');
    if (!Array.isArray(entries)) throw new Error('Native extension index is unavailable');
    const item = entries.find((entry: any) => entry.uuid === uuid);
    if (!item) return {installed: false, uuid, host_version: hostVersion};
    const stored = await rpc('getExtensionPackage', uuid);
    if (!stored?.source || stored.source.size > 4 * 1024 * 1024) throw new Error('Native package backup is unavailable or too large');
    const bytes = new Uint8Array(await stored.source.arrayBuffer());
    const configs = await rpc('getExtensionUserConfig', {uuid});
    if (!configs || typeof configs !== 'object') throw new Error('Native extension configuration is unavailable');
    // Runtime cache and status naturally change during a successful reconnection.
    const durable = Object.fromEntries(Object.entries(configs).filter(([k]) => !['otool.runtime.cache.v1', 'otool.connection.status.v1', 'otool.shell.probe.v1'].includes(k)));
    const result: any = {installed: true, uuid, name: item.config?.name, version: item.config?.version,
      sha256: await hash(bytes), bytes: bytes.length, host_version: hostVersion,
      config_sha256: await hash(new TextEncoder().encode(JSON.stringify(canonical(durable)))),
      flags: Object.fromEntries(['isEnable', 'isAllowExternalInteractions', 'isAutoUpdate', 'isOnlineSync', 'isShowAtHeaderMenu'].map(k => [k, item[k]])),
      probe_version: uuid === probe ? top.__otool_native_shell_test_version : undefined,
      probe_activations: uuid === probe ? top.__otool_native_shell_test_activations : undefined};
    if (backup) { result.package_base64 = encode(bytes); result.configs = JSON.parse(JSON.stringify(configs)); }
    return result;
  }
  function assertIdle(uuid: string, recovery = false): void {
    if (uuid === probe) return;
    const shell = top[bootstrap];
    if (!shell && recovery) return;
    if (!shell || shell.loading || shell.switching || shell.maintenance || !shell.runtime?.idle())
      throw new Error('EXIAOR is busy or its shell identity cannot be proved');
  }
  async function mutate(message: any): Promise<any> {
    const {uuid, action} = message;
    assertIdle(uuid, Boolean(message.restore_configs));
    const before = await inspect(uuid);
    if ((before.sha256 ?? null) !== (message.expected_sha256 ?? null)) throw new Error('Installed package changed since preflight');
    if (action === 'remove_probe') {
      if (uuid !== probe || !before.installed) throw new Error('Only the owned probe can be removed');
      if (await rpc('deleteExtension', uuid) !== true) throw new Error('Native probe removal was not confirmed');
      delete top.__otool_native_shell_test_version;
      delete top.__otool_native_shell_test_activations;
      return inspect(uuid);
    }
    if (action === 'reload') {
      if (!before.installed || !before.flags.isEnable) throw new Error('Only an enabled extension can be reloaded');
      if (uuid !== probe) top[bootstrap].stop();
      if (await rpc('setExtensionStatus', {uuid, statusName: 'isEnable', status: false}) !== true)
        throw new Error('Native unload was not confirmed');
      if (await rpc('setExtensionStatus', {uuid, statusName: 'isEnable', status: true}) !== true)
        throw new Error('Native reload was not confirmed');
      return inspect(uuid);
    }
    if (action !== 'install' || typeof message.package_base64 !== 'string' || message.package_base64.length > 6 * 1024 * 1024)
      throw new Error('Unsupported native shell operation');
    const restore = message.restore_configs;
    if (restore !== undefined && (!restore || typeof restore !== 'object' || Array.isArray(restore)
      || Object.keys(restore).length > 128 || Object.keys(restore).some(k => !k.startsWith('otool.') || k.length > 200)))
      throw new Error('Invalid rollback configuration');
    const bytes = Uint8Array.from(root.atob(message.package_base64), (c: string) => c.charCodeAt(0));
    if (bytes.length !== message.bytes || bytes.length > 4 * 1024 * 1024 || await hash(bytes) !== message.sha256)
      throw new Error('Shell package hash/size mismatch');
    // All checks precede unload. The backend has independently validated the ZIP.
    if (uuid !== probe) { top[bootstrap]?.stop(); await top[bootstrap]?.persistence; }
    if (restore !== undefined) {
      for (const [key, value] of Object.entries(restore)) {
        if (uuid !== probe && !await storage.setExtensionUserConfig(key, value)) throw new Error('Rollback configuration was not persisted');
      }
    }
    const file = new root.File([bytes], `${message.name}_v${message.version}.eext`, {type: 'application/zip'});
    await rpc('importExtensionPackages', {files: [file], action: 'autoInstall'});
    // The native import return value alone does not prove a valid installation.
    const after = await inspect(uuid);
    if (after.version !== message.version || after.sha256 !== message.sha256) throw new Error('Native installation read-back mismatch');
    return after;
  }
  async function command(message: any): Promise<any> {
    if (!allowed.has(message.uuid)) throw new Error('Shell target is outside the maintenance allowlist');
    if (message.action === 'inspect' || message.action === 'backup') return inspect(message.uuid, message.action === 'backup');
    if (message.action === 'transaction') return transactions.get(message.transaction) || {state: 'unknown'};
    if (!/^[a-f0-9]{32}$/.test(message.transaction || '')) throw new Error('Invalid shell transaction identity');
    if (transactions.has(message.transaction)) return transactions.get(message.transaction); // Never replay an import.
    if (busy) throw new Error('A native shell transaction is still running');
    busy = true;
    const transaction: {state: string; result?: unknown; error?: string} = {state: 'running'};
    transactions.set(message.transaction, transaction);
    try { transaction.result = await mutate(message); transaction.state = 'completed'; }
    catch (error) { transaction.error = String(error); transaction.state = 'failed'; }
    finally { busy = false; }
    while (transactions.size > 32) transactions.delete(transactions.keys().next().value!);
    return transaction;
  }
  function connect(): void {
    if (closed || socket && socket.readyState < 2) return;
    socket = new root.WebSocket(config.url.replace(/\/extension$/, '/shell-maintenance'));
    const current = socket!;
    // This coordinator can outlive a runtime reload. Each socket needs its own grant.
    let authorized = false;
    const active = () => !closed && socket === current && current.readyState === 1;
    current.onopen = () => current.send(JSON.stringify({type: 'hello', protocol: 1, token: config.token,
      instance_id: instanceId, installer_protocol: 1, host_version: hostVersion}));
    current.onmessage = event => {
      if (!active()) return;
      let message: any;
      try { message = JSON.parse(String(event.data)); } catch { return; }
      if (message?.type === 'welcome' || message?.type === 'authorization.revoked') {
        authorized = message.type === 'welcome' && message.protocol === 1 && message.authorized === true;
        if (!authorized) current.close();
        return;
      }
      if (!authorized || message?.type !== 'shell.command' || typeof message.id !== 'string') return;
      void command(message).then(result => {
        if (authorized && active()) current.send(JSON.stringify({type: 'shell.result', id: message.id, ok: true, result}));
      }, error => {
        if (authorized && active()) current.send(JSON.stringify({type: 'shell.result', id: message.id, ok: false, error: String(error)}));
      });
    };
    current.onerror = () => { /* Reconnection is bounded by the single native timer. */ };
  }
  const timer = root.setInterval(connect, 4000);
  top[key] = {identity, revision: 4, get busy() {return busy;}, close() {closed = true; root.clearInterval(timer); socket?.close();}};
  void (async () => {
    hostVersion = await eda.sys_Environment.getEditorCurrentVersion();
    if (hostVersion !== '4.1.126') { top[key].close(); return; }
    const value = await inspect('c6c84daaf76a43428bd91fe1f30462ab');
    await eda.sys_Storage.setExtensionUserConfig('otool.shell.probe.v1', {host_version: hostVersion, manager: true, installed_version: value.version, installer_protocol: 1});
    connect();
  })().catch(() => { /* A missing current-host capability must not break engineering RPCs. */ });
}
