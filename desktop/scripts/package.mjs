import {createRequire} from 'node:module';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import './build.mjs';

const require = createRequire(import.meta.url);
const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const manifest = require.resolve('@electron-forge/cli/package.json');
const cli = path.join(path.dirname(manifest), 'dist/electron-forge.js');
const command = process.argv[2] || 'package';
if (!['package', 'make'].includes(command)) throw new Error('未知的发行操作');
const child = spawn(process.execPath, [cli, command, '--platform=win32', '--arch=x64'], {
  cwd:desktop, stdio:'inherit', windowsHide:true,
});
child.once('error', error => { throw error; });
child.once('exit', code => { process.exitCode = code ?? 1; });
