const assert = require('node:assert/strict');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('rapid deployment edits share a durable write and window closing flushes the last draft', {timeout:60000},async t => {
  const server = await fixture({rendererRoot:process.env.BREEZE_TEST_RENDERER_ROOT});
  let browser;
  t.after(async () => {try {await browser?.close();} finally {await server.close();}});
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  await page.addInitScript(() => {
    window.breezeDesktop = {
      dataTools:async () => ({version:'4.0.0'}),
      onWorkspaceClose:callback => {window.testWorkspaceClose = callback;},
    };
  });
  const writes = [], reads = [];
  page.on('request',request => {
    if (new URL(request.url()).pathname === '/api/workspaces/deployment' && request.method() === 'POST') {
      const value = request.postDataJSON();
      if (value.op === 'write') writes.push(value.data);
      else reads.push(value.op);
    }
  });
  await page.goto(new URL('?view=roguelike',server.url).href);
  await page.locator('#overview-global').evaluate(panel => {panel.open = true;});
  await page.locator('#global-map-panel').evaluate(panel => {panel.open = true;});
  const planner = page.locator('#deployment-planner');
  const field = name => planner.locator(`[data-deploy-${name}]`);
  if (await field('follow').isChecked()) await field('follow').uncheck();
  await field('stage').fill('ro5_b_10');
  await field('stage').press('Enter');
  await field('status').filter({hasText:'离线部署预设'}).waitFor();
  await field('search').fill('能天使');
  await planner.getByRole('button',{name:'加入编队 · 能天使'}).click();
  await field('squad').getByRole('button',{name:'能天使',exact:true}).click();
  await field('board').locator('[data-cell="2:2"]').press('Enter');
  await planner.getByRole('button',{name:'朝右',exact:true}).click();
  await field('board').locator('[data-unit-cell="2:2"]').waitFor();
  assert.equal((await page.evaluate(() => window.testWorkspaceClose())).saved,true);
  const before = writes.length;
  assert.ok(before >= 1);
  await planner.evaluate(root => {
    const undo = root.querySelector('[data-deploy-undo]'),redo = root.querySelector('[data-deploy-redo]');
    for (let index=0;index<40;index++) {undo.click();redo.click();}
    undo.click();
  });
  assert.equal((await page.evaluate(() => window.testWorkspaceClose())).saved,true);
  assert.equal(writes.length,before + 1);
  assert.equal(writes.at(-1).plan.placements.length,0);
  assert.equal(await field('board').locator('[data-unit-cell="2:2"]').count(),0);
  assert.ok(reads.includes('read-target'));
  assert.ok(reads.includes('history-index'));
  assert.ok(!reads.includes('read'));
  await page.reload();
  await page.locator('#overview-global').evaluate(panel => {panel.open = true;});
  await page.locator('#global-map-panel').evaluate(panel => {panel.open = true;});
  if (await field('follow').isChecked()) await field('follow').uncheck();
  await field('stage').fill('ro5_b_10');
  await field('stage').press('Enter');
  await field('status').filter({hasText:'离线部署预设'}).waitFor();
  await field('squad').getByRole('button',{name:'能天使',exact:true}).waitFor();
  assert.equal(await field('board').locator('[data-unit-cell="2:2"]').count(),0);
});
