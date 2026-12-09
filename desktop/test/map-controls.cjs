const assert = require('node:assert/strict');
const test = require('node:test');
const { chromium } = require('playwright-core');
const {approveModeSwitch,  fixture } = require('./harness.cjs');

async function checkMap(map, realTime = false) {
  await map.locator('.viewport').scrollIntoViewIfNeeded();
  const tile = map.locator('[data-key="tile_road"]').first();
  await tile.waitFor();
  const labels = realTime ? ['立体视图', '显示坐标', '实时渲染'] : ['立体视图', '显示坐标'];
  assert.deepEqual(await map.locator('.controls label').allTextContents(), labels);
  assert.equal(await map.locator('select, .operator-status').count(), 0);
  const detail = map.locator('.detail');
  assert.equal(await detail.isVisible(), false);
  const depth = map.getByRole('switch', { name: '立体视图' });
  await depth.uncheck();
  await map.locator('.scene:not(.map_render_hover)').waitFor();
  await depth.check();
  await map.locator('.scene.map_render_hover').waitFor();
  const coords = map.getByRole('switch', { name: '显示坐标' });
  await coords.uncheck();
  assert.equal(await map.locator('.scene.hide-coords').count(), 1);
  await coords.check();
  await tile.focus();
  await tile.press('Enter');
  await detail.waitFor();
  assert.match(await detail.innerText(), /tile_road[\s\S]*blackboard/);
  assert.equal(await detail.evaluate(el => getComputedStyle(el).borderTopStyle), 'solid');
}

test('the unopened live garrison panel can reveal its empty board after visibility is deferred', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(2500);
  const panel = page.locator('#garrison-map-panel');
  const map = page.locator('#garrison-map');
  await page.goto(new URL('?view=garrison', service.url).href);
  assert.equal(await panel.evaluate(el => el.open), false);
  await page.waitForFunction(() => document.getElementById('garrison-map').shadowRoot
    ?.querySelector('.viewport').style.contentVisibility === 'hidden');
  await panel.locator(':scope > summary').click();
  const board = map.getByRole('img', {name:'空棋盘，暂无地图数据'});
  await board.waitFor();
  assert.equal(await board.locator('[data-cell]').count(), 60);
  assert.deepEqual(await map.locator('.controls label').allTextContents(), ['立体视图', '显示坐标', '实时渲染']);
  assert.equal(await map.getByRole('switch', {name:'实时渲染'}).isChecked(), false);
  assert.equal(await map.getByRole('switch', {name:'立体视图'}).isChecked(), true);
  assert.equal(await map.getByRole('switch', {name:'显示坐标'}).isChecked(), true);
  assert.equal(await map.locator('.detail').isVisible(), false);
  await page.reload();
  await board.waitFor();
  assert.equal(await panel.evaluate(el => el.open), true);
  assert.equal(await board.locator('[data-cell]').count(), 60);
  assert.equal(await map.getByRole('switch', {name:'实时渲染'}).isChecked(), false);
});

test('general and garrison maps share controls and tile inspection', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  await page.route('**/api/state', async route => {
    const response = await route.fetch();
    const state = await response.json();
    const tiles = [[{ tileKey: 'tile_road' }, { tileKey: 'tile_road' }]];
    state.stage_global = { waves: { nextEnemies: [{ enemyId: 'enemy_test', count: 3 }] } };
    state.stage_map = { map: { revision: 1, rows: 1, cols: 2, tiles } };
    state.stage_units = { allyLayout: [{ id: 'ally', characterId: 'char_002_amiya', direction: 1, grid: { row: 0, col: 0 } }] };
    await route.fulfill({ response, json: state });
  });
  await page.goto(new URL('?preview=1', service.url).href);
  await page.locator('#overview-global > summary').click();
  const nextWave = page.locator('#overview-global summary').filter({ hasText: '下一波敌人配置' });
  const mapSummary = page.locator('#overview-global summary').filter({ hasText: '关卡地图与敌人预告' });
  const waveTable = page.locator('#global-wave-table');
  const general = page.locator('#global-perspective-map');
  assert.equal(await waveTable.isVisible(), false);
  assert.equal(await general.isVisible(), false);
  await nextWave.press('Enter');
  await waveTable.waitFor();
  await waveTable.getByText('enemy_test', { exact: true }).waitFor();
  assert.equal(await general.isVisible(), false);
  await mapSummary.click();
  await checkMap(general, true);
  const realTime = general.getByRole('switch', {name:'实时渲染'});
  assert.equal(await realTime.isChecked(), false);
  assert.equal(await general.locator('.live-unit').count(), 0);
  await realTime.check();
  await general.locator('.live-unit.ally').press('Enter');
  await general.locator('.scene[data-preview-range-count]:not([data-preview-range-count="0"])').waitFor();
  await realTime.uncheck();
  await general.locator('.live-unit.ally').waitFor({state:'hidden'});
  assert.equal(await general.locator('[data-key="tile_road"]').count(), 2);
  await mapSummary.press('Enter');
  assert.equal(await general.isVisible(), false);
  assert.equal(await waveTable.isVisible(), true);

  await page.locator('img.dshwv-img').hover();
  await page.locator('.dshwv-timeline-settings').click();
  await page.locator('#pet-menu [data-page=garrison]').click();
  await approveModeSwitch(page, 'garrison');
  await page.locator('#garrison-scenario').selectOption('prepare');
  await page.locator('#garrison-map-panel > summary').click();
  const garrison = page.locator('#garrison-map');
  await checkMap(garrison);
  await page.locator('#garrison-scenario').selectOption('waiting');
  await garrison.getByRole('img', { name: '空棋盘，暂无地图数据' }).waitFor();
  assert.equal(await garrison.locator('.detail').isVisible(), false);

  await page.locator('#garrison-shop').evaluate(panel => { panel.open = true; });
  const history = page.locator('.garrison-refresh-field').getByRole('button', {name:'刷新记录'});
  await page.setViewportSize({width:414, height:900});
  assert.equal(await history.count(),1);
  assert.equal(await history.evaluate(button => {
    const card = button.closest('.garrison-refresh-field').getBoundingClientRect();
    const bounds = button.getBoundingClientRect();
    return bounds.width > 0 && bounds.left >= card.left && bounds.right <= card.right;
  }), true);
  await history.press('Enter');
  await page.getByRole('dialog', {name:'商店刷新记录'}).waitFor();
});
