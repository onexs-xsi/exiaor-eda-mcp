// The console, source service and Windows packager share one self-contained adapter.
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';

export async function cliBundle() {
  const output = await build({
    absWorkingDir: fileURLToPath(new URL('.', import.meta.url)),
    entryPoints: ['src/cli-host.ts'],
    bundle: true, write: false, platform: 'browser', format: 'iife',
    globalName: 'ExiaorHost', target: 'es2022', minify: true, charset: 'ascii', metafile: true,
    footer: {js: 'return await ExiaorHost.run(__CLI__.args);'},
  });
  const inputs = Object.keys(output.metafile.inputs).map(key => key.replaceAll('\\', '/'));
  if (!inputs.includes('src/cli-host.ts') || inputs.some(name =>
    name !== 'src/cli-host.ts' && name !== '../src/exiaor_eda_mcp/data/current-document.js'
    && !name.startsWith('src/runtime/') && !name.startsWith('node_modules/@noble/hashes/')))
    throw Error('Unexpected dependency in the CLI adapter');
  const body = output.outputFiles[0].contents;
  if (output.outputFiles.length !== 1 || !body.length || body.length >= 1024 * 1024)
    throw Error('Invalid CLI adapter output');
  const sha256 = createHash('sha256').update(body).digest('hex');
  return {body, sha256, inputs};
}
