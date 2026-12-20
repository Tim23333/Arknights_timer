const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const {hooks} = require('../forge.config.cjs');
const {verifyResources} = require('../scripts/verify-resources.cjs');
const {verifyRelease} = require('../dist/main/release');

test('packaging generates a verifiable manifest and altered bytes fail verification', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-release-test-'));
  t.after(async () => {
    assert.equal(path.dirname(dir), os.tmpdir());
    assert.ok(path.basename(dir).startsWith('breeze-release-test-'));
    await fs.rm(dir, {recursive:true, force:true});
  });
  const zip = path.join(dir, '微风的工具包.zip');
  await fs.writeFile(zip, 'example-package');
  await assert.rejects(() => verifyRelease(zip), /清单/);
  const [result] = await hooks.postMake({}, [{artifacts:[zip]}]);
  assert.deepEqual(result.artifacts, [zip, zip + '.release.json']);
  const report = await verifyRelease(zip);
  assert.equal(report.version, require('../package.json').version);
  await fs.writeFile(zip, 'altered-package');
  await assert.rejects(() => verifyRelease(zip), /校验失败/);
});

test('rejects a prebuilt backend containing a developer ADB configuration', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-release-test-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const monitor = path.join(root, '_internal', 'tools', 'enemy_health');
  await fs.mkdir(monitor, {recursive:true});
  await fs.writeFile(path.join(monitor, 'config.json'), '{}');
  await assert.rejects(verifyResources(root, root), /本机 ADB 配置/);
});

test('rejects a prebuilt backend with development-only knowledge tools', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-release-test-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  await fs.mkdir(path.join(root, '_internal', 'tools', 'knowledge'), {recursive:true});
  await assert.rejects(verifyResources(root, root), /开发用知识库工具/);
});

test('rejects a prebuilt backend containing the test-build marker', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-release-test-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const internal = path.join(root, '_internal');
  await fs.mkdir(internal);
  await fs.writeFile(path.join(internal, 'TEST_BUILD'), 'test build\n');
  await assert.rejects(verifyResources(root, root), /TEST_BUILD/);
});
