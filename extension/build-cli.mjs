// Build a fixed, self-contained function body for the official CLI invoke command.
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';

const output = await build({
  entryPoints: [fileURLToPath(new URL('./src/cli-host.ts', import.meta.url))],
  bundle: true, write: false, platform: 'browser', format: 'iife',
  globalName: 'ExiaorHost', target: 'es2022', minify: true, charset: 'utf8',
  footer: {js: 'return await ExiaorHost.run(__CLI__.args);'},
});
process.stdout.write(output.outputFiles[0].contents);
