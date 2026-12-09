// Exercise both real SSE sockets against an isolated enhanced-mode replay.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('enemy frames advance independently of shop/report and late packets stay in their own round', async t => {
  const server = await fixture();
  t.after(() => server.close());
  const emit = (topic, value) => server.command('garrison-replay ' + JSON.stringify([topic, value]));
  const scope = {captureSessionId:'replay', stageId:'demo', round:2, phase:4,
    observedSeatCode:1, selfSeat:1, _clockEpoch:1};
  const branch = (frame, name) => ({
    battleEnemies:{sourceFrame:frame, items:name ? [{id:'enemy-1',enemyId:'demo',name,hp:31,maxHp:35,
      position:{x:frame % 2,y:0}}] : []},
    fieldStates:{battleEnemies:{collectionState:'current',sourceFrame:frame}},
  });
  const scene = {...scope,status:'active',meta:{captureMode:'enhanced',collectionState:'current'},
    phaseLabel:'自战',battleClock:{sourceFrame:11},...branch(11,'初始敌人'),
    map:{scope:'current',rows:1,cols:2,originX:0,originY:0,tiles:[0,1].map(col => ({col,row:0,tileKey:'tile_road'}))}};
  scene.fieldStates.map = {collectionState:'current'};
  emit('initial', {captureEngines:{source:'pc',garrison_enabled:true},enemyFastStream:true,
    columns:{enemy:[{key:'name',label:'名称'}]},garrison:scene});
  await server.counts(); // stdin commands are processed in order
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(server.url + '?view=garrison');
  const panel = page.locator('#garrison-battle-panel');
  await panel.evaluate(element => { element.open = true; });
  emit('garrison', scene);
  await panel.getByText('初始敌人',{exact:true}).waitFor();
  const mapPanel = page.locator('#garrison-map-panel');
  await mapPanel.evaluate(element => { element.open = true; });
  const map = mapPanel.locator('#garrison-map');
  const realTime = map.getByRole('switch',{name:'实时渲染'});
  const unitLayer = map.locator('[data-map-layer="units"]');
  await map.locator('[data-key="tile_road"]').first().scrollIntoViewIfNeeded();
  assert.equal(await realTime.isChecked(),false);
  const staticUnits = await unitLayer.evaluate(canvas => canvas.toDataURL());
  await page.evaluate(() => {
    window.shopWrites = 0;
    new MutationObserver(() => window.shopWrites++).observe(document.querySelector('#garrison-shop'),
      {childList:true,characterData:true,subtree:true});
  });
  emit('garrison_enemies', {...scope,latestKnownFrame:21,...branch(20,'新敌人')});
  await panel.getByText('新敌人',{exact:true}).waitFor();
  assert.equal(await unitLayer.evaluate(canvas => canvas.toDataURL()),staticUnits);
  await realTime.check();
  await page.waitForFunction(before => document.getElementById('garrison-map').shadowRoot
    .querySelector('[data-map-layer="units"]').toDataURL() !== before,staticUnits);
  await realTime.uncheck();
  await page.waitForFunction(before => document.getElementById('garrison-map').shadowRoot
    .querySelector('[data-map-layer="units"]').toDataURL() === before,staticUnits);
  assert.equal(await page.evaluate(() => window.shopWrites),0);
  emit('garrison', {...scene, extra:'new slow update'});
  emit('garrison_enemies', {...scope,latestKnownFrame:22,...branch(22,null)});
  await panel.locator('[aria-label="来源帧"]').filter({hasText:/^22$/}).waitFor();
  assert.equal(await panel.getByText('新敌人',{exact:true}).count(),0);
  emit('garrison', {...scene,round:3,battleClock:{sourceFrame:1},...branch(1,'下一回合')});
  await panel.getByText('下一回合',{exact:true}).waitFor();
  emit('garrison_enemies', {...scope,latestKnownFrame:23,...branch(23,'过期敌人')});
  // An accepted packet on the same socket provides a deterministic barrier.
  emit('garrison_enemies', {...scope,round:3,latestKnownFrame:2,...branch(2,'当前回合')});
  await panel.getByText('当前回合',{exact:true}).waitFor();
  assert.equal(await panel.getByText('过期敌人',{exact:true}).count(),0);
  assert.deepEqual(errors,[]);
});
