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
  await page.addInitScript(() => {
    if (location.pathname !== '/') return;
    sessionStorage.setItem('breeze.announcement.startup-handled','1');
    const open = window.open.bind(window);
    const children = new Map();
    window.open = (...args) => {
      const child = open(...args);
      const key = new URL(args[0],location.href).searchParams.get('key');
      if (child && key) children.set(key,child);
      return child;
    };
    window.breezeDesktop = {
      async dataTools(action) {
        if (action === 'status') return {version:'4.0.0'};
        if (action === 'notes') return '';
        return {};
      },
      async floatingNote(action,{token}) {
        if (action === 'dispose') {
          children.get(token)?.close();
          children.delete(token);
        }
        return true;
      },
      onFloatingNoteState() {return () => {};},
    };
  });
  const errors = [];
  const diagnostics = [];
  page.on('pageerror',error => errors.push(error.message));
  page.on('request',request => {
    if (new URL(request.url()).pathname === '/api/diagnostics/event') diagnostics.push(request.postDataJSON());
  });
  let rejectElite = false;
  const stageRequests = [];
  const missingExact = 'review_missing_detail.json:0';
  const livePath = 'obt/roguelike/ro4/levelreplacers/level_rogue4_1-2_r2';
  const liveStageId = 'ro4_e_1_2';
  let missingExactRequests = 0;
  await page.route('**/api/stage-simulator/stage?*', async route => {
    if (new URL(route.request().url()).searchParams.get('id') === missingExact) {
      missingExactRequests++;
      await route.fulfill({status:404,json:{error:'关卡配置不存在'}});
      return;
    }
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

  const cases = [...Array.from({length:6},(_,index) => [index + 1,null,'normal',false,false,undefined,
    ({4:'level_rogue4_1-1.json:0',5:'level_rogue5_1-1.json:0'})[index + 1]]),
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-4_r2','normal',false,false,undefined,'level_rogue4_1-4.json:0'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-4_r2','elite',false,false,undefined,'level_rogue4_1-4.json:0'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_5-8_r1','normal',false,true,undefined,'level_rogue4_5-8.json:0'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-2_r1','normal',false,false,'ro4_n_1_2','level_rogue4_1-2.json:0'],
    [4,'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-2_r2','elite',false,false,'ro4_n_1_2','level_rogue4_1-2.json:0'],
    [5,'Obt/Roguelike/RO5/DLC1/level_rogue5_1-1_dlc1','normal',false,false,'ro5_n_1_1','level_rogue5_1-1.json:0'],
    [6,'Obt/Roguelike/RO6/DLC1/level_rogue6_3-4_dlc1','elite',false,false,'ro6_e_3_4_dlc1','level_rogue6_3-4.json:0'],
    [4,'Obt/Roguelike/RO4/level_rogue4_b-4-c','normal',false,false,'ro4_b_4_c','level_rogue4_b-4.json:0'],
    [4,'Obt/Roguelike/RO4/level_rogue4_b-4-d','normal',false,false,'ro4_b_4_d','level_rogue4_b-4-b.json:0'],
    [4,'Obt/Roguelike/RO4/level_rogue4_b-5-c','normal',false,false,'ro4_b_5_c','level_rogue4_b-5.json:0'],
    [4,'Obt/Roguelike/RO4/level_rogue4_b-5-d','normal',false,true,'ro4_b_5_d','level_rogue4_b-5-b.json:0'],
    [6,null,'elite',true]];
  for (const [theme,replacement,variant,unavailable,partial,stageOverride,baseSelection] of cases) {
    rejectElite = Boolean(unavailable);
    const topicId = `rogue_${theme}`;
    const response = await page.request.get(new URL(`/api/resources/roguelike-catalog?topic=${topicId}`,service.url).href);
    assert.equal(response.ok(),true);
    const catalog = await response.json();
    const exactId = stageOverride ?? (unavailable ? 'ro6_n_1_2' : replacement && (partial ? 'ro4_n_5_8' : 'ro4_n_1_4'));
    const battle = Object.entries(catalog.stages).find(([id,stage]) => exactId
      ? id === exactId : id.startsWith(`ro${theme}_n_1_`) && stage.variant === 'normal');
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
    await page.waitForFunction(({runId, levelId}) => {
      const key = document.querySelector('#stage-simulator')?.dataset.nodeTarget;
      return key?.includes(runId) && key.includes(levelId);
    }, {runId:run.runId,levelId:replacement || stage.levelId});
    const simulation = page.locator('[data-simulator-viewport]');
    await simulation.scrollIntoViewIfNeeded();
    await simulation.locator('canvas').first().waitFor();
    await page.waitForFunction(() => {
      const panel = document.querySelector('#stage-simulator');
      return !panel.querySelector('[data-simulator-play]').disabled ||
        Boolean(panel.querySelector('[data-simulator-static-map]')?.shadowRoot?.querySelector('[data-cell][data-key]'));
    });
    const notice = page.locator('[data-simulator-base-notice]');
    if (baseSelection) {
      assert.equal(await notice.isVisible(),true);
      assert.ok((await notice.textContent()).includes(baseSelection.split('.json:')[0]));
      assert.match(await notice.textContent(),/未应用本局条件/);
      assert.equal(await page.locator('#stage-simulator [data-stage-picker]').getAttribute('data-stage-selection'),baseSelection);
      assert.equal(await page.locator('[data-simulator-play]').isEnabled(),true);
      assert.equal(await page.locator('[data-simulator-variant]').inputValue(),variant);
      assert.equal(await page.locator('[data-simulator-status]').textContent(),'');
      if (stageOverride === 'ro4_n_1_2' && variant === 'normal') {
        await page.locator('[data-simulator-play]').click();
        await page.waitForFunction(() => /^0:0[1-9] \/ /.test(document.querySelector('[data-simulator-clock]').textContent));
        assert.equal(await notice.isVisible(),true);
        await page.locator('[data-simulator-play]').click();
      }
    } else {
      assert.equal(await notice.isVisible(),false);
    }
    const enemies = page.locator('#enemy-preview-side');
    await enemies.scrollIntoViewIfNeeded();
    if (unavailable) {
      assert.equal(await page.locator('[data-simulator-play]').isDisabled(),true);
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
  rejectElite = false;
  await page.route('**/api/stage-simulator/stages', async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.stages = body.stages.filter(stage =>
      stage.id !== liveStageId || stage.levelPath?.toLowerCase() !== livePath);
    body.stages.push({file:'review_missing_detail.json',row:0,id:liveStageId,levelPath:livePath,name:'公害'});
    await route.fulfill({response,json:body});
  });
  await page.reload({waitUntil:'domcontentloaded'});
  await page.locator('#modules[data-rogue-offline]').waitFor();
  await page.locator('#overview-global, #global-map-panel').evaluateAll(panels => {
    for (const panel of panels) panel.open = true;
  });
  const stamp = {captureSource:'pc',collectionState:'current',policyGeneration:0,sessionId:'replacement-live',sourceFrame:30};
  const liveStage = {name:'公害',stageId:'ro4_e_1_2',levelId:'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_1-2_r2'};
  service.command('soak-replay ' + JSON.stringify({captureEngines:{source:'pc',general_enabled:true},
    stage:{meta:stamp,stage:liveStage,squad:[]},
    stage_global:{meta:stamp,identity:{levelId:liveStage.levelId,stageName:liveStage.name},runtime:{state:'PLAYING'}},
    stage_enemy_preview:{meta:stamp,levelId:liveStage.levelId,context:{variant:'elite'},routes:[]},
  }));
  try {
    await page.waitForFunction(() =>
      document.querySelector('#stage-simulator [data-stage-picker]').dataset.stageSelection === 'level_rogue4_1-2.json:0' &&
      !document.querySelector('[data-simulator-play]').disabled,undefined,{timeout:8000});
  } catch (error) {
    t.diagnostic(JSON.stringify({stageRequests:stageRequests.slice(-6),ui:await page.evaluate(()=>({
      status:document.querySelector('[data-simulator-status]').textContent,
      selection:document.querySelector('#stage-simulator [data-stage-picker]').dataset.stageSelection,
      nodeTarget:document.querySelector('#stage-simulator').dataset.nodeTarget,
      offline:document.querySelector('#modules').hasAttribute('data-rogue-offline'),
    }))}));
    throw error;
  }
  assert.equal(await page.locator('[data-simulator-variant]').inputValue(),'elite');
  assert.equal(await page.locator('[data-simulator-status]').textContent(),'');
  assert.match(await page.locator('[data-simulator-base-notice]').textContent(),/level_rogue4_1-2/);
  assert.equal(missingExactRequests,1);
  const popupReady = page.waitForEvent('popup');
  const grip = '#overview-global > summary > .floating-note-grip';
  await page.locator(grip).press('Enter');
  const popup = await popupReady;
  await popup.locator('#overview-global > summary > strong').click();
  await page.evaluate(() => {
    Object.defineProperty(document,'hidden',{configurable:true,value:true});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await popup.locator('[data-simulator-play]').click();
  await popup.waitForFunction(() => /^0:0[1-9] \/ /.test(document.querySelector('[data-simulator-clock]').textContent));
  const popupClosed = popup.waitForEvent('close');
  await popup.locator(grip).dblclick().catch(error => {
    if (!popup.isClosed()) throw error;
  });
  await popupClosed;
  await page.evaluate(() => {
    delete document.hidden;
    document.dispatchEvent(new Event('visibilitychange'));
  });
  assert.equal(await page.locator('[data-simulator-play]').textContent(),'播放');
  assert.deepEqual(errors,[]);
});
