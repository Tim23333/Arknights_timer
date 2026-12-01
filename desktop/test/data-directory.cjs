const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {DataDirectory} = require('../dist/main/dataDirectory');

async function fixture(t) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-dir-test-'));
  t.after(async () => {
    assert.equal(path.dirname(dir), os.tmpdir());
    assert.ok(path.basename(dir).startsWith('breeze-dir-test-'));
    await fs.rm(dir, {force:true, recursive:true});
  });
  const source = path.join(dir, 'data'), parent = path.join(dir, 'destination');
  await fs.mkdir(parent);
  await fs.mkdir(path.join(source, 'garrison', 'reports'), {recursive:true});
  const file = path.join('garrison','reports','save.json');
  await fs.writeFile(path.join(source, file), '{"round":3}');
  const create = () => new DataDirectory(source, path.join(dir,'profile','location.json'), true);
  return {source, parent, file, create};
}

test('migrates on the next launch and verifies copies while preserving the original', async t => {
  const {source,parent,file,create} = await fixture(t);
  const first = create();
  const userFiles = ['art/files/icon.webp', 'art/thumbnails/icon.webp', 'art/library.sqlite3', 'plugins/breeze/resources.sqlite3'];
  for (const name of userFiles) {
    await fs.mkdir(path.dirname(path.join(source, name)), {recursive:true});
    await fs.writeFile(path.join(source, name), Buffer.from([0x00, 0x80, 0xff]));
  }
  await assert.rejects(() => first.schedule(source));
  const target = await first.schedule(parent);
  assert.equal(first.current, source);
  await fs.writeFile(path.join(source,file), '{"round":4}');
  const next = create();
  assert.equal(await next.init(), undefined);
  assert.equal(next.current, target);
  for (const name of userFiles) {
    assert.deepEqual(await fs.readFile(path.join(target, name)), Buffer.from([0x00, 0x80, 0xff]));
  }
  assert.equal(await fs.readFile(path.join(target,file),'utf8'), '{"round":4}');
  assert.equal(await fs.readFile(path.join(source,file),'utf8'), '{"round":4}');
  const resume = create();
  await resume.init();
  assert.equal(resume.current, target);
});

test('target collision preserves both directories and clears the pending request', async t => {
  const {source,parent,create} = await fixture(t);
  const target = await create().schedule(parent);
  await fs.mkdir(target);
  await fs.writeFile(path.join(target, 'other.txt'), 'keep');
  await fs.writeFile(path.join(target, '.breeze-migration-id'), 'unrelated transaction');
  const next = create();
  assert.ok(await next.init());
  assert.equal(next.current, source);
  assert.equal(await fs.readFile(path.join(target, 'other.txt'),'utf8'), 'keep');
  assert.equal(await create().init(), undefined);
});

test('resumes a verified migration after publication but before pointer commit', async t => {
  const {source,parent,file,create} = await fixture(t);
  const target = await create().schedule(parent);
  const state = path.join(path.dirname(source), 'profile', 'location.json');
  const pending = await fs.readFile(state);
  await create().init();
  // Restore the atomically saved pre-commit profile, as left by a power loss.
  await fs.writeFile(state, pending);
  const next = create();
  assert.equal(await next.init(), undefined);
  assert.equal(next.current, target);
  assert.equal(await fs.readFile(path.join(target,file),'utf8'), '{"round":3}');
  assert.equal((JSON.parse(await fs.readFile(state))).pending, undefined);
});
