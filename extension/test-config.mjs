import assert from 'node:assert/strict';
import { build } from 'esbuild';
import vm from 'node:vm';

const built = await build({entryPoints:['src/connection-config.ts'],bundle:true,format:'esm',write:false});
const {parseConnectionInput} = await import('data:text/javascript;base64,' + Buffer.from(built.outputFiles[0].text).toString('base64'));
const config = {url:'ws://127.0.0.1:18767/extension',token:'test-only-token'};
const json = JSON.stringify(config);
assert.deepEqual(await parseConnectionInput(json,()=>assert.fail('JSON must not read files')),config);
assert.deepEqual(await parseConnectionInput('D:\\example\\pairing.json',async path=>{assert.equal(path,'D:\\example\\pairing.json');return json;}),config);
await assert.rejects(parseConnectionInput('D:\\missing\\pairing.json',async()=>{throw new Error('file not found');}),/file not found/);
await assert.rejects(parseConnectionInput('{broken',async()=>''),/JSON/);
await assert.rejects(parseConnectionInput('{"url":"ws://127.0.0.1:18767/extension"}',async()=>''),/token/);
console.log('Connection configuration: JSON, path, missing file and invalid input checks passed.');

// Exercise the actual submit handler: invalid input must be visible and the button must recover.
const elements = Object.fromEntries(['config','file','feedback','status','save','browse','form','code','pair','paste-pair','pair-feedback'].map(id => [id, {
  value: '', disabled: false, textContent: '', handlers: {},
  addEventListener(event, fn) { this.handlers[event] = fn; }, click() {},
}]));
const settings = await build({entryPoints:['src/settings.ts'],bundle:true,format:'iife',write:false});
let saved, finishFileRead;
const storage = new Map(), windowEvents = new Map();
let clearedIntervals = 0;
vm.runInNewContext(settings.outputFiles[0].text, {
  document: {querySelector: selector => elements[selector.slice(1)]},
  window: {setInterval() {return 1;}, clearInterval() {clearedIntervals++;}, addEventListener(name,fn) {windowEvents.set(name,fn);}},
  eda: {sys_Storage: {getExtensionUserConfig(key) {return storage.get(key);}, async setExtensionUserConfig(key,value) {saved=value;storage.set(key,value);return true;}},
    sys_FileSystem: {async readFileFromFileSystem() {return await new Promise(resolve=>{finishFileRead=resolve;});}}},
});
elements.config.value = '{broken';
await elements.save.handlers.click();
assert.equal(elements.feedback.className,'error');
assert.equal(elements.save.disabled,false);
elements.config.value = json;
await elements.save.handlers.click();
assert.equal(elements.feedback.className,'success');
assert.equal(saved.url,config.url);
assert.equal(elements.save.disabled,false);
console.log('Settings click handler: visible failure and successful save passed.');

storage.set('otool.connection.paused.v1',true);
await elements.save.handlers.click();
assert.match(elements.feedback.textContent,/连接已暂停/);
storage.set('otool.connection.paused.v1',false);
elements.config.value='D:\\example\\pairing.json';
const pending=elements.save.handlers.click();
await Promise.resolve();
windowEvents.get('pagehide')();
finishFileRead({size:json.length,async text(){return JSON.stringify({...config,token:'must-not-save'});}});
await pending;
assert.match(elements.feedback.textContent,/连接设置已关闭/);
assert.equal(saved.token,config.token);
assert.equal(clearedIntervals,1);
console.log('PASS: paused settings reject writes; closing cancels status timer and prevents delayed file-save continuation.');
