const {createHash} = require('node:crypto');
const {lstat, readFile, readdir, realpath} = require('node:fs/promises');
const path = require('node:path');
const {verifyBuild} = require('./build-integrity.cjs');

function inside(root,file){
  const relative=path.relative(path.resolve(root),file);
  return Boolean(relative)&&!path.isAbsolute(relative)&&relative!=='..'&&!relative.startsWith('..'+path.sep);
}

async function catalogFile(root,relative){
  if(typeof relative!=='string'||!relative||path.isAbsolute(relative)||/[\\:\x00-\x1f]/.test(relative)||
    relative.split('/').some(part=>!part||part==='.'||part==='..'))throw Error('资源清单无效：文件路径越界');
  const file=path.resolve(root,relative);
  if(!inside(root,file)||!inside(await realpath(root),await realpath(file)))throw Error('资源清单无效：文件路径越界');
  if(!(await lstat(file)).isFile())throw Error('资源清单无效：必须是普通文件');
  return file;
}

async function compareAssetTree(source, target, excluded=new Set()) {
  const [sourceInfo,targetInfo]=await Promise.all([lstat(source),lstat(target)]);
  if(!sourceInfo.isDirectory()||!targetInfo.isDirectory()||sourceInfo.isSymbolicLink()||targetInfo.isSymbolicLink())
    throw Error('发布资源必须是普通目录：'+target);
  const entries = await readdir(source, {withFileTypes: true});
  const bundledEntries=await readdir(target,{withFileTypes:true});
  const expected=entries.filter(entry=>!excluded.has(entry.name)).map(entry=>entry.name).sort();
  const actual=bundledEntries.filter(entry=>!excluded.has(entry.name)).map(entry=>entry.name).sort();
  if(JSON.stringify(expected)!==JSON.stringify(actual))throw Error('发布资源包含多余或缺失文件：'+target);
  const byName=new Map(bundledEntries.map(entry=>[entry.name,entry]));
  for (const entry of entries) {
    if (excluded.has(entry.name)) continue;
    const from = path.join(source, entry.name);
    const to = path.join(target, entry.name);
    const bundled=byName.get(entry.name);
    if(entry.isSymbolicLink()||bundled.isSymbolicLink()||entry.isDirectory()!==bundled.isDirectory()||entry.isFile()!==bundled.isFile())
      throw Error('发布资源类型不同或包含链接：'+to);
    if (entry.isDirectory()) {
      await compareAssetTree(from, to, excluded);
    } else if (entry.isFile()) {
      const [original, bundled] = await Promise.all([readFile(from), readFile(to)]);
      if (!original.equals(bundled)) throw new Error(`发布资源与源码不同：${to}`);
    }else throw Error('发布资源必须是普通文件：'+from);
  }
}

async function verifyResources(repoRoot, bundlePath) {
  const internal = path.join(bundlePath, '_internal');
  const testBuild = await lstat(path.join(internal, 'TEST_BUILD')).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  if (testBuild) throw new Error('后端发行包包含 TEST_BUILD 标记，请使用正式构建。');
  const knowledgeTools = await lstat(path.join(internal, 'tools', 'knowledge')).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  if (knowledgeTools) throw new Error('后端发行包包含开发用知识库工具，请重新构建。');
  for (const folder of ['tools', 'core/emulator']) {
    const localConfig = await lstat(path.join(internal, folder, 'enemy_health/config.json')).catch(error => {
      if (error.code !== 'ENOENT') throw error;
    });
    if (localConfig) throw new Error('后端发行包包含本机 ADB 配置，请清理后重建。');
  }
  await verifyFrontend(repoRoot);
  const contract = 'backend/app/contracts/runtime_storage.json';
  const declared = await readFile(path.join(repoRoot,contract));
  if (!declared.equals(await readFile(await catalogFile(internal,contract)))) {
    throw new Error('前后台运行时存储合同与源码不一致。');
  }

  const dataDir = path.join(internal, 'game_data');
  const source = JSON.parse(await readFile(path.join(repoRoot, 'game_data/manifest.json'), 'utf8'));
  const bundled = JSON.parse(await readFile(path.join(dataDir, 'manifest.json'), 'utf8'));
  const folders = new Set(['tables', 'catalogs', 'offsets', 'overrides', 'schemas']);
  if(!source.files||!bundled.files)throw Error('发布数据清单校验不符');
  const names=Object.keys(source.files).filter(name=>folders.has(name.split('/')[0])).sort();
  const bundledNames=Object.keys(bundled.files).filter(name=>folders.has(name.split('/')[0])).sort();
  if(JSON.stringify(names)!==JSON.stringify(bundledNames))throw Error('发布数据清单校验不符：文件范围不同');
  for(const key of ['schema_version','data_version','runtime_platform','android_game_version']){
    if(source[key]!==undefined&&source[key]!==bundled[key])throw Error('发布数据清单校验不符：'+key);
  }
  for (const [name, expected] of Object.entries(source.files)) {
    if (!folders.has(name.split('/')[0])) continue;
    const [original,bytes]=await Promise.all([
      readFile(await catalogFile(path.join(repoRoot,'game_data'),name)),
      readFile(await catalogFile(dataDir,name)),
    ]);
    const hash = createHash('sha256').update(bytes).digest('hex');
    if(createHash('sha256').update(original).digest('hex')!==expected.sha256||
      original.length!==expected.size)throw Error('发布数据源码与清单校验不符：'+name);
    if (hash !== expected.sha256 || bundled.files[name]?.sha256 !== hash || bundled.files[name].size !== bytes.length)
      throw new Error(`发布数据与清单校验不符：${name}`);
  }
  const arts = path.join(repoRoot,'resources');
  const raw = await readFile(path.join(arts,'snapshots/bundled.json')).catch(error => {
    if (error.code !== 'ENOENT') throw error;
    return null;
  });
  if (raw) await verifySnapshot(JSON.parse(raw),arts,dataDir,bundled);
}

async function verifySnapshot(snapshot, arts, gameData, game) {
  if (snapshot?.version !== 1 || !snapshot.packs
      || snapshot.game?.clientVersion !== game.pc_game_version || snapshot.game?.resVersion !== game.resource_data_version)
    throw Error('内置资源快照与发布游戏版本不一致');
  const seen = new Set();
  for (const pack of Object.values(snapshot.packs)) {
    for (const [logical, expected] of Object.entries(pack.files)) {
      const slash = logical.indexOf('/');
      const root = {resources:arts, game_data:gameData}[logical.slice(0,slash)];
      if (!root || seen.has(logical)) throw Error('内置资源快照条目无效：' + logical);
      seen.add(logical);
      const file = await catalogFile(root,logical.slice(slash+1));
      const data = await readFile(file);
      if (data.length !== expected.bytes || createHash('sha256').update(data).digest('hex') !== expected.sha256)
        throw Error('内置资源快照的字节校验失败：' + logical);
    }
  }
}

async function verifyCatalog(root) {
  const catalog = JSON.parse(await readFile(path.join(root, 'catalog.json'), 'utf8'));
  if(catalog?.version!==1||!Array.isArray(catalog.entries))throw Error('资源清单无效：格式或版本');
  const ids = new Set(),paths=new Set();
  for (const entry of catalog.entries) {
    if(!entry||typeof entry.id!=='string'||!entry.id||ids.has(entry.id)||paths.has(entry.path)||
      !Number.isSafeInteger(entry.bytes)||entry.bytes<0||typeof entry.sha256!=='string'||!/^[a-f0-9]{64}$/.test(entry.sha256))
      throw Error('资源清单无效：标识、路径或哈希');
    const file=await catalogFile(root,entry.path);ids.add(entry.id);paths.add(entry.path);
    const bytes = await readFile(file);
    if (bytes.length !== entry.bytes || createHash('sha256').update(bytes).digest('hex') !== entry.sha256) {
      throw new Error('资源字节校验失败：' + entry.id);
    }
  }
}

async function verifyFrontend(repoRoot) {
  await Promise.all([
    verifyBuild(repoRoot),
    verifyCatalog(path.join(repoRoot, 'resources')),
    verifyCatalog(path.join(repoRoot, 'plugins/breeze/resources')),
  ]);
  for (const entry of [
    'renderer/index.html', 'renderer/logs.html', 'renderer/standby.html', 'renderer/timeline-tool/index.html',
    'renderer/features/garrison/mini.html', 'renderer/enemy-mini/index.html', 'renderer/addressing/index.html',
    'renderer/addressing/clock.html', 'preload/clock.js',
    'renderer/floating-note/index.html', 'renderer/floating-note/shell.mjs', 'main/main.js', 'preload/index.js',
  ]) {
    const info = await lstat(path.join(repoRoot, 'desktop/dist', entry)).catch(error => {
      if (error.code !== 'ENOENT' && error.code !== 'ENOTDIR') throw error;
      return null;
    });
    if (!info?.isFile() || info.size === 0) throw new Error(`前端构建入口缺失或为空：${entry}`);
  }
}

async function verifyPackagedFrontend(repoRoot, output) {
  const target = path.join(output, 'resources');
  await Promise.all([
    compareAssetTree(path.join(repoRoot, 'desktop/dist/renderer'), path.join(target, 'ui'), new Set()),
    compareAssetTree(path.join(repoRoot, 'resources'), path.join(target, 'art'), new Set()),
    compareAssetTree(path.join(repoRoot, 'plugins/breeze/resources'), path.join(target, 'plugins/breeze/resources'), new Set()),
  ]);
}

module.exports = {verifyResources, verifyFrontend, verifyPackagedFrontend,verifyCatalog,compareAssetTree};
