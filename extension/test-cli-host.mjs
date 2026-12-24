import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {randomUUID} from 'node:crypto';
import {frame, unframe} from './test-host.mjs';

const js = execFileSync(process.execPath, [fileURLToPath(new URL('./build-cli.mjs', import.meta.url))], {encoding:'utf8'});
const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
const invokeAdapter = new AsyncFunction('eda', '__CLI__', js);
const run = async (eda, {args}) => unframe(await invokeAdapter(eda, {args:frame(args)}));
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
const corrupted = frame(first.args);
corrupted.json += ' ';
await assert.rejects(invokeAdapter(eda, {args:corrupted}), /Invalid CLI request frame/);
assert.equal(reads, 0);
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
// Library saves share a scheduling key with the plan. The editor document
// itself has no project, and the companion schematic has a real project.
for (const type of [2, 4]) {
  for (const fault of ['none', 'old', 'owner', 'tab', 'project', 'type', 'scope', 'after']) {
    const doc = {uuid:'asset', parentLibraryUuid:'personal', tabId:'asset@personal', documentType:type};
    let saves = 0;
    const mock = {
      dmt_SelectControl: {getCurrentDocumentInfo: async () => doc},
      sys_FileManager: {getDocumentSource: async () => 'source'},
      [type === 2 ? 'sch_Document' : 'pcb_Document']: {save: async () => {
        saves++;
        if (fault === 'after') doc.tabId = 'asset@other';
        return true;
      }},
    };
    const command = (path) => {
      const item = input();
      item.args.project = fault === 'scope' ? 'library:other' : 'library:personal';
      item.args.tab = 'asset@personal';
      item.args.request.parameters = {document_id:'asset', path, args:[],
        ...fault === 'old' ? {} : {expected_library_uuid:'personal', expected_library_type:type}};
      return run(mock, item);
    };
    if (fault === 'owner') doc.parentLibraryUuid = 'other';
    if (fault === 'tab') doc.tabId = 'asset@other';
    if (fault === 'project') doc.parentProjectUuid = 'project';
    if (fault === 'type') doc.documentType = 1;
    const source = await command('sys_FileManager.getDocumentSource');
    assert.equal(source.ok, ['none','after'].includes(fault), source.error);
    if (fault === 'old') assert.match(source.error, /Active tab changed/);
    const saved = await command(type === 2 ? 'sch_Document.save' : 'pcb_Document.save');
    assert.equal(saved.ok, fault === 'none', saved.error);
    assert.equal(saves, ['none','after'].includes(fault) ? 1 : 0);
  }
}
console.log('Library API calls pin exact projectless symbol and footprint editors before and after dispatch.');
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
{
  let complete, started;
  const pending = new Promise(resolve => {complete = resolve;});
  const entered = new Promise(resolve => {started = resolve;});
  let count = 0;
  const host = {...eda, sch_SelectControl: {doSelectPrimitives: () => {count++; started(); return pending;}},
    sys_FileManager: {getDocumentSource: async () => 'sheet'},
    lib_Device: {search: async () => ['found']}};
  const invoke = (path, args = []) => {
    const item = input();
    Object.assign(item.args.request.parameters, {path, args});
    return run(host, item);
  };
  const prior = invoke('sch_SelectControl.doSelectPrimitives', [['part']]);
  await entered;
  assert.equal((await invoke('sys_FileManager.getDocumentSource')).result, 'sheet');
  assert.deepEqual((await invoke('lib_Device.search', ['fixture'])).result, ['found']);
  for (const path of ['sch_SelectControl.doSelectPrimitives', 'sch_PrimitiveComponent.delete',
                      'sch_Netlist.getNetlist', 'sch_Document.save', 'dmt_EditorControl.activateDocument']) {
    const result = await invoke(path);
    assert.equal(result.ok, false);
    assert.match(result.error, /Selection pending/);
  }
  assert.equal(count, 1);
  complete(true);
  assert.equal((await prior).ok, true);
  assert.equal(globalThis.__exiaor_cli_session_v1.busy, false);
  assert.equal(globalThis.__exiaor_cli_session_v1.selectionRequest, null);
}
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

// The page mode never accepts caller-provided paths or touches another tab.
async function componentPage(ids, options = {}) {
  const item = input();
  const trace = [];
  current.tabId = item.args.tab = 'page@project';
  current.documentType = options.type ?? 1;
  item.args.request.action = 'api.read_batch';
  item.args.request.parameters = {
    mode: 'schematic.components', project_id: 'project', document_id: 'page', ...options.extra,
  };
  eda.sch_PrimitiveComponent = {
    async getAllPrimitiveId(kind, all) {
      assert.equal(kind, null);
      assert.equal(all, false);
      trace.push('ids');
      if (options.switchAt === 'ids') current.tabId = 'other';
      return ids;
    },
    async get(request) {
      trace.push('get');
      assert.deepEqual(request, ids);
      assert.ok(request.length > 0 && request.length <= 20);
      if (options.switchAt === 'get') current.parentProjectUuid = 'other';
      if (options.timeout) throw new Error('no response');
      if (options.drift) ids.push('added');
      return request.map(id => ({getState_PrimitiveId: () => id, getState_ComponentType: () => 'part'}));
    },
  };
  const reply = await run(eda, item);
  Object.assign(current, {tabId:'tab', documentType:1, parentProjectUuid:'project'});
  return {reply, trace};
}
for (const size of [0, 1, 20, 21, 275]) {
  const ids = Array.from({length:size}, (_, i) => 'c' + i);
  const {reply, trace} = await componentPage(ids);
  assert.equal(reply.ok, true, reply.error);
  assert.deepEqual(reply.result.ids, ids);
  if (size <= 20) {
    assert.deepEqual(trace, size ? ['ids','get','ids'] : ['ids','ids']);
    assert.deepEqual(reply.result.after, ids);
    assert.deepEqual(reply.result.objects.map(row => row.PrimitiveId), ids);
  } else {
    assert.deepEqual(trace, ['ids']);
    assert.deepEqual(Object.keys(reply.result), ['ids']);
  }
}
const drift = await componentPage(['a'], {drift:true});
assert.deepEqual(drift.reply.result.ids, ['a']);
assert.deepEqual(drift.reply.result.after, ['a','added']);
for (const [ids, options, trace] of [
  [['x','x'], {}, ['ids']], [[''], {}, ['ids']], [[1], {}, ['ids']],
  [['x'], {switchAt:'ids'}, ['ids']], [['x'], {switchAt:'get'}, ['ids','get']],
  [['x'], {timeout:true}, ['ids','get']], [['x'], {type:3}, []],
  [['x'], {extra:{calls:[]}}, []], [['x'], {extra:{path:'sch_PrimitiveComponent.create'}}, []],
]) {
  const attempt = await componentPage(ids, options);
  assert.equal(attempt.reply.ok, false);
  assert.deepEqual(attempt.trace, trace);
}
console.log('Schematic reads OK: fixed methods, bounded components, independent identities and document guards.');

// The PCB document can retain the same UUID across views. Both boundaries matter.
for (const change of ['stable','before','tab','type','project','tooMany','pinnedType']) {
  const doc = { uuid:'board', parentProjectUuid:'project', tabId:'tab', documentType:3 };
  if (change === 'before') doc.tabId = 'other';
  let calls = 0;
  const mock = {
    dmt_SelectControl: {getCurrentDocumentInfo: async () => ({...doc})},
    pcb_Primitive: {getPrimitivesBBox: async () => {
      calls++;
      if (change === 'tab') doc.tabId = 'other';
      if (change === 'type') doc.documentType = 1;
      if (change === 'project') doc.parentProjectUuid = 'other';
      return [1, 2];
    }},
  };
  const item = input();
  item.args.request.action = 'api.read_batch';
  item.args.request.parameters = {document_id:'board', project_id:'project',
    calls:Array.from({length:change === 'tooMany' ? 65 : 1}, () =>
      ({path:'pcb_Primitive.getPrimitivesBBox',args:[['object']]}))};
  if (change === 'pinnedType') Object.assign(item.args.request.parameters,
    {expected_tab_id:'tab',expected_document_type:1});
  const reply = await run(mock, item);
  assert.equal(reply.ok, change === 'stable', change);
  assert.equal(calls, ['before','tooMany','pinnedType'].includes(change) ? 0 : 1, change);
}
console.log('PCB batches OK: seven stable, oversized and changed-target cases.');

for (const change of ['stable','wrongTab','wrongType','during']) {
  const doc = {uuid:'board', tabId:'tab', documentType:3, parentProjectUuid:'project'};
  let saves = 0;
  const mock = {
    dmt_SelectControl:{getCurrentDocumentInfo:async () => ({...doc})},
    pcb_Document:{save:async () => {
      saves++;
      if (change === 'during') doc.tabId = 'another';
      return true;
    }},
  };
  const item = input();
  item.args.request.parameters = {document_id:'board', project_id:'project', path:'pcb_Document.save', args:[],
    expected_tab_id:change === 'wrongTab' ? 'old' : 'tab', expected_document_type:change === 'wrongType' ? 1 : 3};
  const reply = await run(mock, item);
  assert.equal(reply.ok, change === 'stable', reply.error);
  assert.equal(saves, ['stable','during'].includes(change) ? 1 : 0, change);
}
console.log('PCB save OK: validate pinned tab and type before and after a single native call.');

{
  // A getter and even a successful PCB save can reflect canvas-only changes.
  // Exercise the actual CLI boundary with both handles and literal IDs.
  const doc = {uuid:'board', tabId:'tab', documentType:3, parentProjectUuid:'project'};
  const row = (type,id,p) => JSON.stringify({type,id})+'||'+(p ? JSON.stringify(p) : '')+'|\n';
  const geometry = {centerX:10,centerY:20,holeDiameter:12,viaDiameter:24};
  const head = row('DOCHEAD',undefined,{docType:'PCB',uuid:'board'});
  const base = head + row('COMPONENT','part',{}) +
    row('PAD_NET',JSON.stringify(['PAD_NET','part','pin','v1']),{padNet:'GND'}) +
    row('VIA','partStandalone',geometry) + row('VIA','v2',geometry);
  let source = base, drift = false, reads = 0;
  const writes = [];
  const mock = {
    dmt_SelectControl:{getCurrentDocumentInfo:async () => ({...doc})},
    sys_FileManager:{getDocumentSource:async () => {
      reads++;
      if (drift) doc.tabId = 'other';
      return source;
    }},
    pcb_PrimitiveVia:{
      get:async id => ({getState_PrimitiveId:() => id,getState_PrimitiveType:() => 'Via'}),
      modify:async (id,change) => { writes.push(['modify',id,change]); return {PrimitiveId:id}; },
      delete:async ids => { writes.push(['delete',ids]); return true; },
      create:async () => ({PrimitiveId:'new'}),
    },
  };
  const call = async (method,...args) => {
    const item = input();
    item.args.request.parameters = {document_id:'board',project_id:'project',
      path:'pcb_PrimitiveVia.'+method,args,document_write_only:method!=='get'};
    return run(mock,item);
  };
  const child = (await call('get','partv1')).result, root = (await call('get','partStandalone')).result;
  assert.ok(child.$handle && root.$handle);
  assert.equal((await call('create','GND',1,2,12,24)).ok,true);
  assert.equal(reads,0);
  for (const target of ['partv1',{$handle:child.$handle,PrimitiveId:'v2'}]) {
    for (const result of [await call('modify',target,{x:123,diameter:18}),
        await call('delete',target),await call('delete',['v2',target])]) {
      assert.equal(result.ok,false);
      assert.match(result.error,/Footprint via.*PAD_NET/);
    }
  }
  for (source of [base + row('VIA','partv1',geometry), head,
      head + row('VIA','partv1',{...geometry,parentId:'part'}),
      head + row('VIA','partv1',geometry) + row('VIA','partv1',null),
      base.replace('"board"','"other"'), base + head, '', 'unreadable']) {
    assert.equal((await call('modify','partv1',{x:1})).ok,false);
  }
  source = base.replace('"board"','"other"');
  assert.equal((await call('delete','v2')).ok,false);
  source = base;
  assert.equal((await call('delete',['v2','missing'])).ok,false);
  assert.equal((await call('delete',[])).ok,false);
  assert.equal((await call('modify',['v2'],{x:20})).ok,false);
  assert.equal((await call('modify',{PrimitiveId:'v2'},{x:20})).ok,false);
  drift = true;
  assert.equal((await call('delete','v2')).ok,false);
  assert.deepEqual(writes,[]);
  drift = false; doc.tabId = 'tab';
  assert.equal((await call('modify',root,{x:12})).result.PrimitiveId,'partStandalone');
  assert.equal((await call('delete',['v2',root])).result,true);
  assert.deepEqual(writes,[['modify','partStandalone',{x:12}],['delete',['v2','partStandalone']]]);
}
console.log('PCB via ownership OK: refused child IDs, handles, mixed deletes, stale or absent source and tab drift before dispatch. Standalone vias remain writable.');
