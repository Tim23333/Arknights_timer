const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('the shared canvas preserves map layers, placement anchors and the latest visible state', async t => {
  const service = await fixture();
  let browser;
  t.after(async () => { try { await browser?.close(); } finally { await service.close(); } });
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage({viewport:{width:1150,height:830},reducedMotion:'reduce'});
  const errors = [];
  page.on('pageerror',error => errors.push(error.message));
  await page.route('**/map-canvas-replay',route => route.fulfill({contentType:'text/html',
    body:'<!doctype html><meta charset=utf-8><div id="map" style="width:570px"></div><div style="height:1500px"></div>'}));
  await page.goto(new URL('/map-canvas-replay',service.url).href);
  await page.evaluate(async () => {
    const {createMapRenderer} = await import('/shared/map/renderer.mjs');
    const {mapVisuals} = await import('/shared/map/visuals.mjs');
    await mapVisuals(null);
    const host = document.getElementById('map');
    const actions = [];
    const renderer = createMapRenderer(host,{interaction:{
      onTile(tile,node) { actions.push(['tile',tile.row,tile.col,node.isConnected]); },
      onMarker(item,node) { actions.push(['unit',item.id,node.isConnected]); },
      canDrop(tile) { return tile.buildableType === 'RANGED'; },
      onDrop(tile,node) { actions.push(['drop',tile.row,tile.col,node.isConnected]); },
    }});
    let tiles = Array.from({length:12},(_,index) => ({
      row:Math.floor(index/4),col:index%4,tileKey:index === 0 ? 'tile_start' : index === 7 ? 'tile_end' : 'tile_road',
      heightType:index === 6 ? 'HIGHLAND' : 'LOWLAND',buildableType:index === 6 ? 'RANGED' : 'MELEE',
    }));
    window.mapReplay = {
      actions, renderer,
      push(frame,x,session = 'test',changeTerrain = false) {
        if (changeTerrain) tiles = tiles.map(tile => tile.row === 1 && tile.col === 2 ?
          {...tile,tileKey:'tile_hole',heightType:'LOWLAND'} : tile);
        renderer.update({rows:3,cols:4,available:true,tiles,
          sources:{enemyLayout:{state:frame === 9 ? 'last_known' : 'current',sourceFrame:frame}},
          markers:[{id:'a',kind:'ally',x:2,y:1,name:'阿米娅',characterId:'char_002_amiya',directionName:'右'},
            {id:'e',kind:'enemy',x,y:1.6,name:'测试敌人'}]},session);
      },
      route() {
        renderer.showRoutes([{id:'r',label:'测试路线',selected:true,
          points:[{col:0,row:0,kind:'start'},{col:3,row:1,kind:'end'}]}]);
      },
      hash(name) { return host.shadowRoot.querySelector(`[data-map-layer="${name}"]`).toDataURL(); },
    };
    window.mapReplay.push(1,1);
    window.mapReplay.route();
    renderer.annotate(new Map([['1:2',{kind:'skill'}]]));
  });

  const map = page.locator('#map');
  const highland = map.locator('[data-cell="1:2"]');
  await highland.waitFor();
  await map.locator('.preview-route').waitFor({state:'attached'});
  await highland.press('Enter');
  await map.locator('[data-unit-key="ally:a"]').press('Enter');
  await highland.dispatchEvent('drop',{dataTransfer:await page.evaluateHandle(() => new DataTransfer())});
  assert.deepEqual(await page.evaluate(() => window.mapReplay.actions),[
    ['tile',1,2,true],['unit','a',true],['drop',1,2,true],
  ]);
  assert.equal(await highland.getAttribute('data-kind'),'skill');
  assert.equal(await map.locator('[data-unit-key="enemy:e"]').count(),0);
  // Let the portrait decode before testing frame-to-frame bitmap differences.
  await page.waitForLoadState('networkidle');
  const terrain = await page.evaluate(() => window.mapReplay.hash('terrain'));
  const unitLayer = await page.evaluate(() => window.mapReplay.hash('units'));
  await page.evaluate(() => window.mapReplay.push(2,2));
  await page.waitForFunction(old => window.mapReplay.hash('units') !== old,unitLayer);
  assert.equal(await page.evaluate(() => window.mapReplay.hash('terrain')),terrain);
  assert.equal(await map.locator('.preview-route').count(),1);

  await page.evaluate(() => scrollTo(0,1450));
  await page.waitForFunction(() => document.querySelector('#map').shadowRoot.querySelector('.viewport').style.contentVisibility === 'hidden');
  const before = await page.evaluate(() => window.mapReplay.hash('units'));
  await page.evaluate(async () => {
    window.mapReplay.push(8,1);
    window.mapReplay.push(9,.1,'next',true);
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  assert.equal(await page.evaluate(() => window.mapReplay.hash('units')),before);
  await page.waitForFunction(() => [...document.getElementById('map').shadowRoot
    .querySelectorAll('[data-map-layer]')].every(canvas => canvas.width === 0 && canvas.height === 0));
  assert.deepEqual(await page.evaluate(async () => {
    const {canvasBudgetUsage} = await import('/shared/map/canvasBudget.mjs');
    const {pixels,maps} = canvasBudgetUsage();
    return {pixels,maps};
  }),{pixels:0,maps:0});
  await page.evaluate(() => scrollTo(0,0));
  await map.locator('[data-cell="1:2"][data-key="tile_hole"]').waitFor();
  assert.notEqual(await page.evaluate(() => window.mapReplay.hash('units')),before);
  assert.equal(await map.locator('.preview-route').count(),0);
  assert.equal(await map.locator('[data-kind="skill"]').count(),0);
  assert.deepEqual(errors,[]);
});

test('the optional live control pauses work while retaining static routes and new terrain', async t => {
  const service = await fixture();
  let browser;
  t.after(async () => { try { await browser?.close(); } finally { await service.close(); } });
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage();
  await page.route('**/static-map-replay', route => route.fulfill({contentType:'text/html',
    body:'<!doctype html><meta charset=utf-8><div id="map" style="width:570px"></div>'}));
  await page.goto(new URL('/static-map-replay',service.url).href);
  await page.evaluate(async () => {
    const {createMapRenderer} = await import('/shared/map/renderer.mjs');
    const {mapVisuals} = await import('/shared/map/visuals.mjs');
    await mapVisuals(null);
    const host = document.getElementById('map');
    const requestFrame = requestAnimationFrame.bind(window);
    const settled = () => new Promise(resolve => requestFrame(() => requestFrame(resolve)));
    let frameRequests = 0;
    window.requestAnimationFrame = callback => {frameRequests++;return requestFrame(callback);};
    const renderer = createMapRenderer(host,{onRealTimeChange:() => draw()});
    let session = 'first';
    let tiles = [0,1,2].map(col => ({row:0,col,tileKey:'tile_road'}));
    let frame = 1, x = 0;
    function draw() {
      renderer.update({available:true,rows:1,cols:3,tiles,
        sources:{allyLayout:{state:'current',sourceFrame:frame}},
        markers:[{id:'a',kind:'ally',characterId:'char_002_amiya',x,y:0}]},session);
    }
    const points = [{col:0,row:0,kind:'start'},{col:2,row:0,kind:'end'}];
    window.staticMapReplay = {
      draw,
      route(selected) {renderer.showRoutes([{id:'r',label:'测试路线',selected,animated:true,speed:'slow',points}]);},
      async sample(nextX) {
        const before = frameRequests;
        for (let index=0; index<120; index++) {frame++;x = nextX;draw();}
        await settled();
        return frameRequests - before;
      },
      nextStage() {session = 'next';tiles = tiles.map(tile => ({...tile,tileKey:'tile_hole'}));draw();},
    };
    draw();
    window.staticMapReplay.route(true);
  });
  const map = page.locator('#map');
  const live = map.getByRole('switch',{name:'实时渲染'});
  const ally = map.locator('[data-unit-key="ally:a"]');
  const route = map.locator('.preview-route');
  const line = route.locator('.route-line');
  await route.waitFor({state:'attached'});
  assert.equal(await live.isChecked(),false);
  assert.equal(await ally.count(),0);
  assert.equal(await route.getAttribute('data-route-playing'),null);
  const fullPath = await line.getAttribute('d');
  assert.match(fullPath,/^M .+ L /);
  await map.locator('[data-cell="0:0"]').waitFor();
  await page.waitForLoadState('networkidle');
  assert.equal(await page.evaluate(() => window.staticMapReplay.sample(2)),0);

  await live.check();
  await map.locator('[data-unit-key="ally:a"][data-unit-cell="0:2"]').waitFor();
  assert.match(await ally.getAttribute('title'),/F121/);
  await page.evaluate(() => window.staticMapReplay.route(false));
  await page.waitForFunction(() => document.querySelector('#map').shadowRoot.querySelector('.preview-route').getAttribute('aria-pressed') === 'false');
  await page.evaluate(() => window.staticMapReplay.route(true));
  await map.locator('.preview-route[data-route-playing]').waitFor({state:'attached'});
  await live.uncheck();
  await ally.waitFor({state:'detached'});
  assert.equal(await route.getAttribute('data-route-playing'),null);
  assert.equal(await line.getAttribute('d'),fullPath);
  assert.equal(await page.evaluate(() => window.staticMapReplay.sample(1)),0);

  await page.evaluate(() => window.staticMapReplay.nextStage());
  await map.locator('[data-cell="0:2"][data-key="tile_hole"]').waitFor();
  assert.equal(await route.count(),0);
  assert.equal(await ally.count(),0);
});
