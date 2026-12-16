import assert from 'node:assert/strict';
import {commandHost} from './test-host.mjs';

// Native netlist calls may annotate and save. Neither another client nor a
// new service scope may start a second operation while one is unsettled.
for (const path of ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile',
                    'sys_FileManager.getDocumentSource']) {
  let finish, calls = 0, saves = 0;
  const entered = Promise.withResolvers();
  const native = () => {
    calls++;
    entered.resolve();
    return new Promise(resolve => { finish = resolve; });
  };
  const doc = {uuid:'sheet', tabId:'sheet@project', documentType:1, parentProjectUuid:'project'};
  const {request} = commandHost({
    dmt_SelectControl:{async getCurrentDocumentInfo(){return doc;}},
    sch_Netlist:{getNetlist:native}, sch_ManufactureData:{getNetlistFile:native},
    sys_FileManager:{getDocumentSource:native},
    sch_Document:{async waitForAllDocsConsistent(){return {ok:true};},async save(){saves++;return true;}},
  });
  const invoke = (method, options) => request('api.call', {
    path:method, args:[], document_id:'sheet', project_id:'project',
  }, options);
  const first = invoke(path);
  await entered.promise;
  await assert.rejects(invoke(path), /still running/);
  await assert.rejects(invoke('sch_Document.save',{scope:'b'.repeat(64)}), /still running/);
  assert.equal(calls,1);
  assert.equal(saves,0);
  finish('done');
  assert.equal((await first).ok,true);
  assert.equal((await invoke('sch_Document.save')).ok,true);
  assert.equal(saves,1);
  assert.equal(calls,1);
}
console.log('PASS: one in-flight native request across CLI owners, no concurrent save or replay.');
