import {cliBundle} from './cli-bundle.mjs';

process.stdout.write((await cliBundle()).body);
