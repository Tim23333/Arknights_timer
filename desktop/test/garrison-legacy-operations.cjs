const test = require('node:test');
const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('legacy deployments render in live, last battle and imported reports using the recorded local seat', async () => {
  const service = await fixture();
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', headless:true});
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const base = {captureSessionId:'legacy-fixture', round:3, selfSeat:1, phase:4,
      phaseLabel:'本席战斗', players:[], meta:{collectionState:'current'}};
    const event = {id:1, type:'开战部署', seat:1, round:3, chessId:'fixture-A', sourceFrame:0, position:{x:1,y:2}};
    const records = [event, {...event, id:2, chessId:'fixture-B', position:{x:3,y:4}},
      {...event, id:3, type:'重新部署', sourceFrame:200}, {...event, id:4, seat:2, chessId:'other-seat'}];
    let garrison = {...base, status:'active', records};
    await page.route('**/api/state', async route => {
      const response = await route.fetch();
      await route.fulfill({response, json:{...await response.json(), garrison}});
    });
    const section = page.locator('#garrison-record');
    const inspect = async () => {
      if (!await section.evaluate(node => node.open)) await section.locator(':scope > summary').click();
      await section.getByText('开战阵容', {exact:true}).waitFor();
      const contents = await section.innerText();
      assert.match(contents, /第 3 回合 · 2 条/);
      assert.match(contents, /fixture-A \(1, 2\)、fixture-B \(3, 4\)/);
      assert.match(contents, /重新部署/);
      assert.doesNotMatch(contents, /other-seat/);
    };
    await page.goto(new URL('?view=garrison', service.url).href);
    await inspect();
    garrison = {status:'waiting', lastBattle:{...base, records, finished:true}};
    await page.reload();
    await inspect();

    const betaReport = {captureSessionId:base.captureSessionId, capture:{self:1,round:3}, records};
    garrison = {status:'waiting', lastBattle:{...base,selfSeat:null,betaReport,finished:true}};
    await page.reload();
    await inspect();
    garrison = {status:'waiting', lastBattle:{...base,selfSeat:null,
      betaReport:{...betaReport,captureSessionId:'other-session'},finished:true}};
    await page.reload();
    if (!await section.evaluate(node => node.open)) await section.locator(':scope > summary').click();
    await section.getByText('暂无符合条件的本席操作。').waitFor();

    const analytics = page.locator('#garrison-analytics');
    if (!await analytics.evaluate(node => node.open)) await analytics.locator(':scope > summary').click();
    const report = {captureSessionId:'history-fixture', capture:{round:3,self:1}, players:{1:'本席'},
      rounds:{3:{phase:'self'}}, records:records.map(row => ({...row, chessId:row.chessId.replace('fixture', 'import')}))};
    const upload = value => page.locator('#beta-report-input').setInputFiles({name:'legacy.json',
      mimeType:'application/json', buffer:Buffer.from(JSON.stringify(value))});
    await upload(report);
    await section.getByText('import-A (1, 2)、import-B (3, 4)', {exact:true}).waitFor();
    await upload({...report, capture:{round:3}});
    await section.getByText('暂无符合条件的本席操作。').waitFor();
    assert.equal(await section.locator('table').count(), 0);
  } finally {
    await browser?.close();
    await service.close();
  }
});

test('a terminal scene clears the live round placeholder and archived Boss totals agree across views', async () => {
  const service = await fixture();
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', headless:true});
    const page = await browser.newPage();
    await page.goto(new URL('?view=garrison', service.url).href);
    const values = await page.evaluate(async () => {
      const {createOperationLog} = await import('/features/garrison/operationLog.mjs');
      const {createBossDetail} = await import('/features/garrison/analytics/bossDetail.mjs');
      const host = document.createElement('div'), select = document.createElement('select');
      select.append(new Option('全部操作', ''));
      const operations = createOperationLog(host, select, () => ({}));
      const live = {session:'fixture', round:4, selfSeat:1, recordsVersion:2, records:[]};
      operations.update(live);
      const liveRound = host.querySelector('summary')?.textContent;
      operations.update({...live, settlement:'本局已结束'});
      const ended = host.textContent;
      const detail = document.createElement('div'), show = createBossDetail(detail, () => {});
      const report = {capture:{self:1}, players:{1:'甲',2:'乙'}, rounds:{14:{phase:'boss',
        boss_damage:{1:0,2:350}, boss_protocol_rank:[{player:1,identifier:2,damage:900}]}}};
      show(report, 14, [1,2], 1, 'archive');
      const zero = detail.querySelector('.beta-boss-sources p').textContent;
      show(report, 14, [1,2], 2, 'archive');
      const positive = detail.querySelector('.beta-boss-sources p').textContent;
      const missingReport = {...report, rounds:{14:{phase:'boss',boss_protocol_rank:report.rounds[14].boss_protocol_rank}}};
      show(missingReport, 14, [1,2], 1, 'other');
      return {liveRound, ended, zero, positive, missing:detail.querySelector('.beta-boss-sources p').textContent};
    });
    assert.deepEqual(values, {liveRound:'第 4 回合 · 0 条', ended:'暂无符合条件的本席操作。',
      zero:'结算伤害 0', positive:'结算伤害 350', missing:'结算伤害 —'});
  } finally {
    await browser?.close();
    await service.close();
  }
});
