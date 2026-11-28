const assert = require('node:assert/strict');
const test = require('node:test');
const { chromium } = require('playwright-core');
const { fixture } = require('./harness.cjs');

async function checkMap(map) {
  const tile = map.locator('[data-key="tile_road"]').first();
  await tile.waitFor();
  assert.deepEqual(await map.locator('.controls label').allTextContents(), ['立体视图', '显示坐标']);
  assert.equal(await map.locator('select, .operator-status').count(), 0);
  const detail = map.locator('.detail');
  assert.equal(await detail.isVisible(), false);
  const depth = map.getByRole('switch', { name: '立体视图' });
  await depth.uncheck();
  assert.equal(await map.locator('.scene.map_render_hover').count(), 0);
  await depth.check();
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

test('general and garrison maps share controls and tile inspection', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({ channel: 'chrome' });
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
  const mapSummary = page.locator('#overview-global summary').filter({ hasText: '二维地图与当前布局' });
  const waveTable = page.locator('#global-wave-table');
  const general = page.locator('#global-perspective-map');
  assert.equal(await waveTable.isVisible(), false);
  assert.equal(await general.isVisible(), false);
  await nextWave.press('Enter');
  await waveTable.waitFor();
  await waveTable.getByText('enemy_test', { exact: true }).waitFor();
  assert.equal(await general.isVisible(), false);
  await mapSummary.click();
  await checkMap(general);
  await general.locator('.live-unit.ally').press('Enter');
  assert.ok(await general.locator('.preview-range').count() > 0);
  await mapSummary.press('Enter');
  assert.equal(await general.isVisible(), false);
  assert.equal(await waveTable.isVisible(), true);

  await page.locator('img.dshwv-img').hover();
  await page.locator('.dshwv-timeline-settings').click();
  await page.locator('#pet-menu [data-page=garrison]').click();
  await page.locator('#garrison-scenario').selectOption('prepare');
  await page.locator('#garrison-map-panel > summary').click();
  const garrison = page.locator('#garrison-map');
  await checkMap(garrison);
  await page.locator('#garrison-scenario').selectOption('waiting');
  await garrison.getByRole('img', { name: '空棋盘，暂无地图数据' }).waitFor();
  assert.equal(await garrison.locator('.detail').isVisible(), false);
});
