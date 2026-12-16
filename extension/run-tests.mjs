// Each test runs in a fresh process. Never execute a locally generated package.
import {readdirSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const cwd = fileURLToPath(new URL('.', import.meta.url));
const tests = readdirSync(cwd).filter(name => /^test-[\w-]+\.mjs$/.test(name) && name !== 'test-host.mjs').sort();
if (!tests.includes('test-build.mjs') || !tests.includes('test-cli-host.mjs'))
  throw Error('Missing CLI adapter checks');
let failed = 0;
for (const test of tests) {
  console.log('Running',test);
  const child = spawnSync(process.execPath, [test], {cwd, stdio:'inherit', timeout:150000, windowsHide:true});
  if (child.error || child.status !== 0) {
    console.error('Failed',test,child.error ?? child.status);
    failed++;
  }
}
console.log('CLI suites', tests.length, 'failed', failed);
if (failed) process.exitCode = 1;
