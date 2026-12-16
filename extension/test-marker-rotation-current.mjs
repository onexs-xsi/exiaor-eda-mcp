import vm from 'node:vm';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
import { build } from 'esbuild';

const built = await build({
  absWorkingDir: fileURLToPath(new URL('.', import.meta.url)),
  entryPoints: ['src/runtime/schematic-mutations.ts'],
  bundle: true,
  format: 'iife',
  globalName: 'schematicMutations',
  write: false,
});

async function scenario(type, defect) {
  const state = {
    ComponentType: type, Component: { uuid: 'marker', libraryUuid: 'library' }, Symbol: { uuid: 'symbol', libraryUuid: 'library' }, Footprint: null,
    SubPartName: 'unit', Designator: null, Name: 'NET_A', UniqueId: null, Manufacturer: null, ManufacturerId: null, Supplier: null, SupplierId: null,
    OtherProperty: {}, AddIntoBom: true, AddIntoPcb: true, Net: 'NET_A', X: 10, Y: 20, Rotation: 0, Mirror: false,
  };
  let done = 0, repairs = 0;
  const object = {
    getState_PrimitiveId: () => 'marker-id',
    toAsync: () => {
      const pending = { done: async () => { done++; state.Net = ''; if (defect === 'identity') state.Symbol = { uuid: 'wrong' }; } };
      for (const k of Object.keys(state)) pending['setState_' + k] = value => { if (defect !== 'ignored' || k !== 'Rotation') state[k] = value; };
      return pending;
    },
  };
  for (const k of Object.keys(state)) { object['getState_' + k] = () => state[k]; object['setState_' + k] = v => { state[k] = v; }; }
  const name = { getState_Key: () => 'Name', getState_Value: () => state.Net, getState_PrimitiveId: () => 'name-id', getState_ParentPrimitiveId: () => 'marker-id' };
  const pin = Object.fromEntries(Object.entries({ X: 10, Y: 20, PinNumber: '1', PinName: '', PinLength: 0, PinShape: 'line', NoConnected: false })
    .map(([k, v]) => ['getState_' + k, () => defect === 'anchor' && done && k === 'X' ? 11 : v]));
  const host = {
    sch_PrimitiveComponent: { get: async () => object, getAllPinsByPrimitiveId: async () => [pin] },
    sch_PrimitiveAttribute: { getAll: async () => [name], get: async () => name, modify: async (_, p) => { repairs++; state.Net = p.value; } },
  };
  const ctx = {
    host,
    isRunning: () => true,
    getGeneration: () => 1,
    decode: x => x,
    encode: async x => structuredClone(x),
    currentDocument: async () => ({ id: 'sheet' }),
  };
  const sandbox = { eda: host, structuredClone };
  vm.runInNewContext(built.outputFiles[0].text, sandbox);
  let error = null;
  try { await sandbox.schematicMutations.preservingNetPortGeometry(ctx, { primitive_id: 'marker-id', pose: { rotation: 270 } }, type); }
  catch (e) { error = e; }
  assert.equal(done, 1, 'one geometry commit only');
  return { state, done, repairs, error };
}

for (const type of ['netport', 'netflag']) {
  const r = await scenario(type);
  assert.equal(r.error, null);
  assert.equal(r.state.Rotation, 270);
  assert.equal(r.state.Net, 'NET_A');
  assert.equal(r.repairs, 1);
  for (const defect of ['ignored', 'identity', 'anchor']) {
    assert.ok((await scenario(type, defect)).error, defect + ' must fail after one commit');
  }
}
console.log('PASS: 8 real extension marker-adapter scenarios, including Name/Net preservation, ignored setter, identity drift and pin anchor drift.');
