const {test} = require('node:test');
const {Worker} = require('node:worker_threads');
const path = require('node:path');
const {pathToFileURL} = require('node:url');

// Separate workers isolate the real modules' successful-cache lifetime without
// changing production imports or adding cache-reset hooks to the application.
function scenario(body) {
  const renderer = path.resolve(__dirname,'../src/renderer');
  const entry = relative => pathToFileURL(path.join(renderer,relative)).href;
  return new Promise((resolve,reject) => {
    const worker = new Worker(`
      const {parentPort,workerData} = require('node:worker_threads');
      const assert = require('node:assert/strict');
      (async () => {
        const requests = [];
        const response = (value,status=200) => new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
        let send = () => { throw Error('unexpected resource request'); };
        globalThis.fetch = (url,options) => {
          requests.push(String(url));
          return Promise.resolve(url === '/api/diagnostics/event' ? response({ok:true}) : send(String(url),options));
        };
        const catalog = await import(workerData.catalog);
        const portraits = await import(workerData.portraits);
        const images = await import(workerData.images);
        const imageEntry = (id,path,category,gameId) => ({id,path,category,gameId,source:'migration/original.png',mime:'image/png',bytes:3,sha256:'0'.repeat(64)});
        const resources = {version:1,entries:[
          imageEntry('items/coin','images/items/coin icon.png','items','coin'),
          imageEntry('operators/shop/test','images/operators/test.png','operators','char_test'),
          imageEntry('enemies/test','images/enemies/test.png','enemies','enemy_test'),
          imageEntry('effects/band_test','images/effects/band_test.png','effects','band_test'),
        ]};
        const shop = {activity:'act3autochess',key:'test/act3autochess/V1',modes:{mode_test:'season'},
          items:{season:{piece_1:{name:'测试角色',characterId:'char_test'}}},
          operations:{season:{templates:{1:'piece_1'},recipes:{}}},operators:{char_test:'测试角色'}};
        await (${body.toString()})({assert,requests,response,resources,shop,...catalog,...portraits,...images,setFetch:value => {send=value;}});
        parentPort.postMessage({ok:true});
      })().catch(error => parentPort.postMessage({error:error.stack}));
    `,{eval:true,workerData:{catalog:entry('shared/resources/catalog.mjs'),portraits:entry('shared/resources/enemyPortraits.mjs'),images:entry('features/garrison/imagePack.mjs')}});
    worker.once('error',reject);
    worker.once('message',message => {
      void worker.terminate();
      if (message.error) reject(new Error(message.error)); else resolve();
    });
    worker.once('exit',code => { if (code !== 0 && code !== 1) reject(new Error('Resource test worker exited: '+code)); });
  });
}

test('concurrent catalog, portraits and shop consumers share one catalog read and resolve canonical assets', () => scenario(async ({
  assert,requests,response,resources,shop,setFetch,loadResourceCatalog,loadEnemyPortraits,loadImagePack,enemyPortraitKey,enemyPortraitSource,
}) => {
  let finish;
  const ready = new Promise(resolve => { finish=resolve; });
  setFetch(async url => {
    if (url === '/resources/catalog.json') { await ready; return response(resources); }
    if (url === '/api/resources/shop-catalog') return response(shop);
    throw Error('unknown request');
  });
  const first = loadResourceCatalog(), second = loadResourceCatalog();
  assert.equal(first,second);
  const portraits = loadEnemyPortraits(), pack = loadImagePack();
  await new Promise(setImmediate);
  assert.equal(requests.filter(url => url === '/resources/catalog.json').length,1);
  finish();
  const [, , , imagePack] = await Promise.all([first,second,portraits,pack]);
  assert.equal(enemyPortraitKey('enemy_test'),'enemy_test');
  assert.equal(enemyPortraitSource('enemy_test'),'/resources/images/enemies/test.png');
  assert.equal(enemyPortraitKey('constructor'),null);
  assert.equal(enemyPortraitKey('unknown'),null);
  assert.equal(imagePack.image('coin'),'/resources/images/items/coin%20icon.png');
  assert.equal(imagePack.image('char_test'),'/resources/images/operators/test.png');
  assert.equal(imagePack.image('band_test'),'/resources/images/effects/band_test.png');
  assert.equal(imagePack.image('unknown'),'');
  assert.deepEqual(imagePack.definition('act3autochess_stage','mode_test','piece_1'),shop.items.season.piece_1);
  assert.equal(imagePack.definition('other_stage','mode_test','piece_1'),null);
  assert.equal(imagePack.definition('act3autochess_stage','missing_mode','piece_1'),null);
  assert.equal(imagePack.definition('act3autochess_stage','mode_test','missing_piece'),null);
}));

test('failed catalog requests and portrait requests retry together without retaining a failed cache', () => scenario(async ({
  assert,requests,response,resources,setFetch,loadResourceCatalog,loadEnemyPortraits,enemyPortraitSource,
}) => {
  let fail = true;
  setFetch(() => fail ? response({error:'temporary unavailable'},503) : response(resources));
  const failed = await Promise.allSettled([loadResourceCatalog(),loadEnemyPortraits()]);
  assert.ok(failed.every(result => result.status === 'rejected'));
  assert.equal(requests.filter(url => url === '/resources/catalog.json').length,1);
  fail = false;
  await Promise.all([loadResourceCatalog(),loadEnemyPortraits()]);
  assert.equal(requests.filter(url => url === '/resources/catalog.json').length,2);
  assert.equal(enemyPortraitSource('enemy_test'),'/resources/images/enemies/test.png');
}));

test('invalid duplicate IDs reject a catalog and permit a corrected catalog on the next read', () => scenario(async ({
  assert,response,resources,setFetch,loadResourceCatalog,
}) => {
  setFetch(() => response({...resources,entries:[resources.entries[0],resources.entries[0]]}));
  await assert.rejects(loadResourceCatalog(),/标识/);
  setFetch(() => response(resources));
  assert.equal((await loadResourceCatalog()).entries.length,4);
}));

test('asset URLs encode each path component and reject absent, absolute or traversal paths before HTTP', () => scenario(async ({assert,resourceUrl}) => {
  assert.equal(resourceUrl({path:'images/角色 甲.png'}),'/resources/images/%E8%A7%92%E8%89%B2%20%E7%94%B2.png');
  for (const entry of [null,{}, {path:''},{path:'/images/x.png'},{path:'../outside.png'},{path:'images/../outside.png'},{path:'images\\outside.png'}]) {
    assert.throws(() => resourceUrl(entry));
  }
}));

test('malformed shop mappings reject during loading and a later corrected response can load', () => scenario(async ({
  assert,response,resources,shop,setFetch,loadImagePack,
}) => {
  let mapping = {activity:'act3autochess'};
  setFetch(url => response(url === '/resources/catalog.json' ? resources : mapping));
  await assert.rejects(loadImagePack());
  mapping = shop;
  const imagePack = await loadImagePack();
  assert.equal(imagePack.definition('act3autochess_stage','mode_test','piece_1').characterId,'char_test');
}));

test('plugin resource registration protects namespaces and releases them for a later mount', () => scenario(async ({assert,registerPluginResources}) => {
  const catalog = {version:1,namespace:'breeze',entries:[]};
  const release = registerPluginResources(catalog);
  assert.throws(() => registerPluginResources(catalog),/命名空间/);
  release();
  const releaseAgain = registerPluginResources(catalog);
  releaseAgain();
}));
