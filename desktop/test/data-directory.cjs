const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const main = require.resolve(process.env.BREEZE_MIGRATION_TEST_MAIN || '../dist/main/dataDirectory');
const {DataDirectory} = require(main);
const {createMigrationBackend} = require(path.join(path.dirname(main),'storage/storageProcess'));
const {createScratch} = require('./scratch.cjs');
const {bootstrapLocation,installedProgramRoot} = require(path.join(path.dirname(main),'storage/bootstrap'));

test('installed and portable upgrades keep distinct bootstrap pointers', async t => {
  const {directory:base,remove} = await createScratch('bootstrap-test-');
  t.after(remove);
  const profile = path.join(base,'data','desktop-profile');
  const legacy = path.join(profile,'data-location.json');
  const localAppData = path.join(base,'user');
  const opts = {base,profile,localAppData,packaged:true};
  const program = path.join(base,'app');
  const executable = path.join(program,'微风的工具包.exe');
  await fs.mkdir(program);
  assert.equal(installedProgramRoot(executable,localAppData),undefined);
  assert.equal(installedProgramRoot(executable,base),base);
  await fs.writeFile(path.join(program,'breeze-installed.ini'),
    '\ufeff[Install]\r\nProductId=72071201-7851-4EE4-964B-CB19BAEA997F\r\nLayout=1\r\n','utf16le');
  assert.equal(installedProgramRoot(executable),base);
  await fs.mkdir(profile,{recursive:true});
  await fs.writeFile(legacy,JSON.stringify({schema:1,current:base}));
  assert.equal(await bootstrapLocation({...opts,installed:true}),
    path.join(localAppData,'BreezeToolkit','bootstrap','data-location.json'));
  assert.equal(await bootstrapLocation({...opts,packaged:false,installed:false}),legacy);
  const pointer = await bootstrapLocation({...opts,installed:false});
  assert.equal(pointer,path.join(base,'bootstrap','data-location.json'));
  assert.equal(JSON.parse(await fs.readFile(pointer,'utf8')).current,base);
  const journal = path.join(localAppData,'BreezeToolkit','bootstrap','install-reset.json');
  await fs.mkdir(path.dirname(journal),{recursive:true});
  await fs.writeFile(journal,'{}');
  await assert.rejects(bootstrapLocation({...opts,installed:true}),/重新运行安装程序/);
  assert.equal(await bootstrapLocation({...opts,installed:false}),pointer);
  await assert.rejects(fs.stat(legacy),{code:'ENOENT'});
  await fs.writeFile(legacy,'obsolete');
  assert.equal(await bootstrapLocation({...opts,installed:false}),pointer);
  assert.equal(JSON.parse(await fs.readFile(pointer,'utf8')).current,base);
});

async function fixture(t) {
  const {directory:dir,remove} = await createScratch('breeze-dir-test-');
  t.after(remove);
  const source = path.join(dir, 'data'), parent = path.join(dir, 'destination');
  await fs.mkdir(parent);
  await fs.mkdir(path.join(source, 'garrison', 'reports'), {recursive:true});
  const file = path.join('garrison','reports','save.json');
  await fs.writeFile(path.join(source, file), '{"round":3}');
  const backend = {
    async acquire() {return {signal:new AbortController().signal,async release() {}};},
    async validate() {},
  };
  const create = (tools = backend) => new DataDirectory(source,path.join(dir,'profile','location.json'),true,tools);
  return {source,parent,file,create,backend};
}

test('migrates on the next launch and verifies copies while preserving the original', async t => {
  const {source,parent,file,create} = await fixture(t);
  const first = create();
  const userFiles = ['art/files/icon.webp','art/thumbnails/icon.webp','art/library.sqlite3','plugins/breeze/resources.sqlite3',
    'storage/workspaces.sqlite3','resource_versions/activation.json','resource_versions/snapshots/version.json','exports/manual.json'];
  for (const name of userFiles) {
    await fs.mkdir(path.dirname(path.join(source, name)), {recursive:true});
    await fs.writeFile(path.join(source, name), Buffer.from([0x00, 0x80, 0xff]));
  }
  await fs.mkdir(path.join(source,'desktop-profile'));
  await fs.writeFile(path.join(source,'desktop-profile','Local State'),'running-profile');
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
  await assert.rejects(fs.stat(path.join(target,'desktop-profile')),{code:'ENOENT'});
  assert.equal(await fs.readFile(path.join(target,file),'utf8'), '{"round":4}');
  assert.equal(await fs.readFile(path.join(source,file),'utf8'), '{"round":4}');
  assert.deepEqual(next.retained,{path:source,bytes:Buffer.byteLength('{"round":4}') + userFiles.length * 3});
  const resume = create();
  await resume.init();
  assert.equal(resume.current, target);
});

test('publication keeps the migration pending if another process owns the destination', async t => {
  const {source,parent,file,create,backend} = await fixture(t);
  const target = await create().schedule(parent);
  const stateFile = path.join(path.dirname(source),'profile','location.json');
  const busy = {...backend,async acquire(root) {
    if (root === target) throw new Error('目标由另一后台使用');
    return backend.acquire();
  }};
  await assert.rejects(async () => {
    const warning = await create(busy).init();
    assert.fail(warning?.stack ?? 'The migration unexpectedly committed');
  },error => {
    assert.match(error.message,/目标由另一后台使用/);
    return true;
  });
  assert.equal(JSON.parse(await fs.readFile(stateFile)).current,source);
  assert.equal(JSON.parse(await fs.readFile(stateFile)).pending,parent);
  assert.equal(await fs.readFile(path.join(target,file),'utf8'),'{"round":3}');
  const next = create();
  await next.init();
  assert.equal(next.current,target);
});

test('a stranger changing already-published data cannot cause an unsafe source fallback', async t => {
  const {source,parent,file,create,backend} = await fixture(t);
  const target = await create().schedule(parent);
  const invalid = {...backend,async validate(root) {
    if (root === target) throw new Error('fault after rename');
  }};
  await assert.rejects(async () => {
    const warning = await create(invalid).init();
    assert.fail(warning?.stack ?? 'The migration unexpectedly committed');
  },error => {
    assert.match(error.message,/fault after rename/);
    return true;
  });
  await fs.writeFile(path.join(target,file),'{"round":8}');
  await assert.rejects(create().init(),/已变化/);
  assert.equal(await fs.readFile(path.join(source,file),'utf8'),'{"round":3}');
  assert.equal(await fs.readFile(path.join(target,file),'utf8'),'{"round":8}');
});

test('a broken publication receipt keeps the migration pending instead of opening the old root', async t => {
  const {source,parent,create} = await fixture(t);
  const folder = await create().schedule(parent);
  const pointer = path.join(path.dirname(source),'profile','location.json');
  const pending = await fs.readFile(pointer);
  await create().init();
  await fs.writeFile(pointer,pending);
  await fs.writeFile(path.join(folder,'.breeze-migration.json'),'{}');
  await assert.rejects(create().init(),/迁移回执不匹配或损坏/);
  assert.deepEqual(await fs.readFile(pointer),pending);
});

test('unknown source data is preserved and the migration reports its location', async t => {
  const {source,parent,create} = await fixture(t);
  await fs.writeFile(path.join(source,'unknown.workspace'),'user-data');
  const target = await create().schedule(parent);
  const next = create();
  assert.match((await next.init()).message,/unknown\.workspace/);
  assert.equal(next.current,source);
  assert.equal(await fs.readFile(path.join(source,'unknown.workspace'),'utf8'),'user-data');
  await assert.rejects(fs.stat(target),{code:'ENOENT'});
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

test('the Electron adapter and backend use the same real lock and validation process', {timeout:45000}, async t => {
  const {source,parent,create} = await fixture(t);
  const repository = path.resolve(__dirname,'../..');
  const python = process.env.BREEZE_PYTHON || 'python';
  const script = "from backend.app.storage import WorkspaceStorage; WorkspaceStorage().handle('timeline', {'op': 'read'})";
  const seed = spawnSync(python,['-c',script],{cwd:repository,windowsHide:true,encoding:'utf8',
    env:{...process.env,BREEZE_DATA_ROOT:source}});
  assert.equal(seed.status,0,seed.stderr ?? seed.error?.message);
  const adapter = createMigrationBackend({appPath:path.join(repository,'desktop'),packaged:false,
    resources:'',executable:process.execPath});
  const signal = new AbortController().signal;
  const lease = await adapter.acquire(source,signal);
  try {
    await assert.rejects(adapter.acquire(source,signal),/数据目录已由另一后台或迁移任务使用/);
    await adapter.validate(source,signal);
  } finally {await lease.release();}
  const target = await create(adapter).schedule(parent);
  const resumed = create(adapter);
  assert.equal(await resumed.init(),undefined);
  assert.equal(resumed.current,target);
  assert.deepEqual(await fs.readFile(path.join(target,'storage','workspaces.sqlite3')),
    await fs.readFile(path.join(source,'storage','workspaces.sqlite3')));
});
