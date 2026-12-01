// Production renderer against an isolated HTTP/SSE replay, including independent consumers.
const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('operations replay uses real HTTP, separates source units, and catches up after reopening', {timeout:40000}, async () => {
  const service = await fixture();
  let browser;
  const errors = [];
  try {
    browser = await chromium.launch({channel:'chrome',headless:true});
    const context = await browser.newContext({viewport:{width:1000,height:760}});
    const open = async () => {
      const page = await context.newPage();
      page.on('pageerror',error => errors.push(error.message));
      page.setDefaultTimeout(7000);
      const requests = [];
      page.on('request',r => { if (new URL(r.url()).pathname === '/api/operations/metrics') requests.push(r); });
      await page.goto(service.url);
      await page.locator('.top-settings').click();
      await page.locator('[data-settings-view="metrics"]').click();
      return {page,requests};
    };
    const engines = {general_enabled:true,garrison_enabled:true,garrison_pc_only:true,protocol_tool:'safe',protocol_status:'capturing'};
    const first = {segmentId:'battle', mode:'running',effectiveHz:2/3,seconds:3,measuredAt:90,lastNewAt:89,
      rounds:6,duplicateFrames:2,newFrames:2,failedRounds:1,recoveredRounds:1};
    const zero = {...first,effectiveHz:0,newFrames:0,duplicateFrames:6,measuredAt:100,segmentId:'rebound'};
    const pc = {segmentId:'pc',mode:'listening',messageHz:6,seconds:3,measuredAt:100,lastNewAt:99,
      metricLabel:'已解码业务消息',catchUp:true,messages:18};
    const series = {general:[first,{...first,mode:'paused',effectiveHz:null,measuredAt:93},
      {segmentId:'battle',mode:'gap',reason:'source_unavailable',measuredAt:94},zero],device:[],protocol:[pc]};
    const publish = (revision,now,series,options=engines) => service.command('operations ' + JSON.stringify({
      history:{sessionId:'offline-qa',revision,now,series},engines:options}));
    publish(0,99,{general:[],device:[],protocol:[]});
    const {page,requests} = await open();
    const comparison = page.locator('#operations-comparison');
    await comparison.waitFor();
    await comparison.getByText(/等待/).first().waitFor();
    publish(1,100,series);
    await page.getByText('6 条/秒',{exact:true}).waitFor();
    await page.locator('#operations-comparison-plot').waitFor();
    const legend = page.locator('#operations-comparison-legend');
    assert.match(await legend.innerText(),/通用/);
    assert.match(await legend.innerText(),/卫戍/);
    assert.match(await legend.innerText(),/左轴.*帧\/秒.*右轴.*条\/秒/);
    const comparePlot = page.locator('#operations-comparison-plot');
    const readings = page.locator('#operations-comparison-readout');
    await comparePlot.focus();
    await page.keyboard.press('Home');
    assert.match(await readings.innerText(), /0 秒.*0\.67 帧\/秒（0）.*6 条\/秒（0）/);
    await page.keyboard.press('ArrowRight');
    await page.keyboard.press('ArrowRight');
    assert.match(await readings.innerText(), /10 秒.*0 帧\/秒（-0\.67）.*无观测/);
    await page.keyboard.press('End');
    assert.match(await readings.innerText(), /13 秒.*0 帧\/秒（-0\.67）.*无观测/);
    assert.match(await page.locator('#operations-sources').innerText(),/0 帧\/秒/);
    await page.locator('#operations-plot').focus();
    await page.keyboard.press('Home');
    assert.match(await page.locator('#operations-cursor').innerText(), /0.67 帧\/秒/);
    await page.keyboard.press('ArrowRight');
    assert.match(await page.locator('#operations-cursor').innerText(), /暂停/);
    await page.keyboard.press('ArrowRight');
    assert.match(await page.locator('#operations-cursor').innerText(), /中断/);
    await page.keyboard.press('End');
    assert.match(await page.locator('#operations-cursor').innerText(), /0 帧\/秒.*6 条\/秒/);
    const box = await page.locator('#operations-plot').boundingBox();
    await page.mouse.move(box.x + box.width - 16 - (box.width - 52) * 2 / 300, box.y + 45);
    assert.match(await page.locator('#operations-cursor').innerText(), /0 帧\/秒.*6 条\/秒/);
    await page.locator('#operations-detail summary').click();
    await page.getByText('该窗口包含补收消息').waitFor();
    const stableRequests = requests.length;
    await page.waitForTimeout(1150);
    assert.equal(requests.length,stableRequests,'no timer polling while the revision remains unchanged');

    const other = await open();
    await other.page.getByText('6 条/秒',{exact:true}).waitFor();
    await page.locator('[data-settings-view="general"]').click();
    const hiddenRequests = requests.length;
    const newer = {...series,protocol:[pc,{...pc,messageHz:0,messages:0,catchUp:false,measuredAt:103}]};
    publish(2,103,newer);
    await other.page.getByText('0 条/秒',{exact:true}).waitFor();
    assert.equal(requests.length,hiddenRequests,'hidden panel must not read history');
    await page.locator('[data-settings-view="metrics"]').click();
    await page.getByText('0 条/秒',{exact:true}).waitFor();
    assert.ok(requests.length > hiddenRequests);
    await page.setViewportSize({width:390,height:720});
    assert.ok(await page.locator('#operations-metrics').evaluate(el => el.scrollWidth <= el.clientWidth+1));
    await page.route('**/api/operations/metrics', route => route.fulfill({status:503,body:'{}'}), {times:1});
    await page.locator('[data-settings-view="general"]').click();
    await page.locator('[data-settings-view="metrics"]').click();
    await page.locator('#operations-fetch-error button').click();
    await page.locator('#operations-fetch-error').waitFor({state:'hidden'});
    const diagnostics = [];
    await page.route('**/api/diagnostics/event', route => {
      diagnostics.push(route.request().postDataJSON());
      return route.fulfill({json:{ok:true}});
    });
    await page.route('**/api/operations/metrics', route => route.fulfill({json:{
      sessionId:'offline-qa', revision:2, now:103, series:{general:[null],device:[],protocol:[]},
    }}), {times:1});
    await page.locator('[data-settings-view="general"]').click();
    await page.locator('[data-settings-view="metrics"]').click();
    await page.locator('#operations-fetch-error').waitFor();
    await page.locator('#operations-fetch-error button').click();
    await page.locator('#operations-fetch-error').waitFor({state:'hidden'});
    assert.deepEqual(diagnostics.map(d => d.event),['ui.request_failed']);
    const device = {segmentId:'device',mode:'combat',seconds:3,measuredAt:104,effectiveHz:4,newFrames:12};
    publish(3,104,{...newer,device:[device]},{...engines,garrison_pc_only:false,protocol_tool:'auto'});
    await page.locator('#operations-sources').getByText('4 帧/秒',{exact:true}).waitFor();
    assert.match(await legend.innerText(), /卫戍设备/);
    assert.doesNotMatch(await legend.innerText(), /条\/秒/);
    publish(4,104,newer,{...engines,garrison_enabled:false});
    await comparison.waitFor({state:'hidden'});
    assert.ok(await page.locator('#operations-plot').isVisible());
    publish(5,104,newer,{...engines,general_enabled:false,garrison_enabled:false});
    await page.getByText('采集引擎已关闭',{exact:true}).waitFor();
    assert.ok(await page.locator('#operations-dashboard').isHidden());
    const brief = {...zero, seconds:0.25, measuredAt:105};
    const burst = {...pc, seconds:0.125, measuredAt:106, messageHz:8, messages:1};
    publish(6,106,{general:[brief],device:[],protocol:[burst]});
    await page.getByText('8 条/秒',{exact:true}).waitFor();
    await comparePlot.waitFor();
    await comparePlot.focus();
    await page.keyboard.press('End');
    assert.match(await readings.innerText(), /0\.25 秒.*0 帧\/秒（0）.*无观测/);
    // Return revision 7 via HTTP while the stream still advertises revision 6.
    const ahead = {general:[brief],device:[],protocol:[{...burst,messageHz:16,messages:2}]};
    await page.route('**/api/operations/metrics', route => route.fulfill({json:{
      sessionId:'offline-qa',revision:7,now:106,series:ahead,
    }}), {times:1});
    await page.locator('[data-settings-view="general"]').click();
    await page.locator('[data-settings-view="metrics"]').click();
    await page.getByText('16 条/秒',{exact:true}).waitFor();
    const aheadRequests = requests.length;
    publish(7,106,ahead);
    await page.waitForFunction(() => {
      const term = [...document.querySelectorAll('#operations-diagnostic-rows dt')].find(el => el.textContent === '模块流已接收');
      return term?.nextElementSibling?.textContent === '7';
    });
    await page.waitForTimeout(1150);
    assert.equal(requests.length,aheadRequests,'history already covers the incoming stream revision');
    assert.deepEqual(errors,[]);
  } finally {
    await browser?.close();
    await service.close();
  }
});
