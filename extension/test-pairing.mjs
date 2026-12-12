import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({entryPoints:['src/index.ts'], bundle:true, format:'iife', globalName:'runtime', write:false});
const drain = async () => { for (let i=0;i<100;i++) await Promise.resolve(); };
function fixture(initialConfig) {
  const store = new Map(initialConfig ? [['otool.connection.v1',initialConfig]] : []);
  const sockets = new Map(), timers = new Map(), intervals = new Map(), sent = [], messages = [], closed = [];
  let select, input, modal, now=20000, pairResponse;
  const openDialog = (kind, callback) => {
    assert.equal(modal, undefined, 'A native dialog must close before the next one opens');
    modal = kind;
    return value => {
      callback(value); // EDA invokes confirm before closing the shared dialog.
      modal = undefined;
      callback(undefined); // EDA also invokes its onClose callback.
    };
  };
  const finishDialog = () => {
    for (const [id, tick] of [...timers]) if (id.startsWith('otool-dialog-next-')) tick();
  };
  const eda = {
    sys_Storage:{getExtensionUserConfig:key=>store.get(key),async setExtensionUserConfig(key,value){store.set(key,value);return true;}},
    sys_Timer:{setTimeoutTimer(id,ms,fn){timers.set(id,fn);},clearTimeoutTimer:id=>timers.delete(id),
      setIntervalTimer(id,ms,fn){intervals.set(id,fn);},clearIntervalTimer:id=>intervals.delete(id)},
    sys_WebSocket:{register(id,url,onMessage,onOpen){sockets.set(id,{url,onMessage});void onOpen();},
      send(id,json){const payload=JSON.parse(json);sent.push({url:sockets.get(id).url,payload});
        if(payload.type==='discover') void sockets.get(id).onMessage({data:JSON.stringify({type:'discovery',service:'otool-jlceda',protocol:1,pairing_open:true,port:18767})});
        if(payload.type==='pair'&&pairResponse) void sockets.get(id).onMessage({data:JSON.stringify(pairResponse)});
      },close(id){closed.push(id);sockets.delete(id);}},
    sys_Dialog:{showSelectDialog(...args){assert.fail('Native chooser must not be used');},
      showInputDialog(...args){assert.fail('Native input must not be used');},
      showInformationMessage(message){assert.equal(modal,undefined);messages.push(message);}},
    sys_IFrame:{async openIFrame(){messages.push('advanced');}},
    dmt_SelectControl:{async getCurrentDocumentInfo(){return undefined;}},
  };
  const context={eda,Date:class extends Date{static now(){return now;}}};
  vm.createContext(context);vm.runInContext(built.outputFiles[0].text,context);
  return {store,sent,messages,timers,intervals,closed,runtime:context.runtime,
    respond(value){pairResponse=value;},
    enter(value){context.runtime.configure();assert.equal(context.runtime.idle(),false);
      select('pair');assert.equal(context.runtime.idle(),false);finishDialog();
      assert.equal(modal,'input');input(value);finishDialog();},
    advance(){now+=16000;for(const tick of intervals.values())tick();},
    advanced(){context.runtime.configure();select('advanced');finishDialog();},
    cancel(){context.runtime.configure();select(undefined);finishDialog();assert.equal(modal,undefined);},
  };
}

const fresh=fixture();fresh.runtime.activate();await drain();
assert.equal(fresh.sent.filter(item=>item.payload.type==='discover').length,1);
assert.equal(fresh.store.has('otool.connection.v1'),false,'Discovery cannot pair or save credentials');
assert.match(fresh.store.get('otool.connection.status.v1').message,/配对窗口已开启/);
for(const tick of fresh.intervals.values())tick();await drain();
assert.equal(fresh.sent.filter(item=>item.payload.type==='discover').length,1,'Discovery is throttled');
fresh.runtime.configure();await drain();
assert.equal(fresh.messages.at(-1),'advanced','Connection menu must open the extension page directly');
assert.equal(fresh.runtime.idle(),true);
const configured=fixture({url:'ws://127.0.0.1:18767/extension',token:'keep-me'});
configured.runtime.activate();await drain();
assert(!configured.sent.some(item=>item.payload.type==='discover'));
configured.runtime.configure();await drain();
assert.equal(configured.messages.at(-1),'advanced');
assert.equal(configured.store.get('otool.connection.v1').token,'keep-me');
fresh.runtime.deactivate();configured.runtime.deactivate();
console.log('PASS: token-free discovery, throttling, configuration preservation, direct pairing page without native dialogs.');
