const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {createHash}=require('node:crypto');
const {sources,recordBuild,verifyBuild}=require('../scripts/build-integrity.cjs');
const {verifyCatalog,compareAssetTree,verifyFrontend,verifyResources}=require('../scripts/verify-resources.cjs');
const {createScratch}=require('./scratch.cjs');
const storageContract='backend/app/contracts/runtime_storage.json';
const hash=raw=>createHash('sha256').update(raw).digest('hex');
async function file(root,name,raw='example'){const target=path.join(root,name);await fs.mkdir(path.dirname(target),{recursive:true});await fs.writeFile(target,raw);}
async function fixture(t){
  const {directory,remove}=await createScratch('integrity-');t.after(remove);return directory;
}
async function buildFixture(root,{complete=true}={}){
  for(const name of ['desktop/src/main.mjs','plugins/breeze/src/index.mjs','desktop/tsconfig.json','desktop/vite.config.mjs',
    'desktop/scripts/build.mjs','desktop/scripts/build-integrity.cjs','desktop/scripts/dev-proxy.mjs',
    'package.json','package-lock.json','desktop/package.json','plugins/breeze/package.json','plugins/breeze/plugin.json',
    storageContract,'backend/app/storage/registry_generated.py','tools/generate_storage_contract.py'])await file(root,name);
  for(const entry of ['index.html','logs.html','timeline-tool/index.html','features/garrison/mini.html',
    ...(complete?['standby.html','enemy-mini/index.html','addressing/index.html','addressing/clock.html','floating-note/index.html','floating-note/shell.mjs']:[])])await file(root,'desktop/dist/renderer/'+entry,'<!doctype html><html></html>');
  await file(root,'desktop/dist/main/main.js');await file(root,'desktop/dist/preload/index.js');await file(root,'desktop/dist/preload/clock.js');
  for(const directory of ['resources','plugins/breeze/resources']){
    await file(root,directory+'/test.png','png');
    await file(root,directory+'/catalog.json',JSON.stringify({version:1,entries:[{id:'test',path:'test.png',bytes:3,sha256:hash('png')}]}));
  }
  await recordBuild(root,await sources(root));
}
test('build fingerprints detect source changes, output tampering, and edits during compilation',async t=>{
  const root=await fixture(t);await buildFixture(root);await verifyBuild(root);
  await file(root,'desktop/src/main.mjs','changed');await assert.rejects(verifyBuild(root),/过期|不完整/);
  const before=await sources(root);await file(root,'desktop/src/main.mjs','changed again');await assert.rejects(recordBuild(root,before),/源码发生变化/);
  await recordBuild(root,await sources(root));await file(root,'desktop/dist/main/main.js','tampered');await assert.rejects(verifyBuild(root),/过期|不完整/);
});
test('catalog gates validate schema and reject path escape before reading any external file',async t=>{
  const root=await fixture(t);await file(root,'test.png','png');
  const row={id:'test',path:'test.png',bytes:3,sha256:hash('png')};
  await file(root,'catalog.json',JSON.stringify({version:1,entries:[row]}));await verifyCatalog(root);
  for(const candidate of [{version:2,entries:[row]},{version:1,entries:[row,row]},
    {version:1,entries:[{...row,path:'../outside.png'}]},
    ...(process.platform==='win32'?[{version:1,entries:[{...row,path:'C:/breeze-test-unavailable/outside.png'}]}]:[])]){
    await file(root,'catalog.json',JSON.stringify(candidate));await assert.rejects(verifyCatalog(root),/清单无效/);
  }
});
test('packaged asset trees reject unexpected leftover files and changed bytes',async t=>{
  const root=await fixture(t),source=path.join(root,'source'),target=path.join(root,'target');
  await file(source,'image.png','original');await file(target,'image.png','original');await compareAssetTree(source,target,new Set());
  await file(target,'obsolete.mjs','stale');await assert.rejects(compareAssetTree(source,target,new Set()),/多余|缺失|不同/);
  await fs.unlink(path.join(target,'obsolete.mjs'));await file(target,'image.png','changed');await assert.rejects(compareAssetTree(source,target,new Set()),/不同/);
});
test('frontend gate requires the independent windows and standby entries as well as the original workbench',async t=>{
  const root=await fixture(t);await buildFixture(root,{complete:false});
  for(const entry of ['standby.html','enemy-mini/index.html','addressing/index.html','addressing/clock.html','floating-note/index.html','floating-note/shell.mjs']){
    await assert.rejects(verifyFrontend(root), error => error.message.endsWith('renderer/'+entry));
    await file(root,'desktop/dist/renderer/'+entry);
    await recordBuild(root,await sources(root));
  }
  await verifyFrontend(root);
  await file(root,'desktop/dist/renderer/floating-note/shell.mjs','');
  await recordBuild(root,await sources(root));
  await assert.rejects(verifyFrontend(root),/入口缺失或为空：renderer\/floating-note\/shell\.mjs/);
});
test('a reused backend cannot pass with stale source bytes even when its old manifest still agrees',async t=>{
  const root=await fixture(t);await buildFixture(root);
  const manifest={files:{'tables/test.json':{sha256:hash('old'),size:3}}};
  await file(root,'game_data/manifest.json',JSON.stringify(manifest));await file(root,'game_data/tables/test.json','new');
  const bundle=path.join(root,'bundle');await file(bundle,'_internal/game_data/manifest.json',JSON.stringify(manifest));await file(bundle,'_internal/game_data/tables/test.json','old');
  await file(bundle,'_internal/'+storageContract);
  await assert.rejects(verifyResources(root,bundle),/源码|清单校验/);
  await file(root,'game_data/tables/test.json','old');await verifyResources(root,bundle);
  manifest.files['tables/test.json'].size = 42;
  await file(bundle, '_internal/game_data/manifest.json', JSON.stringify(manifest));
  await assert.rejects(verifyResources(root, bundle), /清单校验/);
});
test('a reused backend with a stale storage contract fails release verification',async t=>{
  const root=await fixture(t);await buildFixture(root);
  const bundle=path.join(root,'bundle');
  await file(bundle,'_internal/'+storageContract,'old storage contract');
  await assert.rejects(verifyResources(root,bundle),/存储合同/);
});
