const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {approveModeSwitch, fixture} = require('./harness.cjs');

test('inactive workspaces stay unchanged and reopening projects the latest accepted snapshot', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const scope = {captureSessionId:'garrison-replay', stageId:'demo', round:2, phase:4, observedSeatCode:1, selfSeat:1};
  const garrison = (frame, name) => service.command('garrison-replay ' + JSON.stringify(['garrison',{
    ...scope, status:'active', phaseLabel:'自战', meta:{captureMode:'enhanced',collectionState:'current'},
    battleClock:{sourceFrame:frame,seconds:frame/30},
    battleEnemies:{sourceFrame:frame,items:[{id:'enemy-1',enemyId:'demo',name,hp:30,maxHp:30}]},
    fieldStates:{battleEnemies:{collectionState:'current',sourceFrame:frame}},
  }]));
  const rogue = difficulty => service.command('roguelike-replay ' + JSON.stringify({
    runId:'replay-run', topicId:'rogue_6', difficulty,
    meta:{captureSource:'pc',collectionState:'current',policyGeneration:0},
  }));
  const engines = {source:'pc',general_enabled:true,garrison_enabled:true,protocol_tool:'enhanced',protocol_status:'capturing'};
  service.command('garrison-replay ' + JSON.stringify(['initial',{columns:{enemy:[{key:'name',label:'名称'}]}}]));
  service.command('operations ' + JSON.stringify({
    engines, history:{sessionId:'mode-isolation',revision:1},
  }));
  await service.counts();
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(service.url);
  const switchMode = async mode => {
    await page.locator(`#pet-menu [data-page=${mode}]`).evaluate(button => button.click());
    await approveModeSwitch(page, mode);
    await page.locator(`#page-${mode}.active`).waitFor();
  };
  const settle = () => page.evaluate(() => new Promise(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const time = page.locator('#global-time');
  const difficulty = page.locator('[data-rogue=difficulty]');
  const enemyPanel = page.locator('#garrison-battle-panel');
  service.command('start');
  await page.waitForFunction(() => document.getElementById('global-time').textContent !== '—');
  await switchMode('roguelike');
  rogue(7);
  const shownDifficulty = value => page.waitForFunction(expected =>
    document.querySelector('[data-rogue=difficulty]').textContent === expected, value);
  await shownDifficulty('7');
  await switchMode('garrison');
  await enemyPanel.evaluate(panel => { panel.open = true; });
  garrison(11,'卫戍样本一');
  await enemyPanel.getByText('卫戍样本一',{exact:true}).waitFor();
  await settle();
  const frozenClock = await time.textContent();
  await page.evaluate(() => {
    window.roguelikeWrites = 0;
    new MutationObserver(records => window.roguelikeWrites += records.length)
      .observe(document.querySelector('#page-roguelike'), {childList:true,characterData:true,subtree:true,attributes:true});
  });
  rogue(15);
  garrison(12,'卫戍样本二');
  await enemyPanel.getByText('卫戍样本二',{exact:true}).waitFor();
  await settle();
  assert.equal(await difficulty.textContent(), '7');
  assert.equal(await time.textContent(), frozenClock);
  assert.equal(await page.evaluate(() => window.roguelikeWrites), 0);
  await switchMode('overview');
  await settle();
  await page.evaluate(() => {
    window.garrisonWrites = 0;
    new MutationObserver(records => window.garrisonWrites += records.length)
      .observe(document.querySelector('#page-garrison'), {childList:true,characterData:true,subtree:true,attributes:true});
  });
  garrison(13,'卫戍样本三');
  await page.waitForFunction(before => document.getElementById('global-time').textContent !== before, frozenClock);
  await settle();
  assert.equal(await enemyPanel.getByText('卫戍样本二',{exact:true}).count(),1);
  assert.equal(await page.evaluate(() => window.garrisonWrites), 0);
  assert.equal(await difficulty.textContent(),'7');
  await switchMode('roguelike');
  await shownDifficulty('15');
  await switchMode('garrison');
  await enemyPanel.getByText('卫戍样本三',{exact:true}).waitFor();
  assert.deepEqual(errors, []);
});
