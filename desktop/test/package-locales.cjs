const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {checkPackagedLocales} = require('../scripts/package-locales.cjs');

test('release archives contain only Simplified Chinese runtime translations', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-locales-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const electron = path.join(root, 'locales');
  const qt = path.join(root, 'resources/backend/_internal/PySide6/translations');
  await fs.mkdir(electron);
  await fs.mkdir(qt, {recursive:true});
  for (const [dir, names] of [[electron, ['zh-CN.pak', 'zh-TW.pak', 'en-US.pak']],
    [qt, ['qtbase_zh_CN.qm', 'qt_help_zh_CN.qm', 'qtbase_en.qm', 'LICENSE']]]) {
    for (const name of names) await fs.writeFile(path.join(dir, name), 'example');
  }
  await assert.rejects(checkPackagedLocales(root), /多余语言包/);
  await checkPackagedLocales(root, {prune:true});
  await checkPackagedLocales(root);
  assert.deepEqual(await fs.readdir(electron), ['zh-CN.pak']);
  assert.deepEqual((await fs.readdir(qt)).sort(), ['LICENSE','qt_help_zh_CN.qm','qtbase_zh_CN.qm']);
  await fs.truncate(path.join(electron, 'zh-CN.pak'));
  await assert.rejects(checkPackagedLocales(root, {prune:true}), /简体中文语言包/);
});

test('a missing Qt translation fails before any Electron packs are pruned', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-locales-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  await fs.mkdir(path.join(root, 'locales'));
  await fs.mkdir(path.join(root, 'resources/backend/_internal/PySide6/translations'), {recursive:true});
  await fs.writeFile(path.join(root, 'locales/zh-CN.pak'), 'chinese');
  const other = path.join(root, 'locales/en-US.pak');
  await fs.writeFile(other, 'english');
  await assert.rejects(checkPackagedLocales(root, {prune:true}), /qtbase_zh_CN.qm/);
  assert.equal(await fs.readFile(other, 'utf8'), 'english');
});

test('locale pruning rejects a redirected directory before touching external files', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-locales-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const output = path.join(root, 'package');
  const outside = path.join(root, 'elsewhere');
  await fs.mkdir(output);
  await fs.mkdir(outside);
  await fs.symlink(outside, path.join(output, 'locales'), process.platform === 'win32' ? 'junction' : 'dir');
  await fs.writeFile(path.join(outside, 'zh-CN.pak'), 'chinese');
  await fs.writeFile(path.join(outside, 'en-US.pak'), 'external');
  await assert.rejects(checkPackagedLocales(output, {prune:true}), /目录.*locales/);
  assert.equal(await fs.readFile(path.join(outside, 'en-US.pak'), 'utf8'), 'external');
});
