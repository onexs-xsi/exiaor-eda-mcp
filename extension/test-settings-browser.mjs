// Regression for EDA's package-root asset resolution in a real Chromium blob iframe.
// EDA storage is mocked; this is not a claim of a live EDA connection.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const html = await readFile('iframe/settings.html', 'utf8');
const javascript = await readFile('dist/settings.js', 'utf8');
const browser = await chromium.launch({headless: true, executablePath: process.env.OTOOL_TEST_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
try {
  const page = await browser.newPage();
  await page.route('http://otool.test/**', route => route.fulfill({contentType:'text/html',body:'<!doctype html><html><body></body></html>'}));
  await page.goto('http://otool.test/');
  async function mount(broken) {
    await page.evaluate(({html,javascript,broken}) => {
      document.querySelector('#fixture')?.remove();
      window.testStorage = {};
      window.pairReply = {type:'error'};
      window.pairRequests = [];
      window.clipboardText = '';
      window.clipboardError = false;
      window.clipboardReads = 0;
      window.clipboardPending = false;
      window.resolveClipboard = null;
      const sockets = new Map();
      window.testSockets = sockets;
      window.hostFixture = {
        sys_WebSocket: {
          register(id,url,onMessage,onOpen) { sockets.set(id,{url,onMessage}); onOpen(); },
          send(id,data) { window.pairRequests.push(JSON.parse(data)); if(window.pairReply) sockets.get(id).onMessage({data:JSON.stringify(window.pairReply)}); },
          close(id) { sockets.delete(id); },
        },
        sys_Storage: {
          getExtensionUserConfig(key) { return window.testStorage[key]; },
          async setExtensionUserConfig(key,value) { window.testStorage[key] = value; return true; },
        },
        sys_FileSystem: {async readFileFromFileSystem() { throw new Error('file not found'); }},
      };
      const scriptURL = URL.createObjectURL(new Blob([javascript],{type:'text/javascript'}));
      // Match the host's documented/observed root-relative resource rule.
      let content = html.replace('<head>',`<head><script>
        window.eda = window.parent.hostFixture;
        Object.defineProperty(navigator, 'clipboard', {value: {async readText() {
          window.parent.clipboardReads++;
          if (window.parent.clipboardError) throw new Error('clipboard denied');
          if (window.parent.clipboardPending) return new Promise(resolve => { window.parent.resolveClipboard = resolve; });
          return window.parent.clipboardText;
        }}});
      </script>`);
      if (broken) content = content.replace('src="/dist/settings.js"','src="../dist/settings.js"');
      content = content.replace('src="/dist/settings.js"', `src="${scriptURL}"`);
      const frame = document.createElement('iframe');
      frame.id='fixture';
      frame.src=URL.createObjectURL(new Blob([content],{type:'text/html'}));
      document.body.appendChild(frame);
    }, {html,javascript,broken});
    const element = await page.waitForSelector('#fixture');
    const frame = await element.contentFrame();
    await frame.waitForLoadState('load');
    return frame;
  }
  const broken = await mount(true);
  await broken.waitForFunction(() => document.querySelector('#feedback').textContent.includes('加载失败'));
  assert.equal(await broken.locator('#save').isDisabled(), true);
  assert.equal(await broken.locator('#browse').isDisabled(), true);

  const frame = await mount(false);
  await frame.waitForFunction(() => !document.querySelector('#browse').disabled);
  const originalURL = frame.url();
  assert.equal(await frame.locator('#code').isVisible(),true,'Short-code field is visible without confirmation');
  await frame.locator('#code').fill('abc123');
  await frame.locator('#pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').className === 'error');
  assert.equal(await page.evaluate(() => window.pairRequests.length),0);
  await frame.locator('#code').fill('123456');
  await frame.locator('#code').press('Enter');
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('已过期'));
  await page.evaluate(() => { window.pairReply = {type:'paired',configuration:{url:'ws://127.0.0.1:18768/extension',token:'paired-test',protocol:1}}; });
  await frame.locator('#pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('地址与本机'));
  assert.equal(await page.evaluate(() => window.testStorage['otool.connection.v1']),undefined);
  await frame.locator('#code').fill('18768:123456');
  await frame.locator('#pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('配对成功'));
  assert.equal(await page.evaluate(() => window.testStorage['otool.connection.v1'].token),'paired-test');
  assert.equal(await frame.locator('#code').inputValue(),'');
  assert.equal(frame.url(),originalURL);
  assert.equal(await frame.locator('#paste-pair').count(),1,'Paste and connect is a distinct visible action');
  await page.evaluate(() => { window.clipboardText = 'invalid clipboard'; });
  const beforePaste = await page.evaluate(() => window.pairRequests.length);
  await frame.locator('#code').fill('654321');
  await frame.locator('#paste-pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').className === 'error');
  assert.equal(await page.evaluate(() => window.pairRequests.length),beforePaste);
  assert.equal(await frame.locator('#code').inputValue(),'654321','Invalid clipboard cannot trigger the previously typed code');
  await page.evaluate(() => { window.clipboardText = ' 18768:123456 '; });
  await frame.locator('#paste-pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('配对成功'));
  assert.equal(await frame.locator('#code').inputValue(),'');
  assert.equal(await page.evaluate(() => window.pairRequests.at(-1).code),'123456');
  await page.evaluate(() => { window.clipboardError = true; });
  const beforeDenied = await page.evaluate(() => window.pairRequests.length);
  await frame.locator('#paste-pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('剪贴板'));
  assert.equal(await page.evaluate(() => window.pairRequests.length),beforeDenied);
  assert.equal(await frame.locator('#paste-pair').isDisabled(),false);
  await page.evaluate(() => { window.clipboardError = false; });
  await frame.locator('summary').click();
  const chooserReady = page.waitForEvent('filechooser');
  await frame.locator('#browse').click();
  const chooser = await chooserReady;
  const config = {url:'ws://127.0.0.1:18767/extension',token:'browser-regression-only'};
  await chooser.setFiles({name:'pairing.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(config))});
  await frame.waitForFunction(() => document.querySelector('#feedback').textContent.includes('已读取'));
  await frame.locator('#save').click();
  await frame.waitForFunction(() => document.querySelector('#feedback').textContent.includes('配置已保存'));
  assert.deepEqual(await page.evaluate(() => window.testStorage['otool.connection.v1']),config);
  assert.equal(frame.url(), originalURL, 'Saving must never navigate the blob iframe');
  await frame.locator('#config').fill('{invalid');
  await frame.locator('#save').click();
  await frame.waitForFunction(() => document.querySelector('#feedback').className === 'error');
  assert.equal(frame.url(), originalURL);
  assert.equal(await frame.locator('#save').isDisabled(),false);
  console.log('PASS: paste-and-connect validates clipboard and port, reports denied access without requests; file chooser/save remain in the blob iframe.');

  await page.evaluate(() => { window.testStorage['otool.connection.paused.v1']=true; });
  const count=await page.evaluate(() => window.pairRequests.length);
  await frame.locator('#code').fill('123456'); await frame.locator('#pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('连接已暂停'));
  assert.equal(await page.evaluate(() => window.pairRequests.length),count);
  await page.evaluate(() => { window.testStorage['otool.connection.paused.v1']=false; window.pairReply=null; });
  await frame.locator('#pair').click();
  await page.waitForFunction(() => window.testSockets.size===1);
  await frame.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  assert.equal(await page.evaluate(() => window.testSockets.size),0);
  assert.deepEqual(await page.evaluate(() => window.testStorage['otool.connection.v1']),config);
  await frame.locator('#pair').click();
  await frame.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('连接设置已关闭'));
  assert.equal(await page.evaluate(() => window.testSockets.size),0);
  console.log('PASS: paused UI opens no socket; pagehide closes pending pairing and prevents another connection.');
  const late = await mount(false);
  await late.waitForFunction(() => !document.querySelector('#paste-pair').disabled);
  await page.evaluate(() => { window.clipboardPending = true; });
  await late.locator('#paste-pair').click();
  await page.waitForFunction(() => typeof window.resolveClipboard === 'function');
  assert.equal(await late.locator('#pair').isDisabled(),true);
  assert.equal(await late.locator('#paste-pair').isDisabled(),true);
  await late.locator('#code').fill('123456');
  await late.locator('#code').press('Enter');
  assert.equal(await page.evaluate(() => window.pairRequests.length),0);
  await late.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  await page.evaluate(() => window.resolveClipboard('123456'));
  await late.waitForFunction(() => document.querySelector('#pair-feedback').textContent.includes('已关闭'));
  assert.equal(await page.evaluate(() => window.pairRequests.length),0,'Closing during clipboard read must not connect later');
  console.log('PASS: pending clipboard read locks duplicate requests and stops after the settings page closes.');
} finally { await browser.close(); }
