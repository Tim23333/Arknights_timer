const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {createHash, randomUUID} = require('node:crypto');
const {execFileSync} = require('node:child_process');
const {createScratch} = require('./scratch.cjs');

const options = {skip:process.platform !== 'win32'};
const script = path.resolve(__dirname, '../packaging/install-program.ps1');
const shell = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32/WindowsPowerShell/v1.0/powershell.exe');
function run(root, action, layout, product = 'ProgramMaintenanceFixture') {
  return execFileSync(shell, ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script,
    '-Action', action, '-Layout', layout, '-InstallRoot', root, '-ProductId', product], {windowsHide:true, timeout:30000, encoding:'utf8'});
}
async function fixture(t) {
  const folder = await createScratch('program-upgrade-');
  t.after(() => folder.remove());
  await fs.writeFile(path.join(folder.directory,'微风的工具包.exe'), 'previous launcher');
  return folder.directory;
}

test('structured rollback restores both previous programs after interruption', options, async t => {
  const root = await fixture(t);
  await fs.mkdir(path.join(root,'app'));
  await fs.writeFile(path.join(root,'app/old.txt'), 'previous payload');
  run(root, 'prepare', 'structured');
  await fs.mkdir(path.join(root,'app'));
  await fs.writeFile(path.join(root,'微风的工具包.exe'), 'incomplete');
  run(root, 'recover', 'new');
  assert.equal(await fs.readFile(path.join(root,'微风的工具包.exe'),'utf8'), 'previous launcher');
  assert.equal(await fs.readFile(path.join(root,'app/old.txt'),'utf8'), 'previous payload');
  assert.ok(!(await fs.readdir(root)).includes('.breeze-program-transaction'));
});

test('committed cleanup can resume and retains unrelated and modified files', options, async t => {
  const root = await fixture(t);
  const app = path.join(root,'app');
  await fs.mkdir(app);
  const digest = createHash('sha256').update('shipped').digest('hex');
  await fs.writeFile(path.join(app,'installed-files.tsv'), digest+'\tremove.dll\n'+digest+'\tcustom.dll\n');
  await fs.writeFile(path.join(app,'remove.dll'),'shipped');
  await fs.writeFile(path.join(app,'custom.dll'),'edited');
  await fs.writeFile(path.join(app,'personal.txt'),'user');
  run(root,'prepare','structured');
  await fs.mkdir(app);
  run(root,'publish','structured');
  run(root,'recover','new');
  const kept = (await fs.readdir(root)).find(name => name.startsWith('.breeze-preserved-'));
  assert.deepEqual((await fs.readdir(path.join(root,kept))).sort(), ['custom.dll','personal.txt']);
  assert.ok(!(await fs.readdir(root)).includes('.breeze-previous-app'));
});

test('refuses an application directory junction before any change', options, async t => {
  const root = await fixture(t);
  const external = path.join(root,'outside');
  await fs.mkdir(external);
  await fs.symlink(external,path.join(root,'app'),'junction');
  assert.throws(() => run(root,'prepare','structured'), /Linked path/);
  assert.ok(!(await fs.readdir(root)).includes('.breeze-previous-launcher'));
});

test('interrupted first install with no uninstall registration is recoverable', options, async t => {
  const folder = await createScratch('program-first-');
  t.after(() => folder.remove());
  const root = folder.directory;
  const product = randomUUID();
  const registry = path.join(process.env.SystemRoot,'System32','reg.exe');
  t.after(() => execFileSync(registry, ['delete','HKCU\\Software\\BreezeToolkit\\Installer\\' + product,'/f','/reg:64'], {windowsHide:true}));
  run(root,'prepare','new',product);
  await fs.mkdir(path.join(root,'app'));
  await fs.writeFile(path.join(root,'app/partial.txt'),'interrupted');
  run(root,'recover','new',product);
  assert.ok(!(await fs.readdir(root)).includes('app'));
  run(root,'prepare','new',product);
  run(root,'publish','new',product);
  run(root,'recover','new',product);
  assert.ok(!(await fs.readdir(root)).includes('.breeze-program-transaction'));
});
