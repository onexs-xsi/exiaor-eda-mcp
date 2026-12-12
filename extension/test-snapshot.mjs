import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const bundle=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const drain=async()=>{for(let i=0;i<80;i++)await Promise.resolve();};
function harness(services={}) {
  const timers=new Map(),sent=[];
  let receive;
  const state={doc:{uuid:'sheet',tabId:'sheet@project',documentType:1,parentProjectUuid:'project'}};
  const eda={
    sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'test'};},async setExtensionUserConfig(){return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,callback){timers.set(id,callback);},clearTimeoutTimer(id){timers.delete(id);},setIntervalTimer(){},clearIntervalTimer(){}},
    sys_WebSocket:{register(id,url,onMessage,onOpen){receive=onMessage;void onOpen();},send(id,data){sent.push(JSON.parse(data));},close(){}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return state.doc;}},
    sys_Environment:{getEditorCurrentVersion(){return 'fixture';}},
    ...services,
  };
  const context={eda,Blob,btoa};vm.createContext(context);vm.runInContext(bundle.outputFiles[0].text,context);
  context.runtime.activate();
  void receive({data:JSON.stringify({type:'welcome',authorized:true})});
  return {state,eda,timers,sent,runtime:context.runtime,
    async request(id,action,parameters={}) {await receive({data:JSON.stringify({type:'execute',id,action,parameters})});return sent.find(m=>m.id===id&&m.type==='result');},
    async message(message){await receive({data:JSON.stringify(message)});},
  };
}
const pinCall=id=>({path:'sch_PrimitiveComponent.getAllPinsByPrimitiveId',args:[id]});
const batch=(calls)=>({document_id:'sheet',calls});

// Capability discovery must never invoke the methods it probes.
{
  let calls=0;
  const h=harness({sch_PrimitiveComponent:{getAllPinsByPrimitiveId(){calls++;}},pcb_PrimitivePour:{get(){calls++;},getAllPrimitiveId(){calls++;}}});
  const result=await h.request('caps','api.capabilities',{paths:[pinCall('').path,'sch_PrimitiveComponent.missing','pcb_PrimitivePour.rebuildCopperRegions']});
  assert.deepEqual(result.result.methods.map(m=>[m.available,m.implementation]),[[true,'native'],[false,'unavailable'],[true,'public-adapter']]);
  assert.equal(calls,0);
  assert.equal((await h.request('invalid','api.capabilities',{paths:['sch_PrimitiveComponent.constructor']})).ok,false);
  assert.equal((await h.request('too-many','api.capabilities',{paths:Array(101).fill(pinCall('').path)})).ok,false);
}

// Prove bounded overlap and stable output ordering using controlled host RPCs.
{
  const pending=[],started=[];
  let active=0,peak=0;
  const h=harness({sch_PrimitiveComponent:{getAllPinsByPrimitiveId(id){
    started.push(id);active++;peak=Math.max(active,peak);
    return new Promise(resolve=>pending.push(()=>{active--;resolve([{id}]);}));
  }}});
  const operation=h.request('batch','api.read_batch',batch(Array.from({length:9},(_,i)=>pinCall(String(i)))));
  await drain();assert.equal(started.length,4);assert.equal(peak,4);
  for(let i=0;i<9;i++) {const release=pending.pop();assert(release);release();await drain();}
  const result=await operation;
  assert.equal(result.ok,true);assert.equal(peak,4);
  assert.deepEqual(result.result.results.map(r=>r.result[0].id),Array.from({length:9},(_,i)=>String(i)));
  assert.equal(h.runtime.idle(),true);
  const before=started.length;
  assert.equal((await h.request('write-in-batch','api.read_batch',batch([{path:'sch_PrimitiveComponent.delete',args:['x']}]))).ok,false);
  assert.equal((await h.request('too-many','api.read_batch',batch(Array(65).fill(pinCall('x'))))).ok,false);
  assert.equal(started.length,before);
}

// A failed optional read preserves successful siblings; every started RPC is
// settled before the result, and a switched document rejects the whole batch.
{
  let release;
  const h=harness({sch_PrimitiveComponent:{getAllPinsByPrimitiveId(id){
    if(id==='bad')throw new Error('pin fixture failure');
    return new Promise(resolve=>{release=()=>resolve([{id}]);});
  }}});
  const operation=h.request('partial','api.read_batch',batch([pinCall('bad'),pinCall('good')]));
  await drain();assert.equal(h.runtime.idle(),false);assert.equal(h.sent.some(m=>m.id==='partial'&&m.type==='result'),false);
  release();const result=await operation;
  assert.equal(result.ok,true);assert.equal(result.result.results[0].ok,false);assert.match(result.result.results[0].error,/pin fixture failure/);
  assert.equal(result.result.results[1].result[0].id,'good');
  const switched=h.request('switched','api.read_batch',batch([pinCall('later')]));await drain();
  h.state.doc={...h.state.doc,uuid:'other'};release();
  assert.match((await switched).error,/Target document is no longer active/);
}

// The direct snapshot shares bounded component reads and preserves components
// if one optional pins/bounds operation fails.
{
  class Component {constructor(id){this.id=id;}getState_PrimitiveId(){return this.id;}}
  let active=0,peak=0;
  async function read(result){active++;peak=Math.max(peak,active);await Promise.resolve();active--;return result;}
  const h=harness({
    sch_PrimitiveComponent:{getAll(){return [new Component('c1'),new Component('c2')];},getAllPinsByPrimitiveId(id){if(id==='c1')throw new Error('missing pins');return read([{id}]);}},
    sch_Primitive:{getPrimitivesBBox(ids){return read({minX:0,minY:0,maxX:10,maxY:10,id:ids[0]});}},
    sch_PrimitiveWire:{getAll(){return [];}},sch_PrimitiveText:{getAll(){return [];}},sch_Netlist:{getNetlist(){return '{}';}},
  });
  const result=await h.request('snapshot','snapshot',{document_id:'sheet',kind:'sch'});
  assert.equal(result.ok,true);assert.equal(result.result.component.length,2);
  assert.equal(result.result.component[0].bbox.id,'c1');assert.equal(result.result.component[1].pins[0].id,'c2');
  assert.equal(result.result.warnings.length,1);assert.match(result.result.warnings[0],/Component c1 pins.*missing pins/);
  assert(peak>1&&peak<=4);
}

// A read deadline releases later reads, while writes and runtime replacement
// remain behind the original batch, including work still waiting for a worker.
{
  const pending=[];let writes=0,updates=0;
  const h=harness({sch_PrimitiveComponent:{getAllPinsByPrimitiveId(){return new Promise(resolve=>pending.push(()=>resolve([])));}},sch_PrimitiveWire:{create(){writes++;return true;}}});
  h.runtime.setBridge({info:()=>({}),ready(){},async update(){updates++;}});
  const operation=h.request('slow','api.read_batch',batch(Array(5).fill(pinCall('x'))));await drain();
  assert.equal(pending.length,4);
  for(const callback of [...h.timers.values()])callback();
  assert.equal((await operation).ok,false);
  assert.equal(h.runtime.idle(),false);
  assert.equal((await h.request('next-read','api.call',{path:'sys_Environment.getEditorCurrentVersion',args:[]})).result,'fixture');
  const write=h.request('write','api.call',{path:'sch_PrimitiveWire.create',args:[],document_id:'sheet'});await drain();
  assert.equal(writes,0);assert(h.sent.some(m=>m.id==='write'&&m.stage==='waiting_for_reads'));
  await h.message({type:'runtime.update',release:{}});assert.equal(updates,0);assert(h.sent.some(m=>m.type==='runtime.update_result'&&m.deferred));
  for(let i=0;i<4;i++)pending.shift()();await drain();assert.equal(writes,0);assert.equal(pending.length,1);
  pending.shift()();await write;assert.equal(writes,1);assert.equal(h.runtime.idle(),true);
  assert.equal(h.sent.filter(m=>m.id==='slow'&&m.type==='result').length,1,'A late batch result must not be sent after its deadline');
}

// Synchronous getters are captured in one turn. Async getters, files, repeated
// references, cycles, inherited methods and host handles keep their semantics.
{
  let yielded=false;
  class Parent {getState_PrimitiveId(){return 'primitive';}}
  class Primitive extends Parent {
    getState_First(){queueMicrotask(()=>{yielded=true;});return 1;}
    getState_Second(){assert.equal(yielded,false);return 2;}
    getState_Async(){return Promise.resolve({answer:42});}
  }
  class Polygon {getSource(){return Promise.resolve(['POLY',1,2]);}}
  const shared={n:3n},cycle={};cycle.self=cycle;
  const polygon=new Polygon();let decoded;
  const h=harness({sys_Environment:{getFixture(){return {primitive:new Primitive(),shared:[shared,shared],cycle,file:new Blob(['abc'],{type:'text/plain'}),polygon,empty:undefined};},getIdentity(value){decoded=value;return true;}}});
  const result=await h.request('encoding','api.call',{path:'sys_Environment.getFixture',args:[]});
  assert.equal(result.ok,true);
  const value=result.result;assert.equal(value.primitive.First,1);assert.equal(value.primitive.Second,2);assert.equal(value.primitive.PrimitiveId,'primitive');
  assert.deepEqual(value.primitive.Async,{answer:42});assert.deepEqual(value.shared,[{n:'3'},{n:'3'}]);assert.deepEqual(value.cycle.self,{kind:'cycle'});
  assert.equal(value.file.base64,'YWJj');assert.equal(value.empty,null);assert.deepEqual(value.polygon.source,['POLY',1,2]);
  await h.request('decode','api.call',{path:'sys_Environment.getIdentity',args:[{$handle:value.polygon.$handle}]});assert.equal(decoded,polygon);
}
console.log('PASS: capability probes; bounded, ordered batch reads; partial failures; document switch rejection; timeout write/update barriers; synchronous and asynchronous encoding.');
