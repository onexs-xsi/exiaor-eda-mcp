import { CONFIG_KEY, STATUS_KEY, PAUSED_KEY, SETTINGS_SOCKET, parseConnectionInput } from './connection-config';
declare const __OTOOL_RUNTIME_VERSION__: string;
const uiVersion = document.querySelector<HTMLElement>('#ui-version');
if (uiVersion) uiVersion.textContent = typeof __OTOOL_RUNTIME_VERSION__ === 'string' ? __OTOOL_RUNTIME_VERSION__ : 'development';

const codeInput = document.querySelector<HTMLInputElement>('#code')!;
const pairButton = document.querySelector<HTMLButtonElement>('#pair')!;
const pastePairButton = document.querySelector<HTMLButtonElement>('#paste-pair')!;
const pairFeedback = document.querySelector<HTMLElement>('#pair-feedback')!;
let pairingBusy = false;
let closed = false;
function assertOpen(): void {
  if (closed) throw new Error('连接设置已关闭，未继续保存。');
  if (eda.sys_Storage.getExtensionUserConfig(PAUSED_KEY) === true)
    throw new Error('连接已暂停，请先选择“EXIAOR → 恢复连接”。');
}

async function connectShortCode(paste = false): Promise<void> {
  if (pairingBusy) return;
  pairingBusy = true;
  pairButton.disabled = true;
  pastePairButton.disabled = true;
  pairFeedback.textContent = '正在连接本机 EXIAOR…';
  pairFeedback.className = 'muted';
  try {
    assertOpen();
    let value = codeInput.value.trim();
    if (paste) {
      try { value = (await navigator.clipboard.readText()).trim(); }
      catch { throw new Error('无法读取剪贴板，请在输入框中粘贴短码后点击“连接”。'); }
      assertOpen();
    }
    const match = /^(?:(\d{1,5}):)?(\d{6})$/.exec(value);
    const port = match?.[1] ? Number(match[1]) : 18767;
    if (!match || port < 1 || port > 65535) throw new Error('请输入六位数字短码。自定义端口格式为“端口:短码”。');
    if (paste) codeInput.value = value;
    const reply = await new Promise<Record<string, unknown>>((resolve, reject) => {
      const id = SETTINGS_SOCKET;
      let settled = false;
      const finish = (error?: Error, value?: Record<string, unknown>): void => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        window.removeEventListener('pagehide', cancelled);
        try { eda.sys_WebSocket.close(id); } catch { /* Already closed. */ }
        if (error) reject(error); else resolve(value!);
      };
      const cancelled = (): void => finish(new Error('配对窗口已关闭。'));
      const timer = window.setTimeout(() => finish(new Error('未连接到本机服务，请确认工作台已打开，且 EDA 扩展允许外部交互。')), 5000);
      window.addEventListener('pagehide', cancelled, { once: true });
      try {
        eda.sys_WebSocket.register(id, `ws://127.0.0.1:${port}/pairing`, event => {
          try {
            const value = JSON.parse(String(event.data));
            if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('配对响应无效。');
            if (value.type !== 'paired') throw new Error('短码无效、已过期或配对未开启，请在工作台重新生成。');
            finish(undefined, value);
          } catch (error) { finish(error instanceof Error ? error : new Error(String(error))); }
        }, () => {
          if (settled) return;
          try { eda.sys_WebSocket.send(id, JSON.stringify({type: 'pair', protocol: 1, code: match[2], client_name: 'EXIAOR EDA Link'})); }
          catch (error) { finish(new Error(String(error))); }
        });
      } catch (error) { finish(new Error(String(error))); }
    });
    const candidate = reply.configuration as { protocol?: unknown } | undefined;
    assertOpen();
    if (!candidate || candidate.protocol !== 1) throw new Error('配对协议不兼容，请更新 EXIAOR。');
    const config = await parseConnectionInput(JSON.stringify(candidate), async () => { throw new Error('配对响应无效。'); });
    if (config.url !== `ws://127.0.0.1:${port}/extension`) throw new Error('配对地址与本机服务不一致。');
    assertOpen();
    if (!await eda.sys_Storage.setExtensionUserConfig(CONFIG_KEY, config)) throw new Error('EDA 未保存连接，请重试。');
    codeInput.value = '';
    pairFeedback.textContent = '配对成功，连接已自动保存。插件将在数秒内连接，下次会自动重连。';
    pairFeedback.className = 'success';
  } catch (error) {
    pairFeedback.textContent = error instanceof Error ? error.message : String(error);
    pairFeedback.className = 'error';
  } finally { pairingBusy = false; pairButton.disabled = false; pastePairButton.disabled = false; }
}

pairButton.addEventListener('click', () => { void connectShortCode(); });
pastePairButton.addEventListener('click', () => { void connectShortCode(true); });
codeInput.addEventListener('keydown', event => {
  if (event.key === 'Enter') { event.preventDefault(); void connectShortCode(); }
});
pairButton.disabled = false;
pastePairButton.disabled = false;

const input = document.querySelector<HTMLTextAreaElement>('#config')!;
const fileInput = document.querySelector<HTMLInputElement>('#file')!;
const feedback = document.querySelector<HTMLElement>('#feedback')!;
const liveStatus = document.querySelector<HTMLElement>('#status')!;
const saveButton = document.querySelector<HTMLButtonElement>('#save')!;
const browseButton = document.querySelector<HTMLButtonElement>('#browse')!;

function show(message: string, error = false): void {
  feedback.textContent = message;
  feedback.className = error ? 'error' : 'success';
}

browseButton.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', async () => {
  const file = fileInput.files?.[0];
  if (!file) return;
  if (file.size > 65536) { show('配置文件过大，请选择 pairing.json。', true); return; }
  try {
    input.value = await file.text();
    show(`已读取 ${file.name}，请点击“保存连接配置”。`);
  } catch (error) { show(`读取文件失败：${String(error)}`, true); }
});

saveButton.addEventListener('click', async () => {
  saveButton.disabled = true;
  show('正在读取并保存配置…');
  try {
    assertOpen();
    const config = await parseConnectionInput(input.value, async (path) => {
      try {
        const file = await eda.sys_FileSystem.readFileFromFileSystem(path);
        if (!file) throw new Error('找不到文件，请检查完整路径。');
        if (file.size > 65536) throw new Error('配置文件过大。');
        return await file.text();
      } catch (error) {
        throw new Error(`无法读取该路径：${String(error)}。可改用“选择 pairing.json 文件”。`);
      }
    });
    assertOpen();
    const saved = await eda.sys_Storage.setExtensionUserConfig(CONFIG_KEY, config);
    if (!saved) throw new Error('EDA 未保存配置，请重试。');
    show('配置已保存，等待插件连接。请查看下方连接状态。');
  } catch (error) { show(error instanceof Error ? error.message : String(error), true); }
  finally { saveButton.disabled = false; }
});

function refreshStatus(): void {
  try {
    const status = eda.sys_Storage.getExtensionUserConfig(STATUS_KEY) as { connected?: boolean; message?: string; version?: string; shell_version?: string; update_state?: string; update_error?: string } | undefined;
    liveStatus.textContent = [status?.message ?? '尚未配置或正在等待插件状态。',
      status?.version ? `外壳 ${status.shell_version ?? status.version} · 运行 ${status.version}` : '',
      status?.update_state, status?.update_error].filter(Boolean).join('\n');
    liveStatus.style.whiteSpace = 'pre-line';
    liveStatus.className = status?.connected ? 'success' : 'muted';
  } catch { liveStatus.textContent = '无法读取 EDA 插件状态。'; }
}
refreshStatus();
saveButton.disabled = false;
browseButton.disabled = false;
const statusInterval = window.setInterval(refreshStatus, 1500);
window.addEventListener('pagehide', () => {
  closed = true;
  window.clearInterval(statusInterval);
}, { once: true });
