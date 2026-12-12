const assert = require('node:assert/strict');
const {createServer} = require('node:net');
const path = require('node:path');
const {test} = require('node:test');
const {_electron:electron} = require('playwright-core');
const {createScratch} = require('./scratch.cjs');

function injectFixtures() {
  const targets = new Set(['captureEngines','stage','stage_global','stage_map','stage_units','stage_enemy_preview','clock','roguelike',
    'enemies','characters','deploy','rng']);
  const streams = new Map();
  const property = Object.getOwnPropertyDescriptor(EventSource.prototype, 'onmessage');
  let sequence = 1000;
  Object.defineProperty(EventSource.prototype, 'onmessage', {...property, set(handler) {
    const channel = new URL(this.url).pathname.split('/').at(-1);
    streams.set(channel,{source:this,handler});
    property.set.call(this,function(event) {
      if (window.fixtureActive && targets.has(JSON.parse(event.data)?.topic)) return;
      handler.call(this,event);
    });
  }});
  window.sendRogueFixture = (topic, data) => {
    window.fixtureActive = true;
    const channel = topic === 'clock' ? 'clock' : 'modules';
    const {source,handler} = streams.get(channel);
    handler.call(source,new MessageEvent('message',{data:JSON.stringify({
      streamId:`offline-test:${channel}`, sequence:++sequence, topic, data,
    })}));
  };
  window.fixtureStreamsReady = () => ['modules','clock'].every(channel => streams.get(channel)?.source.readyState === EventSource.OPEN);
}

test('roguelike followers restore separate drafts and render a run-owned 3-column formation', {timeout:240000}, async t => {
  const {directory:scratch,remove} = await createScratch('roguelike-follow-');
  t.after(remove);
  const listener = createServer();
  await new Promise((resolve,reject) => listener.once('error',reject).listen(0,'127.0.0.1',resolve));
  const {port} = listener.address();
  await new Promise(resolve => listener.close(resolve));
  const desktop = path.resolve(__dirname,'..');
  const origin = `http://127.0.0.1:${port}`;
  const app = await electron.launch({cwd:desktop,args:[desktop,`--user-data-dir=${path.join(scratch,'profile')}`,
    '--use-angle=swiftshader','--enable-unsafe-swiftshader'],
    env:{...process.env,BREEZE_BACKEND_URL:'',BREEZE_PORT:String(port),BREEZE_PORTABLE_ROOT:scratch,
      BREEZE_DATA_ROOT:path.join(scratch,'data'),BREEZE_SETTINGS_FILE:path.join(scratch,'settings.ini')}});
  try {
    const page = await app.firstWindow();
    const errors = [];
    page.on('pageerror',error => errors.push(error.message));
    await page.addInitScript(injectFixtures);
    // Exercise the live 1×2 board fallback even when the offline pack includes this stage.
    await page.route('**/api/deployment/stages*', async route => {
      const response = await route.fetch();
      const listing = await response.json();
      listing.stages = listing.stages.filter(stage =>
        stage.path.toLowerCase() !== 'obt/roguelike/ro6/level_rogue6_4-9');
      await route.fulfill({response,json:listing});
    });
    await page.route('**/api/ui/workbench-toggles', async route => {
      if (route.request().method() !== 'GET') return route.continue();
      const response = await route.fetch();
      return route.fulfill({response,json:{...await response.json(),showStartupAnnouncement:false}});
    });
    // The fixture supplies renderer-only live snapshots. Authority checks on
    // actual accepted snapshots are tested by the loopback Python API tests.
    let conditionDocument = null, conditionRevision = 0, migrationComplete = false;
    const previewConditions = {document:null,revision:0,writes:[]};
    const groupedEffects = {document:null,revision:0,writes:[]};
    await page.route('**/api/workspaces/roguelike', async route => {
      const {op,scope,data,revision} = route.request().postDataJSON();
      const previewRun = {'fixture-preview-run':previewConditions,'fixture-effect-run':groupedEffects}[scope.storageId];
      if (previewRun) {
        if (op === 'write') {
          assert.equal(revision,previewRun.revision);
          previewRun.revision++;
          const nodes = {...previewRun.document?.nodes};
          if (data.nodeKey) nodes[data.nodeKey] = data.node;
          previewRun.document = {version:1,run:data.run,nodes};
          previewRun.writes.push({scope,data});
        }
        await route.fulfill({json:{ok:true,data:previewRun.document,
          revision:previewRun.revision,migrationComplete:true}});
        return;
      }
      assert.equal(scope.storageId,'fixture-condition-run');
      if (op === 'migrate') {
        migrationComplete = true;
        conditionDocument = data;
      } else if (op === 'write') {
        assert.equal(revision,conditionRevision);
        conditionRevision += 1;
        const nodes = {...conditionDocument?.nodes};
        if (data.nodeKey) nodes[data.nodeKey] = data.node;
        conditionDocument = {version:1,run:data.run,nodes};
      }
      await route.fulfill({json:{ok:true,data:conditionDocument,revision:conditionRevision,migrationComplete}});
    });
    await page.goto(origin + '/?view=roguelike',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(() => window.fixtureStreamsReady());
    async function checkBattleModules(expectedRows) {
      const monitors = [
        ['enemies','#enemy-table','[data-action="enemy-columns"]'],
        ['characters','#character-table','#show-tokens'],
        ['deploy','#deploy-table','#stage-facts'],
        ['rng','#rng-imp-predictions','#rng-count'],
      ];
      for (const [name,table,control] of monitors) {
        const panel = page.locator('#page-roguelike #overview-' + name);
        if (!await panel.evaluate(el => el.open)) await panel.locator(':scope > summary').click();
        await panel.locator(control).waitFor();
        await panel.locator(table + ' thead th').first().waitFor();
        await page.waitForFunction(([id,count]) => document.querySelector(id).tBodies[0].rows.length === count,
          [table,expectedRows]);
      }
    }
    await page.locator('#modules[data-rogue-offline]').waitFor();
    await checkBattleModules(0);
    const generation = await page.evaluate(() => fetch('/api/policy').then(response => response.json()).then(data => data.generation));
    const send = (topic,data) => page.evaluate(([topic,data]) => window.sendRogueFixture(topic,data),[topic,data]);
    await page.locator('#overview-global, #global-map-panel').evaluateAll(groups => groups.forEach(group => {group.open = true;}));
    const waveDetail = page.locator('#global-wave-detail');
    await waveDetail.locator('..').evaluate(panel => {panel.open = true;});
    await page.locator('#global-wave-panel').evaluate(panel => {panel.open = true;});
    async function checkEmptyGlobal() {
      for (const id of ['global-time','global-frame','global-real-time','global-facts','global-counters','global-wave-table','global-wave-detail']) {
        await page.locator('#' + id).waitFor({state:'visible'});
      }
      await page.waitForFunction(() => {
        const text = id => document.getElementById(id).textContent;
        const values = [...document.querySelectorAll('#global-facts strong, #global-counters strong, #global-meta .meta-frame')];
        return document.querySelector('#global-counters strong') && values.every(el => el.textContent === '—') &&
          text('global-time') === '—' && text('global-real-time') === '—' && text('global-frame') === '逻辑帧 —' &&
          text('global-wave-status') === '—' && !document.querySelector('#global-wave-table tbody tr');
      });
      assert.equal(await waveDetail.textContent(),'当前没有可显示的波次数据。');
    }
    await checkEmptyGlobal();
    const simulator = name => page.locator(`[data-simulator-${name}]`);
    const deploy = name => page.locator(`[data-deploy-${name}]`);
    const bothExist = [simulator('follow'),deploy('follow')];
    await bothExist[0].waitFor();
    for (const control of bothExist) assert.equal(await control.isChecked(),true);
    const emptyBoard = {name:'空棋盘，暂无地图数据'};
    const globalBoard = page.locator('#global-perspective-map');
    await globalBoard.scrollIntoViewIfNeeded();
    await globalBoard.getByRole('img',emptyBoard).waitFor();
    await deploy('board').scrollIntoViewIfNeeded();
    await deploy('board').getByRole('img',emptyBoard).waitFor();
    assert.equal(await deploy('board').getByRole('button').count(),0);
    const preview = page.locator('#enemy-preview-side');
    const enemyHeader = preview.locator('thead th[data-stat-key="enemy"]');
    await enemyHeader.waitFor({state:'visible'});
    assert.match(await enemyHeader.textContent(),/^敌人/);
    assert.equal(await preview.getByRole('combobox',{name:'路线'}).isDisabled(),true);
    assert.equal(await preview.locator('tbody tr').count(),0);
    assert.equal(await preview.getByText('等待当前战局的敌人预设',{exact:true}).count(),0);
    await simulator('viewport').waitFor({state:'visible'});
    assert.equal(await simulator('clock').textContent(),'— / —');
    assert.equal(await simulator('play').isDisabled(),true);
    assert.equal(await deploy('squad').textContent(),'');

    const previewRun = {
      meta:{captureSource:'pc',policyGeneration:generation,collectionState:'current',sessionOrigin:'offline-follow-test'},
      runId:'node-follow-fixture',topicId:'rogue_4',floor:3,difficulty:15,areaName:'烟尘末路',
      currentNode:{name:'安全的角落',description:'刚刚到达的节点。',x:2,y:0,zoneId:'zone_3'},
      selectedNode:{name:'信号灯',typeLabel:'紧急作战',description:'已确认的事件战。',depth:3,index:0,
        zoneId:'zone_3',nodeId:'fixture-signal',entry:{costs:[{label:'构想',amount:1}]},
        effects:[{name:'紧急规则',description:'更强的敌人'}],battle:{stageId:'ro4_e_t_2',stageName:'信号灯',
          levelId:'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_t-2_r1',variant:'elite'}},
    };
    const followedPaths = [];
    page.on('request',request => {
      const url = new URL(request.url());
      if (url.pathname === '/api/deployment/stage') followedPaths.push(url.searchParams.get('id'));
    });
    await send('captureEngines',{source:'pc'});
    await send('roguelike',previewRun);
    await page.waitForFunction(() => document.querySelector('[data-rogue="selected"]')?.textContent === '信号灯');
    assert.equal(await page.locator('[data-rogue="current-node-description"]').textContent(),'刚刚到达的节点。');
    assert.match(await page.locator('[data-rogue="selected-entry"]').textContent(),/构想 −1/);
    assert.match(await page.locator('[data-rogue="selected-effects"]').textContent(),/更强的敌人/);
    await simulator('viewport').scrollIntoViewIfNeeded();
    await page.waitForFunction(() => !document.querySelector('[data-simulator-play]').disabled);
    const stageMap = page.locator('#global-perspective-map');
    await stageMap.locator('[data-cell][data-key="tile_start"]').first().waitFor({state:'attached'});
    assert.equal(await simulator('status').textContent(),'');
    await page.waitForFunction(() => document.querySelector('[data-deploy-stage]').value.includes('信号灯'));
    const fullReplacementPath = 'obt/roguelike/ro4/levelreplacers/level_rogue4_t-2_r1';
    assert.ok(followedPaths.some(key => key?.toLowerCase() === fullReplacementPath));
    await page.waitForFunction(() => /^[1-9]\d*\/[1-9]\d*$/.test(document.querySelector('[data-deploy-route-index]').value));
    assert.equal(await enemyHeader.isVisible(),true);
    assert.match(await simulator('base-notice').textContent(),/level_rogue4_t-2[）]/);
    await preview.locator('tbody td[data-column-key="hp"]').first().waitFor();
    await preview.getByText('家族强暴恫吓者',{exact:true}).first().waitFor();
    const requestsBeforeRepeatedSample = followedPaths.length;
    await send('roguelike',{...previewRun,meta:{...previewRun.meta,sourceFrame:10}});
    assert.equal(followedPaths.length,requestsBeforeRepeatedSample);
    await send('roguelike',{...previewRun,selectedNode:null});
    await page.locator('#global-map-retained').waitFor();
    assert.equal(await simulator('play').isDisabled(),false);
    assert.equal(await deploy('board').getByRole('img',emptyBoard).count(),0);
    assert.equal(await page.locator('[data-rogue="selected"]').textContent(),'');

    const matchingNode = {...previewRun.selectedNode, name:'趁火打劫',nodeId:'fixture-fire',battle:{
      stageId:'ro6_n_3_4',stageName:'趁火打劫',levelId:'Obt/Roguelike/RO6/level_rogue6_3-4',variant:'elite',
    }};
    const matchingRun = {...previewRun,runId:'standard-node-fixture',settingsRunId:'fixture-preview-run',
      topicId:'rogue_6',selectedNode:matchingNode,resources:{gold:10,actionPoints:6,scrapBox:9,scrapLimit:10},
      extraResources:[{key:'actionPoints',label:'行动力',iconId:'hud-action-points'},
        {key:'scrapBox',label:'零件箱',iconId:'hud-scrap-box',maxKey:'scrapLimit'}]};
    const outsideSettings = page.getByRole('dialog',{name:'条件设置',exact:true});
    const openOutsideSettings = () => preview.getByRole('button',{name:'条件设置',exact:true}).click();
    const outsideDifficulty = outsideSettings.getByRole('combobox',{name:'难度'});
    const outsideFloor = outsideSettings.getByRole('combobox',{name:'层数'});
    const outsideFollow = outsideSettings.getByRole('switch',{name:'跟随实况'});
    const outsideSave = outsideSettings.getByRole('button',{name:'保存到本次探索'});
    await send('roguelike',{...matchingRun,selectedNode:null});
    await openOutsideSettings();
    await outsideDifficulty.waitFor();
    assert.equal(await outsideFloor.count(),0);
    await outsideFollow.uncheck();
    await outsideDifficulty.selectOption('12');
    await outsideSave.click();
    await outsideSettings.waitFor({state:'hidden'});
    assert.equal(previewConditions.writes.at(-1).scope.editMode,'run');

    await send('roguelike',matchingRun);
    const bar = page.locator('[data-rogue="resources"]');
    const actionPoints = bar.locator('[data-resource="actionPoints"]');
    const scrapBox = bar.locator('[data-resource="scrapBox"]');
    await actionPoints.getByText('6',{exact:true}).waitFor();
    await scrapBox.getByText('9/10',{exact:true}).waitFor();
    await actionPoints.locator('img').evaluate(image => image.decode());
    await scrapBox.locator('img').evaluate(image => image.decode());
    await preview.locator('tbody tr').first().waitFor();
    await preview.locator('tbody .enemy-preview-portrait').first().evaluate(image => image.decode());
    await stageMap.locator('[data-cell][data-key="tile_start"]').first().waitFor({state:'attached'});
    await deploy('routes').evaluate(section => {section.open = true;});
    await deploy('route-list').getByRole('button',{name:/匪帮斧手头目/}).first().waitFor({state:'attached'});
    assert.equal(await deploy('route-list').getByRole('button',{name:/匪帮斧手 ×/}).count(),0);
    const firstHp = preview.locator('tbody td[data-column-key="hp"]').first();
    const oldHp = await firstHp.textContent();
    await openOutsideSettings();
    await outsideFloor.waitFor();
    assert.equal(await outsideFloor.locator('option:checked').textContent(),'第 3 层');
    assert.equal(await outsideSettings.locator('.drawer-header').innerText(),'条件设置\n×');
    assert.equal(await outsideSettings.locator('details').count(),0);
    assert.equal(await outsideSettings.locator('[data-condition-parameters] > label').evaluateAll(labels =>
      new Set(labels.map(label => label.getBoundingClientRect().top)).size),1);
    assert.equal(await outsideDifficulty.inputValue(),'12');
    assert.equal(await outsideSettings.getByRole('combobox',{name:'作战模式'}).count(),0);
    await outsideDifficulty.selectOption('3');
    await outsideFloor.selectOption('4');
    await send('roguelike',{...matchingRun,selectedNode:{...matchingNode,nodeId:'fixture-fire-rerolled'}});
    await page.waitForFunction(() => [...document.querySelectorAll('#roguelike-conditions-dialog select')]
      .some(select => select.parentElement.textContent.startsWith('层数') && select.value === '' && !select.disabled));
    await outsideFloor.waitFor();
    assert.equal(await outsideDifficulty.inputValue(),'3');
    assert.equal(await outsideFloor.inputValue(),'');
    await outsideFloor.selectOption('2');
    const simRelic = page.locator('#stage-simulator [data-simulator-option="shadvr"]');
    await simRelic.waitFor({state:'attached'});
    assert.equal(await simRelic.getAttribute('aria-pressed'),'false');
    const relicSearch = outsideSettings.getByRole('searchbox',{name:'搜索藏品'});
    await relicSearch.fill('谒日之祈');
    const relicCard = outsideSettings.getByRole('button',{name:'谒日之祈',exact:true});
    await relicCard.click();
    await relicCard.locator('img').evaluate(image => image.decode());
    const relicDetails = outsideSettings.getByRole('group',{name:'谒日之祈设置'});
    await relicDetails.getByRole('button',{name:'手动启用',exact:true}).click();
    assert.equal(await relicCard.getAttribute('data-relic-state'),'enabled');
    await outsideSettings.getByRole('button',{name:'已覆盖',exact:true}).click();
    assert.equal(await outsideSettings.locator('.condition-relic-card').count(),1);
    await outsideSave.click();
    await outsideSettings.waitFor({state:'hidden'});
    assert.equal(previewConditions.writes.at(-1).scope.editMode,'node');
    assert.match(previewConditions.writes.at(-1).data.nodeKey,/fixture-fire-rerolled/);
    assert.equal(previewConditions.document.run.difficulty,3);
    await page.waitForFunction(value => document.querySelector('#enemy-preview-side tbody td[data-column-key="hp"]')?.textContent !== value,oldHp);
    assert.notEqual(await firstHp.textContent(),oldHp);
    await page.locator('#stage-simulator [data-simulator-option="shadvr"][aria-pressed="true"]').waitFor({state:'attached'});
    await openOutsideSettings();
    await outsideFloor.waitFor();
    assert.equal(await outsideFloor.inputValue(),'2');
    await outsideSettings.getByRole('button',{name:'取消',exact:true}).click();
    for (const control of bothExist) await control.uncheck();
    assert.ok(await preview.locator('tbody tr').count() > 0,'上方预告独立于两个下方开关');
    await send('roguelike',{...matchingRun,selectedNode:null});
    await page.locator('#global-map-retained').waitFor();
    assert.ok(await preview.locator('tbody tr').count() > 0);
    assert.equal(await stageMap.getByRole('img',emptyBoard).count(),0);
    const phantom = {...matchingRun,topicId:'rogue_1',runId:'separate-effect-run',settingsRunId:'fixture-effect-run',
      selectedNode:{...matchingNode,name:'与虫为伴',nodeId:'fixture-phantom',battle:{stageId:'ro1_e_1_1',stageName:'与虫为伴',
        levelId:'Obt/Roguelike/RO1/level_rogue1_1-1',variant:'elite'}}};
    await send('roguelike',phantom);
    await page.locator('[data-rogue="selected"]').getByText('与虫为伴',{exact:true}).waitFor();
    await openOutsideSettings();
    const effectMode = outsideSettings.getByRole('combobox',{name:'主题效果'});
    await effectMode.waitFor();
    await outsideFollow.uncheck();
    await effectMode.selectOption('custom');
    await outsideSettings.getByRole('combobox',{name:'剧目'}).selectOption('rogue_1_capsule_8');
    await outsideSettings.getByRole('checkbox',{name:'敏感',exact:true}).check();
    await outsideSave.click();
    await outsideSettings.waitFor({state:'hidden'});
    assert.deepEqual(groupedEffects.writes.at(-1).data.node.effects,['rogue_1_capsule_8','variation_6']);
    await send('roguelike',{...matchingRun,selectedNode:null});
    await page.locator('#global-map-retained').waitFor();
    const stage = simulator('stage');
    const stageSelection = page.locator('#stage-simulator [data-stage-picker]');
    const stageId = 'level_rogue5_b-10.json:0';
    await stage.fill(stageId);
    await stage.press('Enter');
    await page.waitForFunction(() => !document.querySelector('[data-simulator-time]').disabled);
    await simulator('time').evaluate(el => {el.value='30';el.dispatchEvent(new Event('input',{bubbles:true}));});
    await deploy('stage').fill('ro5_b_10');
    await deploy('stage').press('Enter');
    await page.waitForFunction(() => document.querySelector('[data-deploy-status]').textContent.includes('离线部署预设'));
    await deploy('search').fill('能天使');
    await page.getByRole('button',{name:'加入编队 · 能天使',exact:true}).click();
    await deploy('squad').getByRole('button',{name:'能天使',exact:true}).click();
    await deploy('board').locator('[data-cell="2:2"]').press('Enter');
    const committedDraft = page.waitForResponse(response => {
      if (!response.url().endsWith('/api/workspaces/deployment') || !response.ok()) return false;
      const body = response.request().postDataJSON();
      return body?.op === 'write' && Boolean(body.data?.plan?.placements?.length);
    });
    await page.getByRole('button',{name:'朝右',exact:true}).click();
    await committedDraft;
    const readDraft = () => page.evaluate(async () => (await (await fetch('/api/workspaces/deployment',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'read'}),
    })).json()).data);
    const savedDraft = await readDraft();
    assert.ok(Object.values(savedDraft.plans).some(plan => plan.placements?.length));

    await simulator('follow').check();
    await page.locator('[data-simulator-viewport]:empty').waitFor({state:'visible'});
    assert.equal(await simulator('status').textContent(),'');
    assert.equal(await deploy('follow').isChecked(),false);
    assert.equal(await deploy('board').locator('[data-cell="2:2"] .live-unit').count(),1);

    const levelId = 'Obt/Roguelike/RO6/level_rogue6_4-9';
    const meta = (sessionId,frame,sessionOrdinal) => ({captureSource:'pc',sessionId,
      sourceFrame:frame,sessionOrdinal,sessionOrigin:'offline-follow-test',policyGeneration:generation,collectionState:'current'});
    const first = meta('offline-tested-1',18,1);
    const scope = {generation, sourceFrame:18, collectionState:'current'};
    const angel = {id:'ally-fixture',kind:'operator',name:'能天使',grid:{col:0,row:0},direction:1};
    await send('captureEngines',{source:'pc'});
    await send('stage',{meta:first,stage:{levelId,stageId:'ro6_n_4_9',name:'安魂节起义'},squad:[{charId:'char_103_angel@fixture',skillIndex:2,level:60,phase:2}]});
    await send('clock',{meta:first,clockSource:'pc',connected:true,gameTime:91,fixedFrame:18,realPlayTime:12});
    const globalMeta = {...first};
    delete globalMeta.captureSource;
    const global = {meta:globalMeta, identity:{stageName:'安魂节起义'},runtime:{state:'PLAYING',totalEnemies:12,killedEnemies:0},
      waves:{nextEnemies:[{enemyId:'enemy_wave_fixture',count:3}]},
      fieldStates:Object.fromEntries(['stageName','state','totalEnemies','killedEnemies','nextWaveEnemies'].map(key=>['stage_global.'+key,scope]))};
    await send('stage_global',global);
    await page.locator('#global-facts').getByText('安魂节起义',{exact:true}).waitFor();
    await page.locator('#global-counters').getByText('12',{exact:true}).waitFor();
    await page.locator('#global-counters').getByText('0',{exact:true}).waitFor();
    await page.locator('#global-time').getByText('01:31.00',{exact:true}).waitFor();
    await page.locator('#global-real-time').getByText('00:12.00',{exact:true}).waitFor();
    await page.locator('#global-wave-table').getByText('enemy_wave_fixture',{exact:true}).waitFor();
    await send('stage_map',{meta:first,map:{rows:1,cols:2,revision:'fixture',
      tiles:[[{tileKey:'tile_floor',buildableType:'RANGED'},{tileKey:'tile_end'}]]},
      fieldStates:{'stage_global.map':{...scope,collectionState:'static'}}});
    await send('stage_units',{meta:first,allyLayout:[angel],enemyLayout:[],
      fieldStates:{'stage_global.allyLayout':scope,'stage_global.enemyLayout':scope}});
    await simulator('viewport').getByRole('img',{name:'安魂节起义'}).waitFor();
    await send('enemies',{meta:first,items:[{id:'enemy-a',name:'样本敌人甲'}]});
    await send('characters',{meta:{...first,latestKnownFrame:19},items:[{id:'ally-a',name:'能天使',kind:'operator'}]});
    await send('deploy',{meta:first,events:[{op:0,charName:'能天使',frame:18}]});
    await send('rng',{meta:first,by_role:{imp:{predictions:[{n:1,raw:42,frac:0.1}]}}});
    await checkBattleModules(1);
    const characterMonitor = page.locator('#overview-characters');
    const characterMeta = characterMonitor.locator('#character-meta');
    assert.equal(await characterMonitor.locator('#character-status, .meta-status').count(),0);
    assert.equal(await characterMeta.locator('[aria-label="来源帧"]').textContent(),'18');
    assert.equal(await characterMeta.locator('[aria-label="最近已知帧"]').textContent(),'19');
    await page.waitForFunction(() => !document.querySelector('[data-simulator-play]').disabled);
    assert.equal(await stageSelection.getAttribute('data-stage-selection'),'level_rogue6_4-9.json:0');
    const themeRules = await page.evaluate(async () => {
      const engine = await import('/features/stage-simulator/original/entry.mjs');
      const {stages} = await fetch('/api/stage-simulator/stages').then(response => response.json());
      const examples = [
        ['剧目',{effects:['rogue_1_capsule_21']},'hp',2],
        ['委托',{effects:['mizuki_mission']},'hp',1.3],
        ['深埋迷境',{effects:['sami_portal']},'def',800],
        ['年代',{difficultyMode:'deepseek'},'hp',2],
        ['岁时',{configured:true},'hp',.8],
        ['区域效果',{effects:['rogue_6_variation_7'],gold:20},'hp',1.2],
      ];
      return Promise.all(examples.map(async ([group,overrides,stat,expected],i) => {
        const topic = i+1;
        const option = engine.getConditionOptions(`rogue_${topic}`);
        const listed = stages.find(item => item.file.startsWith(`level_rogue${topic}_1-`) && item.row === 0);
        if (!listed) throw new Error(`缺少主题 ${topic} 的回放关卡`);
        const stage = await fetch(`/api/stage-simulator/stage?id=${encodeURIComponent(`${listed.file}:${listed.row}`)}`)
          .then(response => response.json());
        const inputs = {variant:'normal',floor:3,difficulty:0,configured:topic !== 5};
        const before = await engine.calculateConditionPreview(stage,inputs);
        const after = await engine.calculateConditionPreview(stage,{...inputs,...overrides});
        const value = new Map(before.rows.map(row => [row.key,row.base[stat]]));
        const changed = after.rows.some(row => {
          const previous = value.get(row.key);
          const target = stat === 'def' ? previous + expected : previous * expected;
          return Number.isFinite(previous) && previous !== row.base[stat] && Math.abs(row.base[stat] - target) <= 2;
        });
        return {topic,group,found:option.groups[group] > 0,changed};
      }));
    });
    for (const rule of themeRules) assert.ok(rule.found && rule.changed,JSON.stringify(rule));
    const tomimiCandidates = preview.locator('tbody tr[data-condition="分支待确定"]');
    await tomimiCandidates.first().waitFor();
    assert.ok((await tomimiCandidates.locator('td[data-column-key="hp"]').allTextContents()).some(value => /\d/.test(value)));
    assert.equal(await preview.getByText(/^Tomimi 配置参考/).count(),0);
    assert.equal(await simulator('status').isVisible(),false);
    const runConditions = {meta:first,runId:'condition-run',settingsRunId:'fixture-condition-run',topicId:'rogue_6',
      runNumber:'1795777868', difficulty:0,floor:4,areaName:'样本区域',currentNode:{name:'坐标 (1, 2)'},
      selectedNode:{name:'样本节点',depth:1,index:3,renderType:1,description:'节点说明样本'},items:[],resources:{gold:25}};
    await send('roguelike',runConditions);
    const nodePanel = page.locator('[data-rogue="node-section"]');
    await nodePanel.getByText('节点说明样本',{exact:true}).waitFor();
    assert.equal(await page.locator('[data-rogue="run-number"]').textContent(),'1795777868');
    assert.equal(await page.locator('.rogue-run-number dt').textContent(),'标识号');
    assert.equal(await nodePanel.locator('[data-rogue="area"]').textContent(),'样本区域');
    assert.equal(await nodePanel.locator('[data-rogue="selected-position"]').textContent(),'坐标 (1, 3)');
    const settingsButton = preview.getByRole('button',{name:'条件设置',exact:true});
    const settings = page.getByRole('dialog',{name:'条件设置',exact:true});
    await settingsButton.click();
    const followConditions = settings.getByRole('switch',{name:'跟随实况'});
    const grade = settings.getByRole('combobox',{name:'难度'});
    const operation = settings.getByRole('combobox',{name:'作战模式'});
    const apply = settings.getByRole('button',{name:'保存到本次探索'});
    await grade.waitFor();
    assert.equal(await followConditions.isChecked(),true);
    assert.equal(await grade.isDisabled(),true);
    await followConditions.uncheck();
    await grade.selectOption({value:'0'});
    await operation.selectOption('elite');
    const beforeConditions = await preview.locator('tbody td[data-column-key="hp"]').allTextContents();
    await apply.click();
    await settings.waitFor({state:'hidden'});
    await preview.getByRole('button',{name:'条件预览',exact:true}).waitFor();
    assert.equal(await simulator('variant').inputValue(),'elite');
    assert.notDeepEqual(await preview.locator('tbody td[data-column-key="hp"]').allTextContents(),beforeConditions);
    assert.equal(conditionDocument.run.difficulty,0);
    await settingsButton.click();
    await operation.waitFor();
    assert.equal(await operation.inputValue(),'elite');
    await followConditions.check();
    await apply.click();
    await settings.waitFor({state:'hidden'});
    assert.equal(await simulator('variant').inputValue(),'normal');
    const following = conditionDocument;
    assert.equal(following.run.follow,true);
    assert.equal(Object.values(following.nodes)[0].variant,'elite');
    await settingsButton.click();
    await operation.waitFor();
    await followConditions.uncheck();
    assert.equal(await operation.inputValue(),'elite');
    await apply.click();
    await settings.waitFor({state:'hidden'});
    assert.equal(await simulator('variant').inputValue(),'elite');
    await send('roguelike',{...runConditions,currentNode:{name:'坐标 (2, 2)'}});
    await page.waitForFunction(() => document.querySelector('[data-simulator-variant]').value === 'normal');
    await settingsButton.click();
    await operation.waitFor();
    assert.equal(await operation.inputValue(),'');
    assert.equal(await grade.inputValue(),'0');
    await settings.getByRole('button',{name:'取消',exact:true}).click();
    await send('roguelike',{...runConditions,runId:'condition-run-reattached'});
    await page.waitForFunction(() => document.querySelector('[data-simulator-variant]').value === 'elite');
    await settingsButton.click();
    await operation.waitFor();
    assert.equal(await operation.inputValue(),'elite');
    await settings.getByRole('button',{name:'清除覆盖'}).click();
    await settings.waitFor({state:'hidden'});
    await simulator('play').click();
    await simulator('play').getByText('暂停').waitFor();
    await simulator('play').click();

    await deploy('follow').check();
    await deploy('count').getByText('实况 1 人',{exact:true}).waitFor();
    assert.equal(await deploy('status').isVisible(),false);
    await deploy('squad').getByRole('button',{name:'能天使',exact:true}).locator('img').waitFor();
    await stageMap.getByRole('switch',{name:'实时渲染'}).check();
    await stageMap.locator('.live-unit.ally[data-unit-cell="0:0"], [data-cell="0:0"] .live-unit.ally').waitFor();
    await page.waitForFunction(() => document.querySelector('[data-deploy-stage]').value.includes('安魂节起义'));
    const plannedMap = deploy('board');
    assert.equal(await plannedMap.locator('.live-unit[title^="能天使"]').count(),0);
    await deploy('squad').getByRole('button',{name:'能天使',exact:true}).click();
    await plannedMap.locator('[data-cell="0:0"][data-key="tile_floor"]').press('Enter');
    await page.getByRole('button',{name:'朝右',exact:true}).click();
    const plannedAngel = plannedMap.locator('[data-cell="0:0"] .live-unit[title^="能天使"]');
    await plannedAngel.waitFor();
    const followedStage = await deploy('stage').inputValue();
    assert.match(await page.getByRole('combobox',{name:'搜索模拟关卡'}).inputValue(),/安魂节起义/);
    const deployToggle = page.getByRole('button',{name:'部署关卡列表'});
    await deployToggle.click();
    const followedOptionLabel = await page.getByRole('listbox',{name:'匹配的部署关卡'})
      .getByRole('option',{selected:true}).textContent();
    assert.equal(followedOptionLabel,followedStage);
    for (const control of bothExist) assert.equal(await control.isChecked(),true);
    const mapGap = await page.locator('#deployment-planner').evaluate(panel =>
      panel.querySelector('.deploy-map-wrap').getBoundingClientRect().top -
      panel.querySelector('.deploy-stage-toolbar').getBoundingClientRect().bottom);
    assert.equal(Math.round(mapGap),8);
    await deployToggle.click();
    assert.equal(await deploy('stage').inputValue(),followedStage);
    assert.ok(await deploy('search').isVisible());
    assert.equal(await deploy('route-mode').count(),1);
    await send('stage_units',{meta:first,allyLayout:[{...angel,grid:{row:0,col:1},direction:3}],enemyLayout:[],
      fieldStates:{'stage_global.allyLayout':scope,'stage_global.enemyLayout':scope}});
    await stageMap.locator('.live-unit.ally[data-unit-cell="0:1"], [data-cell="0:1"] .live-unit.ally').waitFor();
    assert.equal(await stageMap.locator('.live-unit.ally[data-unit-cell="0:0"], [data-cell="0:0"] .live-unit.ally').count(),0);
    assert.equal(await plannedAngel.getAttribute('title'),'能天使 · 右');
    assert.equal(await plannedMap.locator('.live-unit[title^="能天使"]').count(),1);
    await send('stage_enemy_preview',{meta:first,levelId,enemies:[{key:'enemy_fixture',name:'样本敌人',stats:{hp:1000}}],
      routes:[{id:'normal:0',points:[{row:0,col:0},{row:0,col:1}]}],actions:[]});
    const enemy = page.locator('#enemy-preview-side').getByText('样本敌人',{exact:true});
    await enemy.first().waitFor();
    assert.equal(await tomimiCandidates.count(),0);

    const roster = [1,2,3,4].map((id,index) => ({id,phase:2,level:70 + id,recruitType:id === 4 ? 4 : 0,
      characterId:['char_002_amiya','char_103_angel','char_248_mgllan','char_010_chen'][index],defaultSkillIndex:0}));
    roster.push({id:5,phase:0,level:30,characterId:'char_4091_ulika',defaultSkillIndex:0});
    const formation = [2,1,4].map(id => ({id,skillIndex:2,skillCount:3}));
    const panels = page.locator('[data-rogue="formation"], [data-rogue="operators"]');
    await panels.evaluateAll(groups => groups.forEach(group => {group.open = true;}));
    await send('roguelike',{meta:first,runId:'offline-run-a',topicId:'rogue_5',operators:roster,formation,formationCapacity:12});
    await page.getByText('编队上限 3/12').waitFor();
    await page.locator('.rogue-formation-grid').getByText('能天使',{exact:true}).waitFor();
    assert.equal(await page.locator('.rogue-formation-grid .rogue-operator-card').count(),12);
    assert.equal(await page.locator('.rogue-formation-grid .rogue-operator-skill.selected').count(),3);
    const skillFlow = page.locator('.rogue-formation-grid .rogue-operator-skill.selected .rogue-skill-flow');
    assert.equal(await skillFlow.count(),3);
    assert.equal(await page.locator('.rogue-operator-skill:not(.selected) .rogue-skill-flow').count(),0);
    await page.locator('.rogue-formation-grid .selected > .deploy-skill-icon[style*="skills-"]').first().waitFor();
    for (const flow of await skillFlow.all()) {
      assert.ok(await flow.evaluate(node => {
        const slot = node.parentElement;
        const icon = slot.querySelector('.deploy-skill-icon');
        const box = slot.getBoundingClientRect();
        const frame = node.getBoundingClientRect();
        const art = icon.getBoundingClientRect();
        const style = getComputedStyle(slot);
        const inset = parseFloat(style.paddingTop);
        const close = (a,b) => Math.abs(a-b) < 0.05;
        return inset === 2.5 && style.borderTopWidth === '0px' && style.boxShadow === 'none' && getComputedStyle(node).maskImage === 'none'
          && close(frame.left,box.left) && close(frame.top,box.top) && close(frame.right,box.right) && close(frame.bottom,box.bottom)
          && close(art.left,frame.left+inset) && close(art.top,frame.top+inset)
          && close(art.right,frame.right-inset) && close(art.bottom,frame.bottom-inset);
      }));
    }
    const animated = await skillFlow.first().elementHandle();
    assert.deepEqual(await animated.evaluate(node => ['::before','::after'].map(pseudo =>
      getComputedStyle(node,pseudo).animationName)),['color-flow-clockwise','color-flow-clockwise']);
    assert.ok(await animated.evaluate(async node => {
      const animations = node.getAnimations({subtree:true});
      if (animations.length !== 2) return false;
      for (const effect of animations) effect.pause();
      await Promise.all(animations.map(effect => effect.ready));
      for (const effect of animations) effect.currentTime = effect.effect.getTiming().duration / 4;
      const clockwise = ['::before','::after'].every(pseudo => {
        const style = getComputedStyle(node,pseudo);
        const matrix = new DOMMatrixReadOnly(style.transform);
        return style.backgroundImage.startsWith('conic-gradient(') && matrix.b > .99 && matrix.c < -.99;
      });
      for (const effect of animations) effect.play();
      return clockwise;
    }));
    await send('roguelike',{meta:first,runId:'offline-run-a',topicId:'rogue_5',operators:roster,formation,formationCapacity:12,difficulty:7});
    await page.locator('[data-rogue="difficulty"]').getByText('7',{exact:true}).waitFor();
    assert.ok(await animated.evaluate(node => node.isConnected));
    await page.emulateMedia({reducedMotion:'reduce'});
    assert.deepEqual(await animated.evaluate(node => ['::before','::after'].map(pseudo =>
      getComputedStyle(node,pseudo).animationName)),['none','none']);
    await page.emulateMedia({reducedMotion:'no-preference'});
    const cards = page.locator('[data-rogue="operators"] .rogue-operator-card');
    const withoutSkill = cards.filter({hasText:'U-Official'});
    await withoutSkill.getByRole('img',{name:'无技能'}).waitFor();
    assert.equal(await withoutSkill.locator('.selected, .deploy-skill-icon, .rogue-skill-flow').count(),0);
    assert.equal(await cards.count(),5);
    assert.equal(await page.locator('[data-rogue="operators"]').getByText('未编队',{exact:true}).count(),2);
    assert.equal(await panels.locator('button').count(),0);
    const screenshot = path.join(scratch,'编队状态-离线样本.png');
    await page.locator('[data-rogue="formation"]').screenshot({path:screenshot});
    console.log(JSON.stringify({formationScreenshot:screenshot}));

    const beforeExit = await simulator('viewport').locator('canvas').elementHandle();
    // END can arrive while stage and clock still carry the last in-battle sample.
    await send('stage_global',{...global,runtime:{...global.runtime,state:'END'}});
    await checkEmptyGlobal();
    const idle = {...meta('offline-between',null,2),collectionState:'unavailable',reason:'pc_waiting_battle',code:'CAPTURE.NOT_IN_MATCH'};
    await send('stage_units',{meta:idle});
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.ok(await beforeExit.evaluate(node => node.isConnected));
    await send('clock',{meta:idle,connected:false});
    for (const topic of ['stage','stage_map','stage_units','stage_enemy_preview']) await send(topic,{meta:idle});
    await page.locator('#modules[data-rogue-offline]').waitFor();
    await checkBattleModules(0);
    await checkEmptyGlobal();
    await plannedMap.scrollIntoViewIfNeeded();
    await plannedAngel.waitFor();
    assert.equal(await plannedAngel.getAttribute('title'),'能天使 · 右');
    await stageMap.locator('.live-unit.ally[data-unit-cell="0:1"], [data-cell="0:1"] .live-unit.ally').waitFor();
    await enemy.first().waitFor();
    assert.ok(await beforeExit.evaluate(node => node.isConnected));
    await simulator('play').click();
    await simulator('play').getByText('暂停').waitFor();
    await simulator('play').click();
    await deploy('search').fill('阿米娅');
    await deploy('squad').getByRole('button',{name:'能天使',exact:true}).click();
    await page.getByRole('button',{name:'调整朝向',exact:true}).click();
    await page.getByRole('button',{name:'朝下',exact:true}).click();
    assert.equal(await plannedAngel.getAttribute('title'),'能天使 · 下');
    const mapPanel = page.locator('#global-map-panel');
    await mapPanel.evaluate(node => {node.open=false;});
    await mapPanel.evaluate(node => {node.open=true;});
    assert.equal(await deploy('search').inputValue(),'阿米娅');
    assert.equal(await plannedAngel.getAttribute('title'),'能天使 · 下');
    await enemy.first().waitFor();

    const second = meta('offline-tested-2',2,3);
    await send('clock',{meta:second,clockSource:'pc',connected:true,gameTime:2});
    await send('stage',{meta:second,stage:{levelId,stageId:'ro6_n_4_9',name:'安魂节起义'},squad:[]});
    await send('stage_units',{meta:first,allyLayout:[angel],fieldStates:{'stage_global.allyLayout':scope}});
    await enemy.first().waitFor({state:'detached'});
    await page.waitForFunction(() => document.querySelector('[data-deploy-stage]').value.includes('安魂节起义'));
    assert.equal(await deploy('status').isVisible(),false);
    await plannedMap.scrollIntoViewIfNeeded();
    await plannedAngel.waitFor({state:'detached'});
    assert.equal(await deploy('board').locator('.live-unit').count(),0);
    await send('roguelike',{meta:second,runId:'offline-run-b',topicId:'rogue_5',operators:[],formation:[],formationCapacity:6});
    await page.getByText('编队上限 0/6').waitFor();
    assert.equal(await panels.getByText('能天使',{exact:true}).count(),0);

    await deploy('follow').uncheck();
    assert.equal(await simulator('follow').isChecked(),true);
    await plannedMap.scrollIntoViewIfNeeded();
    await plannedMap.locator('[data-cell="2:2"] .live-unit').waitFor();
    assert.equal(await deploy('board').locator('[data-cell="2:2"] .live-unit').count(),1);
    assert.deepEqual(await readDraft(),savedDraft);
    await simulator('follow').uncheck();
    assert.equal(await stageSelection.getAttribute('data-stage-selection'),stageId);
    await page.waitForFunction(() => document.querySelector('[data-simulator-time]').value === '30');
    assert.equal(await simulator('time').inputValue(),'30');
    assert.equal(await simulator('play').textContent(),'播放');
    await simulator('follow').check();
    await page.reload({waitUntil:'domcontentloaded'});
    await page.waitForFunction(() => window.fixtureStreamsReady());
    assert.equal(await simulator('follow').isChecked(),true);
    assert.equal(await deploy('follow').isChecked(),false);
    assert.deepEqual(errors,[]);
  } catch (error) {
    const page = app.windows()[0];
    const status = await page?.locator('[data-simulator-status], [data-simulator-seek-state], [data-deploy-status]').allTextContents();
    throw Error(`${error.message} · ${status?.join(' / ')}`,{cause:error});
  } finally {
    await app.close();
  }
});
