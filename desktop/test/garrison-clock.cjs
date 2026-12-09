const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('the garrison clock advances without a scene update and discards a retired board', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const emit = (topic, value) => service.command('garrison-replay ' + JSON.stringify([topic, value]));
  const engines = {source:'pc', general_enabled:false, garrison_enabled:true,
    protocol_tool:'enhanced', protocol_status:'capturing', pc_capture:{state:'idle'}};
  const scene = {status:'active', captureSessionId:'match', stageId:'stage', modeId:'mode_multi_normal',
    phase:4, round:1, clockGeneration:1, meta:{target:'pc', captureMode:'enhanced', collectionState:'current'}};
  const sample = (clockGeneration, sourceFrame, seconds) => ({
    clockGeneration, captureSessionId:'match', battleClock:{sourceFrame, seconds},
  });
  const publishEngines = (options, revision) => service.command('operations ' + JSON.stringify({
    engines:{...engines, ...options}, history:{sessionId:'garrison-clock-replay', revision},
  }));
  publishEngines({}, 1);
  await service.counts();
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(7000);
  await page.goto(new URL('?view=garrison', service.url).href);
  const readout = page.locator('#pet-floating-clock');
  const frame = value => readout.getByText(value,{exact:true}).waitFor();
  const ready = () => frame('卫戍引擎已就绪');
  emit('garrison', scene);
  await ready();
  emit('garrison_clock', sample(1, 30, 1));
  await frame('F30');
  await page.evaluate(() => {
    window.shopWrites = 0;
    new MutationObserver(() => window.shopWrites++).observe(document.querySelector('#garrison-shop'),
      {childList:true, characterData:true, subtree:true});
  });
  emit('garrison_clock', sample(1, 31, 1.03));
  await frame('F31');
  await frame('00:01.03');
  assert.equal(await page.evaluate(() => window.shopWrites), 0);
  emit('garrison', {...scene, round:2, clockGeneration:2});
  await ready();
  emit('garrison_clock', sample(2, 2, .07));
  await frame('F2');
  emit('garrison_clock', null);
  await ready();
  emit('garrison_clock', sample(2, 3, .1));
  await frame('F3');
  publishEngines({garrison_enabled:false}, 2);
  await frame('卫戍引擎已关闭');
});
