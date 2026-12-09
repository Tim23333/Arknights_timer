// Drive production UI through the same modules SSE route with display-only reports.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {once} = require('node:events');
const {pathToFileURL} = require('node:url');
const {spawnSync} = require('node:child_process');
const {approveModeSwitch, fixture, open, desktop, python} = require('./harness.cjs');

const out = path.join(desktop, 'out', 'qa', 'garrison');
const source = name => import(pathToFileURL(path.resolve(desktop, 'src/renderer/features/garrison', name)));
async function replay(service) {
  const clients = new Set();
  let sequence = 0;
  const server = http.createServer((request, response) => {
    const here = '127.0.0.1:' + server.address().port;
    const incoming = new URL(request.url, 'http://' + here);
    if (incoming.origin !== 'http://' + here || request.headers.host !== here ||
        (request.headers.origin && request.headers.origin !== 'http://' + here)) {
      response.writeHead(403).end();
      return;
    }
    if (incoming.pathname === '/api/stream/modules') {
      response.writeHead(200, {'Content-Type':'text/event-stream', 'Cache-Control':'no-store'});
      response.write(': ready\n\n');
      clients.add(response);
      response.once('close', () => clients.delete(response));
      return;
    }
    const origin = new URL(service.url);
    const headers = {...request.headers,host:origin.host};
    if (headers.origin) headers.origin = origin.origin;
    const backend = http.request(origin, {method:request.method, path:incoming.pathname + incoming.search, headers}, remote => {
      response.writeHead(remote.statusCode, remote.headers);
      remote.pipe(response);
    });
    response.on('close', () => backend.destroy());
    backend.on('error', () => response.destroy());
    request.pipe(backend);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return {url:'http://127.0.0.1:' + server.address().port + '/', send(data, topic = 'garrison') {
    assert.equal(clients.size, 1, 'one modules stream per host');
    const msg = {topic, streamId:'fixture', sequence:++sequence, data};
    for (const connection of clients) connection.write('data: ' + JSON.stringify(msg) + '\n\n');
  }, async close() {
    for (const connection of clients) connection.end();
    const closed = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await closed;
  }};
}

async function checkProtocolSettings(page, stream) {
  let engines = {source:'emulator', general_enabled:true, garrison_enabled:true, protocol_enabled:true, protocol_tool:'auto'};
  const savedTools = {pc:'safe',emulator:'auto'};
  const send = patch => {
    engines = {...engines,...patch};
    stream.send(engines, 'captureEngines');
  };
  const commands = [];
  const verifiedConnection = {state:'connected', verified:true, requestId:0, completedId:0};
  const endpoint = '**/api/command';
  const respond = route => {
    const {action,params} = route.request().postDataJSON();
    if (!['capture-engine','capture-source','pc-redetect'].includes(action)) return route.continue();
    commands.push({action,params});
    if (action === 'pc-redetect') {
      return route.fulfill({json:{accepted:true,requestId:1}});
    }
    if (action === 'capture-engine') {
      if (params.key === 'tool') {
        assert.equal(params.source,engines.source);
        savedTools[params.source] = params.value;
        send({protocol_tool:params.value,protocol_status:'waiting_game'});
      } else {
        send({garrison_enabled:params.value,protocol_enabled:params.value,
          protocol_status:params.value ? 'waiting_match' : 'disabled'});
      }
    }
    if (action === 'capture-source') {
      const pc = params.source === 'pc';
      send({source:params.source,protocol_tool:savedTools[params.source],
        protocol_status:pc ? 'npcap_missing' : 'waiting_game',
        pc_capture:pc ? {state:'waiting_battle',message:'等待进入 PC 战局',connection:verifiedConnection} : {state:'idle'}});
    }
    return route.fulfill({json:{accepted:true}});
  };
  await page.route(endpoint,respond);
  try {
    send({protocol_status:'waiting_game'});
    const openSettings = async () => {
      await page.locator('#pet-menu').evaluate(menu => menu.showPopover());
      await page.getByRole('button',{name:'其他设置'}).click();
    };
    const closeSettings = page.getByRole('button',{name:'关闭运行设置'});
    const captureSource = page.locator('#capture-source');
    const target = page.locator('#adb-select');
    const mode = page.getByRole('group',{name:'采集模式'});
    await mode.getByRole('button',{name:/^模拟器，/}).waitFor();
    assert.equal((await target.innerText()).trim(),'模拟器');
    await page.locator('.brand-home').click();
    await approveModeSwitch(page,'overview');
    await page.locator('#overview-global > summary').click();
    const globalToolbar = page.locator('.global-toolbar');
    const verifyGlobalToolbar = async visibleGroups => {
      const centers = await globalToolbar.evaluate(toolbar => [...toolbar.children]
        .map(element => element.getBoundingClientRect())
        .filter(rect => rect.width && rect.height)
        .map(rect => rect.y + rect.height / 2));
      assert.equal(centers.length,visibleGroups);
      assert.ok(Math.max(...centers) - Math.min(...centers) <= 1);
      assert.ok((await globalToolbar.boundingBox()).height <= 45);
      assert.equal(await globalToolbar.locator('#global-meta .meta-frame').count(),3);
    };
    await verifyGlobalToolbar(3);
    assert.equal(await mode.getByRole('button').count(),2);
    assert.equal(await mode.locator('.adb-lamp').count(),1);
    assert.equal(await page.locator('.top-brand').innerText(),'');
    const modeSizes = () => mode.evaluate(group => [group,...group.children].map(element => {
      const {width,height} = element.getBoundingClientRect();
      return {width,height};
    }));
    const simulatorSizes = await modeSizes();
    await openSettings();
    const group = page.getByRole('group',{name:'卫戍引擎',exact:true});
    const visibleToolRows = () => group.locator('[data-protocol-tool]').evaluateAll(inputs =>
      inputs.filter(input => input.closest('label').getClientRects().length > 0).map(input => input.value));
    const waitGarrisonEnabled = value => page.waitForFunction(wanted =>
      document.querySelector('[data-engine=garrison][data-engine-key=enabled]').checked === wanted,value);
    const versionInfo = page.getByRole('region',{name:'版本信息'});
    const dependencies = page.getByRole('region',{name:'依赖管理'});
    await versionInfo.getByRole('link',{name:'项目仓库'}).waitFor();
    await versionInfo.getByRole('link',{name:'版本发布'}).waitFor();
    const version = await page.evaluate(async () => {
      if (window.breezeDesktop) return (await window.breezeDesktop.dataTools('status')).version;
      return (await (await fetch('/api/state')).json()).version;
    });
    assert.ok(version);
    await versionInfo.getByText('v' + version.replace(/^v/i,''),{exact:true}).waitFor();
    assert.equal(await versionInfo.evaluate(section => section.nextElementSibling.id),'settings-dependencies');
    assert.ok((await versionInfo.boundingBox()).y < (await dependencies.boundingBox()).y);
    assert.equal(await group.getByRole('switch',{name:'仅检测 PC',includeHidden:true}).count(),0);
    assert.equal(await group.getByRole('radio').count(),3);
    assert.deepEqual(await visibleToolRows(),['auto','builtin','safe']);
    send({source:undefined, protocol_tool:undefined, garrison_enabled:false});
    await waitGarrisonEnabled(false);
    assert.ok(!(await visibleToolRows()).some(tool => ['auto','builtin'].includes(tool)),
      'device tools must not occupy rows until the emulator source is known');
    send({source:'emulator',protocol_tool:savedTools.emulator,garrison_enabled:true});
    await waitGarrisonEnabled(true);
    assert.equal(await page.locator('[data-engine="protocol"]').count(),0);
    const safe = page.getByRole('radio',{name:'采集方式：安全模式'});
    send({protocol_status:'capture_unavailable'});
    await page.getByRole('button',{name:'切换并重试'}).click();
    const builtin = page.getByRole('radio',{name:'采集方式：内置抓包器'});
    await page.waitForFunction(() => document.querySelector('[data-protocol-tool][value=builtin]').checked);
    await closeSettings.click();
    await captureSource.click();
    await page.locator('#adb-select[data-tone=online]').waitFor({state:'attached'});
    assert.equal((await target.innerText()).trim(),'PC端');
    assert.deepEqual(await modeSizes(),simulatorSizes);
    assert.equal(await page.locator('#pc-overview').count(),0);
    assert.equal(await page.locator('#global-real-play').evaluate(row => row.hidden),false);
    await verifyGlobalToolbar(2);
    await openSettings();
    assert.equal(await group.getByRole('radio').count(),2);
    assert.deepEqual(await visibleToolRows(),['safe','enhanced']);
    assert.equal(await safe.isChecked(),true);
    assert.equal(await safe.isEnabled(),true);
    send({protocol_tool:'builtin',garrison_enabled:false});
    await waitGarrisonEnabled(false);
    assert.deepEqual(await visibleToolRows(),['safe','enhanced']);
    assert.ok(await safe.isChecked(),'a PC state carrying an emulator preference still displays the effective PC mode');
    send({protocol_tool:'safe',garrison_enabled:true});
    await waitGarrisonEnabled(true);
    const enhanced = group.getByRole('radio',{name:'采集方式：增强模式'});
    await enhanced.check();
    await page.waitForFunction(() => document.querySelector('[data-protocol-tool][value=enhanced]').checked
      && !document.querySelector('[data-protocol-tool][value=enhanced]').disabled);
    await dependencies.getByRole('button',{name:'检测状态'}).waitFor();
    await dependencies.getByRole('button',{name:/安装 Npcap/}).waitFor();
    await closeSettings.click();
    await page.getByRole('dialog',{name:'运行设置'}).waitFor({state:'hidden'});
    await target.focus();
    await page.keyboard.press('Enter');
    const details = page.getByRole('dialog',{name:'PC端模式'});
    const client = details.getByRole('region',{name:'客户端连接'});
    await client.getByText('已连接',{exact:true}).waitFor();
    await client.getByText('已取得只读权限',{exact:true}).waitFor();
    assert.equal(await details.getByRole('region').count(),1);
    assert.equal(await details.getByRole('heading',{name:/通用采集|卫戍采集/}).count(),0);
    assert.equal(await page.locator('[data-action="pc-scan"]').count(),0);
    await client.getByRole('button',{name:'重新检测'}).click();
    await page.waitForFunction(() => document.querySelector('#pc-redetect')?.disabled);
    send({pc_capture:{...engines.pc_capture,connection:{...verifiedConnection,requestId:1,completedId:1}}});
    await page.waitForFunction(() => document.querySelector('#pc-redetect')?.disabled === false);
    send({pc_capture:{state:'authorizing',message:'请在 Windows 中确认本次只读授权',
      connection:{state:'authorizing',verified:false,requestId:1,completedId:1}}});
    await client.getByText('等待 Windows 确认',{exact:true}).waitFor();
    await client.getByText('已发现客户端',{exact:true}).waitFor();
    send({pc_capture:{state:'current',message:'PC 战局采集中',
      connection:{...verifiedConnection,requestId:1,completedId:1}}});
    await client.getByText('已取得只读权限',{exact:true}).waitFor();
    const closeDetails = page.getByRole('button',{name:'关闭详情'});
    await page.keyboard.press('Escape');
    await details.waitFor({state:'hidden'});
    assert.equal(await target.evaluate(button => document.activeElement === button),true);
    await openSettings();
    await group.getByRole('switch',{name:'卫戍引擎当前启用'}).uncheck();
    await closeSettings.click();
    await target.click();
    await client.getByText('已连接',{exact:true}).waitFor();
    await closeDetails.click();
    await captureSource.click();
    await mode.getByRole('button',{name:/^模拟器，/}).waitFor();
    assert.deepEqual(await modeSizes(),simulatorSizes);
    assert.equal(await page.locator('#global-real-play').evaluate(row => row.hidden),true);
    await verifyGlobalToolbar(3);
    await target.click();
    await page.getByRole('dialog',{name:'选择 ADB'}).getByRole('textbox',{name:'ADB 可执行文件'}).waitFor();
    await closeDetails.click();
    await openSettings();
    assert.equal(await group.getByRole('radio').count(),3);
    assert.deepEqual(await visibleToolRows(),['auto','builtin','safe']);
    assert.equal(await builtin.isChecked(),true);
    await closeSettings.click();
    assert.deepEqual(commands,[
      {action:'capture-engine',params:{engine:'protocol',key:'tool',value:'builtin',source:'emulator'}},
      {action:'capture-source',params:{source:'pc'}},
      {action:'capture-engine',params:{engine:'protocol',key:'tool',value:'enhanced',source:'pc'}},
      {action:'pc-redetect',params:{}},
      {action:'capture-engine',params:{engine:'garrison',key:'enabled',value:false}},
      {action:'capture-source',params:{source:'emulator'}},
    ]);
  } finally {
    await page.unroute(endpoint,respond);
  }
}

async function snapshots() {
  const {exampleReport} = await source('analytics/preview.mjs');
  const {previewScene} = await source('previewData.mjs');
  const {players, enemyPlan} = previewScene('prepare');
  const report = {...exampleReport, captureSessionId:'alpha'};
  const alpha = {status:'active', captureSessionId:'alpha', round:14, phase:7, phaseLabel:'结算', selfSeat:1,
    meta:{collectionState:'current'}, fieldStates:{betaReport:{collectionState:'current'}, players:{collectionState:'current'}},
    players:players.map(p=>({...p, seat:p.id, name:report.players[p.id]})), enemyPlan, betaReport:report};
  const hidden = {...alpha, round:15, betaReport:{...report, capture:{...report.capture, round:15},
    rounds:{...report.rounds,15:{phase:'boss',boss_damage:{1:0,2:500,4:200}}}}};
  // A new battle has fresh seats but carries a late report belonging to the old one.
  const next = {...alpha, captureSessionId:'bravo', round:1, phase:3, phaseLabel:'战备',
    players:[{seat:1,name:'新局席位'}], enemyPlan:{rounds:[1],byRound:{1:[]}}, betaReport:hidden.betaReport};
  return {alpha, hidden, next};
}

async function checkEnemyLampVisibility(page, stream, base) {
  const panel = page.locator('#garrison-battle-panel');
  const rows = panel.locator('#garrison-enemy-table tbody tr');
  const size = panel.getByRole('combobox', {name:'卫戍战时敌人每页条数'});
  const sample = Array.from({length:60}, (_, i) => ({
    id:i + 1, enemyId:'enemy_1001_slime', name:'样本' + i, hp:100 - i, maxHp:100,
  }));
  const send = frame => stream.send({...base, phase:4, observedSeatCode:base.selfSeat,
    _clockEpoch:1, battleClock:{sourceFrame:frame}, battleEnemies:{sourceFrame:frame,
      items:sample.map(item => ({...item, hp:item.hp - frame}))},
    fieldStates:{...base.fieldStates, battleEnemies:{collectionState:'current'}}});
  if (!(await panel.evaluate(node => node.open))) await panel.locator(':scope > summary').click();
  stream.send({enemy: [
    {key:'name', label:'名称', width:160}, {key:'hp', label:'血量', width:150},
  ]}, 'columns');
  send(1);
  await size.selectOption('0');
  await rows.nth(59).waitFor({state:'attached'});
  const lamp = row => row.locator('td[data-column-key=hp]');
  const animation = cell => cell.evaluate(node => getComputedStyle(node,'::before').animationName);
  await rows.first().scrollIntoViewIfNeeded();
  await page.waitForFunction(() => document.querySelector('#garrison-enemy-table tbody tr:last-child[data-lamps-offscreen]'));
  assert.equal(await animation(lamp(rows.last())), 'none');
  send(2);
  await page.waitForFunction(() => document.querySelector('#garrison-enemy-table tbody tr:last-child td[data-column-key=hp]')?.textContent === '39 / 100');
  await rows.last().scrollIntoViewIfNeeded();
  await page.waitForFunction(() => !document.querySelector('#garrison-enemy-table tbody tr:last-child[data-lamps-offscreen]'));
  assert.equal(await lamp(rows.last()).getAttribute('data-attribute-state'), 'live');
  if (!(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches))) {
    assert.equal(await animation(lamp(rows.last())), 'attribute-lamp-pulse');
  }
  const meta = panel.locator('#garrison-enemy-meta');
  assert.equal(await meta.locator('.meta-status').count(),0);
  assert.deepEqual(await meta.locator('.meta-frame').allTextContents(),['2','2']);
  stream.send({...base, phase:4, observedSeatCode:base.selfSeat, _clockEpoch:1, battleClock:{sourceFrame:3},
    fieldStates:{...base.fieldStates, battleEnemies:{collectionState:'unavailable'}}});
  await panel.locator('#garrison-enemy-read-failure').waitFor();
  assert.equal(await meta.locator('.meta-status').count(),0);
  assert.deepEqual(await meta.locator('.meta-frame').allTextContents(),['2','3']);
  await size.selectOption('5');
  await panel.locator(':scope > summary').click();
}

async function checkPhaseSwitch(page, stream, base) {
  const map = page.locator('#garrison-map-panel');
  const mapTitle = map.locator('summary strong');
  const wasOpen = await map.evaluate(node => node.open);
  if (!wasOpen) await map.locator(':scope > summary').click();
  const tile = map.locator('#garrison-map [data-cell="0:0"]');
  const kit = page.locator('#garrison-enemy-meta');
  const preparing = {...base, phase:3, phaseLabel:'战备', observedSeatCode:base.selfSeat, _clockEpoch:1,
    battleClock:{sourceFrame:1546}, map:{rows:1, cols:1, originX:0, originY:0,
      tiles:[{col:0, row:0, tileKey:'tile_floor', heightType:0}]},
    fieldStates:{...base.fieldStates, map:{collectionState:'current'}}};
  stream.send(preparing);
  await tile.waitFor();
  await page.waitForFunction(() => document.querySelector('#garrison-enemy-meta').textContent.includes('1546'));
  assert.equal(await kit.locator('.meta-status').count(),0);
  assert.deepEqual(await kit.locator('.meta-frame').allTextContents(),['—','1546']);
  await tile.evaluate(node => { node.dataset.phaseFixture = 'kept'; });

  stream.send({...preparing, status:'old', meta:{collectionState:'last_known', reason:'scene_transition'}});
  stream.send({...preparing, phase:4, phaseLabel:'自战', battleClock:{sourceFrame:4}, _clockEpoch:2});
  await mapTitle.filter({hasText:'战区地图'}).waitFor();
  assert.equal(await tile.getAttribute('data-phase-fixture'), 'kept');

  stream.send({...preparing, round:preparing.round + 1});
  await mapTitle.filter({hasText:'战备布局'}).waitFor();
  assert.equal(await tile.getAttribute('data-phase-fixture'), 'kept');
  if (!wasOpen) await map.locator(':scope > summary').click();
}

async function checkEquipmentStrips(page, stream, base) {
  const hand = page.locator('#garrison-hand');
  const lineup = page.locator('#garrison-lineup');
  const panels = [hand, lineup];
  const opened = await Promise.all(panels.map(panel => panel.evaluate(node => node.open)));
  for (const [index, panel] of panels.entries()) {
    if (!opened[index]) await panel.locator(':scope > summary').click();
  }
  const piece = {id:21, seat:base.selfSeat, chessId:'chess_char_5_22_a', x:1, y:2, directionCode:1,
    equipment:['chess_item_1_01_e_a','chess_item_4_05_e_a','chess_item_3_08_e_a']};
  const six = {...piece, equipment:[...piece.equipment, ...piece.equipment]};
  const snapshot = {...base, phase:3, observedSeatCode:base.selfSeat, stageId:'act3autochess_m05', modeId:'mode_multi_normal',
    chessState:{hand:[piece]}, lineup:[six], fieldStates:{...base.fieldStates, chessState:{collectionState:'current'},
      lineup:{collectionState:'current'}}};
  stream.send(snapshot);
  const handSelector = '#garrison-hand-cards .garrison-equipment-strip[aria-label="已穿戴装备"]';
  const lineupSelector = '#garrison-lineup-table .garrison-equipment-strip';
  for (const [selector, count] of [[handSelector, 2], [lineupSelector, 6]]) {
    const strip = page.locator(selector);
    const hammer = strip.getByRole('img',{name:'维式重锤',exact:true}).first();
    await hammer.waitFor();
    assert.equal(await hammer.getAttribute('title'),'维式重锤');
    await hammer.locator('img').evaluate(image => image.decode());
    assert.equal(await strip.innerText(),'');
    assert.equal(await strip.evaluate(node => {
      const edge = node.getBoundingClientRect().right;
      return [...node.children].filter(tile => tile.getBoundingClientRect().right <= edge + 1).length;
    }), count);
  }
  const worn = page.locator(handSelector);
  const lineupStrip = page.locator(lineupSelector);
  assert.equal(await lineupStrip.evaluate(node => node.scrollWidth - node.clientWidth), 0);
  assert.equal(await lineupStrip.evaluate(node => !node.dispatchEvent(new WheelEvent('wheel', {deltaY:120, cancelable:true}))), false);
  await worn.hover();
  await page.mouse.wheel(0, 120);
  await page.waitForFunction(selector => document.querySelector(selector)?.scrollLeft > 0, handSelector);
  const last = worn.getByRole('img',{name:'坚固维式重锤',exact:true});
  assert.ok(await last.evaluate(tile => tile.getBoundingClientRect().right <= tile.parentElement.getBoundingClientRect().right + 1));

  const widthHandle = lineup.getByRole('columnheader', {name:/已穿戴装备/}).locator('.column-fit-handle');
  await widthHandle.press('ArrowLeft');
  await widthHandle.press('ArrowLeft');
  await widthHandle.press('ArrowLeft');
  assert.ok(await lineupStrip.evaluate(node => node.scrollWidth > node.clientWidth));
  await lineupStrip.hover();
  await page.mouse.wheel(0, 120);
  await page.waitForFunction(selector => document.querySelector(selector)?.scrollLeft > 0, lineupSelector);
  for (let count = 0; count < 3; count += 1) await widthHandle.press('ArrowRight');
  assert.equal(await lineupStrip.evaluate(node => node.scrollWidth - node.clientWidth), 0);

  const unequipped = {...piece, id:22, equipment:[]};
  const unobserved = {...piece, id:23, equipment:undefined};
  await worn.focus();
  stream.send({...snapshot, chessState:{hand:[piece,unequipped,unobserved]}, lineup:[six,unequipped]});
  const empty = hand.getByRole('group',{name:'未装备'});
  await empty.waitFor();
  assert.equal(await empty.locator('.garrison-equipment-tile-empty').count(),2);
  assert.equal(await empty.innerText(),'');
  assert.equal(await empty.evaluate(node => node.scrollWidth - node.clientWidth),0);
  assert.equal(await hand.getByText('未装备',{exact:true}).count(),0);
  await hand.getByText('装备未采集',{exact:true}).waitFor();
  await lineup.getByText('未装备',{exact:true}).waitFor();
  assert.ok(await worn.evaluate(node => node === document.activeElement));
  assert.ok(await worn.evaluate(node => node.scrollLeft > 0));
  await worn.hover();
  await page.mouse.wheel(0, -120);
  await page.waitForFunction(selector => document.querySelector(selector)?.scrollLeft === 0, handSelector);
  stream.send({...snapshot, chessState:{hand:[{...piece,equipment:[]}]}});
  await worn.waitFor({state:'detached'});
  assert.equal(await empty.locator('.garrison-equipment-tile-empty').count(),2);

  const cards = hand.locator('#garrison-hand-cards');
  stream.send({...snapshot, status:'old', meta:{collectionState:'last_known'},
    chessState:{hand:[{...piece,squadType:1,equipment:[]}]}});
  await cards.locator('strong[title$="临时替代 · 战备记录"]').waitFor();
  assert.doesNotMatch(await cards.innerText(),/临时替代|战备记录/);
  assert.equal(await empty.locator('.garrison-equipment-tile-empty').count(),2);

  stream.send({...snapshot, chessState:{hand:[]}, preparationInventory:{source:'protocol_preparation',
    session:snapshot.captureSessionId, seat:snapshot.selfSeat, round:snapshot.round, phase:snapshot.phase,
    observedAt:'2026-01-01T12:00:00Z', hand:[{id:21,kind:'operator',templateId:220,slot:0,equipmentTemplates:[]}]}});
  await cards.locator('strong[title*="战备同步 "]').waitFor();
  assert.doesNotMatch(await cards.innerText(),/战备同步/);
  assert.equal(await empty.locator('.garrison-equipment-tile-empty').count(),2);
  for (const [index, panel] of panels.entries()) {
    if (!opened[index]) await panel.locator(':scope > summary').click();
  }
}

async function run(name, states) {
  const service = await fixture();
  let stream, host;
  const errors = [];
  try {
    stream = await replay(service);
    host = await open(name, stream, {width:1280,height:800}, 1);
    const page = host.p;
    page.on('pageerror', error => errors.push(error.message));
    await page.locator('img.dshwv-img').hover();
    await page.locator('.dshwv-timeline-settings').click();
    await page.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(page, 'garrison');
    await page.locator('#page-garrison.active').waitFor();
    if (!states) {
      await checkProtocolSettings(page,stream);
      assert.deepEqual(errors,[]);
      return;
    }
    await checkPhaseSwitch(page, stream, states.alpha);
    await checkEquipmentStrips(page, stream, states.alpha);
    await checkEnemyLampVisibility(page, stream, states.alpha);
    stream.send(states.alpha);
    const preview = page.locator('#garrison-preview-panel');
    if (!(await preview.evaluate(node=>node.open))) await preview.locator(':scope > summary').click();
    await page.locator('#garrison-preview-round').selectOption('14');
    const bossName = page.locator('#garrison-preview-table tbody tr').filter({hasText:'歼灭机甲'});
    await bossName.waitFor();
    assert.match(await bossName.innerText(), /普通 Boss/);
    const snap = async (locator, label) => {
      await page.bringToFront();
      await page.evaluate(()=>document.fonts.ready);
      await page.mouse.move(1,1);
      await locator.evaluate(node => node.scrollIntoView({block:'center',inline:'nearest'}));
      // Chromium can omit the animating ::details-content from getAnimations().
      // Measure its final geometry before taking the scrollport clip.
      await page.waitForFunction(() => [...document.querySelectorAll('.page.active details.index-note[open]')]
        .filter(note => note.getClientRects().length)
        .every(note => getComputedStyle(note,'::details-content').translate === 'none'));
      await locator.evaluate(async node => {
        await Promise.allSettled([...node.querySelectorAll('img')].map(image=>image.decode()));
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      });
      await fs.writeFile(path.join(out,'1280-'+name+'-'+label+'.json'), JSON.stringify(await locator.evaluate(node=>({
        color:getComputedStyle(node).color, opacity:getComputedStyle(node).opacity,
        cells:[...node.querySelectorAll('td')].map(cell=>({color:getComputedStyle(cell).color,opacity:getComputedStyle(cell).opacity,
          attributes:[...cell.attributes].map(attribute=>[attribute.name,attribute.value]),text:cell.innerText})),
      })),null,2));
      const enclosingScroll = locator.locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," table-scroll ")][1]');
      const options = {path:path.join(out,'1280-'+name+'-'+label+'.png'),animations:'disabled',caret:'hide'};
      if (await enclosingScroll.count()) {
        // Fonts, portraits and the expanded row can move the target after the
        // initial scroll. Measure both axes from the same settled layout.
        const clip = await locator.evaluate(node => {
          node.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
          const row = node.getBoundingClientRect();
          const port = node.closest('.table-scroll').getBoundingClientRect();
          const x = Math.ceil(Math.max(0,row.left,port.left));
          const y = Math.ceil(Math.max(0,row.top,port.top));
          return {x, y, width:Math.floor(Math.min(innerWidth,row.right,port.right))-x,
            height:Math.floor(Math.min(innerHeight,row.bottom,port.bottom))-y};
        });
        assert.ok(clip.width > 0 && clip.height > 0, `${name} ${label}: ${JSON.stringify(clip)}`);
        await page.screenshot({...options, clip});
      } else await locator.screenshot(options);
    };
    await snap(bossName,'boss-forecast');
    const report = page.locator('#garrison-analytics');
    if (!(await report.evaluate(node=>node.open))) await report.locator(':scope > summary').click();
    const grid = page.locator('#beta-rounds-table-host table');
    const round = n => grid.locator('tbody tr').nth(n-1);
    const values = tr => tr.locator('td').evaluateAll(cells=>cells.slice(1).map(c=>[...c.querySelectorAll('dd')].map(v=>v.textContent)));
    try { await round(15).waitFor(); } catch (error) {
      if (errors.length) throw new Error(errors.join('\n'), {cause:error});
      throw error;
    }
    assert.equal(await grid.locator('thead th').count(), 5);
    const sourceLabel = page.locator('#beta-report-source');
    const coverage = page.locator('#beta-report-coverage');
    assert.equal(await sourceLabel.isVisible(), false);
    assert.equal(await coverage.isVisible(), false);
    assert.equal(await grid.locator('tbody tr').count(),16); // 15 rounds plus the total.
    const eighth = await values(round(8));
    const missing = await values(round(1));
    assert.deepEqual(eighth,[['未漏怪','2','未漏怪','0'],['2','未协防','12050','-1'],['未漏怪','未协防','未漏怪','0'],['未漏怪','未协防','未漏怪','0']]);
    assert.deepEqual(missing,Array.from({length:4},()=>Array(4).fill('—')));
    for (const [n, kind] of [[14, 'Boss'], [15, '隐匿 Boss']]) {
      const label = round(n).locator('td').first();
      assert.equal(await label.locator('strong').textContent(), `第 ${n} 回合`);
      assert.ok((await label.innerText()).includes(kind));
    }
    const drilldown = round(8).getByRole('button',{name:'第 8 回合'});
    const ledgerImage = control => control.evaluate(node => getComputedStyle(node,'::after').backgroundImage);
    assert.match(await ledgerImage(report.locator(':scope > summary')), /ledger-open\.svg/);
    assert.match(await ledgerImage(drilldown), /ledger-closed\.svg/);
    await drilldown.click();
    await grid.getByText('协防击杀归属',{exact:true}).waitFor();
    assert.equal(await drilldown.getAttribute('aria-expanded'),'true');
    assert.match(await ledgerImage(drilldown), /ledger-open\.svg/);
    const matrix = page.locator('#beta-rounds-table');
    const playerHeader = matrix.locator('thead [data-column-key="seat4"]').first();
    const mask = playerHeader.locator('.beta-player-inactive-mask');
    assert.equal(await mask.innerText(), '断联');
    await drilldown.focus();
    const geometry = () => matrix.evaluate(table => Array.from(table.rows, row => {
      const rect = row.getBoundingClientRect();
      return [rect.x, rect.y, rect.width, rect.height];
    }));
    const before = await geometry();
    await matrix.evaluate(table => {
      window.reportRowMoves = [];
      window.reportRowObserver = new MutationObserver(records => {
        for (const record of records) window.reportRowMoves.push(...record.removedNodes);
      });
      window.reportRowObserver.observe(table.tBodies[0], {childList:true});
    });
    const updatePlayer = (code, eliminated = {}) => {
      const base = states.alpha;
      stream.send({...base, players:base.players.map(p => p.id === 4
        ? {...p, hp:0, connectionCode:code, connection:code === 1 ? '在线' : code === 2 ? '连接丢失' : null} : p),
        betaReport:{...base.betaReport, eliminated, rounds:{...base.betaReport.rounds,
          8:{...base.betaReport.rounds[8], hp_costs:{1:1,2:1,3:0,4:0}}}}});
    };
    updatePlayer(1);
    await mask.waitFor({state:'detached'});
    assert.equal(await drilldown.evaluate(n => n === document.activeElement), true);
    assert.deepEqual(await geometry(), before);
    assert.equal(await page.evaluate(() => window.reportRowMoves.length), 0);
    await page.evaluate(() => window.reportRowObserver.disconnect());
    updatePlayer(3);
    await mask.filter({hasText:'已退出'}).waitFor();
    assert.equal(await playerHeader.locator('dd').filter({hasText:'已退出'}).count(), 1);
    updatePlayer(null);
    await page.waitForFunction(() => document.querySelector('th[data-column-key="seat4"] .beta-player-status dd:nth-child(4)')?.textContent === '—');
    assert.equal(await mask.count(), 0);
    updatePlayer(1, {4:14});
    await mask.filter({hasText:'已阵亡'}).waitFor();
    updatePlayer(2, {4:14});
    await playerHeader.locator('dd').filter({hasText:'断联'}).waitFor();
    assert.equal(await mask.innerText(), '已阵亡');
    stream.send(states.alpha);
    await mask.filter({hasText:'断联'}).waitFor();
    await drilldown.click();
    await snap(round(8),'round-eight-values');
    const fit = page.locator('#beta-rounds > .table-column-tools').getByRole('button', {name:'列宽自适应'});
    const widths = () => matrix.locator(':scope > colgroup > col').evaluateAll(cols => cols.map(col => col.style.width));
    await fit.click();
    const fitted = await widths();
    await drilldown.click();
    await fit.click();
    assert.deepEqual(await widths(), fitted);
    assert.equal(await drilldown.getAttribute('aria-expanded'), 'true');
    await drilldown.click();
    const bossValues = n => matrix.locator(`.beta-boss-seat[data-round="${n}"] strong`);
    const full = await bossValues(14).allTextContents();
    assert.deepEqual(full,['40,000','62,000','0','18,000']);
    const transition = {...states.hidden, betaReport:{...states.hidden.betaReport,
      rounds:{...states.hidden.betaReport.rounds, 14:{phase:'settle'}}}};
    stream.send(transition);
    const banner = round(14).locator('.beta-hidden-boss-entry');
    await banner.waitFor();
    assert.equal(await banner.innerText(), '进入隐秘BOSS回合');
    assert.equal(await banner.locator('.beta-rainbow-ink').count(), 1);
    assert.equal(await banner.evaluate(node => node.closest('td').colSpan), 4);
    const ink = banner.locator('.beta-rainbow-ink');
    const glyphs = ink.locator(':scope > span');
    assert.deepEqual(await glyphs.allTextContents(), [...'进入隐秘BOSS回合']);
    const digitInk = bossValues(15).filter({hasText:'500'}).locator('.beta-rainbow-ink').first();
    const style = node => node.evaluate(element => {
      const {animationName, backgroundImage, backgroundClip, filter} = getComputedStyle(element);
      return {animationName, backgroundImage, backgroundClip, filter};
    });
    const inkStyle = await style(ink);
    const motion = await page.evaluate(() => ({
      forcedColors: matchMedia('(forced-colors: active)').matches,
      reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
    }));
    assert.equal(inkStyle.filter, 'none');
    if (!motion.forcedColors) assert.equal(inkStyle.backgroundClip, 'text');
    assert.equal(inkStyle.animationName, (await style(digitInk)).animationName);
    if (!motion.reducedMotion && !motion.forcedColors) {
      assert.equal(inkStyle.animationName, 'beta-ink-flow');
      const hops = await glyphs.evaluateAll(nodes => nodes.map(node => {
        const {animationName, animationDelay} = getComputedStyle(node);
        return {animationName, animationDelay};
      }));
      assert.ok(hops.every(hop => hop.animationName === 'beta-banner-hop'));
      assert.equal(new Set(hops.map(hop => hop.animationDelay)).size, hops.length);
      await ink.evaluate(async element => {
        const readPosition = () => getComputedStyle(element).backgroundPosition;
        const initial = readPosition();
        for (let frame = 0; frame < 20; frame++) {
          await new Promise(resolve => requestAnimationFrame(resolve));
          if (readPosition() !== initial) return;
        }
        throw new Error('Boss transition rainbow did not move');
      });
    }
    stream.send(states.alpha);
    await bossValues(14).filter({hasText:'40,000'}).waitFor();
    await matrix.locator('.beta-round-disclosure[data-round="14"]').click();
    await page.getByRole('heading',{name:'官方排行'}).waitFor();
    await page.getByRole('heading',{name:'总览饼图'}).waitFor();
    stream.send(states.hidden);
    await bossValues(15).filter({hasText:'500'}).waitFor();
    const partial = await bossValues(15).allTextContents();
    assert.deepEqual(partial,['0','500','—','200']);
    await matrix.locator('.beta-round-disclosure[data-round="15"]').click();
    await snap(page.locator('#beta-expanded-round'),'hidden-partial');
    stream.send({status:'waiting', lastBattle:{...states.hidden, finished:true}});
    await page.waitForFunction(()=>document.getElementById('beta-report-source').textContent.includes('已结束'));
    assert.equal(await sourceLabel.isVisible(), false);
    assert.equal(await coverage.isVisible(), false);
    const failed = {status:'unavailable', meta:{reason:'host_capture_unavailable', code:'CAPTURE.SOURCE_UNAVAILABLE'}};
    stream.send({...failed, lastBattle:{...states.hidden, finished:false}});
    await page.waitForFunction(()=>document.getElementById('beta-report-source').textContent.includes('已中断'));
    assert.equal(await sourceLabel.isVisible(), false);
    assert.equal(await coverage.isVisible(), false);
    assert.deepEqual(await bossValues(15).allTextContents(), partial);
    for (const mismatch of [{captureSessionId:'other-match'}, {round:16}]) {
      stream.send({...failed, lastBattle:{...states.hidden, ...mismatch}});
      await sourceLabel.filter({hasText:'卫戍采集暂不可用'}).waitFor();
      await coverage.filter({hasText:'CAPTURE.SOURCE_UNAVAILABLE'}).waitFor();
      assert.equal(await bossValues(15).count(), 0);
    }
    stream.send({status:'disabled', meta:{collectionState:'disabled'}});
    await sourceLabel.filter({hasText:'卫戍引擎已关闭'}).waitFor();
    const enable = page.getByRole('button', {name:'启用卫戍引擎'});
    await enable.waitFor();
    const commandSent = page.waitForRequest(req => req.url().endsWith('/api/command') &&
      req.postDataJSON()?.action === 'capture-engine');
    await enable.click();
    assert.deepEqual((await commandSent).postDataJSON().params, {engine:'garrison', key:'enabled', value:true});
    stream.send({status:'waiting', meta:{reason:'waiting_match'}});
    await sourceLabel.filter({hasText:'等待进入卫戍对局'}).waitFor();
    assert.equal(await enable.isVisible(), false);
    stream.send(states.next);
    await page.locator('#beta-tab-rounds').click();
    const selfColumn = grid.getByRole('columnheader').filter({hasText:'新局席位'});
    await selfColumn.getByRole('img',{name:'本机玩家'}).waitFor();
    assert.equal(await grid.locator('thead th').count(),2);
    assert.equal(await grid.getByText('队友示例 A',{exact:true}).count(),0);
    const reset = await values(round(1));
    assert.deepEqual(reset,[Array(4).fill('—')]);
    assert.deepEqual(await page.locator('#garrison-preview-round option').evaluateAll(opts=>opts.map(o=>o.value)),['','all','1']);
    // First-round effects cross two boundaries: the sticky header and the
    // horizontal scroller. Keep both clear while the table itself stays aligned.
    stream.send({...states.alpha, round:1, betaReport:{...states.alpha.betaReport,
      capture:{...states.alpha.betaReport.capture, round:1}}});
    await page.waitForFunction(()=>document.querySelector('.beta-round-matrix tbody tr')?.classList.contains('beta-current-round'));
    const frame = page.locator('.beta-round-frame');
    await frame.scrollIntoViewIfNeeded();
    // Column fit can make the table wider than the window. Check the left
    // margin with the horizontal scroll position at the start of the row.
    await frame.evaluate(node => { node.parentElement.scrollLeft = 0; });
    const edges = await frame.evaluate(node => {
      const host = node.parentElement, row = host.querySelector('.beta-current-round');
      const bounds = node.getBoundingClientRect(), rowBounds = row.getBoundingClientRect();
      return {
        gutter:bounds.left-host.getBoundingClientRect().left,
        aligned:Math.abs(bounds.y-rowBounds.y)<1 && Math.abs(bounds.width-rowBounds.width)<1,
        aboveHeader:Number(getComputedStyle(node).zIndex)>Number(getComputedStyle(host.querySelector('th')).zIndex),
      };
    });
    assert.ok(edges.gutter>=8 && edges.aligned && edges.aboveHeader, JSON.stringify(edges));
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.waitForFunction(()=>document.querySelector('.beta-round-frame').hasAttribute('data-paused'));
    assert.equal(await frame.locator('.beta-meteor-star').first().isVisible(),false);
    stream.send({...states.alpha, betaReport:null});
    await page.waitForFunction(()=>document.getElementById('beta-report-source').textContent.includes('等待战报统计'));
    assert.equal(await sourceLabel.isVisible(), false);
    assert.equal(await coverage.isVisible(), false);
    await checkProtocolSettings(page,stream);
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    assert.deepEqual(errors,[]);
    return {eighth,missing,bossName:'歼灭机甲',full,partial,reset,reportRounds:15,errors};
  } finally {
    try { if(host) await host.close(); } finally { if(stream) await stream.close(); await service.close(); }
  }
}
(async()=>{
  if (process.argv.includes('--protocol-headless')) {
    await run('HeadlessChrome');
    console.log('PC connection and protocol settings passed in headless Chrome.');
    return;
  }
  if (process.argv.includes('--protocol-settings')) {
    await run('Chrome');
    await run('Electron');
    console.log('Garrison protocol settings passed in Chrome and Electron.');
    return;
  }
  await fs.mkdir(out,{recursive:true});
  const states = await snapshots();
  const chrome = await run('Chrome',states);
  const electron = await run('Electron',states);
  assert.deepEqual(chrome,electron);
  const diff = spawnSync(python,[path.join(__dirname,'compare.py'),out],{encoding:'utf8'});
  assert.equal(diff.status,0,diff.stderr);
  const comparisons = JSON.parse(diff.stdout);
  assert.equal(comparisons.length,3);
  await fs.writeFile(path.join(out,'results.json'),JSON.stringify({chrome,electron,comparisons},null,2));
  assert.ok(comparisons.every(c=>c.fractionChannelDeltaOver24<=0.015),JSON.stringify(comparisons));
  console.log(JSON.stringify(comparisons));
})().catch(error=>{console.error(error);process.exitCode=1;});

