import {commandHost} from './test-host.mjs';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

const sourceHead = {header:{ type:'DOCHEAD' }, properties:{ uuid:'sheet', docType:'SCH_PAGE', customField:'keep' }};
const body = '{"type":"COMPONENT","id":"instance"}||{}|\n';
const nativeSource = (properties = {}, pageBody = body) =>
  `${JSON.stringify(sourceHead.header)}||${JSON.stringify({...sourceHead.properties,...properties})}|\n${pageBody}`;
const source = nativeSource({client:'original',updateTime:1,version:1});
const bodyHash = createHash('sha256').update(body).digest('hex');
const changes = [];
const current = { uuid:'sheet', tabId:'sheet@project', documentType:1, parentProjectUuid:'project' };
let returnedSource = source;
let switchOnRead = false;
const eda = {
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

const {request} = commandHost(eda);
const params = {project_id:'project',document_id:'sheet',primitive_id:'instance',unique_id:'unique',designator:'R1',
  new_library_uuid:'library',new_device_name:'part',source_body_sha256:bodyHash,source_head:sourceHead};

const execute = (_scenario, action, parameters) => request(action, parameters);

const caps = await execute('capabilities','api.capabilities',{paths:['sch_SourcePrimitiveComponent.replace']});
assert.equal(caps.result.scoped_component_replacement,true);
const wrong = await execute('wrong-project','schematic.component.replace',{...params,project_id:'other'});
assert.equal(wrong.ok,false);
assert.match(wrong.error,/Active tab changed/);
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
assert.match(staleHead.error,/backed-up page \(DOCHEAD\)/);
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

// Large native text containing literal escape sequences, non-BMP characters
// and a genuine replacement character must round-trip without normalization.
const text = 'a'.repeat(700000) + '顶部 Ω 🧰 \uFFFD \\u90e8';
const largeBody = body + '{"type":"TEXT","id":"note"}||' + JSON.stringify({text});
returnedSource = nativeSource({}, largeBody);
const captured = await request('api.call', {document_id:'sheet',path:'sys_FileManager.getDocumentSource',args:[]});
assert.equal(captured.result, returnedSource);
const exact = {...params, new_device_name:'卧插 🧰',
  source_body_sha256:createHash('sha256').update(captured.result.slice(captured.result.indexOf('\n') + 1)).digest('hex')};
returnedSource = returnedSource.replace('部', '\uFFFD'.repeat(3));
const damaged = await request('schematic.component.replace',exact);
assert.match(damaged.error, /backed-up page \(body SHA-256\)/);
assert.equal(changes.length, 1);
returnedSource = captured.result;
const accepted = await request('schematic.component.replace',exact);
assert.equal(accepted.ok, true, accepted.error);
assert.equal(changes.length, 2);
assert.equal(changes[1].name, exact.new_device_name);
const staged = [];
const originalGet = eda.sch_PrimitiveComponent.get;
eda.sch_PrimitiveComponent.get = async () => ({...await originalGet(),getState_Rotation:()=>0,
  getState_Mirror:()=>false,getState_X:()=>5,getState_Y:()=>10,getState_SupplierId:()=>'C87494'});
eda.sch_SourcePrimitiveComponent.add = async args => {staged.push(args);return {ok:true,value:{primitiveId:'temp',designator:'K5'}}};
const turn={...exact,phase:'add',x:5,y:10,mirror:false,rotation:0,switch_half_turn:true,new_device_name:'1TS026A-1400-0550-CT'};
for (const fault of [{x:4},{mirror:true},{rotation:180},{new_device_name:'other'},{switch_half_turn:1}]) {
  const denied=await request('schematic.component.replace_stage',{...turn,...fault});
  assert.equal(denied.ok,false);
}
assert.equal(staged.length,0);
const turned=await request('schematic.component.replace_stage',turn);
assert.equal(turned.ok,true,turned.error);
assert.equal(staged.length,1);
assert.equal(staged[0].rotation,180);
assert.equal(staged[0].mirror,false);
assert.equal(staged[0].x,5);
assert.equal(staged[0].y,10);
eda.sch_PrimitiveComponent.get=originalGet;
let sourceWrites = 0;
eda.sys_FileManager.setDocumentSource = async () => { sourceWrites++; return true; };
const handoff = {project_id:'project', document_id:'sheet', marker_conversion:true,
  expected_tab_id:'sheet@project', expected_document_type:1, path:'sys_FileManager.setDocumentSource',
  source_head:sourceHead, source_body_sha256:exact.source_body_sha256, args:['candidate']};
for (const change of [{source_body_sha256:bodyHash}, {expected_tab_id:null}, {args:[]}, {path:'sch_Document.save'}]) {
  const blocked = await request('api.call', {...handoff,...change});
  assert.equal(blocked.ok,false);
}
assert.equal(sourceWrites,0);
assert.equal((await request('api.call', handoff)).ok,true);
assert.equal(sourceWrites,1);
console.log('PASS: exact large Unicode source and target name, stale backup rejected before native replacement.');
