import assert from 'node:assert/strict';
import {build} from 'esbuild';
import vm from 'node:vm';

const built=await build({entryPoints:['src/index.ts'],bundle:true,format:'iife',globalName:'runtime',write:false});
const drain=async()=>{for(let i=0;i<45;i++)await Promise.resolve();};
async function harness(options={}) {
  const timers=new Map(),sent=[],doc={uuid:'page',tabId:'page@project',documentType:1,parentProjectUuid:'project'};
  const state={clears:0,loadingClears:0,exports:0,progress:99};let receiver,finishRead;
  const eda={
    sys_Storage:{getExtensionUserConfig(){return {url:'ws://127.0.0.1:18767/extension',token:'fixture'};},async setExtensionUserConfig(){return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,{ms,fn});return true;},clearTimeoutTimer(id){timers.delete(id);return true;},setIntervalTimer(){return true;},clearIntervalTimer(){return true;}},
    sys_WebSocket:{register(id,url,receive,opened){receiver=receive;opened?.();},send(id,text){sent.push(JSON.parse(text));},close(){}},
    sys_Environment:{getEditorCurrentVersion(){return '3.2.149.88089769';}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return {...doc};}},
    dmt_Schematic:{async getCurrentSchematicInfo(){return {uuid:'schematic'};}},
    sch_Document:{async waitForAllDocsConsistent(){return {ok:true,startTime:0,endTime:1};}},
    sys_LoadingAndProgressBar:{destroyProgressBar(){state.clears++;if(options.clearFails)throw new Error('cleanup failed');state.progress=0;},destroyLoading(){state.loadingClears++;}},
    sys_FileManager:{getDocumentSource(){return new Promise(resolve=>{finishRead=resolve;});}},
    sch_ManufactureData:{async getExportDocumentFile(...args){state.exports++;state.exportArgs=args;if(options.exportFails)throw new Error('export failed');return {kind:'file',mime:'application/zip',name:'pages.zip',base64:'UEs=',size:2};},async getNetlistFile(){return {kind:'file',name:'netlist.json',base64:'e30='};}},
  };
  const context=vm.createContext({eda});vm.runInContext(built.outputFiles[0].text,context);context.runtime.activate();await drain();await receiver({data:JSON.stringify({type:'welcome', authorized:true})});
  const send=(id,action,parameters={})=>receiver({data:JSON.stringify({type:'execute',id,action,parameters:{document_id:'page',project_id:'project',...parameters}})});
  const fire=async(predicate)=>{for(const [id,timer]of [...timers])if(predicate(id,timer)){timers.delete(id);timer.fn();}await drain();};
  const result=id=>sent.find(v=>v.type==='result'&&v.id===id);
  return {state,doc,send,fire,result,timers,finishRead:()=>finishRead?.('source'),stop:()=>context.runtime.deactivate()};
}

{
 const h=await harness();await h.send('recover','ui.recover_progress');assert.equal(h.result('recover').result.state,'cleared');assert.equal(h.state.clears,1);assert.equal(h.state.loadingClears,0);h.stop();
}
{
 const h=await harness();await h.send('wrong','ui.recover_progress',{project_id:'other'});assert.equal(h.result('wrong').ok,false);assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness();const work=h.send('pdf','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:[]});await drain();assert.equal(h.state.clears,0);
 await h.fire(id=>id.startsWith('otool-export-progress-'));h.state.progress=99;assert.equal(h.state.clears,0);
 await h.fire(id=>id.startsWith('otool-export-progress-'));await work;assert.equal(h.result('pdf').ok,true);assert.equal(h.result('pdf').result.progress_cleanup.state,'cleared');assert.equal(h.state.progress,0);assert.equal(h.state.exports,1);h.stop();
}
{
 const h=await harness({exportFails:true});await h.send('bad','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:[]});assert.equal(h.result('bad').ok,false);assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness();await h.send('net','api.call',{path:'sch_ManufactureData.getNetlistFile',args:[]});assert.equal(h.result('net').ok,true);assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness({clearFails:true});const work=h.send('pdf','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:[]});await drain();await h.fire(id=>id.startsWith('otool-export-progress-'));await h.fire(id=>id.startsWith('otool-export-progress-'));await work;
 assert.equal(h.result('pdf').ok,true);assert.equal(h.result('pdf').result.kind,'file');assert.equal(h.result('pdf').result.progress_cleanup.state,'failed');assert.equal(h.state.exports,1);h.stop();
}
{
 const h=await harness();const slow=h.send('slow','api.call',{path:'sys_FileManager.getDocumentSource',args:[]});await drain();await h.fire(id=>id.startsWith('otool-deadline-'));await slow;
 await h.send('recover','ui.recover_progress');assert.equal(h.result('recover').result.state,'busy');assert.equal(h.state.clears,0);h.finishRead();await drain();h.stop();
}
{
 const h=await harness();const work=h.send('pdf','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:[]});await drain();await h.fire(id=>id.startsWith('otool-deadline-'));await work;
 await h.fire(id=>id.startsWith('otool-export-progress-'));await drain();assert.equal(h.result('pdf').ok,false);assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness();const work=h.send('pdf','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:[]});await drain();h.doc.uuid='other';await h.fire(id=>id.startsWith('otool-export-progress-'));await h.fire(id=>id.startsWith('otool-export-progress-'));await work;assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness();const work=h.send('page','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:['page','PDF',{},'Current Schematic Page']});await drain();await h.fire(id=>id.startsWith('otool-export-progress-'));await h.fire(id=>id.startsWith('otool-export-progress-'));await work;
 assert.equal(h.result('page').ok,true);assert.equal(h.state.exportArgs[3],'Current Page');assert.equal(h.result('page').result.export_scope.requested,'Current Schematic Page');assert.equal(h.state.exports,1);h.stop();
}
for(const scope of ['missing-id','page',false,{},'Current Schematic page']) {
 const h=await harness();await h.send('bad-scope','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:['page','PDF',{},scope]});assert.equal(h.result('bad-scope').ok,false);assert.equal(h.state.exports,0);assert.equal(h.state.clears,0);h.stop();
}
{
 const h=await harness();const work=h.send('known','api.call',{path:'sch_ManufactureData.getExportDocumentFile',args:['page','PDF',{},'schematic']});await drain();await h.fire(id=>id.startsWith('otool-export-progress-'));await h.fire(id=>id.startsWith('otool-export-progress-'));await work;assert.equal(h.result('known').ok,true);assert.equal(h.state.exportArgs[3],'schematic');h.stop();
}
console.log('PASS: completed export-tail cleanup, explicit idle recovery, failed/late export isolation, legacy single-page scope mapping, unknown scope preflight and no loading-counter mutation or export replay.');
