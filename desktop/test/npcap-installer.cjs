const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawnSync} = require('node:child_process');

const repository = path.resolve(__dirname, '../..');
const helper = path.join(repository, 'desktop/packaging/npcap-dependency.ps1');
const windows = process.platform === 'win32';
const system = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32');
const powershell = path.join(system, 'WindowsPowerShell/v1.0/powershell.exe');

test('local setup build requires its own driver input even if a release input is configured', () => {
  const env = {...process.env, BREEZE_NPCAP_REDIST_INSTALLER: 'release-only.exe'};
  delete env.BREEZE_NPCAP_LOCAL_INSTALLER;
  const result = spawnSync(process.execPath, [path.join(repository, 'desktop/scripts/make-installer.mjs'),
    '--local-npcap'], {env, encoding: 'utf8', windowsHide: true});
  assert.equal(result.status, 1);
  assert.match(result.stderr, /BREEZE_NPCAP_LOCAL_INSTALLER/);
});

test('release setup requires its redistribution input even when a local installer is available', () => {
  const env = {...process.env, BREEZE_NPCAP_LOCAL_INSTALLER:'local-only.exe'};
  delete env.BREEZE_NPCAP_REDIST_INSTALLER;
  const result = spawnSync(process.execPath, [path.join(repository, 'desktop/scripts/make-installer.mjs')],
    {env, encoding:'utf8', windowsHide:true});
  assert.equal(result.status, 1);
  assert.match(result.stderr, /BREEZE_NPCAP_REDIST_INSTALLER/);
});

function invoke(args) {
  const result = spawnSync(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive',
    '-ExecutionPolicy', 'Bypass', ...args], {windowsHide: true, encoding: 'utf8', timeout: 45000});
  if (result.error) throw result.error;
  assert.notEqual(result.status, null, 'PowerShell must finish without interruption');
  return result;
}

function dependency(action, ...args) {
  assert.ok(fs.existsSync(helper), 'Npcap installer helper must exist');
  return invoke(['-File', helper, '-Action', action, ...args]);
}

function temporaryInstaller(t) {
  const scratch = path.join(repository, '.cache');
  fs.mkdirSync(scratch, {recursive: true});
  const folder = fs.mkdtempSync(path.join(scratch, 'npcap-verify-'));
  const candidate = path.join(folder, 'npcap 测试.exe');
  t.after(() => {
    fs.rmSync(candidate, {force: true});
    fs.rmdirSync(folder);
  });
  return candidate;
}

test('Detect reports the local Npcap installation without an installer argument', {skip: !windows}, () => {
  const status = invoke(['-Command',
    "$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules'); " +
    "$driver = Get-Service -Name npcap -ErrorAction SilentlyContinue; " +
    "if (!$driver) { exit 10 }; if ($driver.StartType -eq 'Disabled') { exit 11 }; exit 0"]);
  assert.ok([0, 10, 11].includes(status.status), status.stderr);
  const hasLibrary = fs.existsSync(path.join(system, 'Npcap/wpcap.dll'));
  const result = dependency('Detect');
  if (!hasLibrary && status.status === 10) {
    assert.equal(result.status, 10, 'machine without Npcap');
  } else if (hasLibrary && status.status === 0) {
    assert.equal(result.status, 0, 'machine with registered Npcap and its library');
  } else {
    assert.notEqual(result.status, 0, 'incomplete installation must not be reported as ready');
  }
});

test('Verify rejects text posing as an Npcap installer', {skip: !windows}, t => {
  const candidate = temporaryInstaller(t);
  fs.writeFileSync(candidate, 'Invalid Npcap installer with no Authenticode signature.');
  assert.notEqual(dependency('Verify', '-InstallerPath', candidate).status, 0);
});

test('Install rejects an unsigned file at the same validation step as Verify', {skip: !windows}, t => {
  const candidate = temporaryInstaller(t);
  fs.writeFileSync(candidate, 'Unsigned test data, never an installer.');
  const validation = dependency('Verify', '-InstallerPath', candidate);
  assert.notEqual(validation.status, 0);
  const installation = dependency('Install', '-InstallerPath', candidate);
  assert.equal(installation.status, validation.status);
  assert.equal(installation.stderr, validation.stderr, 'the rejected file must not reach Start-Process');
});

test('Verify rejects a validly signed Microsoft executable', {skip: !windows}, () => {
  const witness = invoke(['-Command',
    "$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules'); " +
    "if ((Get-AuthenticodeSignature -LiteralPath (Join-Path $PSHOME 'powershell.exe')).Status -ne 'Valid') { exit 1 }"]);
  assert.equal(witness.status, 0, 'the unrelated executable used as evidence must have a valid signature');
  assert.notEqual(dependency('Verify', '-InstallerPath', powershell).status, 0);
});

const officialInstaller = process.env.BREEZE_TEST_NPCAP_INSTALLER;
test('Verify rejects a modified copy of the official Npcap installer',
  {skip: !windows || !officialInstaller}, t => {
    const candidate = temporaryInstaller(t);
    const bytes = fs.readFileSync(officialInstaller);
    assert.equal(bytes.subarray(0, 2).toString(), 'MZ');
    // A reserved DOS-header byte is signed but does not contain the PE version metadata.
    bytes[0x30] ^= 1;
    fs.writeFileSync(candidate, bytes);
    assert.notEqual(dependency('Verify', '-InstallerPath', candidate).status, 0);
  });

test('Verify accepts an explicitly supplied official Npcap installer',
  {skip: !windows || !officialInstaller}, () => {
    const result = dependency('Verify', '-InstallerPath', officialInstaller);
    assert.equal(result.status, 0, result.stderr || result.stdout);
  });
