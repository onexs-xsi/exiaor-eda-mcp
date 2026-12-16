// Exercise the shipped command boundary in a separate renderer for each fixture.
import {randomUUID} from 'node:crypto';
import vm from 'node:vm';
import {cliBundle} from './cli-bundle.mjs';

const {body} = await cliBundle();
const adapter = new vm.Script('(async (__CLI__) => {' + Buffer.from(body).toString() + '\n})');
const clone = value => JSON.parse(JSON.stringify(value));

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
    const response = clone(await run({args:clone(args)}));
    if (response.id !== id || response.action !== action || response.scope !== args.scope)
      throw Error('Unexpected response identity');
    return response;
  }
  return {request, context, stop:() => {stopped = true;}};
}
