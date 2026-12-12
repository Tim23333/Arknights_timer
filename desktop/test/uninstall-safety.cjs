// Windows integration test. Set BREEZE_ISCC to the Inno Setup compiler.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {execFileSync, spawnSync} = require('node:child_process');
const {randomUUID, createHash} = require('node:crypto');
const {createScratch} = require('./scratch.cjs');

test('uninstall confines deletions after an upgrade in a shared directory', {
  skip: process.platform !== 'win32' || !process.env.BREEZE_ISCC,
}, async t => {
  const scratch = await createScratch('uninstall-safety-');
  t.after(() => scratch.remove());
  const base = scratch.directory;
  const root = path.join(base, '安装 目录');
  const payload = path.join(base, 'payload');
  const pack = path.resolve(__dirname, '../packaging');
  const product = randomUUID();
  const exe = '微风的工具包.exe';
  const launcher = path.join(payload, 'resources/backend/breeze-backend.exe');
  const manifest = path.join(base, 'manifest.tsv');
  const stateKey = 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{' + product + '}_is1';
  const tempKey = 'HKCU\\Software\\BreezeToolkit\\Installer\\' + product;
  const reg = path.join(process.env.SystemRoot, 'System32/reg.exe');
  t.after(() => {
    for (const key of [stateKey, tempKey]) spawnSync(reg, ['delete', key, '/f', '/reg:64'], {windowsHide:true});
  });
  const env = {...process.env, BREEZE_SETUP_FILES:payload, BREEZE_SETUP_OUTPUT:base,
    BREEZE_SETUP_DRIVER:'', BREEZE_SETUP_LAUNCHER:launcher, BREEZE_SETUP_MANIFEST:manifest,
    BREEZE_SETUP_VERSION:'4.0.0', TEMP:base, TMP:base};
  const options = {env, cwd:base, windowsHide:true, timeout:60000};
  const silent = ['/SP-', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NOICONS'];
  const python = execFileSync(process.env.BREEZE_PYTHON || 'python', ['-c','import sys; print(sys.executable)'],
    {...options, encoding:'utf8'}).trim();
  const cleanupScript = path.join(base, 'cleanup-fixture.py');
  const selectedRoot = path.join(base, 'explicit-data-removal');
  const selectedEnv = {...env, BREEZE_TEST_UNINSTALL_ROOT:selectedRoot,
    BREEZE_TEST_UNINSTALL_PYTHON:python, BREEZE_TEST_CLEANUP_SCRIPT:cleanupScript,
    BREEZE_TEST_SOURCE:path.resolve(__dirname, '../..')};
  await fs.writeFile(cleanupScript, `
import os
import sys
from pathlib import Path

scratch = Path(__file__).resolve().parent
install = Path(os.environ['BREEZE_TEST_UNINSTALL_ROOT']).resolve(strict=True)
if install != scratch / 'explicit-data-removal':
    raise SystemExit('Unexpected fixture installation directory')
sys.path.insert(0, os.environ['BREEZE_TEST_SOURCE'])
from backend.app.install_maintenance import maintain

maintain(sys.argv[1], install, scratch / 'fixture-bootstrap')
`.trimStart());
  await fs.mkdir(path.join(payload, 'resources/backend/_internal/game_data'), {recursive:true});
  const stub = path.join(base, 'fixture.cs');
  await fs.writeFile(stub, String.raw`
using System;
using System.Diagnostics;
class Fixture {
  static int Main(string[] args) {
    if (args.Length >= 2 && args[1] == "update" && Environment.GetEnvironmentVariable("BREEZE_TEST_UPDATE_FAIL") == "1") return 3;
    if (args.Length < 2 || args[1] != "uninstall-data") return 0;
    if (args.Length != 4 || args[3] != Environment.GetEnvironmentVariable("BREEZE_TEST_UNINSTALL_ROOT")) return 1;
    if (Environment.GetEnvironmentVariable("BREEZE_TEST_UNINSTALL_FAIL") == "1") return 3;
    var python = Environment.GetEnvironmentVariable("BREEZE_TEST_UNINSTALL_PYTHON");
    var script = Environment.GetEnvironmentVariable("BREEZE_TEST_CLEANUP_SCRIPT");
    var settings = new ProcessStartInfo(python, "\"" + script + "\" uninstall-data");
    settings.UseShellExecute = false;
    settings.CreateNoWindow = true;
    using (var child = Process.Start(settings)) {
      child.WaitForExit();
      return child.ExitCode;
    }
  }
}`);
  execFileSync(path.join(process.env.SystemRoot, 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'),
    ['/nologo','/target:winexe','/out:' + launcher, stub], {...options, stdio:'inherit'});
  const runtimeLibrary = 'resources/backend/_internal/fixture-library.dll';
  const names = ['resources/backend/breeze-backend.exe', 'resources/backend/_internal/game_data/地图.txt',
    'replacement.txt', 'race-locked.txt', 'other/owned.txt', 'identical.txt', runtimeLibrary];
  await fs.mkdir(path.join(payload,'other'));
  for (const name of names.slice(2)) await fs.writeFile(path.join(payload,name),'package');
  await fs.writeFile(path.join(payload,names[1]), 'map');
  const rows = [];
  for (const name of names) {
    const bytes = await fs.readFile(path.join(payload,name));
    rows.push(createHash('sha256').update(bytes).digest('hex') + '\t' + name);
  }
  await fs.writeFile(manifest, rows.join('\n') + '\n');

  // Simulate a retired entry in an older uninstall log without using a real user's registration.
  const old = path.join(base, 'old.iss');
  await fs.writeFile(old, ['[Setup]', 'AppId={{' + product + '}', 'AppName=UninstallFixture', 'AppVersion=4.0.0',
    'PrivilegesRequired=lowest', 'ArchitecturesInstallIn64BitMode=x64compatible', 'DefaultDirName=' + root,
    'OutputDir=' + base, 'OutputBaseFilename=old', '[Files]',
    'Source: "' + stub + '"; DestDir: "{app}"; DestName: "retired.txt"',
    'Source: "' + launcher + '"; DestDir: "{app}"; DestName: "' + exe + '"',
    'Source: "' + launcher + '"; DestDir: "{app}\\resources\\backend"'].join('\r\n'), 'utf8');
  execFileSync(process.env.BREEZE_ISCC, ['/Q', old], options);
  execFileSync(path.join(base,'old.exe'), [...silent,'/DIR=' + root], options);
  // Insert two deterministic interleavings only into the disposable compiled fixture.
  const fixturePack = path.join(base,'packaging');
  await fs.cp(pack,fixturePack,{recursive:true});
  const script = path.join(fixturePack,'windows.iss');
  await fs.writeFile(script,(await fs.readFile(script,'utf8')).replace('..\\..\\resources\\images\\app\\timeline.ico',
    path.resolve(pack,'../../resources/images/app/timeline.ico')));
  const guard = path.join(fixturePack, 'uninstall-guard.iss');
  const originalGuard = await fs.readFile(guard, 'utf8');
  const silentChoice = '  if UninstallSilent then Exit;';
  assert.ok(originalGuard.includes(silentChoice));
  await fs.writeFile(guard, originalGuard.replace(silentChoice, [
    '  if UninstallSilent then begin',
    "    DeleteUserData := GetEnv('BREEZE_TEST_UNINSTALL_ROOT') <> '';",
    '    Exit;',
    '  end;',
  ].join('\n')));
  const native = path.join(fixturePack,'uninstall-handles.iss');
  const before = await fs.readFile(native,'utf8');
  assert.ok(before.includes('  Flag := 1;'));
  await fs.writeFile(native,before.replace('  Flag := 1;', [
    "  if ExtractFileName(Path) = 'race-locked.txt' then begin",
    "    if RenameFile(Path, Path + '.swapped') then RaiseException('unexpected rename');",
    "    if SaveStringToFile(Path, 'new content', False) then RaiseException('unexpected write');",
    "    Log('fixture: replacement blocked on verified handle');",
    '  end;',
    "  if (GetEnv('BREEZE_TEST_LATE') = '1') and (ExtractFileName(Path) = 'app') then",
    "    if not SaveStringToFile(Path + '\\late.txt', 'late arrival', False) then RaiseException('fixture write failed');",
    '  Flag := 1;',
  ].join('\n')));
  execFileSync(process.env.BREEZE_ISCC, ['/Q','/DFixtureAppId=' + product,script], options);
  const setup = path.join(base,'BreezeToolkit-4.0.0-win-x64-setup.exe');
  const oldLauncher = await fs.readFile(path.join(root,exe));
  const failed = spawnSync(setup, [...silent,'/DIR=' + root], {
    ...options,env:{...env,BREEZE_TEST_UPDATE_FAIL:'1'},
  });
  assert.ifError(failed.error);
  assert.notEqual(failed.status,0);
  assert.deepEqual(await fs.readFile(path.join(root,exe)),oldLauncher);
  await assert.rejects(fs.stat(path.join(root,'app')), {code:'ENOENT'});
  await assert.rejects(fs.stat(path.join(root,'.breeze-program-transaction')), {code:'ENOENT'});
  execFileSync(setup, [...silent,'/DIR=' + root], options);
  const uninstaller = path.join(root,'unins000.exe');
  const retired = path.join(root,'retired.txt');
  const external = path.join(base,'external');
  const inside = path.join(root,'app/resources');
  const owned = path.join(root,'app',names[1]);
  await fs.writeFile(retired, 'new owner');
  const unrelated = path.join(root, 'app/personal.txt');
  await fs.writeFile(unrelated, 'inside app');
  const list = path.join(root, 'app/installed-files.tsv');
  const original = await fs.readFile(list);
  await fs.appendFile(list, createHash('sha256').update('new owner').digest('hex') + '\t../retired.txt\n');
  assert.equal(spawnSync(uninstaller,silent,options).status, 1);
  assert.equal(await fs.readFile(retired,'utf8'), 'new owner');
  await fs.writeFile(list,original);
  function setRegisteredRoot(directory) {
    execFileSync(reg,['add',stateKey,'/v','InstallLocation','/t','REG_SZ','/d',directory,'/f','/reg:64'],options);
  }
  setRegisteredRoot(base);
  try {
    assert.equal(spawnSync(uninstaller,silent,options).status, 1);
    assert.equal(await fs.readFile(owned,'utf8'), 'map');
  } finally {
    setRegisteredRoot(root);
  }
  await fs.rename(inside,external);
  await fs.symlink(external,inside,'junction');
  const replacement = path.join(root,'app/replacement.txt');
  const moved = path.join(base,'original-other');
  await fs.rename(path.join(root,'app/other'),moved);
  await fs.mkdir(path.join(root,'app/other'));
  await fs.writeFile(path.join(root,'app/other/owned.txt'),'package');
  await fs.writeFile(replacement, 'replacement');
  const identical = path.join(root,'app/identical.txt');
  await fs.rename(identical,path.join(base,'original.txt'));
  await fs.writeFile(identical, 'package');
  const report = path.join(root,'data/exports/report.json');
  await fs.mkdir(path.dirname(report), {recursive:true});
  await fs.writeFile(report, 'personal');
  const log = path.join(base,'uninstall.log');
  try {
    execFileSync(uninstaller,[...silent,'/LOG=' + log],options);
    assert.equal(await fs.readFile(owned,'utf8'), 'map');
  } finally {
    await fs.unlink(inside);
  }
  const detail = await fs.readFile(log,'utf8');
  assert.match(detail,/fixture: replacement blocked on verified handle/);
  assert.match(detail,/replacement\.txt — 文件内容已改变/);
  assert.match(detail,/identical\.txt — 已替换为其他文件/);
  assert.equal(await fs.readFile(identical,'utf8'),'package');
  assert.match(detail,/other — 已更换为其他目录/);
  assert.match(detail,/resources — 指向其他位置/);
  assert.equal(await fs.readFile(replacement,'utf8'), 'replacement');
  assert.equal(await fs.readFile(path.join(root,'app/other/owned.txt'),'utf8'), 'package');
  await assert.rejects(fs.stat(path.join(root,'app/race-locked.txt')), {code:'ENOENT'});
  assert.equal(await fs.readFile(retired,'utf8'), 'new owner');
  assert.equal(await fs.readFile(report,'utf8'), 'personal');
  assert.equal(await fs.readFile(unrelated,'utf8'), 'inside app');
  await assert.rejects(fs.stat(path.join(root,exe)), {code:'ENOENT'});
  for (const late of [false,true]) {
    const target = path.join(base, late ? 'late' : 'clean');
    execFileSync(setup,[...silent,'/DIR=' + target],options);
    if (!late) {
      execFileSync(setup,[...silent,'/DIR=' + target],options);
      assert.ok(!(await fs.readdir(target)).some(name => name.startsWith('.breeze-preserved-')));
    }
    execFileSync(path.join(target,'uninstall/unins000.exe'),silent,
      {...options,env:{...env,BREEZE_TEST_LATE:late ? '1' : '0'}});
    if (late) assert.equal(await fs.readFile(path.join(target,'app/late.txt'),'utf8'), 'late arrival');
    else await assert.rejects(fs.stat(path.join(target,'app')), {code:'ENOENT'});
  }
  execFileSync(setup, [...silent, '/DIR=' + selectedRoot], options);
  execFileSync(python, [cleanupScript, 'update'], {...options, env:selectedEnv});
  const selectedData = path.join(selectedRoot, 'data');
  await fs.mkdir(path.join(selectedData, 'exports'), {recursive:true});
  await fs.writeFile(path.join(selectedData, 'exports/report.json'), 'managed');
  await fs.mkdir(path.join(selectedData, 'config'), {recursive:true});
  await fs.writeFile(path.join(selectedData, 'config/settings.json'), '{"fixture":true}');
  const outside = path.join(selectedRoot, 'external-report.json');
  await fs.writeFile(outside, 'outside data');
  const selectedUninstaller = path.join(selectedRoot, 'uninstall/unins000.exe');
  const installedLibrary = path.join(selectedRoot, 'app', runtimeLibrary);
  const cleanupLog = path.join(base, 'data-remove.log');
  const removeArgs = [...silent, '/LOG=' + cleanupLog];
  async function assertCleanupStopped(expected) {
    assert.match(await fs.readFile(cleanupLog, 'utf8'), expected);
    assert.equal(await fs.readFile(path.join(selectedData, 'exports/report.json'), 'utf8'), 'managed');
    assert.ok((await fs.stat(selectedUninstaller)).isFile());
    assert.ok((await fs.stat(path.join(selectedRoot, 'app', names[0]))).isFile());
  }
  await fs.writeFile(installedLibrary, 'changed');
  spawnSync(selectedUninstaller, removeArgs, {...options, env:selectedEnv});
  await assertCleanupStopped(/数据清理程序文件已被修改.*fixture-library/);
  await fs.writeFile(installedLibrary, 'package');
  spawnSync(selectedUninstaller, removeArgs, {...options, env:{...selectedEnv, BREEZE_TEST_UNINSTALL_FAIL:'1'}});
  await assertCleanupStopped(/工具包数据清理未完成.*3/);
  execFileSync(selectedUninstaller, removeArgs, {...options, env:selectedEnv});
  await assert.rejects(fs.stat(selectedData), {code:'ENOENT'});
  assert.equal(await fs.readFile(outside, 'utf8'), 'outside data');
});
