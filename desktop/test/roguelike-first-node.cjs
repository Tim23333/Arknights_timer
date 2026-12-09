const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('both map followers load a first-floor focus without a current node in all six themes', {timeout:90000}, async t => {
  const service = await fixture();
  let browser;
  t.after(async () => { try { await browser?.close(); } finally { await service.close(); } });
  service.command('garrison-replay ' + JSON.stringify(['initial', {
    captureEngines:{source:'pc',general_enabled:true,garrison_enabled:false},
  }]));
  await service.counts();
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage({viewport:{width:1280,height:900},reducedMotion:'reduce'});
  const errors = [];
  const diagnostics = [];
  page.on('pageerror',error => errors.push(error.message));
  page.on('request',request => {
    if (new URL(request.url()).pathname === '/api/diagnostics/event') diagnostics.push(request.postDataJSON());
  });
  let rejectElite = false;
  const stageRequests = [];
  await page.route('**/api/stage-simulator/stage?*', async route => {
    const response = await route.fetch();
    const body = await response.json();
    stageRequests.push({level:body.config?.levelId,rejectElite});
    if (rejectElite) {
      delete body.config.ELITE;
      delete body.config.elite_mods;
    }
    await route.fulfill({response,json:body});
  });
  await page.goto(new URL('?view=roguelike',service.url).href);
  await page.locator('#modules[data-rogue-offline]').waitFor();
  await page.locator('#overview-global, #global-map-panel').evaluateAll(panels => {
    for (const panel of panels) panel.open = true;
  });
  for (const name of ['simulator','deploy']) {
    assert.equal(await page.locator(`[data-${name}-follow]`).isChecked(),true);
  }
  assert.match(await page.evaluate(async () => {
    const {createStagePlayback} = await import('/features/stage-simulator/original/entry.mjs');
    try { await createStagePlayback(document.createElement('div'),{config:{previewOnly:true}}); }
    catch (error) { return error.message; }
  }),/仅提供地图和敌人预告/);

  const cases = [...Array.from({length:6},(_,index) => [index + 1,null,'normal']),
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-4_r2','normal'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-4_r2','elite'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_5-8_r1','normal',false,true],
    [6,null,'elite',true]];
  for (const [theme,replacement,variant,unavailable,partial] of cases) {
    rejectElite = Boolean(unavailable);
    const topicId = `rogue_${theme}`;
    const response = await page.request.get(new URL(`/api/resources/roguelike-catalog?topic=${topicId}`,service.url).href);
    assert.equal(response.ok(),true);
    const catalog = await response.json();
    const battle = Object.entries(catalog.stages).find(([id,stage]) => unavailable ? id === 'ro6_n_1_2' : replacement
      ? id === (partial ? 'ro4_n_5_8' : 'ro4_n_1_4') : id.startsWith(`ro${theme}_n_1_`) && stage.variant === 'normal');
    assert.ok(battle,`a first-floor battle exists for ${topicId}`);
    const [stageId,stage] = battle;
    const run = {
      runId:`first-node-${topicId}-${replacement || 'base'}-${variant}`,topicId,difficulty:0,floor:1,
      meta:{captureSource:'pc',collectionState:'current',policyGeneration:0,
        sessionId:'first-node-session',sessionOrigin:'first-node-test'},
      selectedNode:{nodeId:'0',zoneId:'zone_1',depth:0,index:0,floor:1,name:stage.name,
        battle:{stageId,stageName:stage.name,levelId:replacement || stage.levelId,variant}},
    };
    service.command('roguelike-replay ' + JSON.stringify(run));
    await page.waitForFunction(expected => document.querySelector('[data-rogue="selected"]')?.textContent === expected,stage.name);
    await page.waitForFunction(expected => {
      const simulator = document.querySelector('[data-simulator-stage]');
      const deployment = document.querySelector('[data-deploy-stage]');
      return simulator?.value.includes(expected) && deployment?.value.includes(expected);
    },stage.name);
    const board = page.locator('[data-deploy-board]');
    await board.scrollIntoViewIfNeeded();
    await board.locator('[data-cell][data-key]').first().waitFor();
    assert.equal(await board.getByRole('img',{name:'空棋盘，暂无地图数据'}).count(),0);
    const key = await page.locator('#stage-simulator').getAttribute('data-node-target');
    assert.ok(key?.includes(run.runId),`${topicId} follows the current run`);
    assert.ok(key.includes(replacement || stage.levelId));
    const simulation = page.locator('[data-simulator-viewport]');
    await simulation.scrollIntoViewIfNeeded();
    await simulation.locator('canvas').first().waitFor();
    await page.waitForFunction(() => {
      const panel = document.querySelector('#stage-simulator');
      return !panel.querySelector('[data-simulator-play]').disabled ||
        Boolean(panel.querySelector('[data-simulator-static-map]')?.shadowRoot?.querySelector('[data-cell][data-key]'));
    });
    const enemies = page.locator('#enemy-preview-side');
    await enemies.scrollIntoViewIfNeeded();
    if (unavailable) {
      try {
        await enemies.getByText('暂无法生成此关卡的敌人预告',{exact:true}).waitFor({timeout:8000});
      } catch (error) {
        t.diagnostic(JSON.stringify({stageRequests,diagnostics,preview:await enemies.innerText()}));
        throw error;
      }
      assert.equal(await enemies.locator('tbody td[data-column-key="hp"]').count(),0);
      continue;
    }
    try {
      await enemies.locator('tbody tr:has(td[data-column-key="hp"])').first().waitFor({timeout:10000});
    } catch (error) {
      t.diagnostic(JSON.stringify({topicId,replacement,variant,diagnostics,preview:await enemies.innerText()}));
      throw error;
    }
    assert.ok(await enemies.locator('tbody td[data-column-key="hp"]').count() > 0);
    if (partial) await enemies.getByText('部分敌人缺少可核验的数值资料',{exact:true}).waitFor();
    t.diagnostic(`${topicId}: ${stageId} ${replacement || 'base'} ${variant} loaded with enemy preview`);
  }
  assert.deepEqual(errors,[]);
});
