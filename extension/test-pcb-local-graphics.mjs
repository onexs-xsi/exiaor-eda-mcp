import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import vm from 'node:vm';

const testExports=`
import {newState, createCommandContext} from './runtime/command-context';
const state = newState();
state.busy = true;
const runtimeContext = createCommandContext(state, {document_id:'board'}, 'project', 'test').context;
import {
  pcbGraphicDelta,
  pcbActiveSource,
  samePcbFootprintSource,
  pcbArtworkPadStates,
  preservingPcbLocalGraphicSource,
  validateFootprintHoles,
  verifyFootprintHoleDelta,
  verifyFootprintBoardDelta,
  verifyLocalNpthBoard,
  localPadStates,
} from './runtime/pcb-artwork';
export const test={
  pcbGraphicDelta,
  pcbActiveSource,
  samePcbFootprintSource,
  pcbArtworkPadStates,
  preservingPcbLocalGraphicSource:(args:unknown[],p:Record<string,unknown>)=>preservingPcbLocalGraphicSource(runtimeContext,args,p),
  invoke:(path:string,args?:unknown[])=>runtimeContext.invoke(path,args),
  encode:(value:unknown)=>runtimeContext.encode(value),
  validateFootprintHoles,
  verifyFootprintHoleDelta,
  verifyFootprintBoardDelta,
  verifyLocalNpthBoard:(current:any,holeIds:string[],epoch:number)=>verifyLocalNpthBoard(runtimeContext,current,holeIds,epoch),
  localPadStates:(pads:any)=>localPadStates(runtimeContext,pads),
  epoch:runtimeContext.getGeneration(),
};
`;
const built=await build({stdin:{contents:testExports,
  resolveDir:fileURLToPath(new URL('./src',import.meta.url)),loader:'ts'},bundle:true,format:'iife',globalName:'runtime',write:false});
const uuid='board_component', library='project';
const line=(type,id,p)=>JSON.stringify({type,id,ticket:1})+'||'+JSON.stringify(p)+'|';
const head=line('DOCHEAD',undefined,{docType:'FOOTPRINT',uuid});
const meta=line('META','META',{title:'Module'});
const pad=line('PAD','pad1',{layerId:1,padNumber:'1',x:0,y:0,pad:['RECT',10,10,0]});
const fill=line('FILL','paste',{layerId:5,path:[0,0,'L',1,0,1,1],fillStyle:'SOLID'});
const model=line('ATTR','model',{key:'3D Model',value:'unchanged'});
const poly={layerId:13,width:5,path:['R',-30,53,60,83,0,0],locked:true,netName:'',polyType:'NORMAL'};
const frame=line('POLY','frame',poly), divider=line('POLY','divider',{...poly,path:[-30,30,'L',30,30]});
const tomb='{"type":"VIA","id":"removed","ticket":2}|||';
const before=[head,meta,pad,fill,model,tomb,frame,divider].join('\n');
const after=[head,meta,pad,fill,model,tomb,line('POLY','frame',{...poly,path:['R',-30,30,60,60,0,0]})].join('\n');
const pcb=line('DOCHEAD',undefined,{docType:'PCB',uuid:'board'})+'\n'+line('PAD_NET','net',{net:'GND'});

function fixture(options={}) {
  const state={source:options.source??before,pcb,writes:0,nativePolylineWrites:0,nativeStringWrites:0,sourceReads:0,padX:0,tab:'board@project',tabs:[{tabId:'board@project',isUnSaved:false}],saves:[]};
  if(options.dirtyExisting)state.tabs.push({tabId:uuid+'@project',isUnSaved:true});
  const component={getState_PrimitiveId:()=> 'component',getState_PrimitiveType:()=> 'Component',
    getState_Footprint:()=>({uuid,name:options.brokenName&&!state.writes?'undefined':'Module',libraryUuid:options.footprintLibrary??library}),getState_X:()=>123};
  if(options.brokenName)component.getState_OtherProperty=()=>({Footprint:state.writes?'Module':'undefined'});
  const eda={
    dmt_SelectControl:{async getCurrentDocumentInfo(){return state.tab==='board@project'?{uuid:'board',tabId:state.tab,documentType:3,parentProjectUuid:'project'}:{uuid,tabId:state.tab,documentType:4,parentLibraryUuid:'project'};}},
    dmt_EditorControl:{async getSplitScreenTree(){return {tabs:state.tabs};},async activateDocument(tab){state.tab=tab;return true;},
      async closeDocument(tab){state.tabs=state.tabs.filter(t=>t.tabId!==tab);return true;}},
    lib_Footprint:{
      async get(){return {uuid,name:'Module',libraryUuid:library};},
      async openInEditor(){const tab=uuid+'@project';if(!state.tabs.some(t=>t.tabId===tab))state.tabs.push({tabId:tab,isUnSaved:false});state.tab=tab;return tab;},
      async getDocumentSource(){state.sourceReads++;return options.drift&&state.sourceReads===2?state.source+'\n'+model:state.source;},
      async updateDocumentSource(u,l,s){state.writes++;if(options.rejectWrite)return false;state.source=options.canonicalArtwork?.(s)??s;
        if(options.badPad)state.padX=1;if(options.badPcb)state.pcb+='\n'+line('NET','bad',{name:'BAD'});return true;}
    },
    pcb_PrimitiveComponent:{async getAll(){return options.duplicate?[component,component]:[component];},
      async getAllPrimitiveId(){return ['component'];},
      async get(){return component;},async getAllPinsByPrimitiveId(){
        const pads=[{getState_PrimitiveId:()=> 'componentpad1',getState_X:()=>state.padX}];
        return options.npthPads?options.npthPads(state,pads):pads;
      }},
    pcb_PrimitivePolyline:{async modify(){state.nativePolylineWrites++;return true;},async delete(){state.nativePolylineWrites++;return true;}},
    pcb_PrimitiveString:{async modify(){state.nativeStringWrites++;return true;},async delete(){state.nativeStringWrites++;return true;}},
    pcb_Document:{async save(){state.saves.push(state.tab);return true;}},
    sys_FileManager:{async getDocumentSource(){return state.pcb;}}
  };
  const context=vm.createContext({eda, setTimeout:fn=>setTimeout(fn,0), clearTimeout});vm.runInContext(built.outputFiles[0].text,context);
  return {state,test:context.runtime.test};
}
const {test}=fixture();
assert.deepEqual([...test.pcbGraphicDelta(before,after,uuid)],['frame','divider']);
assert.equal(test.pcbActiveSource(before),test.pcbActiveSource(before+'\n'+tomb));
for(const changed of [
  after.replace('"x":0','"x":1'),after.replace('"layerId":5','"layerId":6'),
  after.replace('unchanged','different'),after.replace('"width":5','"width":-1'),
  after.replace('"layerId":13','"layerId":1'),after.replace('"netName":""','"netName":"GND"'),
  after.replace('"docType":"FOOTPRINT"','"docType":"PCB"'),
  after+'\n'+line('POLY','extra',{...poly,layerId:1}),after.replace(fill+'\n',''),
  after.replace('"path":["R",-30,30,60,60,0,0]','"path":["R",-30,1e9,60,60,0,0]'),
])assert.throws(()=>test.pcbGraphicDelta(before,changed,uuid));
assert.throws(()=>test.pcbGraphicDelta(before,before,uuid));
assert.throws(()=>test.pcbGraphicDelta(before,after,'different'));
console.log('PASS: full-source artwork delta preserves pads, paste/mask, model, metadata, tombstones and local identity.');

{
  const original = {num:'1',plated:true,netName:'',layerId:12,centerX:0,centerY:0,padOffsetX:0,padOffsetY:0,
    hole:{holeType:'ROUND',width:30,height:30},defaultPad:{padType:'ELLIPSE',width:60,height:60},specialPad:[]};
  const footprint = [head,meta,line('PAD','pad1',original),model].join('\n');
  const hole = {x_mil:110,y_mil:-125,diameter_mil:70,primitive_id:'npth1'};
  const added = {...original,num:'',plated:false,centerX:110,centerY:-125,
    hole:{holeType:'ROUND',width:70,height:70},defaultPad:{padType:'ELLIPSE',width:70,height:70}};
  assert.equal(test.validateFootprintHoles(footprint,[hole]).length,1);
  assert.equal(test.validateFootprintHoles(footprint,[{...hole,diameter_mil:2/.0254}])[0].diameter_mil,78.7402);
  assert.throws(()=>test.validateFootprintHoles(footprint,[{...hole,x_mil:25,y_mil:0}]),/overlap/);
  assert.throws(()=>test.validateFootprintHoles(footprint,[hole,hole]),/overlap/);
  const updated = footprint+'\n'+line('PAD','npth1',added);
  test.verifyFootprintHoleDelta(footprint,updated,[hole]);
  for (const fault of [line('PAD','npth1',{...added,num:'N1'}),line('PAD','npth1',{...added,netName:'GND'}),
                        line('PAD','npth1',{...added,plated:true})])
    assert.throws(()=>test.verifyFootprintHoleDelta(footprint,footprint+'\n'+fault,[hole]),/unplated/);
  assert.throws(()=>test.verifyFootprintHoleDelta(footprint,updated.replace('"num":"1"','"num":"2"'),[hole]),/outside/);
  const pins = {componentpad1:{pinClass:'signal',differentialPairClass:''}};
  const empty = {partitionId:'',padNet:'',padLen:null,propagationDelay:null,attrsMap:{}};
  const bind = line('PAD_NET',JSON.stringify(['PAD_NET','component','1','pad1']),{...empty,padNet:'GND'});
  const boardHead = line('DOCHEAD',undefined,{docType:'PCB',uuid:'board'});
  const comp = line('COMPONENT','component',{x:123,pinSwapInfo:pins});
  const boardBefore = [boardHead,comp,bind].join('\n');
  const newComp = line('COMPONENT','component',{x:123,pinSwapInfo:{...pins,componentnpth1:{pinClass:'',differentialPairClass:''}}});
  const placeholder = line('PAD_NET',JSON.stringify(['PAD_NET','component','','npth1']),empty);
  const boardAfter = [boardHead,newComp,bind,placeholder].join('\n');
  assert.equal(test.verifyFootprintBoardDelta(boardBefore,boardAfter,'component',['npth1']),1);
  assert.throws(()=>test.verifyFootprintBoardDelta(boardBefore,boardAfter.replace('"padNet":"GND"','"padNet":"OTHER"'),'component',['npth1']),/beyond/);
  assert.throws(()=>test.verifyFootprintBoardDelta(boardBefore,boardAfter.replace('"padNet":""','"padNet":"GND"'),'component',['npth1']),/electrical/);
  assert.throws(()=>test.verifyFootprintBoardDelta(boardBefore,boardAfter.replace('"x":123','"x":125'),'component',['npth1']),/beyond/);

  const mechanical={getState_PrimitiveId:()=> 'componentnpth1',getState_PadNumber:()=> '',
    getState_Net:()=> '',getState_Metallization:()=>false};
  let polls=0;
  const delayed=fixture({npthPads(state,existing){
    if(++polls===1){state.pcb=boardAfter;return existing;}
    return [...existing,mechanical];
  }});
  delayed.state.pcb=boardBefore;
  const target={doc:{id:'board',tab_id:'board@project'},id:'component',project:'project',board:boardBefore,
    measured:await delayed.test.localPadStates([{getState_PrimitiveId:()=> 'componentpad1',getState_X:()=>0}])};
  const verification=await delayed.test.verifyLocalNpthBoard(target,['npth1'],delayed.test.epoch);
  assert.equal(verification.reads,2);
  assert.equal(verification.placeholders,1);
  delayed.state.padX=1;
  await assert.rejects(delayed.test.verifyLocalNpthBoard(target,['npth1'],delayed.test.epoch),/existing states different/);
}
console.log('PASS: NPTH geometry, existing pad records, board nets and only the observed empty native placeholders.');

const newPoly={...poly,partitionId:'',groupId:0,zIndex:-1,layerId:3,path:[10,10,'L',20,10,20,20]};
const newText={partitionId:'',groupId:0,layerId:3,x:12,y:20,text:'ANT',fontFamily:'default',fontSize:32,strokeWidth:5,
  bold:0,italic:0,origin:'LEFT_BOTTOM',angle:0,reverse:false,expansion:0,mirror:false,locked:true,zIndex:-1,specialColor:null};
const extraPoly=line('POLY','socket',newPoly),extraText=line('STRING','antenna-label',newText);
const appended=before+'\n'+extraPoly+'\n'+extraText;
assert.deepEqual([...test.pcbGraphicDelta(before,appended,uuid)],['socket','antenna-label']);
const moved=appended.replace(extraText,line('STRING','antenna-label',{...newText,x:15,y:21,text:'ANT2'}));
assert.deepEqual([...test.pcbGraphicDelta(appended,moved,uuid)],['antenna-label']);
for(const suffix of [
  line('PAD','added-pad',{layerId:1}),line('POLY','frame',newPoly),extraPoly+'\n'+extraPoly,
  line('POLY','socket',{...newPoly,layerId:2}),line('POLY','socket',{...newPoly,netName:'GND'}),
  line('POLY','socket',{...newPoly,parentId:'other'}),line('POLY','socket',{...newPoly,width:0}),
  line('STRING','label',{...newText,netName:'GND'}),line('STRING','label',{...newText,layerId:1}),
  line('STRING','label',{...newText,text:'bad\ntext'}),line('STRING','label',{...newText,text:'A'.repeat(161)}),
  line('STRING','label',{...newText,x:1e9}),line('STRING','label',{...newText,fontSize:500}),
  line('STRING','label',{...newText,parentId:'other'}),line('STRING','label',{...newText,expansion:10}),
  Array.from({length:33},(_,i)=>line('POLY','extra'+i,newPoly)).join('\n'),
])assert.throws(()=>test.pcbGraphicDelta(before,before+'\n'+suffix,uuid));
{
  const f=fixture();assert.equal(await f.test.preservingPcbLocalGraphicSource([uuid,library,appended],{document_id:'board'}),true);
  assert.equal(f.state.writes,1);assert.equal(f.state.source,appended);assert.deepEqual(f.state.saves,[uuid+'@project']);
  assert.equal(f.state.tab,'board@project');
}
console.log('PASS: instance-only appended line/text persists through the named footprint editor; copper, pad, duplicate, foreign-parent and unbounded additions are refused.');

const compiled=appended.split('\n').map(raw=>{
  const cut=raw.indexOf('||'),h=JSON.parse(raw.slice(0,cut)),tail=raw.slice(cut+2);
  h.ticket=100;
  if(tail==='|')return JSON.stringify(h)+'|||';
  const p=JSON.parse(tail.slice(0,-1));if(p.partitionId==='')delete p.partitionId;
  return JSON.stringify(h)+'||'+JSON.stringify(p)+'|';
}).join('\n');
assert.equal(test.samePcbFootprintSource(appended,compiled,'Module'),true);
{
  const f=fixture({source:compiled,dirtyExisting:true});
  assert.equal(await f.test.preservingPcbLocalGraphicSource([uuid,library,appended],{document_id:'board',local_artwork_baseline:before}),true);
  assert.equal(f.state.writes,0,'A reconciled dirty source must never replay its setter');
  assert.deepEqual(f.state.saves,[uuid+'@project']);assert.equal(f.state.source,compiled);
}
for(const [source,baseline,dirty] of [
  [compiled.replace('"x":0','"x":1'),before,true],
  [compiled,before.replace('"x":0','"x":1'),true],
  [compiled,before,false],[compiled,undefined,true],
]){
  const f=fixture({source,dirtyExisting:dirty});const p={document_id:'board'};
  if(baseline!==undefined)p.local_artwork_baseline=baseline;
  await assert.rejects(f.test.preservingPcbLocalGraphicSource([uuid,library,appended],p));
  assert.equal(f.state.writes,0);assert.equal(f.state.saves.length,0);
}
console.log('PASS: actual compiler ticket/empty-field normalization is harmless; baseline-checked dirty reconciliation saves once without a setter; protected drift or unacknowledged edits are refused.');

for(const [options,args] of [
  [{},[uuid,'personal',after]],[{},['shared',library,after]],
  [{footprintLibrary:'different'},[uuid,library,after]],
  [{duplicate:true},[uuid,library,after]],[{drift:true},[uuid,library,after]],
]){
  const f=fixture(options);await assert.rejects(f.test.preservingPcbLocalGraphicSource(args,{document_id:'board'}));
  assert.equal(f.state.writes,0);
}
{
  const f=fixture();assert.equal(await f.test.preservingPcbLocalGraphicSource([uuid,library,after],{document_id:'board'}),true);
  assert.equal(f.state.writes,1);assert.equal(f.state.source,after);
  assert.deepEqual(f.state.saves,[uuid+'@project']);assert.equal(f.state.tab,'board@project');
}
for(const options of [{badPad:true},{badPcb:true},{rejectWrite:true}]){
  const f=fixture(options);await assert.rejects(f.test.preservingPcbLocalGraphicSource([uuid,library,after],{document_id:'board'}));
  assert.equal(f.state.writes,1);
  if(options.rejectWrite){await assert.rejects(f.test.preservingPcbLocalGraphicSource([uuid,library,after],{document_id:'board'}));assert.equal(f.state.writes,1);}
}
console.log('PASS: shared/ambiguous/drifted targets are refused before dispatch; postflight detects unrelated changes; failed writes never replay.');
{
  const f=fixture();
  for(const path of ['pcb_PrimitivePolyline.modify','pcb_PrimitivePolyline.delete']){
    await assert.rejects(f.test.invoke(path,['componentchild',{}]),/Unsafe nested/);
    const wrapper={getState_PrimitiveId:()=> 'componentchild',getState_PrimitiveType:()=> 'Polyline'};
    const handle=await f.test.encode(wrapper);
    await assert.rejects(f.test.invoke(path,[{$handle:handle.$handle},{}]),/Unsafe nested/);
  }
  assert.equal(f.state.nativePolylineWrites,0);
  assert.equal(await f.test.invoke('pcb_PrimitivePolyline.modify',['root-silk',{}]),true);
  assert.equal(f.state.nativePolylineWrites,1);
}
console.log('PASS: unsafe native child modification/deletion is blocked for both IDs and handles; top-level graphics still work.');

{
  const f=fixture();
  const nested='componente66', standaloneWithLegacyPrefix='componentStandalone';
  const handle=await f.test.encode({getState_PrimitiveId:()=>nested});
  f.state.pcb+='\n'+line('STRING',standaloneWithLegacyPrefix,{layerId:4,text:'Standalone'});
  await assert.rejects(f.test.invoke('pcb_PrimitiveString.modify',[nested,{fontSize:45}]),/scoped footprint artwork/);
  await assert.rejects(f.test.invoke('pcb_PrimitiveString.delete',[[standaloneWithLegacyPrefix,{$handle:handle.$handle}]]),/scoped footprint artwork/);
  assert.equal(f.state.nativeStringWrites,0);
  assert.equal(await f.test.invoke('pcb_PrimitiveString.modify',[standaloneWithLegacyPrefix,{fontSize:45}]),true);
  f.state.tab=uuid+'@project';
  assert.equal(await f.test.invoke('pcb_PrimitiveString.modify',['e66',{fontSize:45}]),true);
  assert.equal(f.state.nativeStringWrites,2);
}
console.log('PASS: inherited PCB strings are refused before dispatch and standalone or named-footprint strings remain editable.');

{
  const attr={parentId:'',key:'Footprint',value:'undefined',keyVisible:false,valueVisible:false,groupID:0,bold:0,italic:0,zIndex:-1};
  const broken=before+'\n'+line('ATTR','hidden-name',attr),repaired=before+'\n'+line('ATTR','hidden-name',{...attr,value:'Module'});
  assert.deepEqual([...test.pcbGraphicDelta(broken,repaired,uuid,'Module')],['hidden-name']);
  assert.throws(()=>test.pcbGraphicDelta(broken,repaired,uuid));
  assert.throws(()=>test.pcbGraphicDelta(broken,repaired.replace('"value":"Module"','"value":"Arbitrary rename"'),uuid,'Module'));
  const zeroDelay=repaired.replace('"pad":["RECT",10,10,0]','"pad":["RECT",10,10,0],"propagationDelay":0')+'\n'+line('PRIMITIVE','ui',{color:'red'});
  assert.equal(test.samePcbFootprintSource(repaired,zeroDelay,'Module'),true);
  assert.equal(test.samePcbFootprintSource(repaired,zeroDelay.replace('"propagationDelay":0','"propagationDelay":1'),'Module'),false);
  assert.throws(()=>test.samePcbFootprintSource(repaired,broken,'Module'));
  assert.equal(test.samePcbFootprintSource(repaired,repaired.replace('"width":5','"width":6'),'Module'),false);
  const f=fixture({source:broken,brokenName:true});
  assert.equal(await f.test.preservingPcbLocalGraphicSource([uuid,library,repaired],{document_id:'board'}),true);
  assert.equal(f.state.source,repaired);assert.equal(f.state.writes,1);assert.equal(f.state.tab,'board@project');
}
console.log('PASS: only the known undefined hidden title can be repaired; compiler UI/default-zero normalization cannot mask pad, drawing or title changes.');

{
  const options=line('SILK_OPTS','["SILK_OPTS",4]',{defaultColor:'#000000',baseColor:'#FFFFFF'});
  const defaultSilk=new Map([['SILK_OPTS:["SILK_OPTS",4]',{defaultColor:'#000000'}]]);
  const round={holeType:'ROUND',width:43.308,height:43.308};
  const plated={layerId:12,padNumber:'18',x:20,y:30,hole:round,netName:''};
  const bottomText={layerId:4,text:'MS1',angle:90,bold:false,italic:false,specialColor:'#000000'};
  const mask={path:[0,0,'L',1,0,1,1],layerId:7,refs:[],netName:''};
  const nativePad={...plated,hole:{...round,cornerRadius:11.811},attrsMap:{},propagationDelay:0};
  const nativeFill={...mask,refs:null,preNet:'',specialColor:null};
  const nativeText={...bottomText,bold:0,italic:0,specialColor:null};
  const source=(p,f,s,g)=>[head,meta,options,line('PAD','p',p),line('FILL','f',f),line('STRING','s',s),line('POLY','g',g)].join('\n');
  const expected=source(plated,mask,bottomText,poly);
  const actual=source(nativePad,nativeFill,nativeText,{...poly,specialColor:null});
  assert.equal(test.samePcbFootprintSource(expected,actual,'Module',defaultSilk),true);
  assert.equal(test.samePcbFootprintSource(expected,actual,'Module'),false);
  assert.equal(test.samePcbFootprintSource(expected,actual,'Module',new Map([['SILK_OPTS:["SILK_OPTS",4]',{defaultColor:'#00AA00'}]])),false);
  for(const changed of [
    source({...nativePad,attrsMap:{key:'value'}},nativeFill,nativeText,poly),
    source({...nativePad,hole:{...nativePad.hole,width:44}},nativeFill,nativeText,poly),
    source({...nativePad,hole:{...nativePad.hole,holeType:'SLOT'}},nativeFill,nativeText,poly),
    source({...nativePad,hole:{...nativePad.hole,cornerRadius:12}},nativeFill,nativeText,poly),
    source(nativePad,{...nativeFill,refs:['p']},nativeText,poly),
    source(nativePad,{...nativeFill,preNet:'GND'},nativeText,poly),
    source(nativePad,nativeFill,{...nativeText,specialColor:'#AA0000'},poly),
    source(nativePad,nativeFill,{...nativeText,angle:0},poly),
    source(nativePad,nativeFill,nativeText,{...poly,width:8}),
  ])assert.equal(test.samePcbFootprintSource(expected,changed,'Module',defaultSilk),false);
}
console.log('PASS: 4.1.126 defaults do not obscure protected drill, pad, fill, silk color or geometry changes.');

{
  const original={$handle:'old',PrimitiveId:'componentpad',PadNumber:'1',X:123,Y:42,Net:'GND',
    Rotation:89.99999999999997,Hole:['ROUND',43.308,43.308]};
  const readback={...original,$handle:'new',Rotation:89.99999999999999};
  assert.equal(test.pcbArtworkPadStates([original]),test.pcbArtworkPadStates([readback]));
  for(const difference of [{Rotation:89.999},{Net:'5V'},{PadNumber:'2'},{X:123.00001},{Hole:['ROUND',43.31,43.31]}])
    assert.notEqual(test.pcbArtworkPadStates([original]),test.pcbArtworkPadStates([{...readback,...difference}]));
}
console.log('PASS: rotated pad readback tolerates numerical rounding while checking real angles, nets, dimensions and identity.');

{
  const expanded=[0,0,'L',10,0,'L',10,10,'ARC',90,0,10,'L',0,20,'L',5,20];
  const compact=[0,0,'L',10,0,10,10,'ARC',90,0,10,'L',0,20,5,20];
  const artwork=(path,extra={})=>before+'\n'+line('POLY','leader',{...poly,layerId:4,path,...extra});
  assert.equal(test.samePcbFootprintSource(artwork(expanded),artwork(compact),'Module'),true);
  for(const changed of [
    [0,0,'L',10,0,10,11,'ARC',90,0,10,'L',0,20,5,20],
    [0,0,'L',10,0,10,10,'ARC',45,0,10,'L',0,20,5,20],
    [0,0,'L',10,0,10,10,'ARC',90,0,10,'M',0,20,'L',5,20],
    [0,0,'L',10,0,10,10,'ARC',90,0,10,'L',5,20,0,20],
    [0,0,'L',10,0,'L',10,'L',10,'ARC',90,0,10,'L',0,20,5,20],
  ])assert.equal(test.samePcbFootprintSource(artwork(expanded),artwork(changed),'Module'),false);
  for(const extra of [{netName:'GND'},{layerId:1},{polyType:'BOARD_OUTLINE'}])
    assert.equal(test.samePcbFootprintSource(artwork(expanded,extra),artwork(compact,extra),'Module'),false);
  assert.equal(test.samePcbFootprintSource(artwork(expanded),artwork(compact,{width:6}),'Module'),false);

  const chosen=line('POLY','added',{...poly,layerId:4,path:expanded,zIndex:-1,groupId:0});
  const f=fixture({canonicalArtwork:source=>source.replace(JSON.stringify(expanded),JSON.stringify(compact))});
  assert.equal(await f.test.preservingPcbLocalGraphicSource([uuid,library,before+'\n'+chosen],{document_id:'board'}),true);
  assert.equal(f.state.writes,1);
  assert.deepEqual(f.state.saves,[uuid+'@project']);
  assert.ok(f.state.source.includes(JSON.stringify(compact)));
}
console.log('PASS: adjacent L commands share one native L while coordinates, boundaries, arcs, layer and width stay exact.');
