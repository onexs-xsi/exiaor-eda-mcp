import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'runtime', write: false });
const clone = value => JSON.parse(JSON.stringify(value));
const plan = 'a'.repeat(32);
async function fixture(options = {}) {
  const assets = new Map(), calls = [], mutations = [], sent = [];
  const key = (kind, uuid, library) => `${kind}:${library}:${uuid}`;
  for (const kind of ['symbol', 'footprint', 'device']) assets.set(key(kind, 'source', 'system'), {
    uuid: 'source', libraryUuid: 'system', name: 'Original', description: 'Original source metadata',
  });
  let receiver, request = 0;
  const eda = {
    sys_Storage: { getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'fixture' }; }, async setExtensionUserConfig() { return true; } },
    sys_Timer: { setTimeoutTimer() { return true; }, clearTimeoutTimer() { return true; }, setIntervalTimer() { return true; }, clearIntervalTimer() { return true; } },
    sys_WebSocket: { register(id, url, receive, opened) { receiver = receive; opened?.(); }, send(id, text) { sent.push(JSON.parse(text)); }, close() {} },
    sys_Environment: { getEditorCurrentVersion() { return '3.2.149.88089769'; } },
    dmt_SelectControl: { async getCurrentDocumentInfo() { return { uuid: 'sheet', tabId: 'sheet@project', parentProjectUuid: 'project', documentType: 1 }; } },
    lib_LibrariesList: { async getPersonalLibraryUuid() { calls.push(['personal']); return 'personal'; } },
  };
  for (const kind of ['symbol', 'footprint', 'device']) {
    const title = kind[0].toUpperCase() + kind.slice(1);
    eda[`lib_${title}`] = {
      async get(uuid, library) { calls.push(['get', kind, uuid, library]); return options.sourceMismatch ? { uuid, libraryUuid: 'other' } : clone(assets.get(key(kind, uuid, library)) ?? {}); },
      async copy(uuid, library, target, classification, name) {
        mutations.push(['copy', kind, uuid, library, target, clone(classification), name]);
        const result = options.invalidResult ? options.copyResult : 'new-copy';
        if (typeof result === 'string' && result) assets.set(key(kind, result, target), { uuid: result, libraryUuid: target, name, description: 'Original source metadata' });
        return result;
      },
      async modify(uuid, library, name, property, description, classification) {
        mutations.push(['mark', kind, uuid, library, name, clone(property), description]);
        if (options.markAccepted === false) return false;
        assert.equal(name, undefined); assert.equal(classification, undefined);
        assert.deepEqual(clone(property), {}, 'copy_mark must preserve existing properties with the native empty patch');
        assets.get(key(kind, uuid, library)).description = description; return true;
      },
    };
  }
  const context = vm.createContext({ eda }); vm.runInContext(built.outputFiles[0].text, context);
  context.runtime.activate(); for (let i = 0; i < 40; i++) await Promise.resolve();
  await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });
  return {
    assets, calls, mutations, stop: () => context.runtime.deactivate(),
    async run(parameters) {
      const id = `copy-${++request}`;
      await receiver({ data: JSON.stringify({ type: 'execute', id, action: 'library.operation', parameters }) });
      const result = sent.find(value => value.type === 'result' && value.id === id); assert(result); return result;
    },
  };
}
const input = kind => ({ mode: 'copy', kind, libraryUuid: 'personal', copy_from: { uuid: 'source', libraryUuid: 'system' },
  name: 'Copied native asset', classification: { primaryClassificationUuid: 'primary', secondaryClassificationUuid: 'secondary' }, plan_id: plan });

for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), original = clone(f.assets.get(`${kind}:system:source`));
  const copied = await f.run(input(kind)); assert.equal(copied.ok, true, copied.error);
  assert.deepEqual(clone(copied.result), { kind, uuid: 'new-copy', libraryUuid: 'personal' });
  assert.deepEqual(f.mutations[0], ['copy', kind, 'source', 'system', 'personal', input(kind).classification, 'Copied native asset']);
  const description = `OTool plan ${plan}; source: Original native library export`;
  const marked = await f.run({ mode: 'copy_mark', ...copied.result, plan_id: plan, description });
  assert.equal(marked.ok, true, marked.error);
  assert.deepEqual(f.mutations[1], ['mark', kind, 'new-copy', 'personal', undefined, {}, description]);
  assert.deepEqual(f.assets.get(`${kind}:system:source`), original, 'Never modify the source asset');
  assert.equal(f.mutations.length, 2); f.stop();
}
console.log('PASS: symbol/footprint copies use exact public signatures, target only personal library, and mark only the new target metadata.');

for (const patch of [{ kind: 'device' }, { libraryUuid: 'team' }, { copy_from: null }, { copy_from: { uuid: 'source' } },
  { copy_from: { uuid: 'source', libraryUuid: 'system', extra: 'forbidden' } }, { copy_from: { uuid: '', libraryUuid: 'system' } },
  { plan_id: 'invalid' }, { name: '' }, { name: 'x'.repeat(121) }, { classification: false }, { classification: {} },
  { classification: ['one', 'two', 'three'] }, { classification: { primaryClassificationUuid: 'p', libraryUuid: 'other' } },
  { classification: { primaryClassificationUuid: 'p', libraryType: '3' } }]) {
  const f = await fixture(), result = await f.run({ ...input('symbol'), ...patch });
  assert.equal(result.ok, false, JSON.stringify(patch)); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture({ sourceMismatch: true }), result = await f.run(input('symbol'));
  assert.equal(result.ok, false); assert.match(result.error, /source identity/); assert.equal(f.mutations.length, 0); f.stop();
}
for (const copyResult of [null, undefined, false, '', 'x'.repeat(129), 'bad identity']) {
  const f = await fixture({ invalidResult: true, copyResult }), result = await f.run(input('footprint'));
  assert.equal(result.ok, false); assert.match(result.error, /target identity/);
  assert.equal(f.mutations.length, 1, 'Uncertain native copy must never be replayed'); f.stop();
}
console.log('PASS: device copies, invalid scope/reference/classification/name and unconfirmed copy identities fail without mutation replay.');

for (const patch of [{ uuid: 'source', libraryUuid: 'system' }, { plan_id: 'b'.repeat(31) },
  { description: 'Unrelated description' }, { description: `OTool plan ${plan}; source: ` + 'x'.repeat(256) }]) {
  const f = await fixture(), copied = await f.run(input('symbol'));
  const result = await f.run({ mode: 'copy_mark', ...copied.result, plan_id: plan, description: `OTool plan ${plan}; source: Fixture`, ...patch });
  assert.equal(result.ok, false); assert.equal(f.mutations.length, 1); f.stop();
}
{
  const f = await fixture({ markAccepted: false }), copied = await f.run(input('footprint'));
  const result = await f.run({ mode: 'copy_mark', ...copied.result, plan_id: plan, description: `OTool plan ${plan}; source: Fixture` });
  assert.equal(result.ok, false); assert.match(result.error, /did not confirm/); assert.equal(f.mutations.length, 2); f.stop();
}
console.log('PASS: copy marker writes require target ownership and exact bounded plan provenance; uncertain metadata writes are never repeated.');
