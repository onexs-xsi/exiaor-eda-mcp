import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const compiled = await build({ entryPoints: ['src/index.ts'], bundle: true, format: 'iife', globalName: 'runtime', write: false });
async function fixture({ project = ['ready'], document = ['ready'], drift = false, wrongProject = false, tree = true,
  waitDocument = true, action = 'documents.ready', extra = {}, canvas = {ok:true},
  overlap = {pageUuid:'sheet',checkedCount:49,overlaps:[],uncheckedComponents:[]},
  folder = false, waitResult = {ok:true,value:{notApplicable:true,waitedMs:0}} } = {}) {
  const sent = [], calls = [], timers = new Map();
  let receiver, now = 1000000, docReads = 0;
  const current = { uuid: 'sheet', parentProjectUuid: wrongProject ? 'other' : 'project', tabId: 'sheet@project', documentType: 1 };
  const state = (values) => values.length > 1 ? values.shift() : values[0];
  const eda = {
    sys_Storage: { getExtensionUserConfig: () => ({url:'ws://127.0.0.1:18767/extension',token:'fixture'}), async setExtensionUserConfig() {} },
    sys_Timer: { setIntervalTimer() {}, clearIntervalTimer() {},
      setTimeoutTimer(id, ms, fn) { timers.set(id, fn); if (ms === 100) queueMicrotask(() => { now += 100; if (timers.has(id)) fn(); }); },
      clearTimeoutTimer(id) { timers.delete(id); } },
    sys_WebSocket: { register(id, url, receive, open) { receiver = receive; open(); },
      send(id, raw) { sent.push(JSON.parse(raw)); }, close() {} },
    dmt_SelectControl: { async getCurrentDocumentInfo() { return { ...current }; } },
    dmt_Project: {
      async waitForReady(id, timeout) { calls.push(['tree', id]); assert.equal(timeout,12000); return tree; },
      async getReadyState(id) { calls.push(['project', id]); return state(project); } },
    dmt_EditorControl: { async waitForDocumentReady(id, timeout) {
      calls.push(['wait_document', id]); assert.ok(timeout>0 && timeout<=12000); return waitDocument;
    }, async getDocumentReadyState(id) {
      calls.push(['document', id]); if (drift && ++docReads === 1) current.parentProjectUuid = 'other'; return state(document);
    } },
    sch_Document: { async waitForAllDocsConsistent() { calls.push(['canvas']); return canvas; },
      async checkComponentOverlaps() { calls.push(['overlaps']); return overlap; } },
    sch_SourceDocument: { async getPersistState({projectId}) {
      calls.push(['persistence', projectId]); return {ok:true,value:{isFolder:folder,pendingDocs:[],pendingManifest:false}};
    }, async waitForPersistReady({projectId,docIds}) {
      calls.push(['wait_persist', projectId, ...docIds]); return waitResult;
    } },
    sch_Drc: { async check() { calls.push(['drc']); return []; } },
  };
  class Clock extends Date { static now() { return now; } }
  const context = vm.createContext({ eda, Date: Clock }); vm.runInContext(compiled.outputFiles[0].text, context);
  context.runtime.activate(); for (let i=0;i<30;i++) await Promise.resolve();
  await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
  await receiver({data:JSON.stringify({type:'execute',id:'ready',action,
    parameters:{project_id:'project',document_id:'sheet',...extra}})});
  context.runtime.deactivate();
  return { response:sent.find(x=>x.type==='result'), calls };
}

let f = await fixture();
assert.equal(f.response.ok,true,f.response.error);
assert.equal(f.response.result.readiness.polls,1);
assert.equal(f.response.result.readiness.persistence_verified,false);
assert.equal(f.response.result.readiness.project_tree_ready,true);
assert.deepEqual(f.calls,[['tree','project'],['wait_document','sheet@project'],['project','project'],['document','sheet@project']]);
for (const bad of ['failed','unknown',null]) {
  f=await fixture({document:[bad]});assert.equal(f.response.ok,false);assert.equal(f.calls.length,4);
}
f=await fixture({document:['loading'],waitDocument:false});assert.equal(f.response.ok,false);assert.match(f.response.error,/timed out/);
assert.equal(f.calls.length,4,'The document is waited on once');
for(const tree of [false,undefined,'ready']) {
  f=await fixture({tree:tree===undefined?null:tree});assert.equal(f.response.ok,false);assert.equal(f.calls.length,1);
}
f=await fixture({wrongProject:true});assert.equal(f.response.ok,false);assert.equal(f.calls.length,0);
f=await fixture({drift:true});assert.equal(f.response.ok,false);assert.match(f.response.error,/target changed/);
f=await fixture({action:'schematic.native',extra:{mode:'review'}});
assert.equal(f.response.ok,true,f.response.error);
assert.equal(f.response.result.overlaps.checked,49);
assert.equal(f.response.result.overlaps.state,'clear');
assert.equal(f.response.result.persistence.state,'cloud');
f=await fixture({action:'schematic.native',extra:{mode:'review'},
  overlap:{pageUuid:'sheet',checkedCount:48,overlaps:[],uncheckedComponents:[{primitiveId:'missed'}]}});
assert.equal(f.response.result.overlaps.state,'incomplete');
assert.equal(f.response.result.overlaps.unchecked,1);
f=await fixture({action:'schematic.native',extra:{mode:'review'},overlap:{pageUuid:'other',checkedCount:49,overlaps:[],uncheckedComponents:[]}});
assert.equal(f.response.ok,false);
f=await fixture({action:'api.call',extra:{path:'sch_Drc.check',args:[]},canvas:{ok:false,timeout:true}});
assert.equal(f.response.ok,false);
assert.deepEqual(f.calls,[['canvas']]);
f=await fixture({action:'api.call',extra:{path:'sch_Drc.check',args:[]}});
assert.equal(f.response.ok,true,f.response.error);
assert.deepEqual(f.calls,[['canvas'],['drc']]);
f=await fixture({action:'schematic.native',extra:{mode:'persist',doc_ids:['sheet','sibling']},
  folder:true,waitResult:{ok:true,value:{waitedMs:10}}});
assert.deepEqual(f.calls,[['wait_persist','project','sheet','sibling']]);
assert.equal(f.response.result.persistence.state,'persisted');
f=await fixture({action:'schematic.native',extra:{mode:'persist',doc_ids:['sibling']}});
assert.equal(f.response.ok,false);
assert.deepEqual(f.calls,[]);
console.log('PASS: native document readiness, exact scope, canvas gate, persistence and overlap coverage.');
