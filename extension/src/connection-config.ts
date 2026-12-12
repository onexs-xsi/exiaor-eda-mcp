export const CONFIG_KEY = 'otool.connection.v1';
export const STATUS_KEY = 'otool.connection.status.v1';
export const PAUSED_KEY = 'otool.connection.paused.v1';
export const SETTINGS_SOCKET = 'otool-settings-pair';
export type ConnectionConfig = { url: string; token: string };

export async function parseConnectionInput(input: string, readFile: (path: string) => Promise<string>): Promise<ConnectionConfig> {
  let value = input.trim().replace(/^\uFEFF/, '');
  if (!value) throw new Error('请选择 pairing.json 文件，或粘贴配置内容。');
  if (!value.startsWith('{')) {
    const path = value.replace(/^"(.*)"$/, '$1');
    if (!/^(?:[a-z]:[\\/]|\\\\|\/)/i.test(path)) {
      throw new Error('请输入完整 JSON 或 pairing.json 的绝对路径，也可以直接选择文件。');
    }
    value = (await readFile(path)).trim().replace(/^\uFEFF/, '');
  }
  let data: unknown;
  try { data = JSON.parse(value); }
  catch { throw new Error('文件内容不是有效的 JSON 配置。请使用 Python 生成的 pairing.json。'); }
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('配置必须是 JSON 对象。');
  const config = data as Record<string, unknown>;
  if (typeof config.url !== 'string' || typeof config.token !== 'string' || !config.token.trim()) {
    throw new Error('配置必须包含 url 和非空 token。');
  }
  const url = config.url.trim();
  const match = /^ws:\/\/127\.0\.0\.1:(\d+)\/extension$/.exec(url);
  if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535) {
    throw new Error('地址格式应为 ws://127.0.0.1:端口/extension。');
  }
  return { url, token: config.token.trim() };
}
