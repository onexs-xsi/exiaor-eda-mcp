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
