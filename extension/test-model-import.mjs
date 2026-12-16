import {commandHost} from './test-host.mjs';
import assert from 'node:assert/strict';

const source = 'ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n'.repeat(3);
const parameters = {
  mode: 'model_import', kind: 'model3d', libraryUuid: 'personal', plan_id: 'a'.repeat(32),
  filename: 'fixture.step', name: 'Fixture_model', base64: Buffer.from(source).toString('base64'),
};

async function run(createResult) {
  const calls = [];
  const eda = {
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
  const {request} = commandHost(eda);
  const result = await request('library.operation', parameters);
  assert(result);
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
