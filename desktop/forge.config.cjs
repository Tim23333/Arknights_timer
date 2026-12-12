const { execFileSync } = require('node:child_process');
const { readFileSync } = require('node:fs');
const { access, cp, stat, writeFile } = require('node:fs/promises');
const {createReadStream} = require('node:fs');
const {createHash} = require('node:crypto');
const path = require('node:path');
const {checkPackagedLocales} = require('./scripts/package-locales.cjs');
const {verifyResources, verifyPackagedFrontend} = require('./scripts/verify-resources.cjs');

const repoRoot = path.resolve(__dirname, '..');
const backendDir = path.join(repoRoot, 'backend');
const bundleName = 'breeze-backend';
const bundlePath = process.env.BREEZE_BACKEND_BUNDLE
  ? path.resolve(process.env.BREEZE_BACKEND_BUNDLE)
  : path.join(backendDir, 'dist', bundleName);
const versionFile = readFileSync(path.join(backendDir, 'app', 'version.py'), 'utf8');
const version = /^VERSION\s*=\s*["']v?([^"']+)["']/im.exec(versionFile)?.[1];
if (!version) throw new Error('无法读取 backend/app/version.py 中的应用版本。');

module.exports = {
  packagerConfig: {
    asar: true,
    icon: path.join(repoRoot, 'resources/images/app/timeline.ico'),
    appVersion: version,
    ...(process.env.BREEZE_ELECTRON_ZIP_DIR && {electronZipDir: path.resolve(process.env.BREEZE_ELECTRON_ZIP_DIR)}),
    ignore: relative => Boolean(relative) && !/^\/(?:dist(?:\/(?:main|preload)(?:\/|$))?$|dist\/(?:main|preload)(?:\/|$)|package\.json$)/.test(relative),
  },
  makers: [{name: '@electron-forge/maker-zip', platforms: ['win32']}],
  hooks: {
    readPackageJson: async (_config, manifest) => ({...manifest, version}),
    postMake: async (_config, results) => {
      for (const result of results) {
        for (const file of result.artifacts.filter(name => name.endsWith('.zip'))) {
          const hash = createHash('sha256');
          for await (const chunk of createReadStream(file)) hash.update(chunk);
          const manifest = {schema:1, product:'微风的工具包', version, file:path.basename(file),
            bytes:(await stat(file)).size, sha256:hash.digest('hex')};
          await writeFile(file + '.release.json', JSON.stringify(manifest, null, 2));
          result.artifacts.push(file + '.release.json');
        }
      }
      return results;
    },
    prePackage: async (_config, platform, arch) => {
      if (platform !== 'win32' || arch !== 'x64' || process.platform !== 'win32') {
        throw new Error('Windows x64 桌面包需要在 Windows 上构建。');
      }
      if (!process.env.BREEZE_BACKEND_BUNDLE) {
        execFileSync(process.env.BREEZE_PYTHON || 'python', [
          path.join(backendDir, 'build_exe.py'), '--onedir', '--console', '--no-clean',
          '--skip-frontend', '--skip-timer', '--name', bundleName,
        ], {cwd: repoRoot, stdio: 'inherit', windowsHide: true});
      }
      for (const relative of [
        'breeze-backend.exe',
        '_internal/game_data/manifest.json', '_internal/tools/garrison_engine/timeline-garrison.exe',
        '_internal/core/pc/pc_native_batch.dll', '_internal/core/emulator/enemy_health/bin/memsrv',
      ]) {
        await access(path.join(bundlePath, relative));
      }
      await verifyResources(repoRoot, bundlePath);
    },
    postPackage: async (_config, {outputPaths}) => {
      for (const output of outputPaths) {
        await cp(path.join(__dirname, 'packaging/npcap-dependency.ps1'), path.join(output, 'resources/dependencies/npcap-dependency.ps1'));
        await cp(path.join(__dirname, 'dist/renderer'), path.join(output, 'resources/ui'), {recursive:true});
        await cp(path.join(repoRoot, 'resources'), path.join(output, 'resources/art'), {recursive:true});
        await cp(path.join(repoRoot, 'plugins/breeze/resources'), path.join(output, 'resources/plugins/breeze/resources'), {recursive:true});
        const notes = 'RELEASE_NOTES_v' + version + '.md';
        await cp(path.join(repoRoot, 'docs', notes), path.join(output, 'resources', notes));
        await cp(bundlePath, path.join(output, 'resources', 'backend'), {
          recursive: true,
          filter(source) {
            const relative = path.relative(bundlePath, source).split(path.sep).join('/');
            if (!relative.startsWith('_internal/tools/') && !relative.startsWith('_internal/core/')) return true;
            return !/(?:^|\/)(?:__pycache__|\.pytest_cache|test_[^/]+\.py)(?:\/|$)|\.(?:pyc|pyo|pkl)$/.test(relative);
          },
        });
        await checkPackagedLocales(output, {prune:true});
        await verifyPackagedFrontend(repoRoot, output);
      }
    },
  },
};
