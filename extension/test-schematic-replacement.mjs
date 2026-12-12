import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import vm from 'node:vm';
import { build } from 'esbuild';

const sourceHead = {header:{ type:'DOCHEAD' }, properties:{ uuid:'sheet', docType:'SCH_PAGE', customField:'keep' }};
const body = '{"type":"COMPONENT","id":"instance"}||{}|\n';
const nativeSource = (properties = {}, pageBody = body) =>
  `${JSON.stringify(sourceHead.header)}||${JSON.stringify({...sourceHead.properties,...properties})}|\n${pageBody}`;
const source = nativeSource({client:'original',updateTime:1,version:1});
const bodyHash = createHash('sha256').update(body).digest('hex');
const changes = [];
const sent = [];
const timers = new Map();
const current = { uuid:'sheet', tabId:'sheet@project', documentType:1, parentProjectUuid:'project' };
let receiver;
let returnedSource = source;
let switchOnRead = false;
const eda = {
  sys_Storage: {
    getExtensionUserConfig:() => ({url:'ws://127.0.0.1:18767/extension',token:'fixture'}),
    async setExtensionUserConfig() { return true; },
  },
  sys_Timer: {
    setTimeoutTimer(id, milliseconds, callback) { timers.set(id,callback); return true; },
    clearTimeoutTimer(id) { timers.delete(id); return true; },
    setIntervalTimer() { return true; },
    clearIntervalTimer() { return true; },
  },
  sys_WebSocket: {
    register(id, url, receive, opened) { receiver = receive; opened?.(); },
    send(id, data) { sent.push(JSON.parse(data)); },
    close() {},
  },
  sys_Environment: { getEditorCurrentVersion:() => '4.1.126' },
  dmt_SelectControl: { getCurrentDocumentInfo:async () => ({...current}) },
  dmt_Schematic: { getCurrentSchematicInfo:async () => ({
    name:'Test Schematic', parentProjectUuid:'project', page:[{uuid:'sheet',name:'Test Page'}],
  }) },
  sys_FileManager: {
    async getDocumentSource() {
      if (switchOnRead) current.tabId = 'other-tab';
      return returnedSource;
    },
  },
  sch_PrimitiveComponent: { get:async () => ({
    getState_PrimitiveId:() => 'instance', getState_ComponentType:() => 'part',
    getState_UniqueId:() => 'unique', getState_Designator:() => 'R1',
  }) },
  sch_SourcePrimitiveComponent: {
    async replace(input) {
      changes.push(JSON.parse(JSON.stringify(input)));
      return {ok:true,value:{primitiveId:'replacement',designator:'R1'}};
    },
  },
};

const built = await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const context = vm.createContext({ eda, TextEncoder });
vm.runInContext(built.outputFiles[0].text,context);
context.runtime.activate();
for (let i=0;i<35;i++) await Promise.resolve();
await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
const params = {project_id:'project',document_id:'sheet',primitive_id:'instance',unique_id:'unique',designator:'R1',
  new_library_uuid:'library',new_device_name:'part',source_body_sha256:bodyHash,source_head:sourceHead};

async function execute(id, action, parameters) {
  await receiver({data:JSON.stringify({type:'execute',id,action,parameters})});
  return sent.find(frame => frame.type==='result' && frame.id===id);
}

const caps = await execute('capabilities','api.capabilities',{paths:['sch_SourcePrimitiveComponent.replace']});
assert.equal(caps.result.scoped_component_replacement,true);
const wrong = await execute('wrong-project','schematic.component.replace',{...params,project_id:'other'});
assert.equal(wrong.ok,false);
assert.match(wrong.error,/target is not/);
const wrongPart = await execute('wrong-instance','schematic.component.replace',{...params,unique_id:'other'});
assert.equal(wrongPart.ok,false);
assert.match(wrongPart.error,/identity changed/);
returnedSource=nativeSource({}, `${body}changed page body`);
const stale = await execute('stale','schematic.component.replace',params);
assert.equal(stale.ok,false);
assert.match(stale.error,/backed-up page/);
returnedSource=nativeSource({customField:'changed'});
const staleHead = await execute('changed-head','schematic.component.replace',params);
assert.equal(staleHead.ok,false);
assert.match(staleHead.error,/backed-up page/);
returnedSource=source;
switchOnRead=true;
const switched = await execute('switched','schematic.component.replace',params);
assert.equal(switched.ok,false);
assert.match(switched.error,/target changed/);
assert.equal(changes.length,0);
switchOnRead=false;
current.tabId='sheet@project';
const raw = await execute('raw','api.call',{document_id:'sheet',path:'sch_SourcePrimitiveComponent.replace',args:[params]});
assert.equal(raw.ok,false);
assert.match(raw.error,/scoped workflow/);
assert.equal(changes.length,0);

returnedSource=nativeSource({client:'reloaded',updateTime:2,version:2});
const valid = await execute('valid','schematic.component.replace',params);
assert.equal(valid.ok,true,valid.error);
assert.equal(valid.result.value.primitiveId,'replacement');
assert.deepEqual(changes,[{projectId:'project',schematicName:'Test Schematic',pageName:'Test Page',primitiveId:'instance',libraryUuid:'library',name:'part'}]);
context.runtime.deactivate();
console.log('PASS: guarded native replacement requires the exact schematic, component identity and backup hash, and calls the official writer only once.');
