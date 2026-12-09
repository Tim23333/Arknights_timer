import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {mkdir, mkdtemp, readFile, rename, rm, stat, writeFile} from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const require = createRequire(import.meta.url);
const desktop = fileURLToPath(new URL('../', import.meta.url));
const {productName, version} = JSON.parse(await readFile(path.join(desktop, 'package.json'), 'utf8'));
const zip = path.join(desktop, 'out/make/zip/win32/x64', `${productName}-win32-x64-${version}.zip`);
const {verifyRelease} = require('../dist/main/release.js');
const release = await verifyRelease(zip);
if (release.version !== version) throw new Error('ZIP 的发行版本与桌面版本不同。');

const framework = path.join(process.env.SystemRoot, 'Microsoft.NET/Framework64/v4.0.30319');
const output = path.join(desktop, 'out/make/exe/win32/x64');
await mkdir(output, {recursive:true});
const stage = await mkdtemp(path.join(output, '.build-'));
const name = `BreezeToolkit-v${version}-win-x64.exe`;
const executable = path.join(output, name);
try {
  const metadata = path.join(stage, 'Payload.cs');
  const fileVersion = version.replace(/_dev$/, '') + '.0';
  await writeFile(metadata, `internal static class Payload {\n    internal const string Version = "${version}";\n    internal const string FileVersion = "${fileVersion}";\n    internal const string Sha256 = "${release.sha256}";\n}\n`);
  const compiled = path.join(stage, name);
  execFileSync(path.join(framework, 'csc.exe'), [
    '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    '/reference:System.Windows.Forms.dll', '/reference:System.IO.Compression.dll', '/reference:System.IO.Compression.FileSystem.dll',
    '/win32icon:' + path.join(desktop, '../resources/images/app/timeline.ico'),
    '/resource:' + zip + ',Breeze.Payload', '/out:' + compiled,
    path.join(desktop, 'packaging/portable-launcher.cs'), path.join(desktop, 'packaging/launcher-arguments.cs'), metadata,
  ], {stdio:'inherit', windowsHide:true});
  await rename(compiled, executable);
} finally {
  await rm(stage, {recursive:true, force:true});
}
const sha = createHash('sha256');
for await (const chunk of createReadStream(executable)) sha.update(chunk);
console.log(JSON.stringify({file:executable, bytes:(await stat(executable)).size, sha256:sha.digest('hex')}));
