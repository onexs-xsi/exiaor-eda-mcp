import {createHash} from 'node:crypto';
import {readFile, readdir} from 'node:fs/promises';
import {join} from 'node:path';

export const options = {bundle:true, platform:'browser', format:'iife', target:'es2022', minify:false, sourcemap:false};
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');

export async function fingerprints(root) {
  const read = name => readFile(join(root, name), 'utf8');
  const lock = JSON.parse(await read('package-lock.json'));
  const manifest = JSON.parse(await read('extension.json'));
  delete manifest.version;
  delete lock.version;
  delete lock.packages[''].version;
  const iframe = await read('iframe/settings.html');
  const files = (await readdir(join(root, 'src'), {recursive:true})).map(s=>s.replaceAll('\\','/'))
    .filter(s=>s.endsWith('.ts')).sort();
  const sources = await Promise.all(files.map(async s=>[s, await read('src/'+s)]));
  const logo = createHash('sha256').update(await readFile(join(root, '../src/exiaor_eda_mcp/data/exiaor.png'))).digest('hex');
  const source = digest([manifest,logo,lock,iframe,sources,await read('build.mjs'),await read('fingerprints.mjs').catch(
    error => { if (error.code!=='ENOENT') throw error; return ''; })]);
  // Runtime-only code is shipped over the paired socket. Static host inputs are versioned separately.
  const host = sources.filter(([name])=>!name.startsWith('runtime/') && !['index.ts','shell-maintenance.ts'].includes(name));
  delete manifest.license;
  delete lock.packages[''].license;
  return {source, shell:digest([options,manifest,logo,lock,iframe,host])};
}
