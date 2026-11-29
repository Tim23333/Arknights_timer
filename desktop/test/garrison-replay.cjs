// Drive production UI through the same modules SSE route with display-only reports.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {once} = require('node:events');
const {pathToFileURL} = require('node:url');
const {spawnSync} = require('node:child_process');
const {fixture, open, desktop, python} = require('./harness.cjs');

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
  const engines = {garrison_enabled:true, protocol_enabled:true, protocol_tool:'auto', garrison_pc_only:false};
  const send = patch => stream.send({...engines,...patch}, 'captureEngines');
  const commands = [];
  const observe = request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/command') {
      const {action,params} = request.postDataJSON();
      if (action === 'capture-engine') commands.push(params);
    }
  };
  page.on('request', observe);
  try {
    send({protocol_status:'waiting_game'});
    await page.locator('#pet-menu').evaluate(menu => menu.showPopover());
    await page.getByRole('button',{name:'其他设置'}).click();
    const group = page.getByRole('group',{name:'卫戍引擎',exact:true});
    assert.equal(await group.getByRole('switch',{name:'仅检测 PC'}).count(),1);
    assert.equal(await group.getByRole('radio').count(),3);
    assert.equal(await page.locator('[data-engine="protocol"]').count(),0);
    const safe = page.getByRole('radio',{name:'抓包方式：安全模式'});
    await page.getByRole('switch',{name:'仅检测 PC'}).check();
    await page.locator('#pc-detection-help').waitFor();
    const target = page.locator('#adb-select');
    await target.filter({hasText:'选择PC端'}).waitFor({state:'attached'});
    send({garrison_pc_only:true,protocol_status:'pc_connected'});
    await page.locator('#adb-select[data-tone=pending]').waitFor({state:'attached'});
    assert.equal(await page.locator('#protocol-status').count(),0);
    await safe.check();
    await page.locator('#pc-detection-help').waitFor({state:'hidden'});
    send({protocol_tool:'safe',garrison_pc_only:true,protocol_status:'npcap_missing',
      pc_check:{state:'connected', checked_at_ms:Date.now()}});
    await page.locator('#adb-select[data-tone=online]').waitFor({state:'attached'});
    const dependencies = page.getByRole('region',{name:'依赖管理'});
    await dependencies.getByRole('button',{name:'检测状态'}).waitFor();
    await dependencies.getByRole('button',{name:/安装 Npcap/}).waitFor();
    send({protocol_status:'capture_unavailable'});
    const confirm = page.getByRole('button',{name:'切换并重试'});
    await confirm.waitFor();
    send({protocol_tool:'safe',garrison_pc_only:true,protocol_status:'waiting_match'});
    await page.waitForFunction(() => document.querySelector('[data-protocol-tool][value=safe]').checked);
    await confirm.click();
    await confirm.waitFor({state:'detached'});
    await page.getByRole('button',{name:'关闭运行设置'}).click();
    await target.click();
    const result = page.locator('#pc-target-status');
    await result.filter({hasText:'等待 PC 客户端核查结果'}).waitFor();
    send({protocol_tool:'safe',garrison_pc_only:true,
      pc_check:{state:'connected',checked_at_ms:Date.now()-9000}});
    await result.filter({hasText:'已失效'}).waitFor();
    send({garrison_pc_only:true,pc_check:{state:'waiting_game',checked_at_ms:Date.now()}});
    await result.filter({hasText:'等待 Arknights.exe 启动'}).waitFor();
    const reconnect = page.getByRole('button',{name:'重新核验并自动连接'});
    const path = '**/api/command';
    let attempts = 0;
    const recheck = route => {
      if (route.request().postDataJSON().action !== 'pc-reconnect') return route.continue();
      attempts++;
      if (attempts === 1) return route.fulfill({status:503,json:{error:'连接核验暂时不可用'}});
      return route.fulfill({json:{accepted:true,revision:2}});
    };
    await page.route(path,recheck);
    try {
      await reconnect.click();
      await result.filter({hasText:'连接核验暂时不可用'}).waitFor();
      await reconnect.click();
      await result.filter({hasText:'正在重新核验'}).waitFor();
      assert.equal(await reconnect.isDisabled(),true);
      await page.getByRole('button',{name:'关闭详情'}).click();
      await target.click();
      assert.equal(await reconnect.isDisabled(),true);
      send({garrison_pc_only:true,pc_check:{state:'connected',checked_at_ms:Date.now(),revision:1}});
      send({garrison_pc_only:true,pc_check:{state:'checking',checked_at_ms:0,revision:2}});
      assert.equal(await reconnect.isDisabled(),true);
      send({garrison_pc_only:true,pc_check:{state:'connected',checked_at_ms:Date.now(),revision:2}});
      await result.filter({hasText:'已核实'}).waitFor();
      assert.equal(await reconnect.isDisabled(),false);
      assert.equal(attempts,2);
    } finally {
      await page.unroute(path,recheck);
    }
    send({garrison_pc_only:false});
    await page.locator('#overlay').waitFor({state:'hidden'});
    assert.equal((await target.innerText()).trim(),'选择 ADB');
    assert.deepEqual(commands,[{engine:'garrison',key:'pc_only',value:true},
      {engine:'protocol',key:'tool',value:'safe'}]);
  } finally {
    page.off('request',observe);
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
    await page.locator('#page-garrison.active').waitFor();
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
      await page.waitForFunction(() => [...document.querySelectorAll('details.index-note[open]')]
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
    assert.deepEqual(errors,[]);
    return {eighth,missing,bossName:'歼灭机甲',full,partial,reset,reportRounds:15,errors};
  } finally {
    try { if(host) await host.close(); } finally { if(stream) await stream.close(); await service.close(); }
  }
}
(async()=>{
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

