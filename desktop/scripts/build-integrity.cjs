const {createHash} = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');

async function fingerprint(root, inputs) {
  const records = {};
  async function visit(relative) {
    const file = path.join(root, relative);
    const info = await fs.lstat(file);
    if (info.isSymbolicLink()) throw new Error('构建输入不允许符号链接：' + relative);
    if (info.isDirectory()) {
      for (const name of (await fs.readdir(file)).sort()) await visit(path.join(relative, name));
    } else if (info.isFile()) {
      records[relative.split(path.sep).join('/')] = createHash('sha256').update(await fs.readFile(file)).digest('hex');
    }
  }
  for (const input of inputs) await visit(input);
  return records;
}

const sourceInputs = [
  'desktop/src', 'plugins/breeze/src', 'desktop/tsconfig.json', 'desktop/vite.config.mjs',
  'desktop/scripts/build.mjs', 'desktop/scripts/build-integrity.cjs', 'desktop/scripts/dev-proxy.mjs',
  'package.json', 'package-lock.json', 'desktop/package.json', 'plugins/breeze/package.json', 'plugins/breeze/plugin.json',
  'backend/app/contracts/runtime_storage.json', 'backend/app/storage/registry_generated.py',
  'tools/generate_storage_contract.py',
];
const outputInputs = ['desktop/dist/main', 'desktop/dist/preload', 'desktop/dist/renderer'];
const sources = root => fingerprint(root,sourceInputs);
const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);

async function recordBuild(root, before) {
  const after = await sources(root);
  if (!same(before, after)) throw new Error('构建过程中源码发生变化，请重新构建。');
  const manifest = {schema:1, sources:after, outputs:await fingerprint(root, outputInputs)};
  await fs.writeFile(path.join(root, 'desktop/dist/build-manifest.json'), JSON.stringify(manifest, null, 2));
}

async function verifyBuild(root) {
  const manifest = JSON.parse(await fs.readFile(path.join(root, 'desktop/dist/build-manifest.json'), 'utf8'));
  if (manifest.schema !== 1 || !same(manifest.sources, await sources(root)) ||
      !same(manifest.outputs, await fingerprint(root, outputInputs))) {
    throw new Error('前端构建已过期或产物不完整，请先运行 npm run build。');
  }
}

module.exports = {sources, recordBuild, verifyBuild};
