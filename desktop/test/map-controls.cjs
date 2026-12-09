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

test('the garrison shop lays out by panel width and preserves refresh evidence', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(5000);
  await page.goto(new URL('?view=garrison',service.url).href);
  const panel = page.locator('#garrison-shop');
  await panel.locator(':scope > summary').click();
  const text = name => panel.locator('#garrison-' + name).textContent();
  const refreshCounts = panel.locator('.garrison-refresh-counts');
  const freeze = name => panel.getByRole('img',{name,exact:true});
  const checkFreeze = async (name, symbol, color) => {
    const icon = freeze(name);
    await icon.waitFor();
    assert.equal(await icon.textContent(),symbol);
    const style = await icon.evaluate(node => {
      const computed = getComputedStyle(node);
      return {background:computed.backgroundColor, color:computed.color};
    });
    assert.equal(style.background,'rgba(0, 0, 0, 0)');
    if (color) assert.equal(style.color,color);
  };
  const history = panel.getByRole('button',{name:'刷新记录'});
  const basis = () => panel.locator('#garrison-refresh-title').getAttribute('title');
  const layout = () => panel.evaluate(shop => {
    const cards = [...shop.querySelector('.garrison-shop-metrics').children];
    const refresh = shop.querySelector('.garrison-refresh-field');
    const status = cards.filter(card => card !== refresh);
    const top = node => Math.round(node.getBoundingClientRect().top);
    const aligned = group => ['dt','dd'].every(tag =>
      new Set(group.map(card => top(card.querySelector(tag)))).size === 1);
    return {
      wide: top(refresh) === top(status[0]),
      aligned: aligned(top(refresh) === top(status[0]) ? cards : status),
      freezeInFirstRow: top(status.at(-1)) === top(status[0]),
      overflow: refresh.scrollWidth > refresh.clientWidth,
    };
  });
  const capture = {status:'active',captureSessionId:'shop-design-review',stageId:'demo',
    phase:3,phaseLabel:'战备',round:2,selfSeat:1,observedSeatCode:1,players:[],
    meta:{collectionState:'current'}};
  const emit = (shop, extra) => service.command('garrison-replay ' + JSON.stringify([
    'garrison',{...capture,...extra,shop:{items:[],...shop}},
  ]));

  await checkFreeze('冻结状态未知','—');
  assert.deepEqual(await Promise.all(['coin','shop-level','paid-refresh'].map(text)),['—','—','—']);
  assert.deepEqual(await layout(),{wide:true,aligned:true,freezeInFirstRow:true,overflow:false});

  // A narrow panel can sit inside a wide workbench. Its layout must still stack.
  await panel.evaluate(element => {element.style.inlineSize = '540px';});
  assert.deepEqual(await layout(),{wide:false,aligned:true,freezeInFirstRow:true,overflow:false});
  await panel.evaluate(element => {element.style.removeProperty('inline-size');});
  await page.setViewportSize({width:390,height:740});
  assert.deepEqual(await layout(),{wide:false,aligned:true,freezeInFirstRow:true,overflow:false});

  emit({coin:0,level:4,frozen:true,paidRefreshCount:0,freeRefreshUsedCount:9,paidRefreshTotal:12,freeRefreshUsedTotal:13});
  await checkFreeze('已冻结','✓','rgb(40, 111, 144)');
  assert.equal(await refreshCounts.getByText('付费',{exact:true}).count(),2);
  assert.equal(await refreshCounts.getByText('免费',{exact:true}).count(),2);
  assert.deepEqual(await Promise.all(['coin','shop-level','paid-refresh','free-refresh','paid-refresh-total','free-refresh-total'].map(text)),
    ['0','Lv.4','0','9','12','13']);
  const countColumn = id => panel.locator('#garrison-' + id).evaluate(node =>
    Math.round(node.getBoundingClientRect().right));
  assert.equal(await countColumn('paid-refresh'),await countColumn('paid-refresh-total'));
  assert.equal(await countColumn('free-refresh'),await countColumn('free-refresh-total'));
  const oldWidth = (await refreshCounts.boundingBox()).width;

  emit({coin:12,level:4,frozen:false,paidRefreshCount:1,freeRefreshUsedCount:10,paidRefreshTotal:13,freeRefreshUsedTotal:14,
    refreshCountsBasis:'observed',unclassifiedRefreshCount:2});
  await checkFreeze('未冻结','×','rgb(160, 53, 45)');
  assert.equal(await text('free-refresh'),'10');
  assert.match(await basis(),/本回合 2 次类型未确认/);
  assert.equal((await refreshCounts.boundingBox()).width,oldWidth);

  emit({coin:12,level:4,frozen:null,observedRefreshCount:0,observedRefreshTotal:7,refreshCountsBasis:'protocol_sequence'},
    {status:'old',fieldStates:{shop:{collectionState:'last_known'}}});
  await panel.getByText('本席商店 · 战备记录',{exact:true}).waitFor();
  assert.deepEqual(await Promise.all(['observed-refresh','observed-refresh-total'].map(text)),['0','7']);
  assert.equal(await freeze('冻结状态未知').isVisible(),true);
  assert.match(await basis(),/付费与免费类型未知/);
  assert.equal(await refreshCounts.locator('.garrison-observed-count:visible').count(),2);
  assert.equal(await refreshCounts.locator('.garrison-refresh-group > span:not(.garrison-observed-count):visible').count(),0);
  await history.press('Enter');
  await page.getByRole('dialog',{name:'商店刷新记录'}).waitFor();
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
