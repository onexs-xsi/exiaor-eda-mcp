import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const sent=[],timers=new Map();let receive,commits=0,corrupt=false,type='part',portNet='ALERT',portCommitNet='',nameWrites=0,nameWriteFails=false;
const library={supplier:'C3640743',other:{enabled:false,count:0,label:''}};
const poses={a:{X:10,Y:20,Rotation:0,Mirror:false},b:{X:100,Y:200,Rotation:0,Mirror:false}};
const metadata={ComponentType:()=>type,Component:()=>({uuid:'device',libraryUuid:'library'}),Symbol:()=>({uuid:'symbol'}),Footprint:()=>({uuid:'footprint'}),SubPartName:()=>'TEST.1',
  Designator:()=>'J1',Name:()=>'={Manufacturer Part}',UniqueId:()=>'unique',Manufacturer:()=>'SAMTEC',ManufacturerId:()=>'QSH-060-01-F-D-A',
  Supplier:()=>'LCSC',SupplierId:()=>library.supplier,OtherProperty:()=>library.other,AddIntoBom:()=>true,AddIntoPcb:()=>true,Net:()=>type==='netport'?portNet:''};
function object(id){
  const obj={getState_PrimitiveId:()=>id,getState_PrimitiveType:()=>'Component'};
  for(const [key,fn] of Object.entries(metadata))obj['getState_'+key]=fn;
  for(const key of ['X','Y','Rotation','Mirror'])obj['getState_'+key]=()=>poses[id][key];
  let pendingNet,asynchronous=false;
  obj.getState_Net=()=>type==='netport'&&asynchronous?'':metadata.Net();
  obj.toAsync=()=>{asynchronous=true;return obj;};obj.setState_Net=value=>{pendingNet=value;return obj;};
  for(const key of ['X','Y','Rotation','Mirror'])obj['setState_'+key]=value=>{poses[id][key]=value;return obj;};
  obj.done=async()=>{commits++;if(type==='netport')portNet=portCommitNet;if(corrupt)library.supplier=null;return obj;};
  return obj;
}
const eda={
  sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
  sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);return true;},clearTimeoutTimer(id){timers.delete(id);return true;},setIntervalTimer(){return true;},clearIntervalTimer(){return true;}},
  sys_WebSocket:{register(id,url,receiver,opened){receive=receiver;void opened();},send(id,data){sent.push(JSON.parse(data));},close(){}},
  dmt_SelectControl:{async getCurrentDocumentInfo(){return {uuid:'sheet',tabId:'sheet@project',documentType:1,parentProjectUuid:'project'};}},
  sys_Environment:{getEditorCurrentVersion(){return '4.1.71';}},
  sch_PrimitiveAttribute:{async getAll(){return [await this.get()];},async get(){return {getState_Key:()=>'Name',getState_Value:()=>portNet||null,getState_PrimitiveId:()=>'port-name',getState_ParentPrimitiveId:()=>'a'};},
    async modify(id,patch){nameWrites++;assert.equal(id,'port-name');assert.deepEqual(Object.keys(patch),['value']);if(nameWriteFails)throw new Error('Unknown attribute effect');portNet=patch.value;}},
  sch_PrimitiveComponent:{async get(id){return object(id);},modify(){throw new Error('Unsafe native partial modify must not run');},
    async getAllPinsByPrimitiveId(id){return [{...Object.fromEntries(Object.entries({X:poses[id].X,Y:poses[id].Y,PinNumber:'1',PinName:'ALERT',PinLength:10,PinShape:0,NoConnected:false}).map(([k,v])=>['getState_'+k,()=>v]))}];}},
};
const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const context={eda};vm.createContext(context);vm.runInContext(built.outputFiles[0].text,context);context.runtime.activate();
for(let i=0;i<25;i++)await Promise.resolve();
await receive({data:JSON.stringify({type:'welcome', authorized:true})});
async function patch(id,props){await receive({data:JSON.stringify({type:'execute',id,action:'api.call',parameters:{document_id:'sheet',path:'sch_PrimitiveComponent.modify',args:['a',props]}})});return sent.find(v=>v.type==='result'&&v.id===id);}
let r=await patch('geometry',{rotation:180,mirror:true,x:234.99999999999997});
assert.equal(r.ok,true,r.error);assert.equal(r.result.SupplierId,'C3640743');assert.equal(r.result.Mirror,true);
assert.deepEqual(library.other,{enabled:false,count:0,label:''});assert.deepEqual(poses.b,{X:100,Y:200,Rotation:0,Mirror:false});
const before=commits;r=await patch('invalid',{rotation:null});assert.equal(r.ok,false);assert.equal(commits,before);
for (const field of ['constructor', 'toString', 'component', 'net']) {
  r = await patch('unsupported-' + field, { [field]: 'bad' });
  assert.equal(r.ok, false);
  assert.match(r.error, /Unsupported component patch fields/);
  assert.equal(commits, before);
}
type='netport';r=await patch('marker',{rotation:0});assert.equal(r.ok,false);assert.equal(commits,before);type='part';
corrupt=true;r=await patch('corruption',{rotation:90});assert.equal(r.ok,false);assert.match(r.error,/unrequested metadata/);assert.equal(commits,before+1);
console.log('PASS: geometry setters preserve inherited/falsy metadata and other instances; invalid/type-incompatible writes are rejected; metadata mutation is reported without retry.');

corrupt=false;library.supplier='C3640743';type='netport';
async function portPatch(id,pose){await receive({data:JSON.stringify({type:'execute',id,action:'netport.geometry',parameters:{document_id:'sheet',primitive_id:'a',pose}})});return sent.find(v=>v.type==='result'&&v.id===id);}
const portBefore=commits;
r=await portPatch('port-rotation',{rotation:180});assert.equal(r.ok,true,r.error);assert.equal(commits,portBefore+1);
assert.equal(portNet,'ALERT','Geometry commits must preserve the original net');
r=await portPatch('port-move',{x:999});assert.equal(r.ok,false);assert.match(r.error,/anchor/);assert.equal(commits,portBefore+1);
r=await portPatch('port-net',{net:'OTHER'});assert.equal(r.ok,false);assert.equal(commits,portBefore+1);
type='part';r=await portPatch('port-part',{rotation:0});assert.equal(r.ok,false);assert.equal(commits,portBefore+1);
console.log('PASS: dedicated netport geometry preserves anchor/identity, rejects translation, net edits and ordinary parts before writing.');
assert.equal(nameWrites,1);
type='netport';portCommitNet='UNEXPECTED';
let commitBaseline=commits;
r=await portPatch('port-unexpected-net',{rotation:0});assert.equal(r.ok,false);assert.equal(nameWrites,1);assert.equal(commits,commitBaseline+1);
portNet='ALERT';portCommitNet='';nameWriteFails=true;commitBaseline=commits;
r=await portPatch('port-unknown-name-effect',{rotation:180});assert.equal(r.ok,false);assert.equal(nameWrites,2);assert.equal(commits,commitBaseline+1);
type='part';nameWriteFails=false;
console.log('PASS: ignored native net setter is repaired once through captured Name; unexpected nonempty nets and uncertain Name writes are never retried.');

const clone = value => JSON.parse(JSON.stringify(value));
const optionalFields = ['Manufacturer', 'ManufacturerId', 'Supplier', 'SupplierId'];
const blankIdentity = Object.fromEntries(optionalFields.map(key => [key, null]));
async function materializationFixture(options = {}) {
  const state = { commits: 0, postReads: 0, timerCalls: 0,
    labelWrites: 0, flagWrites: 0, wireEnd: 40, labelMeasurements: [], labels: {
      name: {PrimitiveId:'label-name', ParentPrimitiveId:'actual-a', Key:'Name', Value:'={Manufacturer Part}',
        X:800, Y:600, Rotation:0, AlignMode:5, KeyVisible:false, ValueVisible:true, FontSize:12, ...options.name},
      ref: {PrimitiveId:'label-ref', ParentPrimitiveId:'actual-a', Key:'Designator', Value:'CN54',
        X:800, Y:640, Rotation:0, AlignMode:5, KeyVisible:false, ValueVisible:true, FontSize:12},
    },
    document: { uuid: 'sheet', tabId: 'sheet@project', documentType: 1, parentProjectUuid: 'project' },
    values: {
      PrimitiveId: 'actual-a', ComponentType: 'part', Component: { uuid: 'device', libraryUuid: 'personal' },
      Symbol: { uuid: 'symbol', libraryUuid: 'personal' }, Footprint: { uuid: 'footprint', libraryUuid: 'personal' },
      SubPartName: 'Fixture.1', Designator: 'CN54', Name: '={Manufacturer Part}', UniqueId: 'unique-a',
      Manufacturer: 'AMASS', ManufacturerId: '24.243.1', Supplier: 'LCSC', SupplierId: 'C7437321',
      OtherProperty: { enabled: false, count: 0, label: '' }, AddIntoBom: true, AddIntoPcb: true, Net: '',
      X: 130, Y: 560, Rotation: 180, Mirror: false, ...options.initial,
    },
  };
  const flags=options.explicitFlags?{
    'attribute-pcb':{key:'Convert to PCB',field:'AddIntoPcb'},
    'attribute-bom':{key:'Add into BOM',field:'AddIntoBom'},
  }:{};
  let receiver; const messages = [];
  const timers = new Map();
  function primitive(snapshot) {
    const pending = {}, result = { getState_PrimitiveType: () => 'Component' };
    for (const key of Object.keys(state.values)) result[`getState_${key}`] = () => snapshot[key];
    result.toAsync = () => result;
    for (const key of ['X', 'Y', 'Rotation', 'Mirror', 'AddIntoBom', 'AddIntoPcb', 'OtherProperty'])
      result[`setState_${key}`] = value => { pending[key] = value; return result; };
    result.done = async () => { state.commits++; Object.assign(state.values, pending); options.onCommit?.(state); return result; };
    return result;
  }
  function attr(value) { const snapshot=clone(value); return Object.fromEntries(Object.entries(snapshot).map(([k,v])=>['getState_'+k,()=>v])); }
  function flagAttributes() {
    return Object.entries(flags).map(([PrimitiveId,{key,field}])=>({PrimitiveId,ParentPrimitiveId:'actual-a',Key:key,
      Value:state.values[field]?'yes':'no',X:null,Y:null,Rotation:null,AlignMode:null,KeyVisible:null,ValueVisible:null}));
  }
  const attrs=()=>[...Object.values(state.labels),...flagAttributes()];
  const line=(type,id,properties)=>JSON.stringify({type,id,ticket:1})+'||'+JSON.stringify(properties)+'|';
  const eda = {
    sys_Storage: { getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'fixture' }; }, async setExtensionUserConfig() { return true; } },
    sys_Timer: { setTimeoutTimer(id, ms, fn) { state.timerCalls++; timers.set(id, fn); return true; },
      clearTimeoutTimer(id) { timers.delete(id); return true; }, setIntervalTimer() { return true; }, clearIntervalTimer() { return true; } },
    sys_WebSocket: { register(id, url, receive, opened) { receiver = receive; opened?.(); },
      send(id, payload) { messages.push(JSON.parse(payload)); }, close() {} },
    dmt_SelectControl: { async getCurrentDocumentInfo() { return clone(state.document); } },
    sys_Environment: { getEditorCurrentVersion() { return '4.1.71'; } },
    sys_FileManager:{async getDocumentSource(){
      if(!options.explicitFlags)return undefined;
      return [line('DOCHEAD',undefined,{docType:'SCH_PAGE',uuid:'sheet'}),
        line('LINE','protected-wire',{startX:0,endX:state.wireEnd}),
        ...attrs().map(a=>line('ATTR',a.PrimitiveId,{parentId:a.ParentPrimitiveId,key:a.Key,value:a.Value,
          x:a.X,y:a.Y,rotation:a.Rotation,align:a.AlignMode,keyVisible:a.KeyVisible,valueVisible:a.ValueVisible}))].join('\n');
    }},
    sch_Primitive: {
      async getPrimitivesBBox(ids) {
        assert.equal(ids.length, 1);
        state.labelMeasurements.push(ids[0]);
        assert.equal(ids[0], 'label-name');
        return options.nameBounds;
      },
    },
    sch_PrimitiveAttribute: {
      async getAll(id) { assert.equal(id, 'actual-a'); return attrs().map(attr); },
      async get(id) { const value=attrs().find(a=>a.PrimitiveId===id); return value && attr(value); },
      async modify(id,patch) {
        if(flags[id]){
          assert.deepEqual(Object.keys(patch),['value']);
          state.flagWrites++;state.values[flags[id].field]=patch.value==='yes';options.onFlagWrite?.(state);
          return;
        }
        state.labelWrites++; options.onLabelWrite?.(state); const value=Object.values(state.labels).find(a=>a.PrimitiveId===id);
        for(const [key,v] of Object.entries(patch)) value[key[0].toUpperCase()+key.slice(1)]=v; },
    },
    sch_PrimitiveComponent: {
      async get(id) {
        assert.equal(id, 'actual-a');
        const snapshot = clone(state.values);
        if (state.commits) {
          state.postReads++;
          const sequence = options.readSequence ?? [];
          if (sequence.length) Object.assign(snapshot, sequence[Math.min(state.postReads - 1, sequence.length - 1)]);
          options.onRead?.(state, snapshot);
        }
        return primitive(snapshot);
      },
      modify() { throw new Error('Unsafe raw native modify must never run'); },
    },
  };
  const context = vm.createContext({ eda }); vm.runInContext(built.outputFiles[0].text, context);
  context.runtime.activate(); for (let i = 0; i < 50; i++) await Promise.resolve();
  await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });
  return {
    state, stop: () => context.runtime.deactivate(),
    async patch(props = { otherProperty: { ...state.values.OtherProperty, Assembly: 'Supplied loose' } }) {
      const beforeTimers = state.timerCalls;
      await receiver({ data: JSON.stringify({ type: 'execute', id: 'patch', action: 'api.call',
        parameters: { document_id: 'sheet', path: 'sch_PrimitiveComponent.modify', args: ['actual-a', props] } }) });
      assert.equal(state.timerCalls, beforeTimers, 'Readback must not add Chromium-throttled timers');
      return messages.find(value => value.type === 'result' && value.id === 'patch');
    },
  };
}

// The first wrapper may have transiently missing inherited fields. Accept only
// after two fresh consecutive matches, without repeating the metadata write.
for (const misses of [1, 2]) {
  const f = await materializationFixture({ readSequence: [...Array.from({ length: misses }, () => blankIdentity), {}, {}] });
  const result = await f.patch();
  assert.equal(result.ok, true, result.error); assert.equal(f.state.commits, 1);
  assert.equal(f.state.postReads, misses + 2);
  assert.equal(result.result.Manufacturer, 'AMASS'); assert.equal(result.result.SupplierId, 'C7437321');
  assert.deepEqual(result.result.OtherProperty, { enabled: false, count: 0, label: '', Assembly: 'Supplied loose' });
  assert.equal(result.result.X, 130); assert.equal(result.result.Y, 560); f.stop();
}
{
  const f = await materializationFixture(); const result = await f.patch();
  assert.equal(result.ok, true, result.error); assert.equal(f.state.commits, 1);
  assert.equal(f.state.postReads, 1, 'A correct first snapshot remains the fast path'); f.stop();
}
console.log('PASS: transient inherited identity materialization uses bounded fresh reads, two stable confirmations and one commit without timers.');

for (const initialValue of [null, undefined, '']) {
  const initial = Object.fromEntries(optionalFields.map(key => [key, initialValue]));
  const f = await materializationFixture({ initial, onCommit(state) { for (const key of optionalFields) state.values[key] = ''; } });
  const result = await f.patch({ otherProperty: { ...f.state.values.OtherProperty, Assembly: 'Not populated' }, addIntoBom: false });
  assert.equal(result.ok, true, result.error); assert.equal(result.result.AddIntoBom, false);
  assert.equal(f.state.commits, 1); assert.equal(f.state.postReads, 1);
  for (const key of optionalFields) assert.equal(result.result[key], ''); f.stop();
}
console.log('PASS: current V4.1.71 optional manufacturer/supplier fields treat null, undefined and empty text as absence only.');

const realChanges = [
  { name: 'nonempty supplier lost', onCommit(state) { state.values.SupplierId = null; } },
  { name: 'nonempty manufacturer changed', onCommit(state) { state.values.Manufacturer = 'DIFFERENT'; } },
  { name: 'whitespace is not absence', initial: { Manufacturer: ' ' }, onCommit(state) { state.values.Manufacturer = ''; } },
  { name: 'false is not absence', initial: { SupplierId: false }, onCommit(state) { state.values.SupplierId = ''; } },
  { name: 'zero is not absence', initial: { SupplierId: 0 }, onCommit(state) { state.values.SupplierId = ''; } },
  { name: 'Name is never normalized', initial: { Name: null }, onCommit(state) { state.values.Name = ''; } },
  { name: 'UniqueId is never normalized', initial: { UniqueId: null }, onCommit(state) { state.values.UniqueId = ''; } },
  { name: 'OtherProperty remains exact', onCommit(state) { state.values.OtherProperty.enabled = ''; }, geometryOnly: true },
  { name: 'ordinary-part Designator is never normalized', initial: { Designator: null }, onCommit(state) { state.values.Designator = ''; } },
];
for (const test of realChanges) {
  const f = await materializationFixture(test);
  const result = await f.patch(test.geometryOnly ? { x: 130 } : undefined);
  assert.equal(result.ok, false, test.name); assert.match(result.error, /unrequested metadata/, test.name);
  assert.equal(f.state.commits, 1, test.name); assert.equal(f.state.postReads, 4, test.name); f.stop();
}
{
  const f = await materializationFixture({ readSequence: [blankIdentity, {}, blankIdentity, {}] });
  const result = await f.patch();
  assert.equal(result.ok, false); assert.match(result.error, /did not stabilize/);
  assert.equal(f.state.commits, 1); assert.equal(f.state.postReads, 4); f.stop();
}
console.log('PASS: nonempty/whitespace/falsy changes, protected ordinary-part fields and unstable samples are rejected without rewriting.');

{
  const f = await materializationFixture({ readSequence: [blankIdentity, {}],
    onRead(state) { if (state.postReads === 2) state.document.tabId = 'different-tab'; } });
  const result = await f.patch();
  assert.equal(result.ok, false); assert.match(result.error, /target document changed/);
  assert.equal(f.state.commits, 1); assert.equal(f.state.postReads, 2); f.stop();
}
{
  const f = await materializationFixture({ readSequence: [blankIdentity, { PrimitiveId: 'wrong-instance' }] });
  const result = await f.patch();
  assert.equal(result.ok, false); assert.match(result.error, /Component identity changed/);
  assert.equal(f.state.commits, 1); assert.equal(f.state.postReads, 2); f.stop();
}
{
  const f = await materializationFixture({ onRead() { throw new Error('Native verification read failed'); } });
  const result = await f.patch();
  assert.equal(result.ok, false); assert.match(result.error, /verification read failed/);
  assert.equal(f.state.commits, 1); assert.equal(f.state.postReads, 1); f.stop();
}
console.log('PASS: changed page/tab/instance identity or read failure aborts bounded verification; no additional mutation is attempted.');

// 4.1.99 metadata commits reset two visible labels without changing pin poses.
{
  const f=await materializationFixture({onCommit(state){for(const a of Object.values(state.labels)){a.X=10;a.Y=20;a.AlignMode=null;}}});
  const expected=clone(f.state.labels); const r=await f.patch();
  assert.equal(r.ok,true,r.error);assert.equal(f.state.commits,1);assert.equal(f.state.labelWrites,2);
  assert.deepEqual(f.state.labels,expected);assert.equal(f.state.postReads,1);f.stop();
}
{
  const f=await materializationFixture({onCommit(state){state.labels.name.FontSize=99;}});
  const r=await f.patch();assert.equal(r.ok,false);assert.match(r.error,/beyond its layout/);
  assert.equal(f.state.commits,1);assert.equal(f.state.labelWrites,0);f.stop();
}
{
  const f=await materializationFixture({onCommit(state){state.labels.name.X=10;},onLabelWrite(){throw new Error('Unknown label write effect');}});
  const r=await f.patch();assert.equal(r.ok,false);assert.match(r.error,/Unknown label write effect/);
  assert.equal(f.state.commits,1);assert.equal(f.state.labelWrites,1);f.stop();
}
console.log('PASS: metadata-only commits preserve independently captured visible label layout; unrelated style changes and uncertain repairs fail without replay.');

// Native 4.1.126 returned this inherited Name with an all-zero canvas box for U10.
const legacyName = { KeyVisible:null, ValueVisible:null, X:null, Y:0, Rotation:null, AlignMode:null, FontSize:null };
const emptyLabelBounds = { minX:0, maxX:0, minY:0, maxY:0 };
const visibleLabelBounds = { minX:495, maxX:511, minY:605, maxY:615 };
for (const [requested, expected] of [
  [{ addIntoPcb:false }, { AddIntoBom:true, AddIntoPcb:false }],
  [{ addIntoBom:false }, { AddIntoBom:false, AddIntoPcb:true }],
  [{ addIntoBom:false, addIntoPcb:false }, { AddIntoBom:false, AddIntoPcb:false }],
]) {
  const f = await materializationFixture({ name:legacyName, nameBounds:emptyLabelBounds,
    onCommit(state) { state.labels.ref.X += 8; } });
  const original = clone(f.state.values), labels = clone(f.state.labels);
  const result = await f.patch(requested);
  assert.equal(result.ok, true, result.error);
  assert.equal(f.state.commits, 1);
  assert.deepEqual(f.state.values, { ...original, ...expected });
  assert.equal(result.result.AddIntoBom, expected.AddIntoBom);
  assert.equal(result.result.AddIntoPcb, expected.AddIntoPcb);
  assert.deepEqual(f.state.labels, labels);
  assert.equal(f.state.labelWrites, 1, 'Only the visible Designator should be repaired');
  assert.deepEqual(f.state.labelMeasurements, ['label-name']);
  f.stop();
}

{
  const f = await materializationFixture({ name:{...legacyName, KeyVisible:false, ValueVisible:false} });
  const result = await f.patch({ addIntoPcb:false });
  assert.equal(result.ok, true, result.error);
  assert.deepEqual(f.state.labelMeasurements, []);
  assert.equal(f.state.labelWrites, 0);
  f.stop();
}
console.log('PASS: legacy hidden labels use the observed zero host box, both assembly flags are independent, and the visible reference retains its layout.');

for (const name of [{ KeyVisible:true, ValueVisible:false }, { KeyVisible:null, ValueVisible:null }]) {
  const f = await materializationFixture({ name, nameBounds:visibleLabelBounds,
    onCommit(state) { state.labels.name.X += 8; } });
  const labels = clone(f.state.labels);
  const result = await f.patch({ addIntoPcb:false });
  assert.equal(result.ok, true, result.error);
  assert.deepEqual(f.state.labels, labels);
  assert.equal(f.state.commits, 1);
  assert.equal(f.state.labelWrites, 1, 'A visible key or inherited visible label needs the same protection');
  f.stop();
}

for (const [name, nameBounds] of [
  [{...legacyName, KeyVisible:true, ValueVisible:false}, emptyLabelBounds],
  [{...legacyName, ValueVisible:true}, emptyLabelBounds],
  [legacyName, visibleLabelBounds],
  [legacyName, undefined],
  [legacyName, { minX:0, maxX:0, minY:0 }],
  [legacyName, { minX:0, maxX:0, minY:6, maxY:12 }],
]) {
  const f = await materializationFixture({ name, nameBounds });
  const values = clone(f.state.values), labels = clone(f.state.labels);
  const result = await f.patch({ addIntoPcb:false });
  assert.equal(result.ok, false);
  assert.match(result.error, /no write attempted/);
  assert.equal(f.state.commits, 0);
  assert.equal(f.state.labelWrites, 0);
  assert.deepEqual(f.state.values, values);
  assert.deepEqual(f.state.labels, labels);
  f.stop();
}
console.log('PASS: explicit or inherited visible labels are protected and ambiguous or incomplete preflight data produces no writes.');

const visibleLegacyName={KeyVisible:null,ValueVisible:true,Rotation:null,AlignMode:null};
for(const [patch,field] of [[{addIntoPcb:true},'AddIntoPcb'],[{addIntoBom:true},'AddIntoBom']]){
  const f=await materializationFixture({name:visibleLegacyName,explicitFlags:true,
    initial:{AddIntoBom:false,AddIntoPcb:false}});
  const before=clone(f.state.values), labels=clone(f.state.labels);
  const result=await f.patch(patch);
  assert.equal(result.ok,true,result.error);
  assert.deepEqual(f.state.values,{...before,[field]:true});
  assert.deepEqual(f.state.labels,labels);
  assert.equal(f.state.flagWrites,1);
  assert.equal(f.state.commits+f.state.labelWrites,0);
  f.stop();
}
{
  const f=await materializationFixture({name:visibleLegacyName,explicitFlags:true,
    initial:{AddIntoBom:false,AddIntoPcb:false},onFlagWrite(state){state.wireEnd=45;}});
  const result=await f.patch({addIntoPcb:true});
  assert.equal(result.ok,false);
  assert.match(result.error,/source changed beyond the requested assembly attribute/);
  assert.equal(f.state.flagWrites,1);
  assert.equal(f.state.commits+f.state.labelWrites,0);
  f.stop();
}
console.log('PASS: an exact hidden source flag preserves a visible nullable Name; protected source drift fails without another write.');

{
  const f = await materializationFixture({ onCommit(state) { state.values.AddIntoPcb = true; } });
  const prior = clone(f.state.values);
  const result = await f.patch({ addIntoPcb:false });
  assert.equal(result.ok, false);
  assert.match(result.error, /addIntoPcb.*readback|readback.*addIntoPcb/i);
  assert.equal(f.state.commits, 1);
  assert.equal(f.state.labelWrites, 0);
  assert.deepEqual(f.state.values, prior);
  f.stop();
}
console.log('PASS: a requested assembly flag ignored by the host is reported after readback without replay.');
