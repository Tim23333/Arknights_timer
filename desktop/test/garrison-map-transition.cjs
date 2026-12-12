const assert = require('node:assert/strict');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

function map(scope, rows, cols, originX = 0, originY = 0) {
  return {scope, rows, cols, originX, originY, layer:'base', tiles:Array.from({length:rows * cols}, (_, index) => ({
    col:index % cols, row:Math.floor(index / cols), tileKey:'tile_road', heightType:0,
  }))};
}

test('unscoped multiplayer samples preserve the existing tile nodes during the handoff', async t => {
  const server = await fixture();
  t.after(() => server.close());
  const push = (topic, value) => server.command('garrison-replay ' + JSON.stringify([topic, value]));
  const base = {captureSessionId:'match', stageId:'stage', stageSeed:42, modeId:'mode_multi_normal',
    selfSeat:1, observedSeatCode:1, status:'active', round:4, phase:3, phaseLabel:'战备',
    meta:{captureMode:'enhanced',transport:'pc_memory',collectionState:'current'},
    fieldStates:{map:{collectionState:'current'}}, map:map('current',7,11,4,6)};
  push('initial', {captureEngines:{source:'pc',garrison_enabled:true}, garrison:base});
  await server.counts();

  const browser = await chromium.launch({channel:'chrome', headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.goto(server.url + '?view=garrison');
  await page.locator('#page-garrison').waitFor();
  const panel = page.locator('#garrison-map-panel');
  await panel.evaluate(element => { element.open = true; });
  await panel.scrollIntoViewIfNeeded();
  const board = panel.locator('#garrison-map');
  const depth = board.getByRole('switch', {name:'立体视图'});
  const firstTile = board.locator('[data-cell="0:0"]');
  await board.locator('[data-cell="6:10"]').waitFor();
  assert.equal(await depth.isChecked(),true);
  await firstTile.evaluate(element => { window.firstGarrisonTile = element; });

  const fallback = map('whole',30,34);
  push('garrison', {...base, phase:4, phaseLabel:'自战', _clockEpoch:2, map:fallback});
  await panel.getByText('战区地图', {exact:true}).waitFor();
  assert.equal(await board.locator('[data-cell]').count(),77);
  assert.equal(await firstTile.evaluate(element => element === window.firstGarrisonTile),true);

  push('garrison', {...base, phase:5, phaseLabel:'协防', map:map('current',5,8,19,9)});
  await board.locator('[data-cell="0:0"]').waitFor();
  await page.waitForFunction(() => document.getElementById('garrison-map').shadowRoot.querySelectorAll('[data-cell]').length === 40);
  assert.equal(await firstTile.evaluate(element => element === window.firstGarrisonTile),false);

  push('garrison', {...base, round:5, map:fallback});
  await panel.getByText('战备布局', {exact:true}).waitFor();
  await page.waitForFunction(() => document.getElementById('garrison-map').shadowRoot.querySelectorAll('[data-cell]').length === 60);
  assert.equal(await board.locator('[data-cell="29:33"]').count(),0);

  push('garrison', {...base, round:5, phase:6, phaseLabel:'Boss 战', map:map('current',6,51,0,4)});
  await board.locator('[data-cell="5:50"]').waitFor();
  assert.equal(await depth.isChecked(),false);
  const terrain = board.locator('.scene');
  assert.match(await terrain.getAttribute('class'), /flat-live-terrain/);
  assert.equal(await terrain.evaluate(scene => getComputedStyle(scene).perspective),'none');
  assert.equal(await firstTile.evaluate(tile => getComputedStyle(tile).transformStyle),'flat');
  await depth.check();
  await terrain.and(board.locator('.map_render_hover')).waitFor();
  assert.match(await terrain.getAttribute('class'), /map_render_hover/);
  assert.match(await terrain.locator('.map-route-plane').evaluate(plane => plane.style.transform),/perspective\(900px\) rotateX\(30deg\)/);
  push('garrison', {...base, round:5, phase:6, phaseLabel:'Boss 战', map:map('current',6,51,0,4),
    battleClock:{sourceFrame:20}});
  assert.equal(await depth.isChecked(),true);
  assert.equal(await board.locator('[data-cell]').count(),306);
});
