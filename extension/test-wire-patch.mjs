import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const copy=v=>JSON.parse(JSON.stringify(v));
async function fixture(mode='',initial={}) {
  const state={writes:0,values:{PrimitiveId:'wire-a',Line:[0,0,10,0],Net:'3V3',Color:'#008800',LineWidth:1,LineType:'Solid',...initial}};
  let receiver;const messages=[],timers=new Map();
  function object(){const snapshot=copy(state.values),obj={getState_PrimitiveType:()=>'Wire'};for(const [k,v] of Object.entries(snapshot))obj['getState_'+k]=()=>v;return obj;}
  const eda={
    sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);return true;},clearTimeoutTimer(id){timers.delete(id);return true;},setIntervalTimer(){return true;},clearIntervalTimer(){return true;}},
    sys_WebSocket:{register(id,url,receive,opened){receiver=receive;opened?.();},send(id,payload){messages.push(JSON.parse(payload));},close(){}},
    sys_Environment:{getEditorCurrentVersion(){return '4.1.99';}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return {uuid:'sheet',tabId:'sheet@project',documentType:1,parentProjectUuid:'project'};}},
    sch_PrimitiveWire:{
      async get(id){assert.equal(id,'wire-a');if(mode==='absent'||mode==='deleted'&&state.writes)return undefined;return object();},
      async modify(id,p){
        assert.equal(id,'wire-a');state.writes++;assert.deepEqual(Object.keys(p).sort(),['color','line','lineType','lineWidth','net']);
        if(mode!=='ignored') {
          state.values={...state.values,Net:p.net,Color:p.color,LineWidth:p.lineWidth,LineType:p.lineType,Line:p.line.flat()};
          if(mode==='split')state.values.Line=[0,0,20,0];
          if(mode==='extra')state.values.Line.push(100,100,110,100);
          if(mode==='net-drift')state.values.Net='OTHER';
        }
        return object();
      },
    },
  };
  const context=vm.createContext({eda});vm.runInContext(built.outputFiles[0].text,context);context.runtime.activate();for(let i=0;i<40;i++)await Promise.resolve();await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
  return {state,stop(){context.runtime.deactivate();},async patch(p){await receiver({data:JSON.stringify({type:'execute',id:'patch',action:'api.call',parameters:{document_id:'sheet',path:'sch_PrimitiveWire.modify',args:['wire-a',p]}})});return messages.find(m=>m.type==='result'&&m.id==='patch');}};
}

let f=await fixture();let r=await f.patch({line:[[0,0,20,0],[10,0,10,10]]});assert.equal(r.ok,true,r.error);assert.equal(f.state.writes,1);assert.equal(r.result.Net,'3V3');assert.equal(r.result.Color,'#008800');assert.equal(r.result.LineWidth,1);f.stop();
f=await fixture('absent');r=await f.patch({line:[0,0,20,0]});assert.equal(r.ok,false);assert.match(r.error,/absent before/);assert.equal(f.state.writes,0);f.stop();
for(const mode of ['deleted','ignored','extra','net-drift']){f=await fixture(mode);r=await f.patch({line:[0,0,20,0]});assert.equal(r.ok,false,mode);assert.equal(f.state.writes,1,mode+' must not replay');f.stop();}
f=await fixture('split');r=await f.patch({line:[0,0,10,0,20,0]});assert.equal(r.ok,true,r.error);assert.equal(f.state.writes,1);f.stop();
f=await fixture('',{Line:[0,0,10,0,20,20,30,20]});r=await f.patch({net:'POWER'});assert.equal(r.ok,true,r.error);assert.deepEqual(copy(f.state.values.Line),[0,0,10,0,20,20,30,20]);f.stop();
for(const line of [[],[0,0,1],[0,0,null,10]]){f=await fixture();r=await f.patch({line});assert.equal(r.ok,false);assert.equal(f.state.writes,0);f.stop();}
for (const key of ['constructor', 'toString', 'rotation']) {
  f = await fixture();
  r = await f.patch({ [key]: true });
  assert.equal(r.ok, false);
  assert.equal(f.state.writes, 0);
  f.stop();
}
console.log('PASS: wire existence, full-field preservation, independent geometry/net readback, collinear coverage, disjoint paths and no replay on uncertain native effects.');
