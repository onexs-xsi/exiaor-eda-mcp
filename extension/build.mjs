import { build } from 'esbuild';
import { createHash } from 'node:crypto';
import { readFile, writeFile, mkdir, rename } from 'node:fs/promises';

const hash = data => createHash('sha256').update(data).digest('hex');
const readJson = async path => JSON.parse(await readFile(path, 'utf8'));
const manifest = await readJson('extension.json');
const pkg = await readJson('package.json');
const lock = await readJson('package-lock.json');
import {options as baseOptions, fingerprints} from './fingerprints.mjs';
const {source:sourceFingerprint, shell:shellFingerprint} = await fingerprints('.');
let previous;
try { previous = await readJson('release.json'); } catch (error) { if (error.code !== 'ENOENT') throw error; }
const parts = value => {
  if (!/^\d+\.\d+\.\d+$/.test(value)) throw new Error(`Invalid release version: ${value}`);
  return value.split('.').map(Number);
};
const compare = (a,b) => {const x=parts(a), y=parts(b); for(let i=0;i<3;i++)if(x[i]!==y[i])return x[i]-y[i]; return 0;};
let version = manifest.version;
if (previous) {
  if (compare(version, previous.version) < 0) throw new Error('Package version cannot go backwards');
  if (sourceFingerprint !== previous.source_fingerprint && compare(version, previous.version) === 0) {
    const v = parts(version); v[2]++; version = v.join('.');
  }
}
const minShell = !previous || shellFingerprint !== previous.shell_contract_sha256 ? version : previous.min_shell_version;
const options = {...baseOptions,
  define:{__OTOOL_RUNTIME_VERSION__:JSON.stringify(version)}};
const runtime = await build({...options, entryPoints:['src/index.ts'], globalName:'OToolRuntime', write:false});
const code = runtime.outputFiles[0].text;
const release = {version, sha256:hash(code), bytes:Buffer.byteLength(code), updater_protocol:1, min_shell_version:minShell};
await build({...options, entryPoints:['src/bootstrap.ts'], outfile:'dist/index.js', globalName:'edaEsbuildExportName',
  define:{...options.define, __OTOOL_BUILTIN__:JSON.stringify({...release,code}), __OTOOL_SHELL_VERSION__:JSON.stringify(version)}});
await build({...options, entryPoints:['src/settings.ts'], outfile:'dist/settings.js', globalName:'edaEsbuildExportName'});

const feed = '../dist/' + version + '/updates';
await mkdir(feed, {recursive:true});
const filename = `runtime-${release.sha256}.js`;
await writeFile(`${feed}/${filename}`, code, 'utf8');
const state = {...release, source_fingerprint:sourceFingerprint, shell_contract_sha256:shellFingerprint};
manifest.version = pkg.version = lock.version = lock.packages[''].version = version;
for (const [path,value] of [['extension.json',manifest],['package.json',pkg],['package-lock.json',lock],['release.json',state]])
  await writeFile(path, JSON.stringify(value,null,2)+'\n', 'utf8');
// Readers see either the old complete release or the new complete release, never a partial payload.
await writeFile(feed + '/latest.json.tmp', JSON.stringify({...release,filename},null,2)+'\n', 'utf8');
await rename(feed + '/latest.json.tmp', feed + '/latest.json');
console.log(`Runtime ${version} published; installed shell >= ${minShell} required.`);
