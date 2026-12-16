import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {cliBundle} from './cli-bundle.mjs';

const {body, inputs} = await cliBundle();
const stdout = execFileSync(process.execPath, [fileURLToPath(new URL('./build-cli.mjs', import.meta.url))]);
assert(Buffer.from(body).equals(stdout));
assert(inputs.includes('src/runtime/action-router.ts'));
assert(inputs.includes('src/runtime/selection.ts'));
assert(!inputs.some(path => /bootstrap|connection-config|shell-maintenance|update-contract|settings|src\/index/.test(path)));
assert(!/sys_WebSocket|\/extension['"]|pairing\.open|runtime\.update/.test(stdout.toString()));
assert(stdout.toString().endsWith('return await ExiaorHost.run(__CLI__.args);\n'));
console.log('CLI bundle OK: reproducible adapter, runtime dependencies, no extension shell.');
