import {cliBundle} from './cli-bundle.mjs';
import {mkdir, writeFile} from 'node:fs/promises';

const {body, sha256} = await cliBundle();
const root = new URL('./dist/', import.meta.url);
await mkdir(root, {recursive:true});
await writeFile(new URL('cli-host.js', root), body);
console.log(JSON.stringify({file:'dist/cli-host.js', bytes:body.length, cli_host_sha256:sha256}));
