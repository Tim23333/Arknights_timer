import {createRequire} from 'node:module';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {build} from 'vite';
import {readdir, rm} from 'node:fs/promises';
import {sources, recordBuild} from './build-integrity.cjs';

const require = createRequire(import.meta.url);
const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repository = path.dirname(desktop);
const storage = spawnSync(process.env.BREEZE_PYTHON || 'python',['tools/generate_storage_contract.py','--check'],
  {cwd:repository,stdio:'inherit',windowsHide:true});
if (storage.error) throw storage.error;
if (storage.status !== 0) process.exit(storage.status ?? 1);
const before = await sources(repository);
const output = path.join(desktop, 'dist');
// Remove retired flat TypeScript output as well as the current host output.
// Vite owns and cleans only dist/renderer.
for (const name of ['main', 'preload', 'build-manifest.json',
  ...(await readdir(output).catch(error => {if (error.code === 'ENOENT') return []; throw error;}))
    .filter(name => /\.(?:js|js\.map|tsbuildinfo)$/.test(name))]) {
  const target = path.resolve(output, name);
  if (path.dirname(target) !== output) throw new Error('构建清理路径越界');
  await rm(target, {recursive:true, force:true});
}
const compiler = require.resolve('typescript/bin/tsc');
const result = spawnSync(process.execPath, [compiler, '-p', path.join(desktop, 'tsconfig.json')], {
  cwd:desktop, stdio:'inherit', windowsHide:true,
});
if (result.error) throw result.error;
if (result.status !== 0) process.exit(result.status || 1);
await build({configFile:path.join(desktop, 'vite.config.mjs')});
await recordBuild(repository, before);
