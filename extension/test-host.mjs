// Exercise the shipped command boundary in a separate renderer for each fixture.
import {createHash, randomUUID} from 'node:crypto';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {cliBundle} from './cli-bundle.mjs';

const {body} = await cliBundle();
const adapter = new vm.Script('(async (__CLI__) => {' + Buffer.from(body).toString() + '\n})');
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
export function frame(args) {
  const json = JSON.stringify(args).replace(/[^\x00-\x7f]/g,
    char => '\\u' + char.charCodeAt(0).toString(16).padStart(4, '0'));
  return {json, sha256:digest(json)};
}
export function unframe(reply) {
  assert.match(JSON.stringify(reply), /^[\x00-\x7f]+$/);
  const bytes = Buffer.from(reply.base64, 'base64');
  assert.equal(digest(bytes), reply.sha256);
  return JSON.parse(bytes.toString('utf8'));
}

export function commandHost(eda, globals = {}) {
  const context = vm.createContext({eda, Blob, File, TextEncoder, TextDecoder, atob, btoa,
    setTimeout, clearTimeout, queueMicrotask, ...globals});
  const run = adapter.runInContext(context);
  let stopped = false;
  async function request(action, parameters = {}, options = {}) {
    if (stopped) throw Error('Test renderer is closed');
    const id = randomUUID().replaceAll('-', '');
    const args = {scope:'a'.repeat(64), version:'test',
      project:parameters.project_id ?? null, tab:null, ...options,
      request:{id, action, parameters}};
    const response = unframe(await run({args:frame(args)}));
    if (response.id !== id || response.action !== action || response.scope !== args.scope)
      throw Error('Unexpected response identity');
    return response;
  }
  return {request, context, stop:() => {stopped = true;}};
}
