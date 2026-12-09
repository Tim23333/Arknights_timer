const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('mode switching prompts only for an engine that still needs to be enabled', async t => {
  const service = await fixture();
  let browser;
  t.after(async () => { try { await browser?.close(); } finally { await service.close(); } });
  browser = await chromium.launch({channel:'chrome', headless:true});
  const page = await browser.newPage({viewport:{width:420,height:700}, reducedMotion:'reduce'});
  page.setDefaultTimeout(8000);
  const engines = {source:'pc', general_enabled:true, garrison_enabled:false,
    protocol_tool:'enhanced', protocol_status:'disabled'};
  const publish = (changes, revision) => service.command('operations ' + JSON.stringify({
    engines:{...engines, ...changes}, history:{sessionId:'breeze-prompt-replay', revision},
  }));
  publish({}, 1);
  await service.counts();

  const requests = [];
  let rejectFirst;
  let observedFirst;
  const firstRequest = new Promise(resolve => { observedFirst = resolve; });
  await page.route('**/api/command', route => {
    const body = route.request().postDataJSON();
    if (body.action !== 'capture-engine') return route.continue();
    requests.push(body.params);
    if (requests.length === 1) {
      return new Promise(resolve => {
        rejectFirst = () => resolve(route.fulfill({status:409, json:{error:'采集正在切换，请重试'}}));
        observedFirst();
      });
    }
    publish({garrison_enabled:true}, 2);
    return route.fulfill({status:200, json:{accepted:true}});
  });

  await page.goto(service.url);
  await page.locator('button.top-settings').press('Enter');
  const settings = page.locator('#settings-dialog');
  await settings.waitFor();
  const opener = settings.locator('[data-settings-view=general]');
  await opener.focus();
  const choose = mode => page.locator(`#pet-menu [data-page=${mode}]`).evaluate(button => button.click());
  const prompt = page.locator('dialog[data-breeze-prompt]');
  const primary = prompt.locator('.tl-confirm');

  await choose('garrison');
  await prompt.getByRole('heading',{name:'切换到卫戍模式'}).waitFor();
  assert.equal(await prompt.locator('#tl-dialog-message').textContent(), '需要开启卫戍引擎');
  assert.equal(await primary.textContent(), '开启并切换');
  assert.equal(await prompt.locator('.tl-cancel').evaluate(button => document.activeElement === button), true);
  assert.equal(await settings.evaluate(node => node.matches(':modal')), true);
  assert.equal(await prompt.evaluate(node => {
    const content = node.querySelector('.tl-dialog');
    const panel = content.getBoundingClientRect();
    const top = document.elementFromPoint(panel.left + 20,panel.top + 20);
    return node.matches(':modal') && node.contains(top) && panel.left >= 0 && panel.right <= innerWidth
      && getComputedStyle(content).backgroundColor !== 'rgb(255, 255, 255)';
  }), true);
  await page.keyboard.press('Escape');
  await prompt.waitFor({state:'detached'});
  assert.equal(requests.length, 0);
  assert.equal(await opener.evaluate(button => document.activeElement === button), true);
  assert.equal(await page.locator('#page-overview.active').count(), 1);

  await choose('garrison');
  await primary.click();
  await prompt.locator('[aria-busy=true]').waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await primary.isDisabled(), true);
  assert.equal(await page.locator('#page-overview.active').count(), 1);
  await firstRequest;
  assert.equal(requests.length, 1);
  await rejectFirst();
  await prompt.getByRole('alert').getByText('采集正在切换，请重试').waitFor();
  assert.equal(await page.locator('#page-overview.active').count(), 1);
  await primary.click();
  await page.locator('#page-garrison.active').waitFor();
  assert.deepEqual(requests, Array(2).fill({engine:'garrison',key:'enabled',value:true,source:'pc'}));
  assert.equal(await settings.isVisible(), true);

  await choose('roguelike');
  await page.locator('#page-roguelike.active').or(prompt).first().waitFor();
  assert.equal(await prompt.count(), 0);

  await choose('overview');
  await page.locator('#page-overview.active').or(prompt).first().waitFor();
  assert.equal(await prompt.count(), 0);

  publish({general_enabled:false, garrison_enabled:true}, 3);
  await settings.locator('[data-engine=general][data-engine-key=enabled]:enabled:not(:checked)').waitFor({state:'attached'});

  await choose('garrison');
  await page.locator('#page-garrison.active').or(prompt).first().waitFor();
  assert.equal(await prompt.count(), 0);
  assert.equal(requests.length, 2);

  await choose('overview');
  await prompt.getByRole('heading',{name:'切换到通用模式'}).waitFor();
  assert.equal(await prompt.locator('#tl-dialog-message').textContent(), '需要开启通用引擎');
  assert.equal(await primary.textContent(), '开启并切换');
  publish({source:'emulator', general_enabled:false}, 4);
  await page.waitForFunction(() => document.getElementById('target-select-label').textContent === '模拟器');
  await primary.click();
  await prompt.getByRole('alert').getByText('采集来源已切换，请取消后重新选择').waitFor();
  assert.equal(await page.locator('#page-garrison.active').count(), 1);
  assert.equal(requests.length, 2);
});
