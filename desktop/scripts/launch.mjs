import {createRequire} from 'node:module';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import './build.mjs';

const require = createRequire(import.meta.url);
const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// Launch the GUI normally so Windows does not suppress its first ShowWindow call.
const child = spawn(require('electron'), [desktop], {cwd:desktop, stdio:'inherit'});
child.once('error', error => { throw error; });
child.once('exit', code => { process.exitCode = code ?? 1; });
