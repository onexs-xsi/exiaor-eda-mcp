import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'runtime', write: false });
const drain = async () => { for (let i = 0; i < 100; i++) await Promise.resolve(); };
const clone = value => JSON.parse(JSON.stringify(value));
const identity = (kind, libraryUuid, uuid) => `${kind}:${libraryUuid}:${uuid}`;
const command = (kind = 'symbol') => ({ path: kind === 'symbol' ? 'sch_PrimitivePin.create' : 'pcb_PrimitivePad.create', args: [1, 2] });
class NativePrimitive {
  constructor(id) { this.id = id; }
  getState_PrimitiveId() { if (this.id === null) throw new Error('Object has no initialized primitive ID'); return this.id; }
}
const nativeRecord = (type, id, ticket, props) => JSON.stringify({ type, id, ticket }) + '||' + JSON.stringify(props) + '|';
function symbolSource(uuid) {
  return [nativeRecord('DOCHEAD', 'document', 1, { uuid, docType: 'SYMBOL' }),
    nativeRecord('PART', 'part-A', 2, { name: 'A' }),
    nativeRecord('PIN', 'pin-1', 3, { partId: 'part-A', x: -40, y: 0, rotation: 0 }),
    nativeRecord('ATTR', 'pin-1-number', 4, { parentId: 'pin-1', key: 'Pin Number', value: '1' }),
    nativeRecord('PIN', 'pin-2', 5, { partId: 'part-A', x: 40, y: 0, rotation: 180 }),
    nativeRecord('ATTR', 'pin-2-number', 6, { parentId: 'pin-2', key: 'Pin Number', value: '2' }),
    nativeRecord('ATTR', 'description', 20, { value: 'literal || inside payload | and \\"quoted\\" text', extra: { nested: 'keep this' } }),
    '',
  ].join('\r\n');
}
function decodeNativeRecord(line) {
  const split = line.indexOf('||');
  return { header: JSON.parse(line.slice(0, split)), props: JSON.parse(line.slice(split + 2).trim().replace(/\|$/, '')) };
}
// Bounded independent record grammar from the installed V3 Eae/parseFull:
// separator is pipe + LF; the last record extends to EOF, with no lone pipe.
// Unlike decodeNativeRecord, this deliberately does not trim a terminal pipe.
function parseNativeSourceGrammar(source) {
  const records = [];
  let offset = 0;
  while (offset < source.length) {
    const boundary = source.indexOf('|\n', offset), end = boundary < 0 ? source.length : boundary;
    const raw = source.slice(offset, end);
    if (raw) {
      const split = raw.indexOf('||');
      assert(split > 0, 'Missing native header/payload delimiter');
      records.push({ header: JSON.parse(raw.slice(0, split)), props: JSON.parse(raw.slice(split + 2)), raw });
    }
    offset = end + 2;
  }
  return records;
}

async function fixture() {
  const initial = { uuid: 'sheet', tabId: 'project-tab', documentType: 1, parentProjectUuid: 'project' };
  const state = { current: { ...initial }, next: 0, openFocus: true, getOverride: null, afterMutation: null,
    sourceHook: null, readHook: null, saveAccepted: true, createResult: undefined, source: 'LIBRARY-SOURCE fixture',
    hostVersion: '3.2.149.88089769', projectDirty: undefined, extraTabs: [], treeOverride: undefined,
    closeAccepted: true, closeKeepsTab: false, closeDelayReads: 0, closingTab: null, nullCurrentReads: 0,
    primitiveResult: undefined, pinNumbers: ['1'], pinModels: null, orientHook: null, pinWrappers: [],
    getResultExplicit: false, getResult: undefined, getError: null, deleteAccepted: true, deleteError: null,
    currentProjectUuid: 'project', activateAccepted: true, searchHook: null, deviceCreateHook: null,
    personalLibrary: 'personal', libraries: [{ uuid: 'personal', name: 'My Library' }], librariesError: null };
  const calls = [], mutations = [], sent = [], assets = new Map(), tabs = new Map(), timers = new Map(), classifications = new Map();
  let receiver, count = 0;
  function add(kind, libraryUuid, uuid) {
    const value = { uuid, libraryUuid, name: `${kind} ${uuid}`, classification: [] };
    assets.set(identity(kind, libraryUuid, uuid), value); return value;
  }
  function openTab(kind, libraryUuid, uuid) {
    const tab = `opaque-editor-${libraryUuid}-${kind}-${++state.next}`;
    const current = { uuid, libraryUuid, parentLibraryUuid: libraryUuid, tabId: tab, documentType: kind === 'symbol' ? 2 : 4 };
    tabs.set(tab, current); if (state.openFocus) state.current = { ...current }; return tab;
  }
  class EditablePin extends NativePrimitive {
    constructor(row) { super(row.PrimitiveId); this.snapshot = clone(row); this.asynchronous = false; this.pending = undefined; state.pinWrappers.push(this); }
    getState_PinNumber() { return this.snapshot.PinNumber; }
    getState_PinName() { return this.snapshot.PinName; }
    getState_pinType() { return this.snapshot.pinType; }
    getState_X() { return this.snapshot.X; }
    getState_Y() { return this.snapshot.Y; }
    getState_PinLength() { return this.snapshot.PinLength; }
    getState_Rotation() { return this.snapshot.Rotation; }
    getState_PinShape() { return this.snapshot.PinShape; }
    getState_PinColor() { return this.snapshot.PinColor; }
    getState_OtherProperty() { return this.snapshot.OtherProperty; }
    toAsync() { this.asynchronous = true; return this; }
    setState_Rotation(value) { assert.equal(this.asynchronous, true, 'Use the fresh asynchronous wrapper'); this.pending = value; return this; }
    async done() {
      assert.equal(this.asynchronous, true); assert.notEqual(this.pending, undefined);
      const row = state.pinModels.find(pin => pin.PrimitiveId === this.id); assert(row);
      mutations.push(['orient', this.id, this.pending]); row.Rotation = this.pending;
      state.orientHook?.(row); state.afterMutation?.(); return this;
    }
  }
  add('symbol', 'personal', 'existing-symbol'); add('footprint', 'personal', 'existing-footprint');
  const eda = {
    sys_Storage: { getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'fixture' }; }, async setExtensionUserConfig() { return true; } },
    sys_Timer: { setTimeoutTimer(id, ms, fn) { timers.set(id, fn); if (ms === 100) queueMicrotask(() => { timers.delete(id); fn(); }); return true; },
      clearTimeoutTimer: id => timers.delete(id), setIntervalTimer() {}, clearIntervalTimer() {} },
    sys_WebSocket: { register(id, url, receive, open) { receiver = receive; open?.(); }, send(id, payload) { sent.push(JSON.parse(payload)); }, close() {} },
    sys_Environment: { getEditorCurrentVersion() { return state.hostVersion; } },
    dmt_SelectControl: { async getCurrentDocumentInfo() {
      if (state.current === null) { state.nullCurrentReads++; throw new Error('Host current document is transitional null'); }
      return { ...state.current };
    } },
    dmt_Project: { async getCurrentProjectInfo() { calls.push(['current-project']); return { uuid: state.currentProjectUuid }; } },
    dmt_EditorControl: { async activateDocument(tab) { calls.push(['activate', tab]); const target = tab === initial.tabId ? initial : tabs.get(tab); if (!target || !state.activateAccepted) return false; state.current = { ...target }; return true; },
      async openLibraryDocument(libraryUuid, type, uuid) {
        calls.push(['open-library', libraryUuid, type, uuid]); assert.equal(type, '4');
        return openTab('footprint', libraryUuid, uuid);
      },
      async getSplitScreenTree() {
        calls.push(['tree']);
        if (state.closingTab && !state.closeKeepsTab && state.closeDelayReads-- <= 0) {
          tabs.delete(state.closingTab); state.closingTab = null;
        }
        return state.treeOverride ?? { children: [
          { tabs: [{ tabId: 'home', data: { doctype: -1 } }, { tabId: initial.tabId, data: { doctype: 1 }, isUnSaved: state.projectDirty }] },
          { children: [{ tabs: [...tabs.values()].map(tab => ({ ...tab, data: { doctype: tab.documentType }, isUnSaved: tab.isUnSaved ?? true })) },
            { tabs: state.extraTabs }] },
        ] };
      },
      async closeDocument(tab) {
        calls.push(['close', tab]);
        if (state.closeAccepted) { state.closingTab = tab; state.current = null; }
        return state.closeAccepted;
      } },
    sch_Document: { async save() { mutations.push(['save-all', state.current.tabId]); state.afterMutation?.(); return state.saveAccepted; } },
    lib_LibrariesList: {
      async getPersonalLibraryUuid() { calls.push(['personal-library']); if (state.librariesError) throw state.librariesError; return state.personalLibrary; },
      async getAllLibrariesList() { calls.push(['all-libraries']); if (state.librariesError) throw state.librariesError; return clone(state.libraries); },
    },
    lib_Classification: {
      async getIndexByName(libraryUuid, type, primary, secondary) {
        calls.push(['classification-get', libraryUuid, type, primary, secondary]);
        const exact = classifications.get(JSON.stringify([libraryUuid, type, primary, secondary]));
        if (exact || secondary === undefined) return exact;
        const parent = classifications.get(JSON.stringify([libraryUuid, type, primary, undefined]));
        return parent ? { ...parent, secondaryClassificationUuid: null, libraryUuid, libraryType: type } : undefined;
      },
      async createPrimary(libraryUuid, type, name) {
        calls.push(['classification-primary', libraryUuid, type, name]);
        const value = { primaryClassificationUuid: `primary-${++state.next}` };
        classifications.set(JSON.stringify([libraryUuid, type, name, undefined]), value); return value;
      },
      async createSecondary(libraryUuid, type, primaryUuid, name) {
        calls.push(['classification-secondary', libraryUuid, type, primaryUuid, name]);
        const primary = [...classifications.entries()].find(([key, value]) => value.primaryClassificationUuid === primaryUuid && !value.secondaryClassificationUuid);
        assert(primary, 'Secondary classification must refer to a real primary');
        const value = { primaryClassificationUuid: primaryUuid, secondaryClassificationUuid: `secondary-${++state.next}` };
        classifications.set(JSON.stringify([libraryUuid, type, JSON.parse(primary[0])[2], name]), value); return value;
      },
    },
    sys_FileManager: { async getDocumentSource() { calls.push(['source']); const source = state.source; state.sourceHook?.(); return source; } },
  };
  for (const kind of ['symbol', 'footprint', 'device']) {
    const title = kind[0].toUpperCase() + kind.slice(1);
    eda[`lib_${title}`] = {
      async get(uuid, libraryUuid) {
        calls.push(['get', kind, uuid, libraryUuid]); if (state.getError) throw state.getError;
        if (state.getResultExplicit) return state.getResult == null ? state.getResult : clone(state.getResult);
        return clone(state.getOverride ?? assets.get(identity(kind, libraryUuid, uuid)) ?? {});
      },
      async delete(uuid, libraryUuid) {
        calls.push(['delete', kind, uuid, libraryUuid]); mutations.push(['delete', kind, uuid, libraryUuid]);
        if (state.deleteError) throw state.deleteError;
        if (state.deleteAccepted === true) assets.delete(identity(kind, libraryUuid, uuid));
        return state.deleteAccepted;
      },
      async create(libraryUuid, name, classification, ...rest) {
        calls.push(['create', kind, libraryUuid, name, classification, ...rest]);
        const uuid = state.createResult === undefined ? `new-${kind}-${++state.next}` : state.createResult;
        if (uuid) {
          const value = add(kind, libraryUuid, uuid); value.name = name; value.classification = clone(classification);
          if (kind === 'device') {
            value.association = clone(rest[0]); value.description = rest[1]; value.property = rest[2];
            await state.deviceCreateHook?.(value);
          }
        }
        return uuid;
      },
      async modify(uuid, libraryUuid, name, property, description, classification) {
        calls.push(['modify', kind, uuid, libraryUuid, name, property, description, classification]);
        const value = assets.get(identity(kind, libraryUuid, uuid)); assert(value);
        if (name !== undefined) value.name = name;
        if (description !== undefined) {
          // V3 Symbol.modify destructures its fourth argument without a default.
          assert.deepEqual(clone(property), {}, 'copy_mark must supply an empty property object');
          value.description = description;
        }
        if (description === undefined && property !== undefined) value.classification = clone(property);
        return true;
      },
      async search(...args) {
        calls.push(['search', kind, ...args]); if (state.searchHook) return state.searchHook(kind, args);
        const values = [...assets.entries()].filter(([key, value]) => key.startsWith(`${kind}:`) && value.libraryUuid === args[1]).map(([, value]) => value);
        const page = args.at(-1), limit = args.at(-2); return clone(values.slice((page - 1) * limit, page * limit));
      },
      async openInEditor(uuid, libraryUuid) {
        calls.push(['open', kind, uuid, libraryUuid]);
        // The host tab is opaque, distinct from the asset UUID, and unique per library.
        return openTab(kind, libraryUuid, uuid);
      },
      async getRenderImage(options) { calls.push(['render', kind, options]); return `fixture-render-${kind}`; },
      async updateDocumentSource(uuid, libraryUuid, source) { mutations.push(['save', kind, uuid, libraryUuid, source]);
        if (state.saveAccepted) state.source = source;
        state.afterMutation?.(); return state.saveAccepted; },
    };
    eda.sys_FileManager[`get${title}FileBy${title}Uuid`] = async (...args) => { calls.push(['export', kind, ...args]); return `fixture-${kind}-elibz`; };
  }
  for (const path of ['sch_PrimitivePin', 'sch_PrimitiveRectangle', 'pcb_PrimitivePad', 'pcb_PrimitiveLine']) {
    eda[path] = {
      async create(...args) { mutations.push([path, ...args]); state.afterMutation?.();
        return state.primitiveResult === undefined ? new NativePrimitive(`primitive-${mutations.length}`) : state.primitiveResult; },
      async getAll() { calls.push(['items', path]); state.readHook?.();
        return path === 'sch_PrimitivePin' ? state.pinModels ? state.pinModels.map(row => new EditablePin(row))
          : state.pinNumbers.map(number => ({ primitiveId: `${path}-${number}`, getState_PinNumber() { return number; } }))
          : [{ primitiveId: `${path}-existing` }]; },
    };
  }
  const context = vm.createContext({ eda }); vm.runInContext(built.outputFiles[0].text, context);
  context.runtime.activate(); await drain(); await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });
  async function execute(parameters, action = 'library.operation') {
    const id = `library-${++count}`;
    await receiver({ data: JSON.stringify({ type: 'execute', id, action, parameters }) });
    const result = sent.find(value => value.type === 'result' && value.id === id);
    assert(result, `Missing result for ${id}`); return result;
  }
  async function ok(parameters) { const response = await execute(parameters); assert.equal(response.ok, true, response.error); return response.result; }
  async function rejected(parameters, pattern) { const response = await execute(parameters); assert.equal(response.ok, false, JSON.stringify(response)); if (pattern) assert.match(response.error, pattern); return response; }
  async function create(kind = 'symbol', libraryUuid = 'personal') {
    return await ok({ mode: 'create', kind, libraryUuid, name: 'OTool isolated fixture', classification: ['Fixtures'] });
  }
  return { state, calls, mutations, assets, tabs, add, eda, execute, ok, rejected, create, stop: () => context.runtime.deactivate() };
}

// Read-only operations preserve focus and pass both library and asset identities.
{
  const f = await fixture(), target = { kind: 'symbol', libraryUuid: 'personal', uuid: 'existing-symbol' };
  const before = { ...f.state.current };
  const libraries = await f.ok({ mode: 'libraries' }); assert.equal(libraries.personal_library, 'personal');
  assert.equal((await f.ok({ mode: 'current' })).tabId, before.tabId);
  assert.equal((await f.ok({ mode: 'get', ...target })).uuid, target.uuid);
  await f.ok({ mode: 'search', kind: 'symbol', libraryUuid: 'personal', query: 'test', classification: ['Fixtures'], page: 2 });
  assert.equal(await f.ok({ mode: 'render', ...target }), 'fixture-render-symbol');
  assert.equal(await f.ok({ mode: 'export', ...target }), 'fixture-symbol-elibz');
  assert.deepEqual(f.calls.find(call => call[0] === 'export'), ['export', 'symbol', target.uuid, target.libraryUuid, 'elibz']);
  assert.deepEqual(clone(f.calls.find(call => call[0] === 'render')), ['render', 'symbol', { symbolUuid: target.uuid, libraryUuid: target.libraryUuid }]);
  assert.deepEqual(f.state.current, before); assert.equal(f.mutations.length, 0);
  await f.rejected({ mode: 'get', ...target, libraryUuid: 'other' }, /identity/i);
  await f.rejected({ mode: 'get', ...target, uuid: 'absent' }, /identity/i);
  f.state.getOverride = { uuid: target.uuid, libraryUuid: 'other' };
  const reads = f.calls.filter(call => ['export', 'render', 'open'].includes(call[0])).length;
  for (const mode of ['get', 'export', 'render', 'open']) await f.rejected({ mode, ...target }, /identity/i);
  assert.equal(f.calls.filter(call => ['export', 'render', 'open'].includes(call[0])).length, reads);
  f.stop();
}
console.log('PASS: read-only library discovery/get/search/render/export and exact library + asset identity checks.');

// Existing assets remain inspectable, while geometry and persistence are new-object-only.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = { kind, libraryUuid: 'personal', uuid: `existing-${kind}` };
  const opened = await f.ok({ mode: 'open', ...target });
  assert.notEqual(opened.tab_id, target.uuid); assert.equal(opened.current.tabId, opened.tab_id);
  const read = await f.ok({ mode: 'inspect', ...target });
  assert.equal(read.source, f.state.source); assert.equal(read.items.length, 1); assert.equal(read.graphics.length, 1);
  assert.equal(read.graphics[0].primitiveId, `${kind === 'symbol' ? 'sch_PrimitiveRectangle' : 'pcb_PrimitiveLine'}-existing`);
  await f.rejected({ mode: 'draw', ...target, commands: [command(kind)] }, /created/i);
  await f.rejected({ mode: 'save', ...target }, /newly created/i);
  assert.equal(f.mutations.length, 0);
  f.stop();
}
console.log('PASS: opaque returned editor tabs, symbol/footprint inspection, and no edits or saves to existing assets.');

// Each identity dimension is checked immediately before a geometry mutation.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind);
  await f.ok({ mode: 'open', ...target }); const active = { ...f.state.current };
  for (const patch of [{ uuid: 'different-asset' }, { tabId: 'another-tab' }, { documentType: kind === 'symbol' ? 4 : 2 }]) {
    f.state.current = { ...active, ...patch };
    await f.rejected({ mode: 'draw', ...target, commands: [command(kind)] }, /no longer active/i);
  }
  f.state.current = active;
  await f.rejected({ mode: 'draw', ...target, libraryUuid: 'other', commands: [command(kind)] }, /no longer active/i);
  // Even a same-UUID asset that exists and is opened in another library is not owned by this creation session.
  f.add(kind, 'other', target.uuid);
  await f.ok({ mode: 'open', ...target, libraryUuid: 'other' });
  await f.rejected({ mode: 'draw', ...target, libraryUuid: 'other', commands: [command(kind)] }, /created/i);
  assert.equal(f.mutations.length, 0);
  f.stop();
}
console.log('PASS: per-library creation ownership and active asset UUID, returned tab, and document type barriers.');

// Validate the complete batch before invoking any command, including later invalid entries.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind); await f.ok({ mode: 'open', ...target });
  const good = command(kind), wrongKind = command(kind === 'symbol' ? 'footprint' : 'symbol');
  for (const commands of [[], Array.from({ length: 65 }, () => good), [good, wrongKind],
    [good, { path: 'sys_FileManager.deleteFile', args: [] }], [good, { path: good.path, args: {} }],
    [good, { path: good.path, args: ['x'.repeat(4001)] }], [good, null]]) {
    await f.rejected({ mode: 'draw', ...target, commands });
    assert.equal(f.mutations.length, 0, 'Invalid complete batch must not leave partial geometry');
  }
  const second = { path: kind === 'symbol' ? 'sch_PrimitiveRectangle.create' : 'pcb_PrimitiveLine.create', args: [3, 4] };
  const result = await f.ok({ mode: 'draw', ...target, commands: [good, second] });
  assert.equal(result.created.length, 2); assert.deepEqual(f.mutations.map(value => value[0]), [good.path.split('.')[0], second.path.split('.')[0]]);
  const saved = await f.ok({ mode: 'save', ...target }); assert.equal(saved.accepted, true);
  assert.deepEqual(f.mutations.at(-1), kind === 'symbol' ? ['save-all', f.state.current.tabId] : ['save', kind, target.uuid, target.libraryUuid, f.state.source]);
  f.stop();
}
console.log('PASS: complete-batch allowlist/shape/size validation, supported geometry, and explicit-source saves.');

// A focus change during one command halts the remaining commands and any later save.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind); await f.ok({ mode: 'open', ...target });
  f.state.afterMutation = () => { f.state.current = { uuid: 'user-sheet', tabId: 'user-tab', documentType: 1 }; };
  await f.rejected({ mode: 'draw', ...target, commands: [command(kind), command(kind)] }, /no longer active/i);
  assert.equal(f.mutations.length, 1); await f.rejected({ mode: 'save', ...target }, /no longer active/i);
  assert.equal(f.mutations.length, 1); f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.sourceHook = () => { f.state.current.tabId = 'user-tab'; };
  await f.rejected({ mode: 'save', ...target }, /no longer active/i);
  assert.equal(f.mutations.length, 0, 'Source read must not authorize a save after focus changed');
  f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.readHook = () => { f.state.current.tabId = 'user-tab'; };
  await f.rejected({ mode: 'inspect', ...target }, /no longer active/i); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: focus changes during geometry, source reads, and inspections halt continuation without retries.');

// A host open result alone is insufficient; the returned tab must actually become active.
{
  const f = await fixture(), target = await f.create(); f.state.openFocus = false;
  await f.rejected({ mode: 'open', ...target }, /did not become ready/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
// Association validation must finish before lib_Device.create is invoked.
{
  const f = await fixture(), symbol = { uuid: 'existing-symbol', libraryUuid: 'personal' }, footprint = { uuid: 'existing-footprint', libraryUuid: 'personal' };
  const spec = { mode: 'create', kind: 'device', libraryUuid: 'personal', name: 'Test connector', classification: [], association: { symbol, footprint } };
  await f.rejected({ ...spec, association: { symbol: { ...symbol, libraryUuid: 'other' }, footprint } }, /association/i);
  assert.equal(f.calls.filter(call => call[0] === 'create').length, 0);
  const device = await f.ok(spec); assert.equal(device.kind, 'device');
  await f.rejected({ mode: 'draw', ...device, commands: [command()] }, /no geometry editor/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: editor readiness timeout and exact saved-asset associations before device creation.');

// Installed V3 implements symbol save as Save All: unrelated dirty tabs must block it.
for (const location of ['project', 'nested-library']) {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  if (location === 'project') f.state.projectDirty = true;
  else f.state.extraTabs = [{ tabId: 'user-library-tab', data: { doctype: 4 }, isUnSaved: true }];
  await f.rejected({ mode: 'save', ...target }, /Another document has unsaved changes/i);
  assert.equal(f.mutations.length, 0, 'Save All must not persist unrelated edits');
  f.stop();
}
// Missing isUnSaved has verified false semantics only on the inspected exact V3 release.
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.hostVersion = '3.2.150';
  await f.rejected({ mode: 'save', ...target }, /Cannot determine/i); assert.equal(f.mutations.length, 0);
  f.state.projectDirty = false;
  assert.equal((await f.ok({ mode: 'save', ...target })).accepted, true);
  assert.equal(f.mutations.length, 1); assert.equal(f.mutations[0][0], 'save-all');
  f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.projectDirty = null;
  await f.rejected({ mode: 'save', ...target }, /Cannot determine/i); assert.equal(f.mutations.length, 0);
  f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.treeOverride = { tabs: [{ tabId: 'unrelated', data: { doctype: 1 }, isUnSaved: false }] };
  await f.rejected({ mode: 'save', ...target }, /Target tab is missing/i); assert.equal(f.mutations.length, 0);
  f.stop();
}
// Failure acknowledgement is never promoted to a successful save or automatically replayed.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind); await f.ok({ mode: 'open', ...target }); f.state.saveAccepted = false;
  await f.rejected({ mode: 'save', ...target }, /did not confirm library persistence/i);
  assert.equal(f.mutations.length, 1); f.stop();
}
console.log('PASS: Save All rejects other dirty/unknown tabs, exact V3 missing-state exception, target presence, and persistence failure.');

// Real 3.2.149 uses numeric dirty flags as well as booleans; keep that compatibility version-scoped.
{
  const f = await fixture(), target = await f.create(); const opened = await f.ok({ mode: 'open', ...target });
  f.tabs.get(opened.tab_id).isUnSaved = 1;
  f.state.projectDirty = 0;
  f.state.extraTabs = [{ tabId: 'clean-library', data: { doctype: 4 }, isUnSaved: 0 }];
  assert.equal((await f.ok({ mode: 'save', ...target })).accepted, true);
  assert.deepEqual(f.mutations, [['save-all', opened.tab_id]]); f.stop();
}
for (const location of ['project', 'nested-library']) {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  if (location === 'project') f.state.projectDirty = 1;
  else f.state.extraTabs = [{ tabId: 'dirty-library', data: { doctype: 4 }, isUnSaved: 1 }];
  await f.rejected({ mode: 'save', ...target }, /Another document has unsaved changes/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
for (const dirty of [2, -1, '0', '1', null]) {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target }); f.state.projectDirty = dirty;
  await f.rejected({ mode: 'save', ...target }, /Cannot determine/i); assert.equal(f.mutations.length, 0); f.stop();
}
for (const dirty of [0, 1]) {
  const f = await fixture(), target = await f.create(); const opened = await f.ok({ mode: 'open', ...target });
  f.state.hostVersion = '3.2.150'; f.state.projectDirty = false; f.tabs.get(opened.tab_id).isUnSaved = dirty;
  await f.rejected({ mode: 'save', ...target }, /Cannot determine/i); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: exact V3 own dirty=1/other clean=0 saves, other dirty=1 blocks, and unknown numeric states/hosts remain rejected.');

// Close confirmation comes from tab-tree absence, not the host's transient current-document state.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind); const opened = await f.ok({ mode: 'open', ...target });
  f.state.closeDelayReads = 2;
  const closed = await f.ok({ mode: 'close', ...target });
  assert.equal(closed.accepted, true); assert.equal(closed.tab_absent, true);
  assert.equal(f.tabs.has(opened.tab_id), false); assert.equal(f.state.current, null);
  assert.equal(f.state.nullCurrentReads, 0, 'A successful close must not query transitional currentDocument');
  assert.deepEqual(f.calls.filter(call => call[0] === 'close'), [['close', opened.tab_id]]);
  f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target }); f.state.closeKeepsTab = true;
  await f.rejected({ mode: 'close', ...target }, /close remains unconfirmed/i);
  assert.equal(f.calls.filter(call => call[0] === 'close').length, 1, 'No blind retry after an uncertain close');
  assert.equal(f.state.nullCurrentReads, 0); f.stop();
}
{
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target }); f.state.closeAccepted = false;
  await f.rejected({ mode: 'close', ...target }, /did not close/i);
  assert.equal(f.calls.filter(call => call[0] === 'close').length, 1); f.stop();
}
console.log('PASS: close polls actual tab absence, tolerates transitional null, and does not repeat uncertain or rejected closes.');

// Scoped raw project drawing cannot bypass the library creation workflow.
for (const kind of ['symbol', 'footprint']) {
  const f = await fixture(), target = await f.create(kind); await f.ok({ mode: 'open', ...target });
  const response = await f.execute({ document_id: target.uuid, document_write_only: true, ...command(kind) }, 'api.call');
  assert.equal(response.ok, false); assert.match(response.error, /cannot modify library editor documents/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture();
  let response = await f.execute({ document_id: 'sheet', document_write_only: true, path: 'pcb_PrimitiveLine.create', args: [1, 2] }, 'api.call');
  assert.equal(response.ok, false); assert.equal(f.mutations.length, 0);
  response = await f.execute({ document_id: 'sheet', document_write_only: true, path: 'sch_PrimitiveRectangle.create', args: [1, 2] }, 'api.call');
  assert.equal(response.ok, true, response.error); assert.equal(f.mutations.length, 1); f.stop();
}
console.log('PASS: raw document-only writes reject library editors and wrong document kinds while preserving schematic drawing.');

// Classification lookup/create is scoped by library and asset type and reuses confirmed results.
for (const [kind, type] of [['symbol', '2'], ['footprint', '4'], ['device', '3']]) {
  const f = await fixture(), spec = { mode: 'classification', kind, libraryUuid: 'personal' };
  assert.deepEqual(await f.ok({ ...spec, names: [] }), []);
  for (const names of [['a', 'b', 'c'], [''], ['valid', 1], null]) await f.rejected({ ...spec, names }, /classification names/i);
  assert.equal(f.calls.filter(call => call[0].startsWith('classification')).length, 0);
  const first = await f.ok({ ...spec, names: ['OTool', 'Fixtures'] });
  assert(first.primaryClassificationUuid); assert(first.secondaryClassificationUuid);
  assert.deepEqual(f.calls.find(call => call[0] === 'classification-primary'), ['classification-primary', 'personal', type, 'OTool']);
  const created = f.calls.filter(call => ['classification-primary', 'classification-secondary'].includes(call[0])).length;
  assert.deepEqual(await f.ok({ ...spec, names: ['OTool', 'Fixtures'] }), first);
  const sibling = await f.ok({ ...spec, names: ['OTool', 'Connectors'] });
  assert.equal(sibling.primaryClassificationUuid, first.primaryClassificationUuid);
  assert.notEqual(sibling.secondaryClassificationUuid, first.secondaryClassificationUuid);
  assert.equal(f.calls.filter(call => call[0] === 'classification-primary').length, 1);
  assert.equal(f.calls.filter(call => ['classification-primary', 'classification-secondary'].includes(call[0])).length, created + 1);
  const other = await f.ok({ ...spec, libraryUuid: 'other', names: ['OTool', 'Fixtures'] });
  assert.notEqual(other.primaryClassificationUuid, first.primaryClassificationUuid);
  assert.equal(f.mutations.length, 0, 'Classification actions must not invoke geometry or document persistence'); f.stop();
}
console.log('PASS: bounded classifications, correct asset type/library, primary reuse, and no duplicate confirmed creation.');

// Native V3 resolves an existing parent even when its requested child is absent.
{
  const f = await fixture(), spec = { mode: 'classification', kind: 'symbol', libraryUuid: 'personal' };
  const primary = await f.ok({ ...spec, names: ['OTool'] });
  const lookup = await f.eda.lib_Classification.getIndexByName('personal', '2', 'OTool', 'RH850 Replica');
  assert.equal(lookup.primaryClassificationUuid, primary.primaryClassificationUuid);
  assert.equal(lookup.secondaryClassificationUuid, null);
  const child = await f.ok({ ...spec, names: ['OTool', 'RH850 Replica'] });
  assert.equal(child.primaryClassificationUuid, primary.primaryClassificationUuid);
  assert(child.secondaryClassificationUuid);
  assert.equal(f.calls.filter(call => call[0] === 'classification-primary').length, 1);
  assert.deepEqual(f.calls.filter(call => call[0] === 'classification-secondary'), [
    ['classification-secondary', 'personal', '2', primary.primaryClassificationUuid, 'RH850 Replica']]);
  assert.deepEqual(await f.ok({ ...spec, names: ['OTool', 'RH850 Replica'] }), child);
  assert.equal(f.calls.filter(call => call[0] === 'classification-secondary').length, 1);
  f.stop();
}
for (const wrong of [
  { primaryClassificationUuid: 'parent', libraryUuid: 'other', libraryType: '2' },
  { primaryClassificationUuid: 'parent', libraryUuid: 'personal', libraryType: '4' },
  { primaryClassificationUuid: true },
]) {
  const f = await fixture();
  f.eda.lib_Classification.getIndexByName = async () => wrong;
  await f.rejected({ mode: 'classification', kind: 'symbol', libraryUuid: 'personal', names: ['OTool', 'RH850 Replica'] }, /another library|invalid classification/);
  assert.equal(f.calls.filter(call => call[0].startsWith('classification-')).length, 0);
  f.stop();
}
for (const rejected of [
  undefined, false, { primaryClassificationUuid: 'parent', secondaryClassificationUuid: null },
  { primaryClassificationUuid: 'wrong-parent', secondaryClassificationUuid: 'child' },
  { primaryClassificationUuid: 'parent', secondaryClassificationUuid: true },
  { primaryClassificationUuid: 'parent', secondaryClassificationUuid: 'child', libraryUuid: 'other' },
]) {
  const f = await fixture();
  f.eda.lib_Classification.getIndexByName = async () => ({ primaryClassificationUuid: 'parent', secondaryClassificationUuid: null });
  let attempts = 0;
  f.eda.lib_Classification.createSecondary = async () => { attempts++; return rejected; };
  await f.rejected({ mode: 'classification', kind: 'symbol', libraryUuid: 'personal', names: ['OTool', 'RH850 Replica'] },
    /did not preserve|did not confirm|invalid classification|another library/);
  assert.equal(attempts, 1, 'Unacknowledged child creation must not retry in the same operation');
  assert.equal(f.calls.filter(call => call[0] === 'classification-primary').length, 0);
  f.stop();
}
console.log('PASS: primary-only lookup creates the missing secondary once; classification scope and native acknowledgements remain strict.');

// Returning a wrapper is insufficient when the host failed to allocate a real primitive ID.
for (const primitiveResult of [{}, { PrimitiveId: '' }, new NativePrimitive(null), new NativePrimitive('')]) {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target }); f.state.primitiveResult = primitiveResult;
  await f.rejected({ mode: 'draw', ...target, commands: [command(), command()] }, /without an actual ID|no initialized primitive ID/i);
  assert.equal(f.mutations.length, 1, 'Invalid wrapper must stop later geometry commands'); f.stop();
}
for (const [hostVersion, deferred] of [['3.2.149.88089769', true], ['3.2.150', false]]) {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target }); f.state.hostVersion = hostVersion;
  const result = await f.ok({ mode: 'draw', ...target, defer_symbol_body: true,
    commands: [{ path: 'sch_PrimitiveRectangle.create', args: [-20, 10, 40, 20] }, command()] });
  assert.equal(result.created[0].deferred === true, deferred); assert.equal(f.mutations.length, deferred ? 1 : 2);
  assert.equal(f.mutations.at(-1)[0], 'sch_PrimitivePin'); f.stop();
}
console.log('PASS: actual primitive-ID acknowledgement and rectangle deferral restricted to the inspected V3 host.');

async function bodyFixture() {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  f.state.pinNumbers = ['1', '2']; f.state.source = symbolSource(target.uuid);
  return { f, target, spec: { mode: 'symbol_body', ...target, width: 40, height: 20, pin_numbers: ['2', '1'] } };
}
// The narrow adaptation creates or reparents exactly one RECT and preserves all
// other header/payload text, normalizing native inter-record/EOF delimiters only.
for (const existing of [false, true]) {
  const { f, target, spec } = await bodyFixture();
  const oldRect = nativeRecord('RECT', 'existing-rectangle', 22,
    { dotX1: -20, dotX2: 20, dotY1: -10, dotY2: 10, rotation: 0, fillColor: '#abc123', custom: 'preserve || this too' });
  if (existing) f.state.source += oldRect;
  const before = f.state.source, untouched = before.split('\n').filter(line => line.trim() && !line.includes('"type":"RECT"'))
    .map(line => line.trimEnd().replace(/\|$/, ''));
  assert.equal((await f.ok(spec)).adapted, true); assert.equal(f.mutations.length, 1);
  assert.deepEqual(f.mutations[0].slice(0, 4), ['save', 'symbol', target.uuid, target.libraryUuid]);
  const after = parseNativeSourceGrammar(f.state.source).map(row => row.raw), rectangles = after.filter(line => line.includes('"type":"RECT"'));
  assert.equal(rectangles.length, 1); assert.deepEqual(after.filter(line => !line.includes('"type":"RECT"')), untouched);
  const rectangle = decodeNativeRecord(rectangles[0]); assert.equal(rectangle.props.partId, 'part-A');
  assert.equal(rectangle.props.dotX1, -20); assert.equal(rectangle.props.dotX2, 20);
  assert.equal(rectangle.props.dotY1, -10); assert.equal(rectangle.props.dotY2, 10);
  if (existing) {
    assert.deepEqual(rectangle.header, decodeNativeRecord(oldRect).header);
    assert.deepEqual(rectangle.props, { ...decodeNativeRecord(oldRect).props, partId: 'part-A' });
  } else { assert.equal(rectangle.header.ticket, 21); assert.equal(rectangle.props.rotation, 0); }
  assert(after.some(line => line.includes('literal || inside payload')), 'Payload delimiters must remain intact');
  f.stop();
}
console.log('PASS: correct PART association, exactly one RECT, literal payload delimiters, and unchanged pin/attribute records.');

// A real 64-pin export ends with an ATTR payload and no final pipe/newline.
// Exercise the native grammar, not an updateDocumentSource mock that accepts any
// string; both the old missing boundary and a final isolated pipe must fail.
{
  const { f, target, spec } = await bodyFixture();
  const numbers = Array.from({ length: 64 }, (_, index) => String(index + 1));
  f.state.pinNumbers = numbers; spec.pin_numbers = numbers;
  const rows = [nativeRecord('DOCHEAD', 'document', 1, { uuid: target.uuid, docType: 'SYMBOL' }),
    nativeRecord('CANVAS', 'CANVAS', 2, { originX: 0, originY: 0 }),
    nativeRecord('PART', 'part-A', 3, { title: 'RH850_F1L_64_REPLICA_V1_SYM.1' })];
  let ticket = 3;
  for (const number of numbers) {
    const id = `pin-${number}`;
    rows.push(nativeRecord('PIN', id, ++ticket, { x: -40, y: Number(number) * 10, length: 20, rotation: 0, partId: 'part-A' }));
    for (const [name, value] of [['Pin Type', 'Passive'], ['Pin Name', `P10[${number}]`], ['Pin Number', number]])
      rows.push(nativeRecord('ATTR', `${id}-${name}`, ++ticket,
        { key: name, value, parentId: id, partId: 'part-A',
          nested: { literal: 'retain || pipes | and \\"quotes\\" and \\n text' }, zIndex: null }));
  }
  f.state.source = rows.map(row => row.slice(0, -1)).join('|\n');
  const before = parseNativeSourceGrammar(f.state.source);
  assert.equal(before.length, 259); assert.equal(before.at(-1).header.type, 'ATTR');
  const exampleRect = nativeRecord('RECT', 'new-body', ++ticket, { partId: 'part-A' }).slice(0, -1);
  assert.throws(() => parseNativeSourceGrammar(f.state.source + '\n' + exampleRect + '|'), SyntaxError);
  assert.throws(() => parseNativeSourceGrammar(f.state.source + '|\n' + exampleRect + '|'), SyntaxError);
  const update = f.eda.lib_Symbol.updateDocumentSource;
  f.eda.lib_Symbol.updateDocumentSource = async (uuid, library, source) => {
    parseNativeSourceGrammar(source);
    return update(uuid, library, source);
  };
  assert.equal((await f.ok(spec)).adapted, true);
  const after = parseNativeSourceGrammar(f.state.source);
  assert.equal(after.length, 260); assert.equal(after.filter(row => row.header.type === 'RECT').length, 1);
  assert.deepEqual(after.filter(row => row.header.type !== 'RECT'), before, 'Keep every existing header and complete payload unchanged');
  assert.equal(after.filter(row => row.header.type === 'PIN').length, 64);
  assert.equal(after.at(-1).header.type, 'RECT'); assert(!f.state.source.endsWith('|'));
  assert.equal(f.mutations.length, 1); assert.equal(f.mutations[0][0], 'save', 'Do not redraw any pin');
  f.stop();
}
console.log('PASS: native EOF/separator grammar accepts 64 unchanged pins plus one body, rejecting merged payloads and isolated trailing pipes.');

const invalidBodyCases = [
  ['wrong source UUID', ({ f }) => { f.state.source = symbolSource('another-symbol'); }, /exact single-part/i],
  ['wrong document type', ({ f }) => { f.state.source = f.state.source.replace('"docType":"SYMBOL"', '"docType":"SCH"'); }, /exact single-part/i],
  ['multi-part source', ({ f }) => { f.state.source += nativeRecord('PART', 'part-B', 21, {}); }, /exact single-part/i],
  ['missing native pin', ({ f }) => { f.state.pinNumbers = ['1']; }, /pins changed/i],
  ['unexpected native pin', ({ f }) => { f.state.pinNumbers = ['1', '2', '3']; }, /pins changed/i],
  ['mismatched expected pins', ({ spec }) => { spec.pin_numbers = ['1', '3']; }, /pins changed/i],
  ['unverified host', ({ f }) => { f.state.hostVersion = '3.2.150'; }, /not verified/i],
  ['invalid dimensions', ({ spec }) => { spec.width = 21; }, /Invalid body dimensions/i],
  ['wrong active tab', ({ f }) => { f.state.current.tabId = 'user-tab'; }, /no longer active/i],
  ['invalid source syntax', ({ f }) => { f.state.source += 'unrecognized source record'; }, /Unsupported native/i],
];
for (const [name, setup, pattern] of invalidBodyCases) {
  const context = await bodyFixture(); setup(context);
  await context.f.rejected(context.spec, pattern); assert.equal(context.f.mutations.length, 0, name); context.f.stop();
}
for (const patch of [{ dotX1: -21 }, { rotation: 90 }, { partId: 'different-part' }]) {
  const { f, spec } = await bodyFixture();
  f.state.source += nativeRecord('RECT', 'incompatible', 21,
    { dotX1: -20, dotX2: 20, dotY1: -10, dotY2: 10, rotation: 0, ...patch });
  await f.rejected(spec, /Existing rectangle differs/i); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const { f, spec } = await bodyFixture();
  const props = { dotX1: -20, dotX2: 20, dotY1: -10, dotY2: 10 };
  f.state.source += nativeRecord('RECT', 'rect-1', 21, props) + '\n' + nativeRecord('RECT', 'rect-2', 22, props);
  await f.rejected(spec, /exact single-part/i); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const { f, spec } = await bodyFixture(); f.state.sourceHook = () => { f.state.current.tabId = 'user-tab'; };
  await f.rejected(spec, /no longer active/i); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: body adaptation refuses identity/part/pin/geometry/host/source mismatches and focus changes before writing.');

async function orientationFixture() {
  const f = await fixture(), target = await f.create(); await f.ok({ mode: 'open', ...target });
  const pins = [
    { number: '1', name: 'LEFT', type: 'Passive', x: -60, y: 5, length: 20, rotation: 0 },
    { number: '2', name: 'RIGHT', type: 'IN', x: 60, y: -5, length: 20, rotation: 180 },
    { number: '3', name: 'TOP', type: 'Power', x: -5, y: 60, length: 20, rotation: 270 },
    { number: '4', name: 'BOTTOM', type: 'OUT', x: 5, y: -60, length: 20, rotation: 90 },
  ];
  f.state.pinModels = pins.map(pin => ({ PrimitiveId: `actual-${pin.number}`, PinNumber: pin.number, PinName: pin.name,
    pinType: pin.type, X: pin.x, Y: pin.y, PinLength: pin.length, Rotation: pin.rotation, PinShape: 'None', PinColor: '#000000',
    OtherProperty: { 'fixture metadata': `retain ${pin.number}` } }));
  return { f, target, spec: { mode: 'symbol_orient', ...target, pins } };
}
// Repair only the known 180-degree legacy orientation; all anchors and metadata remain exact.
{
  const { f, spec } = await orientationFixture(), before = clone(f.state.pinModels);
  const expected = before.map(pin => ({ ...pin, Rotation: (pin.Rotation + 180) % 360 }));
  assert.equal((await f.ok(spec)).changed, 4); assert.deepEqual(f.state.pinModels, expected);
  assert.deepEqual(f.mutations, expected.map(pin => ['orient', pin.PrimitiveId, pin.Rotation]));
  assert(f.state.pinWrappers.length > expected.length, 'Read fresh wrappers after committing changes');
  assert.equal(new Set(f.state.pinWrappers).size, f.state.pinWrappers.length);
  const mutations = f.mutations.length;
  assert.equal((await f.ok(spec)).changed, 0, 'Correct orientations are idempotent');
  assert.equal(f.mutations.length, mutations); assert.deepEqual(f.state.pinModels, expected); f.stop();
}
{
  const { f, spec } = await orientationFixture();
  f.state.pinModels[0].Rotation = 180; f.state.pinModels[2].Rotation = 90;
  assert.equal((await f.ok(spec)).changed, 2);
  assert.deepEqual(f.mutations.map(row => row[1]), ['actual-2', 'actual-4']); f.stop();
}
console.log('PASS: fresh-wrapper orientation correction preserves anchors and pin metadata; correct pins are no-ops.');

// A later mismatch must reject the complete plan before the first otherwise valid pin changes.
for (const patch of [{ name: 'CHANGED' }, { type: 'Ground' }, { x: 61 }, { y: -6 }, { length: 30 }, { rotation: 45 }, { number: 'absent' }]) {
  const { f, spec } = await orientationFixture(); Object.assign(spec.pins[1], patch);
  await f.rejected(spec); assert.equal(f.mutations.length, 0, JSON.stringify(patch)); f.stop();
}
{
  const { f, spec } = await orientationFixture(); f.state.pinModels[1].Rotation = 90;
  await f.rejected(spec, /Unexpected pin rotation/i); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const { f, spec } = await orientationFixture(); spec.pins[1] = { ...spec.pins[0] };
  await f.rejected(spec); assert.equal(f.mutations.length, 0, 'Duplicate planned numbers cannot mask an omitted native pin'); f.stop();
}
{
  const { f, spec } = await orientationFixture(); f.state.pinModels[1].PinNumber = '1';
  await f.rejected(spec); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: orientation preflight rejects complete-plan mismatches and duplicate or missing pin identities before mutations.');

// A host that shifts an electrical anchor must stop the operation without retrying or touching later pins.
for (const coordinate of ['X', 'Y']) {
  const { f, spec } = await orientationFixture(); f.state.orientHook = pin => { pin[coordinate] += 10; };
  await f.rejected(spec, /preserve pin anchor/i); assert.equal(f.mutations.length, 1); f.stop();
}
{
  const { f, spec } = await orientationFixture(); f.state.afterMutation = () => { f.state.current.tabId = 'user-tab'; };
  await f.rejected(spec, /no longer active/i); assert.equal(f.mutations.length, 1); f.stop();
}
console.log('PASS: orientation repair detects moved anchors and halts on changed editor focus.');

for (const patch of [{ PrimitiveId: 'unexpected-id' }, { PinName: 'unexpected-name' }, { PinLength: 30 }, { pinType: 'Ground' },
  { PinShape: 'Inverted' }, { PinColor: '#ff0000' }, { OtherProperty: { changed: 'unexpected metadata' } }]) {
  const { f, spec } = await orientationFixture(); f.state.orientHook = pin => { Object.assign(pin, patch); };
  await f.rejected(spec, /unrequested pin metadata/i); assert.equal(f.mutations.length, 1, JSON.stringify(patch)); f.stop();
}
console.log('PASS: orientation repair rejects host changes to primitive identity, name, length, type, shape, color, or other metadata.');

// Footprint opening must bypass the V3 association prompt without changing the document source.
{
  const f = await fixture(), target = { kind: 'footprint', uuid: 'existing-footprint', libraryUuid: 'personal' };
  const source = f.state.source;
  const opened = await f.ok({ mode: 'open', ...target });
  assert.deepEqual(f.calls.filter(call => call[0] === 'open-library'), [['open-library', 'personal', '4', 'existing-footprint']]);
  assert.equal(f.calls.filter(call => call[0] === 'open').length, 0, 'Never use lib_Footprint.openInEditor on this path');
  assert.equal(opened.current.parentLibraryUuid, target.libraryUuid);
  assert.equal(f.state.source, source); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: footprint editor uses the exact native library-document API and avoids the association-prompt API.');

// Reuse exact preexisting native tabs and already-known opaque tabs, including their dirty state.
for (const kind of ['symbol', 'footprint']) {
  for (const knownOpaque of [false, true]) {
    const f = await fixture(), target = { kind, uuid: `existing-${kind}`, libraryUuid: 'personal' };
    let tab;
    if (knownOpaque) {
      tab = (await f.ok({ mode: 'open', ...target })).tab_id;
      f.tabs.get(tab).isUnSaved = true;
    } else {
      tab = `${target.uuid}@${target.libraryUuid}`;
      f.tabs.set(tab, { uuid: target.uuid, parentLibraryUuid: target.libraryUuid, tabId: tab,
        documentType: kind === 'symbol' ? 2 : 4, isUnSaved: true });
    }
    await f.eda.dmt_EditorControl.activateDocument('project-tab');
    const previous = clone(f.tabs.get(tab));
    const opens = f.calls.filter(call => ['open', 'open-library'].includes(call[0])).length;
    const reopened = await f.ok({ mode: 'open', ...target });
    assert.equal(reopened.tab_id, tab); assert.equal(f.tabs.size, 1);
    assert.deepEqual(f.tabs.get(tab), previous, 'Existing unsaved tab metadata must remain intact');
    assert.equal(f.calls.filter(call => ['open', 'open-library'].includes(call[0])).length, opens);
    assert.deepEqual(f.calls.at(-1), ['activate', tab]);
    assert.equal(f.mutations.length, 0); f.stop();
  }
}
{
  const f = await fixture(), target = { kind: 'footprint', uuid: 'existing-footprint', libraryUuid: 'personal' };
  const otherTab = `${target.uuid}@other`;
  f.tabs.set(otherTab, { uuid: target.uuid, parentLibraryUuid: 'other', tabId: otherTab, documentType: 4, isUnSaved: true });
  const opened = await f.ok({ mode: 'open', ...target });
  assert.notEqual(opened.tab_id, otherTab); assert(f.tabs.has(otherTab));
  assert.equal(f.calls.filter(call => call[0] === 'open-library').length, 1);
  assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: exact existing/opaque library tabs are reused without losing dirty state or confusing another library.');

{
  const f = await fixture(), target = { kind: 'footprint', uuid: 'existing-footprint', libraryUuid: 'personal' };
  const tab = `${target.uuid}@${target.libraryUuid}`;
  f.tabs.set(tab, { uuid: target.uuid, parentLibraryUuid: target.libraryUuid, tabId: tab, documentType: 4 });
  f.state.activateAccepted = false;
  await f.rejected({ mode: 'open', ...target }, /did not activate the existing/i);
  assert.equal(f.calls.filter(call => ['open', 'open-library'].includes(call[0])).length, 0);
  assert.equal(f.mutations.length, 0); f.stop();
}
for (const patch of [{ uuid: 'another-asset' }, { parentLibraryUuid: 'other' }, { documentType: 2 }]) {
  const f = await fixture(), target = { kind: 'footprint', uuid: 'existing-footprint', libraryUuid: 'personal' };
  const tab = `${target.uuid}@${target.libraryUuid}`;
  f.tabs.set(tab, { uuid: target.uuid, parentLibraryUuid: target.libraryUuid, tabId: tab, documentType: 4, ...patch });
  await f.rejected({ mode: 'open', ...target }, /did not become ready/i);
  assert.equal(f.calls.filter(call => ['open', 'open-library'].includes(call[0])).length, 0);
  assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: failed existing-tab activation or mismatched asset/library/type never falls back to another editor or write.');

// A null/undefined native response establishes absence; a failed read alone does not.
for (const kind of ['symbol', 'footprint', 'device']) {
  const f = await fixture(), target = { kind, uuid: `existing-${kind}`, libraryUuid: 'personal' };
  f.add(kind, target.libraryUuid, target.uuid);
  assert.equal((await f.ok({ mode: 'exists', ...target })).exists, true);
  f.state.getResultExplicit = true;
  for (const absent of [null, undefined]) {
    f.state.getResult = absent;
    assert.equal((await f.ok({ mode: 'exists', ...target })).exists, false);
  }
  for (const malformed of [{}, false, 0, '', [], { uuid: target.uuid, libraryUuid: 'other' },
    { uuid: 'other', libraryUuid: target.libraryUuid }]) {
    f.state.getResult = malformed;
    await f.rejected({ mode: 'exists', ...target }, /identity/i);
  }
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 0, 'A successful malformed getter must not fall back to enumeration');
  f.state.getError = new Error('Fixture native read failed');
  const before = f.calls.length;
  const confirmed = await f.ok({ mode: 'exists', ...target });
  assert.equal(confirmed.exists, true); assert.equal(confirmed.verification, 'library-enumeration');
  assert.equal(f.calls.slice(before).filter(call => call[0] === 'get').length, 1, 'The failed getter is not replayed');
  assert.equal(f.calls.slice(before).filter(call => call[0] === 'search').length, 1);
  assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: exists distinguishes null/undefined absence from malformed identities; failed reads require independent enumeration.');

const cleanupPlan = 'a'.repeat(32);
async function adoptedFixture(kind = 'symbol') {
  const f = await fixture(), target = { kind, uuid: `existing-${kind}`, libraryUuid: 'personal' };
  const meta = f.add(kind, target.libraryUuid, target.uuid);
  meta.description = `Isolated test. OTool plan ${cleanupPlan}; source: fixture`;
  await f.ok({ mode: 'adopt', ...target, plan_id: cleanupPlan });
  return { f, target };
}
for (const kind of ['symbol', 'footprint', 'device']) {
  const f = await fixture(), target = { kind, uuid: `existing-${kind}`, libraryUuid: 'personal' };
  const meta = f.add(kind, target.libraryUuid, target.uuid);
  await f.rejected({ mode: 'delete', ...target }, /adopted test assets/i);
  meta.description = `OTool plan ${cleanupPlan}; source: fixture`;
  for (const plan of ['invalid', 'b'.repeat(32)]) await f.rejected({ mode: 'adopt', ...target, plan_id: plan }, /recorded by this creation plan/i);
  assert.equal(f.mutations.length, 0);
  await f.ok({ mode: 'adopt', ...target, plan_id: cleanupPlan });
  assert.equal((await f.ok({ mode: 'delete', ...target })).accepted, true);
  assert.deepEqual(f.mutations, [['delete', kind, target.uuid, target.libraryUuid]]);
  assert.equal(f.assets.has(identity(kind, target.libraryUuid, target.uuid)), false);
  await f.rejected({ mode: 'delete', ...target }, /adopted test assets/i);
  assert.equal(f.mutations.length, 1, 'Acknowledged deletion removes runtime ownership and prevents replay');
  f.stop();
}
console.log('PASS: personal deletion requires exact adopted ownership and plan marker; successful deletion removes ownership.');

{
  const { f, target } = await adoptedFixture();
  f.add(target.kind, 'other', target.uuid);
  await f.rejected({ mode: 'delete', ...target, libraryUuid: 'other' }, /adopted test assets/i);
  f.state.getOverride = { uuid: target.uuid, libraryUuid: 'other' };
  await f.rejected({ mode: 'delete', ...target }, /identity/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
for (const accepted of [false, null, undefined, 'true', 1]) {
  const { f, target } = await adoptedFixture(); f.state.deleteAccepted = accepted;
  await f.rejected({ mode: 'delete', ...target }, /did not accept asset deletion/i);
  assert.equal(f.mutations.length, 1); assert(f.assets.has(identity(target.kind, target.libraryUuid, target.uuid))); f.stop();
}
{
  const { f, target } = await adoptedFixture(); f.state.deleteError = new Error('Fixture deletion result unavailable');
  await f.rejected({ mode: 'delete', ...target }, /result unavailable/i);
  assert.equal(f.mutations.length, 1, 'An uncertain native delete is never replayed'); f.stop();
}
console.log('PASS: personal delete rechecks identity, rejects non-true acknowledgements and never retries uncertain writes.');

for (const kind of ['symbol', 'footprint', 'device']) {
  const f = await fixture(), target = { kind, uuid: '0123456789abcdef', libraryUuid: 'project' };
  f.add(kind, target.libraryUuid, target.uuid);
  assert.equal((await f.ok({ mode: 'delete_project', ...target, plan_id: cleanupPlan })).accepted, true);
  assert.deepEqual(f.mutations, [['delete', kind, target.uuid, target.libraryUuid]]);
  assert.equal(f.calls.filter(call => call[0] === 'get').length, 0, 'Known project getter mismatch must not select an unrelated personal object');
  assert.equal(f.calls.filter(call => call[0] === 'current-project').length, 1);
  f.stop();
}
for (const patch of [{ uuid: 'a'.repeat(32) }, { uuid: 'A'.repeat(16) }, { uuid: 'g'.repeat(16) },
  { uuid: '' }, { plan_id: 'a'.repeat(16) }, { plan_id: 'A'.repeat(32) }, { plan_id: null }, { plan_id: true }]) {
  const f = await fixture();
  await f.rejected({ mode: 'delete_project', kind: 'symbol', uuid: '0123456789abcdef', libraryUuid: 'project', plan_id: cleanupPlan, ...patch }, /exact recorded short UUID and plan/i);
  assert.equal(f.mutations.length, 0); assert.equal(f.calls.filter(call => call[0] === 'current-project').length, 0); f.stop();
}
{
  const f = await fixture(); f.state.currentProjectUuid = 'other-project';
  await f.rejected({ mode: 'delete_project', kind: 'symbol', uuid: '0123456789abcdef', libraryUuid: 'project', plan_id: cleanupPlan }, /not the active project/i);
  assert.equal(f.mutations.length, 0); f.stop();
}
for (const accepted of [false, null, undefined, 'true']) {
  const f = await fixture(); f.state.deleteAccepted = accepted;
  await f.rejected({ mode: 'delete_project', kind: 'symbol', uuid: '0123456789abcdef', libraryUuid: 'project', plan_id: cleanupPlan }, /did not accept project asset deletion/i);
  assert.equal(f.mutations.length, 1); f.stop();
}
console.log('PASS: project deletion requires exact lowercase 16-hex asset/32-hex plan, active project match, and strict acknowledgement.');

const enumerationRows = (count, prefix = 'listed', libraryUuid = 'personal') =>
  Array.from({ length: count }, (_, index) => ({ uuid: `${prefix}-${index}`, libraryUuid }));
// A throwing deleted-symbol getter may establish absence only after complete valid enumeration.
for (const kind of ['symbol', 'footprint', 'device']) {
  const f = await fixture(), target = { kind, uuid: 'deleted-target', libraryUuid: 'personal' };
  f.state.getError = new Error('[object Object]');
  f.state.searchHook = (actualKind, args) => {
    assert.equal(actualKind, kind);
    assert.deepEqual(clone(args), kind === 'footprint' ? ['', 'personal', [], 100, args.at(-1)] : ['', 'personal', [], null, 100, args.at(-1)]);
    return args.at(-1) === 1 ? enumerationRows(100) : enumerationRows(2, 'last');
  };
  const before = clone(f.state.current);
  const result = await f.ok({ mode: 'exists', ...target });
  assert.deepEqual(clone(result), { exists: false, verification: 'library-enumeration', count: 102, pages: 2 });
  assert.deepEqual(f.calls.filter(call => call[0] === 'search').map(call => call.at(-1)), [1, 2]);
  assert.equal(f.calls.filter(call => call[0] === 'get').length, 1);
  assert.deepEqual(f.state.current, before); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const { f, target } = await adoptedFixture('symbol');
  await f.ok({ mode: 'delete', ...target });
  f.state.getError = new Error('[object Object]');
  const result = await f.ok({ mode: 'exists', ...target });
  assert.equal(result.exists, false); assert.equal(result.verification, 'library-enumeration');
  assert.equal(f.mutations.length, 1, 'Confirming a deleted symbol must never repeat its delete'); f.stop();
}
console.log('PASS: throwing getters use full bounded exact-kind enumeration and confirm deleted symbols without repeating deletion.');

{
  const f = await fixture(), target = { kind: 'symbol', uuid: 'target-on-second-page', libraryUuid: 'personal' };
  f.state.getError = new Error('Getter failed');
  f.state.searchHook = (kind, args) => args.at(-1) === 1 ? enumerationRows(100) : [{ uuid: target.uuid, libraryUuid: target.libraryUuid }];
  assert.deepEqual(clone(await f.ok({ mode: 'exists', ...target })), { exists: true, verification: 'library-enumeration', count: 101, pages: 2 });
  assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture(), target = { kind: 'footprint', uuid: 'absent-team-target', libraryUuid: 'team-library' };
  f.state.getError = new Error('Getter failed'); f.state.libraries = [{ uuid: 'team-library' }];
  assert.equal((await f.ok({ mode: 'exists', ...target })).exists, false);
  assert.equal(f.calls.filter(call => call[0] === 'all-libraries').length, 1);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 1); assert.equal(f.mutations.length, 0); f.stop();
}
for (const libraries of [[], null, {}, [{ name: 'No UUID' }], [{ uuid: 'different-library' }]]) {
  const f = await fixture(); f.state.getError = new Error('Getter failed'); f.state.libraries = libraries;
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'unverified-library' }, /Library access is unverified/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 0); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture(); f.state.getError = new Error('Getter failed'); f.state.librariesError = new Error('Account library read failed');
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'personal' }, /Account library read failed/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 0); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: enumeration detects a present later-page asset and requires independent access to personal or listed libraries.');

for (const rows of [null, {}, false, 'not-a-page', enumerationRows(101), [null], [{}], [{ uuid: 'valid-without-library' }],
  [{ uuid: 'target', libraryUuid: 'other' }], [{ uuid: '', libraryUuid: 'personal' }],
  [{ uuid: 'bad id', libraryUuid: 'personal' }], [{ uuid: 'target', libraryUuid: 'personal' }, {}],
  [{ uuid: 'repeated', libraryUuid: 'personal' }, { uuid: 'repeated', libraryUuid: 'personal' }]]) {
  const f = await fixture(); f.state.getError = new Error('Getter failed'); f.state.searchHook = () => rows;
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'personal' }, /invalid page|invalid identity|repeated UUID/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 1); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture(); f.state.getError = new Error('Getter failed'); f.state.searchHook = () => enumerationRows(100, 'repeated-page');
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'personal' }, /repeated UUID\/page/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 2); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture(); f.state.getError = new Error('Getter failed');
  f.state.searchHook = (kind, args) => enumerationRows(100, `unique-page-${args.at(-1)}`);
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'personal' }, /exceeded ten pages; absence is unverified/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 10); assert.equal(f.mutations.length, 0); f.stop();
}
{
  const f = await fixture(); f.state.getError = new Error('Getter failed');
  f.state.searchHook = () => { throw new Error('Enumeration connection failed'); };
  await f.rejected({ mode: 'exists', kind: 'symbol', uuid: 'target', libraryUuid: 'personal' }, /Enumeration connection failed/i);
  assert.equal(f.calls.filter(call => call[0] === 'search').length, 1); assert.equal(f.mutations.length, 0); f.stop();
}
console.log('PASS: malformed/oversized pages, wrong libraries, duplicate identities/pages, bounds and search failures never establish absence.');

// System-library fallback uses a read-only source snapshot and a fresh target.
const derivePlan='d'.repeat(32),systemLibrary='0819f05c4eef4c71ace90d822a990e87';
const sourceRows=(kind,uuid)=>[
  {header:{type:'DOCHEAD'},props:{uuid,docType:kind.toUpperCase(),version:'source-version'}},
  {header:{type:'CANVAS',id:'CANVAS',ticket:1},props:{originX:0,originY:0}},
  ...(kind==='symbol'?[{header:{type:'PART',id:'original-part',ticket:2},props:{title:'Original.1'}}]:[]),
  {header:{type:kind==='symbol'?'PIN':'PAD',id:'original-pin',ticket:3},props:{x:-15,y:0,partId:kind==='symbol'?'original-part':undefined}},
  {header:{type:'ATTR',id:'number',ticket:4},props:{parentId:'original-pin',key:kind==='symbol'?'Pin Number':'Number',value:'1'}},
  {header:{type:kind==='symbol'?'RECT':'POLY',id:'original-outline',ticket:5},props:{partId:kind==='symbol'?'original-part':undefined,strokeColor:'#aabbcc',literal:'Keep || and | verbatim'}},
];
const joinRows=rows=>rows.map(({header,props})=>JSON.stringify(header)+'||'+JSON.stringify(props)).join('|\n');
async function derivationFixture(kind='symbol',nativeType=kind.toUpperCase()) {
  const f=await fixture(),source={kind,libraryUuid:systemLibrary,uuid:'system-source'};
  f.add(kind,systemLibrary,source.uuid);
  const opened=await f.ok({mode:'open',...source});f.tabs.get(opened.tab_id).isUnSaved=false;
  const originals=sourceRows(kind,source.uuid);originals[0].props.docType=nativeType;
  const original=joinRows(originals);f.state.source=original;
  const captured=await f.ok({mode:'copy_source',...source,plan_id:derivePlan});assert.equal(captured.source,original);
  const target=await f.create(kind);f.assets.get(identity(kind,target.libraryUuid,target.uuid)).description=`OTool plan ${derivePlan}; source: Original geometry`;
  await f.ok({mode:'open',...target});
  const blank=joinRows([{header:{type:'DOCHEAD'},props:{uuid:target.uuid,docType:nativeType,version:'target-version'}},
    {header:{type:'CANVAS',id:'CANVAS',ticket:1},props:{originX:0,originY:0}},
    ...(kind==='symbol'?[{header:{type:'PART',id:'new-empty-part',ticket:2},props:{title:'New.1'}}]:[])]);
  f.state.source=blank;
  const desired=[parseNativeSourceGrammar(blank)[0].raw,...parseNativeSourceGrammar(original).slice(1).map(row=>row.raw)].join('|\n');
  return {f,source,target,blank,desired,args:{mode:'derive_source',...target,copy_from:{uuid:source.uuid,libraryUuid:source.libraryUuid},plan_id:derivePlan,target_before_source:blank,source:desired}};
}
for(const kind of ['symbol','footprint']) {
  const {f,args,desired,blank}=await derivationFixture(kind);
  assert.equal(f.mutations.length,0,'Capturing source and creating a blank target must not mutate any source geometry');
  const result=await f.ok(args);assert.equal(result.accepted,true);assert.equal(result.source,desired);
  assert.equal(f.mutations.length,1);assert.equal(f.mutations[0][0],'save');
  assert.equal(parseNativeSourceGrammar(desired)[0].raw,parseNativeSourceGrammar(blank)[0].raw);
  const shapes=parseNativeSourceGrammar(desired).slice(1);
  assert.deepEqual(shapes.map(row=>row.header.id),kind==='symbol'?['CANVAS','original-part','original-pin','number','original-outline']:['CANVAS','original-pin','number','original-outline']);
  assert(!desired.endsWith('|'));
  await f.rejected(args,/captured system source|already dispatched|changed after/i);
  assert.equal(f.mutations.length,1);f.stop();
}
for(const mutation of [
  a=>({...a,source:a.source.replace('#aabbcc','#ffffff')}),
  a=>({...a,target_before_source:a.target_before_source+' '}),
  a=>({...a,copy_from:{...a.copy_from,uuid:'other-source'}}),
  a=>({...a,plan_id:'e'.repeat(32)}),
  a=>({...a,source:'["DOCTYPE","SYMBOL","1.1"]'}),
]) {
  const {f,args}=await derivationFixture();await f.rejected(mutation(args));assert.equal(f.mutations.length,0);f.stop();
}
{
  const {f,args,target}=await derivationFixture();
  f.assets.get(identity(target.kind,target.libraryUuid,target.uuid)).description='Not this plan';
  await f.rejected(args,/marker/);assert.equal(f.mutations.length,0);f.stop();
}
{
  const {f,args}=await derivationFixture();f.state.source=args.target_before_source=args.source;
  await f.rejected(args,/nonempty/);assert.equal(f.mutations.length,0);f.stop();
}
{
  const {f,args}=await derivationFixture();f.state.saveAccepted=false;
  await f.rejected(args,/did not confirm/);await f.rejected(args,/already dispatched/);
  assert.equal(f.mutations.length,1,'Even an unconfirmed native write cannot be repeated');f.stop();
}
{
  const f=await fixture(),source={kind:'symbol',libraryUuid:systemLibrary,uuid:'system-source'};
  f.add(source.kind,source.libraryUuid,source.uuid);await f.ok({mode:'open',...source});f.state.source=joinRows(sourceRows('symbol',source.uuid));
  await f.rejected({mode:'copy_source',...source,plan_id:derivePlan},/unsaved or unknown/);
  assert.equal(f.mutations.length,0);f.stop();
}
console.log('PASS: system-source derivation preserves native records, targets only a new owned empty asset, and never replays an uncertain write.');
for(const kind of ['symbol','footprint']) {
  for(const type of ['DIMENSION','VIA','FUTURE_GRAPHIC','ATTR']) {
    const {f,args,blank}=await derivationFixture(kind);
    args.target_before_source=blank+'|\n'+joinRows([{header:{type,id:'preexisting-content'},props:{key:'Custom label',value:'Do not erase',valueVisible:true,x:0,y:0}}]);
    f.state.source=args.target_before_source;
    await f.rejected(args,/nonempty|non-template/);assert.equal(f.mutations.length,0);f.stop();
  }
}
{
  const {f,args}=await derivationFixture('footprint','PCB');
  const config=joinRows([
    {header:{type:'LAYER',id:'1'},props:{layerId:1,layerType:'TOP'}},
    {header:{type:'PRIMITIVE',id:'pad'},props:{display:true,pick:false}},
    {header:{type:'ATTR',id:'footprint-title'},props:{key:'Footprint',parentId:'',value:'New target',keyVisible:false,valueVisible:false,x:null,y:null}},
  ]);
  args.target_before_source+='|\n'+config;f.state.source=args.target_before_source;
  assert.equal((await f.ok(args)).accepted,true);assert.equal(f.mutations.length,1);f.stop();
}
console.log('PASS: empty-target whitelist rejects dimensions/vias/future records/visible attributes and accepts scoped V3 footprint PCB heads.');

// Native cross-library association localization and ownership boundaries.
const localizationPlan = 'a'.repeat(32);
const localizationDescription = `OTool plan ${localizationPlan}; source: fixture`;
function crossDevice(f, kinds = ['symbol', 'footprint']) {
  const association = {};
  for (const kind of kinds) {
    const source = f.add(kind, 'system', `source-${kind}`); source.name = `Original ${kind}`;
    association[kind] = { uuid: source.uuid, libraryUuid: source.libraryUuid };
  }
  return { mode:'create', kind:'device', libraryUuid:'personal', name:'Localized connector', classification:[], association };
}
for (const isNew of [true, false]) {
  const f = await fixture(), request = crossDevice(f), before = clone([...f.assets.entries()]);
  f.state.deviceCreateHook = device => {
    for (const kind of ['symbol', 'footprint']) {
      const uuid = isNew ? `localized-${kind}` : `existing-${kind}`;
      if (isNew) f.add(kind, 'personal', uuid);
      device.association[kind] = { uuid, libraryUuid:'personal' };
    }
  };
  const result = await f.ok(request);
  for (const kind of ['symbol', 'footprint']) {
    const target = { kind, libraryUuid:'personal', uuid:`${isNew ? 'localized' : 'existing'}-${kind}` };
    assert.deepEqual(result.localization_candidates[kind], { ...target, source_ref:request.association[kind], newly_created:isNew });
    const mark = { mode:'copy_mark', ...target, plan_id:localizationPlan, description:localizationDescription };
    const classify = { mode:'classify', ...target, classification:{primaryClassificationUuid:'classification'} };
    if (isNew) {
      await f.ok(mark); await f.ok(classify);
      const modifications = f.calls.filter(call => call[0] === 'modify' && call[1] === kind);
      assert.deepEqual(clone(modifications[0].slice(2)), [target.uuid, 'personal', null, {}, localizationDescription, null]);
    } else {
      await f.rejected(mark, /new copied asset/i); await f.rejected(classify, /workflow.*assets/i);
      assert.equal(f.calls.filter(call => call[0] === 'modify').length, 0);
    }
    const index = f.calls.findIndex(call => call[0] === 'search' && call[1] === kind);
    assert(index >= 0 && index < f.calls.findIndex(call => call[0] === 'create'));
    assert.deepEqual(f.assets.get(identity(kind,'system',`source-${kind}`)), before.find(([key]) => key === identity(kind,'system',`source-${kind}`))[1]);
  }
  assert.equal(f.calls.filter(call => call[0] === 'create').length, 1); f.stop();
}
console.log('PASS: localized new associations are owned; existing UUIDs stay read-only; copy_mark passes the required empty property object.');
for (const kind of ['symbol','footprint']) {
  for (const malformed of [null, {}, [{uuid:'x',libraryUuid:'wrong',name:'Distinct'}],
      [{uuid:'x',libraryUuid:'personal',name:'Distinct'},{uuid:'x',libraryUuid:'personal',name:'Distinct'}],
      [{uuid:'x',libraryUuid:'personal'}], [{uuid:'x x',libraryUuid:'personal',name:'Distinct'}]]) {
    const f = await fixture(), request = crossDevice(f);
    f.state.searchHook = asset => asset === kind ? malformed : [];
    await f.rejected(request, /enumerate|inventory|names.*unavailable/i);
    assert.equal(f.calls.filter(call => call[0] === 'create').length, 0); f.stop();
  }
  for (const repeatPage of [true,false]) {
    const f = await fixture(), request = crossDevice(f);
    f.state.searchHook = (asset,args) => asset !== kind ? [] : Array.from({length:100}, (_,i) => ({
      uuid:`inventory-${repeatPage ? 0 : args.at(-1)}-${i}`,libraryUuid:'personal',name:`Distinct ${i}` }));
    await f.rejected(request, /repeated association|exceeded ten pages/i);
    assert.equal(f.calls.filter(call => call[0] === 'create').length, 0); f.stop();
  }
  for (const sameUuid of [false,true]) {
    const f = await fixture(), request = crossDevice(f);
    f.add(kind,'personal',sameUuid ? `source-${kind}` : `conflict-${kind}`).name = `  ORIGINAL ${kind.toUpperCase()}  `;
    await f.rejected(request,/name already exists/i);
    assert.equal(f.calls.filter(call => call[0] === 'create').length,0); f.stop();
  }
  for (const name of [null,'','   ',17]) {
    const f = await fixture(), request = crossDevice(f);
    f.assets.get(identity(kind,'system',`source-${kind}`)).name=name;
    await f.rejected(request,/source association name is unavailable/i);
    assert.equal(f.calls.filter(call => call[0] === 'create').length,0); f.stop();
  }
}
console.log('PASS: complete bounded inventories and valid source names are required; case-insensitive collisions block hidden dialogs before create.');
for (const corrupt of [
  device => device.libraryUuid='wrong',
  device => device.association.symbol={uuid:'existing-symbol',libraryUuid:'third'},
  device => device.association.symbol={uuid:'missing-symbol',libraryUuid:'personal'},
  device => device.association.symbol={uuid:'bad uuid',libraryUuid:'personal'},
]) {
  const f = await fixture(), request=crossDevice(f,['symbol']); f.state.deviceCreateHook=corrupt;
  await f.rejected(request,/identity.*unverified|not localized|does not resolve/i);
  assert.equal(f.calls.filter(call => call[0] === 'create').length,1);
  assert.equal(f.calls.filter(call => call[0] === 'modify').length,0); f.stop();
}
console.log('PASS: invalid post-create identity and associations never trigger metadata writes or repeat native create.');

{
  const f = await fixture();
  let tree = [{uuid:'source', name:'OTool', children:[]}, {uuid:'target', name:'OTool_eda', children:[]}];
  f.eda.lib_Classification.getAllClassificationTree = async () => clone(tree);
  f.eda.lib_Classification.deleteByUuid = async (_lib, uuid) => { tree = tree.filter(r=>r.uuid!==uuid); return true; };
  const asset = f.assets.get(identity('symbol','personal','existing-symbol'));
  asset.classification = {libraryUuid:'personal',libraryType:'2',primaryClassificationUuid:'source'};
  const p = {kind:'symbol',libraryUuid:'personal',plan_id:'a'.repeat(32)};
  const snap = await f.ok({...p,mode:'merge_snapshot'});
  assert.equal(snap.tree.length,2);
  await f.rejected({...p,libraryUuid:'team',mode:'merge_snapshot'},/personal/i);
  await f.rejected({...p,mode:'merge_delete_empty',uuid:'source',name:'OTool'},/not empty/i);
  asset.name = 'originalcase';
  asset.optional = undefined;
  // Preserve undefined fields exactly as the native getter does; JSON cloning
  // would hide this V3 shape and fail to exercise the wire-format boundary.
  f.eda.lib_Symbol.get = async () => ({...asset});
  const expected = {...clone(asset), optional:null}, destination = {libraryUuid:'personal',libraryType:'2',primaryClassificationUuid:'target'};
  await f.rejected({...p,mode:'merge_classify',uuid:asset.uuid,expected:{...expected,name:'stale'},classification:destination},/changed/i);
  await f.rejected({...p,mode:'merge_classify',uuid:asset.uuid,expected,classification:{...destination,libraryUuid:'other'}},/destination/i);
  await f.rejected({...p,mode:'merge_classify',uuid:asset.uuid,expected,classification:destination,preserved_name:'UnrelatedName'},/display name/i);
  const moved = await f.ok({...p,mode:'merge_classify',uuid:asset.uuid,expected,classification:destination,preserved_name:'OriginalCase'});
  assert.deepEqual(clone(moved.classification),destination);
  assert.equal(f.calls.filter(c=>c[0]==='modify').at(-1)[4],'OriginalCase');
  asset.name='originalcase';
  await f.ok({...p,mode:'merge_restore_name',uuid:asset.uuid,expected:{...clone(asset),optional:null},classification:destination,restored_name:'OriginalCase'});
  assert.equal(asset.name,'OriginalCase');
  await f.ok({...p,mode:'merge_delete_empty',uuid:'source',name:'OTool'});
  assert.equal(tree.length,1);
  f.state.searchHook=()=>Array.from({length:100},()=>({...asset}));
  await f.rejected({...p,mode:'merge_snapshot'},/repeated/i);
  f.stop();
}
console.log('PASS: personal merge rejects stale/cross-library moves, nonempty categories and repeated enumeration.');

{
  const f = await fixture(), uuid = 'old-device', creation = 'a'.repeat(32);
  const device = f.add('device', 'personal', uuid);
  device.name = 'Old socket';
  device.description = `OTool plan ${creation}; source: fixture`;
  device.property = {otherProperty:{'OTool Plan':creation,'OTool Origin':'custom-library'}};
  const request = {mode:'device_delete',kind:'device',libraryUuid:'personal',uuid,
    plan_id:'b'.repeat(32),creation_plan_id:creation,name:'Old socket',expected:clone(device)};
  const before = clone([...f.assets]);
  await f.rejected({...request,name:'Wrong socket'}, /name|identity/i);
  await f.rejected({...request,expected:{...request.expected,description:'stale'}}, /changed/i);
  await f.rejected({...request,kind:'symbol',uuid:'existing-symbol'}, /personal.*device/i);
  await f.rejected({...request,libraryUuid:'team'}, /personal.*device/i);
  assert.deepEqual(clone([...f.assets]),before);
  const result = await f.ok(request);
  assert.equal(result.accepted,true);
  assert.equal(f.assets.has(identity('device','personal',uuid)),false);
  assert.equal(f.assets.has(identity('symbol','personal','existing-symbol')),true);
  assert.equal(f.assets.has(identity('footprint','personal','existing-footprint')),true);
  assert.deepEqual(f.calls.filter(c=>c[0]==='delete').map(c=>c.slice(1)),[['device',uuid,'personal']]);
  f.stop();
}
console.log('PASS: exact owned personal-device deletion checks the backup in the host and preserves other assets.');

// Current-device footprint reuse changes only its exact association/description.
{
  const f=await fixture(), device=f.add('device','personal','usb-device'), fp=f.add('footprint','personal','usb-fp');
  device.description='old'; device.association={symbol:{uuid:'sym',libraryUuid:'personal'},footprint:{uuid:'old-fp',libraryUuid:'personal'},images:['keep']};
  device.property={name:'resolved getter name',designator:'USB?',addIntoBom:true,
    otherProperty:{Symbol:'sym',Footprint:'old-fp',Name:'={Manufacturer Part}','3D Model':'keep-model'}};
  let writes=0;
  f.eda.lib_Device.modify=async (uuid,lib,name,classification,association,description,property)=>{
    writes++; assert.equal(uuid,device.uuid); assert.equal(lib,'personal');
    assert.equal(name,device.name); assert.deepEqual(clone(classification),device.classification);
    assert.deepEqual(clone(association.symbol),device.association.symbol);
    assert.deepEqual(clone(association.images),device.association.images);
    assert.equal(property.otherProperty['3D Model'],'keep-model');
    assert.deepEqual(Object.keys(property),['otherProperty']);
    assert.equal(property.otherProperty.Name,'={Manufacturer Part}');
    device.association=clone(association);device.description=description;device.property=clone(property);return true;
  };
  const p={mode:'device_footprint_update',kind:'device',uuid:device.uuid,libraryUuid:'personal',plan_id:'e'.repeat(32),expected:clone(device),
    footprint_ref:{uuid:fp.uuid,libraryUuid:'personal'},expected_footprint:clone(fp),description:'User current holes'};
  await f.rejected({...p,expected:{...p.expected,description:'stale'}},/changed/i);
  await f.rejected({...p,footprint_ref:{uuid:fp.uuid,libraryUuid:'foreign'}},/personal|reference/i);
  await f.rejected({...p,expected_footprint:{...p.expected_footprint,name:'stale'}},/changed/i);
  await f.rejected({...p,description:'bad\ntext'},/description/i);
  await f.rejected({...p,properties:{Symbol:'wrong'}},/unsupported|field/i);
  assert.equal(writes,0);
  await f.ok(p);
  assert.equal(writes,1);assert.deepEqual(device.association.footprint,{uuid:fp.uuid,libraryUuid:'personal'});
  assert.equal(device.description,p.description);assert.equal(device.property.otherProperty.Footprint,fp.uuid);
  assert.equal(device.property.otherProperty.Description,p.description);
  f.stop();
}
console.log('PASS: scoped device footprint binding preserves unrelated associations and properties.');

{
  const f=await fixture(), fp=f.add('footprint','personal','usb-fp');fp.description='old';let writes=0;
  f.eda.lib_Footprint.modify=async (uuid,lib,name,classification,description,otherProperty,model3D)=>{
    writes++;assert.equal(uuid,fp.uuid);assert.equal(lib,'personal');assert.equal(name,fp.name);
    assert.deepEqual(clone(classification),fp.classification);assert.equal(otherProperty,undefined);assert.equal(model3D,undefined);
    fp.description=description;return true;
  };
  const p={mode:'footprint_description_update',kind:'footprint',uuid:fp.uuid,libraryUuid:'personal',plan_id:'f'.repeat(32),expected:clone(fp),description:'1/4 drill1.6;2/3 drill1.2'};
  await f.rejected({...p,expected:{...p.expected,name:'stale'}},/changed/i);
  await f.rejected({...p,description:'x'.repeat(256)},/description/i);
  await f.rejected({...p,kind:'symbol'},/footprint/i);
  assert.equal(writes,0);await f.ok(p);assert.equal(writes,1);assert.equal(fp.description,p.description);f.stop();
}
console.log('PASS: footprint description update does not write geometry or other fields.');
