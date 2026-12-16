import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {randomUUID} from 'node:crypto';

const js = execFileSync(process.execPath, [fileURLToPath(new URL('./build-cli.mjs', import.meta.url))], {encoding:'utf8'});
const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
const run = new AsyncFunction('eda', '__CLI__', js);
let reads = 0;
const current = {uuid:'page', tabId:'tab', documentType:1, parentProjectUuid:'project'};
const eda = {
  dmt_SelectControl: {getCurrentDocumentInfo: async () => current},
  sch_SelectControl: {getAllSelectedPrimitives_PrimitiveId: async () => { reads++; return ['part']; }},
};
const input = () => ({args: {
  scope:'a'.repeat(64), version:'test', project:'project', tab:'tab',
  request:{ id:randomUUID().replaceAll('-', ''), action:'api.call',
    parameters:{document_id:'page', path:'sch_SelectControl.getAllSelectedPrimitives_PrimitiveId', args:[]} },
}});
const first = input();
const outcome = await run(eda, first);
assert.equal(outcome.ok, true, outcome.error);
assert.deepEqual(outcome.result, ['part']);
assert.equal(outcome.document.id, 'page');
await assert.rejects(run(eda, first), /Duplicate/);
for (const key of ['tabId', 'uuid', 'parentProjectUuid']) {
  const previous = current[key];
  current[key] = 'other';
  const refused = await run(eda, input());
  assert.equal(refused.ok, false);
  assert.match(refused.error, /Active tab changed/);
  current[key] = previous;
}
const invalid = input();
invalid.args.request.action = 'arbitrary.js';
await assert.rejects(run(eda, invalid), /Invalid native action/);
assert.equal(reads, 1);
console.log('CLI adapter OK: guarded selection, identity checks, replay and unknown action rejection.');

const selection = async (action, params = {}) => {
  const item = input();
  item.args.request.action = action;
  item.args.request.parameters = { project_id: 'project', document_id: 'page', ...params };
  const reply = await run(eda, item);
  assert.equal(reply.ok, true, reply.error);
  return reply.result;
};
let selected = ['part'], dispatched = 0;
const controls = {
  getAllSelectedPrimitives_PrimitiveId: async () => selected,
  getAllSelectedPrimitives: async () => selected.map(id => ({
    getState_PrimitiveId: () => id, getState_Designator: () => 'C1',
  })),
  getCurrentMousePosition: async () => ({x:30, y:-15}),
  doSelectPrimitives: async ids => { dispatched++; selected = [...new Set([...selected, ...ids])]; return true; },
  clearSelected: async () => { dispatched++; selected = []; return true; },
};
eda.pcb_SelectControl = eda.sch_SelectControl = controls;
eda.pcb_Primitive = eda.sch_Primitive = {
  getPrimitivesByPrimitiveId: async ids => ids.filter(id => id !== 'missing').map(id => ({getState_PrimitiveId: () => id})),
};
eda.dmt_EditorControl = {zoomToSelectedPrimitives: async tab => tab === 'tab'};
for (const type of [1, 3]) {
  current.documentType = type;
  selected = ['part'];
  const read = await selection('selection.read', {details:true, mouse:true});
  assert.deepEqual(read.primitive_ids, ['part']);
  assert.equal(read.items[0].Designator, 'C1');
  assert.equal(read.mouse.y, -15);
  const count = dispatched;
  const changed = await selection('selection.set', {primitive_ids:['p'], expected_primitive_ids:[]});
  assert.equal(changed.state, 'blocked');
  const unknown = await selection('selection.set', {primitive_ids:['missing'], expected_primitive_ids:['part']});
  assert.equal(unknown.reason, 'unknown_primitive');
  assert.equal(dispatched, count);
  const set = await selection('selection.set', {primitive_ids:['p'], expected_primitive_ids:['part'], zoom:true});
  assert.equal(set.selected_verified && set.zoomed, true);
  assert.deepEqual((await selection('selection.set', {primitive_ids:[], expected_primitive_ids:['p']})).primitive_ids, []);
}
console.log('Selection OK: active tab, expected IDs, pointer, replace, zoom and clear.');

current.documentType = 1;
eda.sys_Environment = {getEditorCurrentVersion: () => '4.1.128'};
eda.sch_PrimitiveComponent = {
  async getAll() { const values = [{id:'one'}]; return values; },
  async getPlaceholder() { return []; },
};
eda.dmt_Project = {getCurrentProjectInfo: async () => ({uuid:'project', friendlyName:'Test', data:[]})};
eda.dmt_EditorControl.getSplitScreenTree = async () => ({id:'main', tabs:[{...current, title:'Test'}]});
const probe = await selection('api.capabilities', {
  paths:['sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.getPlaceholder', 'sch_PrimitiveComponent.missing'],
});
assert.equal(probe.runtime_version, 'test');
assert.equal(probe.methods[0].available, true);
assert.equal(probe.methods[1].implementation, 'placeholder');
assert.equal(probe.methods[2].available, false);
const listing = await selection('documents.list', {include_projects:false});
assert.equal(listing.current.id, 'page');
assert.equal(listing.tabs.length, 1);
console.log('Discovery OK: native capabilities and visible project tabs.');
