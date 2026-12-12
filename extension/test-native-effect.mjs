import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'runtime', write: false });
const marker = 'OTOOL_NATIVE_EFFECT_V1=';
async function run(options = {}) {
  const path = options.path ?? 'sch_PrimitiveComponent.create';
  const [owner, method] = path.split('.');
  const expected = options.expected ?? 'page-p1';
  const state = { calls: 0, current: { uuid: expected, tabId: 'original-tab', documentType: path.startsWith('pcb_') ? 3 : 1, parentProjectUuid: 'project' } };
  const sent = []; let receiver;
  const eda = {
    sys_Storage: { getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'fixture' }; }, async setExtensionUserConfig() { return true; } },
    sys_Timer: { setTimeoutTimer() { return true; }, clearTimeoutTimer() { return true; }, setIntervalTimer() { return true; }, clearIntervalTimer() { return true; } },
    sys_WebSocket: { register(id, url, receive, opened) { receiver = receive; opened?.(); }, send(id, text) { sent.push(JSON.parse(text)); }, close() {} },
    sys_Environment: { getEditorCurrentVersion() { return '3.2.149.88089769'; } },
    dmt_SelectControl: { async getCurrentDocumentInfo() {
      if (state.calls && options.observationFails) throw new Error('Current document is unavailable');
      return { ...state.current };
    } },
    [owner]: { async [method]() {
      state.calls++;
      await Promise.resolve();
      if (options.changeFocus !== false) state.current.uuid = options.observed ?? 'page-p3';
      if (options.result !== undefined) return options.result;
      return { getState_PrimitiveId() { return 'native-created-id'; }, getState_PrimitiveType() { return 'Component'; } };
    } },
  };
  const context = vm.createContext({ eda }); vm.runInContext(built.outputFiles[0].text, context);
  context.runtime.activate(); for (let i = 0; i < 40; i++) await Promise.resolve();
  await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });
  await receiver({ data: JSON.stringify({ type: 'execute', id: 'audit', action: 'api.call',
    parameters: { path, document_id: expected, args: [] } }) });
  const response = sent.find(value => value.type === 'result' && value.id === 'audit');
  assert(response); assert.equal(state.calls, 1, 'Neither writes nor reads are replayed to recover an effect');
  context.runtime.deactivate(); return response;
}

for (const path of ['sch_PrimitiveComponent.create', 'pcb_PrimitiveComponent.create', 'sch_PrimitiveRectangle.create', 'pcb_PrimitivePad.create']) {
  const result = await run({ path });
  assert.equal(result.ok, false); assert.match(result.error, /Target document is no longer active/);
  const last = result.error.split('\n').at(-1); assert(last.startsWith(marker));
  assert.deepEqual(JSON.parse(last.slice(marker.length)), {
    primitive_id: 'native-created-id', api_path: path, expected_document_id: 'page-p1', observed_document_id: 'page-p3',
  });
  assert(!result.error.includes('actual_document_id'));
}
{
  const result = await run({ observationFails: true });
  const effect = JSON.parse(result.error.split('\n').at(-1).slice(marker.length));
  assert.equal(effect.observed_document_id, null); assert.equal(effect.primitive_id, 'native-created-id');
}
console.log('PASS: post-create scope errors retain bounded native identity audit data without claiming the actual creation page or replaying writes.');

for (const options of [
  { path: 'sch_PrimitiveComponent.get' },
  { path: 'pcb_PrimitiveComponent.get' },
  { path: 'sch_PrimitiveComponent.createNetPort' },
  { result: {} }, { result: null }, { result: { PrimitiveId: '' } },
  { result: { PrimitiveId: 'x'.repeat(129) } }, { result: { PrimitiveId: ['invalid'] } },
  { result: { PrimitiveId: 'invalid\nid' } }, { expected: 'x'.repeat(129) },
]) {
  const result = await run(options);
  assert.equal(result.ok, false); assert(!result.error.includes(marker), JSON.stringify(options));
}
{
  const result = await run({ changeFocus: false });
  assert.equal(result.ok, true); assert.equal(result.result.PrimitiveId, 'native-created-id');
}
console.log('PASS: read errors, unsupported create methods, missing/invalid IDs and successful writes never fabricate uncertain native effects.');
