import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'runtime', write: false });
const source = 'ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n'.repeat(3);
const parameters = {
  mode: 'model_import', kind: 'model3d', libraryUuid: 'personal', plan_id: 'a'.repeat(32),
  filename: 'fixture.step', name: 'Fixture_model', base64: Buffer.from(source).toString('base64'),
};

async function run(createResult) {
  let receiver;
  const sent = [], calls = [];
  const eda = {
    sys_Storage: { getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'fixture' }; },
      async setExtensionUserConfig() { return true; } },
    sys_Timer: { setTimeoutTimer() { return true; }, clearTimeoutTimer() { return true; },
      setIntervalTimer() { return true; }, clearIntervalTimer() { return true; } },
    sys_WebSocket: { register(id, url, receive, opened) { receiver = receive; opened?.(); },
      send(id, message) { sent.push(JSON.parse(message)); }, close() {} },
    sys_Environment: { getEditorCurrentVersion() { return '3.2.149.88089769'; } },
    dmt_SelectControl: { async getCurrentDocumentInfo() { return { uuid: 'sheet', tabId: 'sheet@project',
      parentProjectUuid: 'project', documentType: 1 }; } },
    lib_LibrariesList: { async getPersonalLibraryUuid() { return 'personal'; } },
    lib_3DModel: {
      async search() { return []; },
      async create(libraryUuid, file, classification, unit) {
        calls.push({ libraryUuid, file, classification, unit });
        return createResult;
      },
    },
  };
  const context = vm.createContext({ eda, File, Blob, Uint8Array, atob });
  vm.runInContext(built.outputFiles[0].text, context);
  context.runtime.activate();
  for (let i = 0; i < 40; i++) await Promise.resolve();
  await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });
  await receiver({ data: JSON.stringify({ type: 'execute', id: 'import', action: 'library.operation', parameters }) });
  const result = sent.find(value => value.type === 'result' && value.id === 'import');
  assert(result);
  context.runtime.deactivate();
  return { result, calls };
}

{
  const { result, calls } = await run(['new-model']);
  assert.equal(result.ok, true, result.error);
  assert.deepEqual(result.result, { uuid: 'new-model', libraryUuid: 'personal', kind: 'model3d' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].libraryUuid, 'personal');
  assert(calls[0].file instanceof File, 'Native create must receive the actual File');
  assert.equal(calls[0].file.name, parameters.filename);
  assert.equal(await calls[0].file.text(), source);
  assert.deepEqual(Array.from(calls[0].classification), []);
  assert.equal(calls[0].unit, 'mm');
}
{
  const { result, calls } = await run(undefined);
  assert.equal(result.ok, false);
  assert.match(result.error, /no unique identity/);
  assert.equal(calls.length, 1, 'Uncertain native import must not be repeated');
}
console.log('PASS: native 3D import receives the STEP File bytes and rejects uncertain results without retry.');
