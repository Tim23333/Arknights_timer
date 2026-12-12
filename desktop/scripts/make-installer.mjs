import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {copyFile, mkdir, mkdtemp, readFile, readdir, realpath, rename, rm, stat, writeFile} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import localeChecks from './package-locales.cjs';

const desktop = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = dirname(desktop);
const switches = process.argv.slice(2);
const local = switches.length === 1 && switches[0] === '--local-npcap';
if (switches.length && !local) throw new Error('未知参数。可以使用 --local-npcap 构建本机验证包。');
const driver = local ? process.env.BREEZE_NPCAP_LOCAL_INSTALLER : process.env.BREEZE_NPCAP_REDIST_INSTALLER;
if (local && !driver) throw new Error('请通过 BREEZE_NPCAP_LOCAL_INSTALLER 指定本机 Npcap 安装文件。');
if (!driver) throw new Error('正式安装包必须内置 Npcap。请通过 BREEZE_NPCAP_REDIST_INSTALLER 指定获准分发的原厂安装文件。');
const {version, productName} = JSON.parse(await readFile(join(desktop, 'package.json'), 'utf8'));
const archiveName = productName + '-win32-x64-' + version + '.zip';
const zip = local && process.env.BREEZE_NPCAP_LOCAL_ZIP ? resolve(process.env.BREEZE_NPCAP_LOCAL_ZIP) :
  join(desktop, 'out/make/zip/win32/x64', archiveName);
const manifest = JSON.parse(await readFile(zip + '.release.json', 'utf8'));

async function sha256(file) {
  const hash = createHash('sha256');
  for await (const bytes of createReadStream(file)) hash.update(bytes);
  return hash.digest('hex');
}

if (process.platform !== 'win32') throw new Error('安装器需要在 Windows 上构建。');
const pack = join(desktop, 'packaging');
const shell = join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe');
const compiler = process.env.BREEZE_ISCC || 'ISCC.exe';
const scratch = join(desktop, 'out', 'dev-scratch', 'installer-build');
await mkdir(scratch, {recursive:true});
const base = await realpath(scratch);
const stage = await mkdtemp(join(base, 'setup-'));
try {
  const source = join(stage, 'portable.zip');
  await copyFile(zip, source);
  if (manifest.schema !== 1 || manifest.version !== version || manifest.product !== productName ||
      manifest.file !== archiveName || manifest.bytes !== (await stat(source)).size || manifest.sha256 !== await sha256(source)) {
    throw new Error('桌面 ZIP 与发行清单不匹配，请重新执行 npm run make。');
  }
  const payload = join(stage, 'app');
  const output = join(stage, 'output');
  const env = {...process.env, BREEZE_SETUP_FILES:payload, BREEZE_SETUP_OUTPUT:output,
    BREEZE_SETUP_VERSION:version, BREEZE_SETUP_ZIP:source, BREEZE_SETUP_DRIVER:'',
    TEMP:stage, TMP:stage};
  const args = ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass'];
  env.BREEZE_SETUP_DRIVER = join(stage, 'vendor-npcap.exe');
  await copyFile(resolve(driver), env.BREEZE_SETUP_DRIVER);
  execFileSync(shell, [...args, '-File', join(pack, 'npcap-dependency.ps1'),
    '-Action', 'Verify', '-InstallerPath', env.BREEZE_SETUP_DRIVER], {env, stdio:'inherit', windowsHide:true});
  execFileSync(shell, [...args, '-Command',
    "Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction Stop; " +
    "[IO.Compression.ZipFile]::ExtractToDirectory($env:BREEZE_SETUP_ZIP, $env:BREEZE_SETUP_FILES)"],
    {env, stdio:'inherit'});
  await localeChecks.checkPackagedLocales(payload);
  const metadata = join(stage, 'InstalledVersion.cs');
  const numeric = (version.match(/\d+(?:\.\d+){0,3}/)?.[0] || '0').split('.').map(part => Math.min(Number(part), 65535));
  while (numeric.length < 4) numeric.push(0);
  await writeFile(metadata, `internal static class InstalledVersion { internal const string Value = "${numeric.join('.') }"; }\n`);
  env.BREEZE_SETUP_LAUNCHER = join(stage, 'installed-launcher.exe');
  execFileSync(join(process.env.SystemRoot, 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'), [
    '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    '/reference:System.Windows.Forms.dll', '/win32icon:' + join(repo, 'resources/images/app/timeline.ico'),
    '/out:' + env.BREEZE_SETUP_LAUNCHER, metadata, join(pack, 'launcher-arguments.cs'), join(pack, 'installed-launcher.cs'),
  ], {env, stdio:'inherit', windowsHide:true});
  const files = [];
  async function listPayload(directory, prefix) {
    for (const entry of await readdir(directory, {withFileTypes:true})) {
      const name = prefix + entry.name;
      if (entry.isDirectory()) await listPayload(join(directory, entry.name), name + '/');
      else if (entry.isFile()) files.push(await sha256(join(directory, entry.name)) + '\t' + name);
      else throw new Error('安装器载荷包含不支持的文件类型：' + name);
    }
  }
  const driverDigest = await sha256(env.BREEZE_SETUP_DRIVER);
  await mkdir(join(payload, 'resources/dependencies'), {recursive:true});
  await copyFile(env.BREEZE_SETUP_DRIVER, join(payload, 'resources/dependencies/vendor-npcap.exe'));
  await listPayload(payload, '');
  if (!files.includes(driverDigest + '\tresources/dependencies/vendor-npcap.exe')) {
    throw new Error('安装载荷中的 Npcap 文件与已验证的原厂安装程序不一致。');
  }
  env.BREEZE_SETUP_MANIFEST = join(stage, 'installed-files.tsv');
  await writeFile(env.BREEZE_SETUP_MANIFEST, files.sort().join('\n') + '\n');
  execFileSync(compiler, ['/Qp', join(pack, 'windows.iss')], {env, stdio:'inherit', windowsHide:true});
  const name = 'BreezeToolkit-' + version + '-win-x64-setup.exe';
  const destination = local ? join(base, 'local') :
    join(desktop, 'out/make/setup/win32/x64/bundled');
  await mkdir(destination, {recursive:true});
  const file = join(output, name);
  const receipt = {schema:1, product:productName, version, file:name, bytes:(await stat(file)).size,
    scope:local ? 'local' : 'release',
    sha256:await sha256(file), portableSha256:manifest.sha256,
    npcap:{source:'bundled', sha256:driverDigest}};
  await writeFile(file + '.release.json', JSON.stringify(receipt, null, 2) + '\n');
  await rename(file, join(destination, name));
  await rename(file + '.release.json', join(destination, name + '.release.json'));
  console.log(join(destination, name));
} finally {
  if (dirname(await realpath(stage)) === base) await rm(stage, {recursive:true, force:true});
}
