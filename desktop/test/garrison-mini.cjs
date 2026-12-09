const assert = require('node:assert/strict');
const test = require('node:test');
const {approveModeSwitch, fixture, open} = require('./harness.cjs');

test('cross-round search and detached report share the active workbench', async () => {
  const service = await fixture();
  let host;
  try {
    host = await open('Electron', service, {width:1280, height:800}, 1);
    const page = host.p;
    await page.goto(new URL('?preview=1', service.url).href);
    await page.locator('img.dshwv-img').hover();
    await page.locator('.dshwv-timeline-settings').click();
    await page.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(page, 'garrison');
    await page.locator('#garrison-scenario').selectOption('waiting');
    await page.locator('#garrison-map-panel > summary').click();
    const map = page.locator('#garrison-map');
    await map.getByRole('img', {name:'空棋盘，暂无地图数据'}).waitFor();
    assert.equal(await map.getByRole('switch').count(), 2);
    assert.equal(await map.locator('select, .operator-status').count(), 0);
    assert.equal(await map.locator('.detail').isVisible(), false);
    assert.equal(await page.locator('#garrison-goods').evaluate(el=>getComputedStyle(el).display), 'none');
    assert.equal(await page.locator('#garrison-lineup-table tbody tr').count(), 0);
    await page.locator('#garrison-scenario').selectOption('prepare');
    const tile = map.locator('[data-key="tile_road"]').first();
    await tile.focus();
    await tile.press('Enter');
    const detail = map.locator('.tile-inspection');
    await detail.waitFor();
    assert.match(await detail.innerText(), /tile_road[\s\S]*blackboard/);
    assert.equal(await detail.evaluate(el=>getComputedStyle(el).borderTopStyle), 'solid');
    await page.locator('#garrison-scenario').selectOption('waiting');
    await map.getByRole('img', {name:'空棋盘，暂无地图数据'}).waitFor();
    assert.equal(await detail.isVisible(), false);
    await page.locator('#garrison-scenario').selectOption('prepare');
    await page.locator('#garrison-preview-panel > summary').click();
    await page.locator('#garrison-preview-round').selectOption('all');
    const search = page.locator('#garrison-preview-search');
    await search.fill('ENEMY_1007_SLIME');
    const rows = page.locator('#garrison-preview-table tbody tr');
    assert.equal(await rows.count(), 2);
    await search.fill('歼灭机甲');
    await rows.getByRole('button', {name:'详情'}).click();
    await page.getByText('出怪回合', {exact:true}).waitFor();
    await page.keyboard.press('Escape');
    await page.locator('#garrison-analytics > summary').click();
    // Navigating the main window into preview can retire its previous SSE
    // sockets asynchronously. Count requests from the new window directly.
    const childStreams = [];
    page.context().on('request', request => {
      if (new URL(request.url()).pathname.startsWith('/api/stream/') && request.frame().page() !== page) {
        childStreams.push(request.url());
      }
    });
    const appearing = host.browser.waitForEvent('window');
    await page.locator('#beta-popout').click();
    const child = await appearing;
    await child.locator('#table tbody tr').first().waitFor();
    assert.equal(await child.locator('#table tbody tr').count(), 4);
    await page.locator('#beta-passthrough').check();
    assert.equal((await page.evaluate(() => window.breezeDesktop.miniWindow('status'))).passthrough, true);
    await page.locator('#beta-passthrough').uncheck();
    assert.deepEqual(childStreams, []);
    await child.close();
    await page.locator('#beta-passthrough-label').waitFor({state:'hidden'});
  } finally {
    if (host) await host.close();
    await service.close();
  }
});
