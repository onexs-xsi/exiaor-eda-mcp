import assert from 'node:assert/strict';
import {mkdtemp, mkdir, cp, symlink, readFile, writeFile, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';

const root=await mkdtemp(path.join(tmpdir(),'otool-build-check-'));
const dir=path.join(root,'extension');await mkdir(dir);
try {
  for(const name of ['src','iframe','build.mjs','fingerprints.mjs','extension.json','package.json','package-lock.json'])
    await cp(name,path.join(dir,name),{recursive:true});
  await cp('../src/exiaor_eda_mcp/data/exiaor.png',path.join(root,'src/exiaor_eda_mcp/data/exiaor.png'));
  await symlink(path.resolve('node_modules'),path.join(dir,'node_modules'),process.platform==='win32'?'junction':'dir');
  const build=()=>execFileSync(process.execPath,['build.mjs'],{cwd:dir,stdio:'pipe'});
  const state=async()=>JSON.parse(await readFile(path.join(dir,'release.json'),'utf8'));
  build();const first=await state();
  build();assert.deepEqual(await state(),first);
  const runtime=path.join(dir,'src/index.ts');
  await writeFile(runtime,(await readFile(runtime,'utf8')).replace('只读自检','只读链路自检'));
  build();const second=await state();
  assert.equal(Number(second.version.split('.')[2]),Number(first.version.split('.')[2])+1);
  assert.equal(second.min_shell_version,first.min_shell_version);
  assert.notEqual(second.sha256,first.sha256);
  const ui=path.join(dir,'iframe/settings.html');
  await writeFile(ui,(await readFile(ui,'utf8'))+'\n<!-- shell fixture change -->\n');
  build();const third=await state();
  assert.equal(third.min_shell_version,third.version);
  assert.equal(Number(third.version.split('.')[2]),Number(second.version.split('.')[2])+1);
  console.log('PASS: unchanged build keeps version; runtime edit increments version without shell upgrade; static shell edit requires new shell.');
} finally {
  if(!path.resolve(root).startsWith(path.resolve(tmpdir())+path.sep+'otool-build-check-'))throw new Error('Unexpected cleanup path');
  await rm(root,{recursive:true,force:true});
}
