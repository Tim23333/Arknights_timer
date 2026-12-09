const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

async function verifyBounds(page, header) {
  const bounds = await page.locator('#toast-stack').evaluate(async (stack, selector) => {
    const caption = parseFloat(getComputedStyle(document.documentElement, '::before').height) || 0;
    const headerBottom = selector ? document.querySelector(selector).getBoundingClientRect().bottom : 0;
    const protectedBottom = Math.max(caption, headerBottom);
    const mascotTop = () => stack.getBoundingClientRect().top + parseFloat(getComputedStyle(stack, '::before').top);
    const entry = stack.getAnimations()[0];
    if (entry) {
      entry.pause();
      entry.currentTime = 0;
    }
    const entering = mascotTop();
    if (entry) {
      entry.finish();
      await new Promise(requestAnimationFrame);
    }
    const rect = stack.getBoundingClientRect();
    return {protectedBottom, entering, top:mascotTop(), bottom:rect.bottom, height:innerHeight,
      left:rect.left, right:rect.right, width:innerWidth};
  }, header);
  assert.ok(bounds.entering >= bounds.protectedBottom && bounds.top >= bounds.protectedBottom,
    'mascot should clear the caption and controls for the entire entrance: ' + JSON.stringify(bounds));
  assert.ok(bounds.left >= 0 && bounds.right <= bounds.width && bounds.bottom <= bounds.height);
}

test('notification paper clears captions and wrapping toolbars in the workbench and logs', async () => {
  const service = await fixture();
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', headless:true});
    for (const {width, scale, caption} of [
      {width:1280, scale:1, caption:0}, {width:1100, scale:1.25, caption:30}, {width:375, scale:2, caption:30},
    ]) {
      const page = await browser.newPage({viewport:{width, height:640}, deviceScaleFactor:scale});
      // The production Electron window supplies this value via env(titlebar-area-height).
      await page.addInitScript(height => {
        document.addEventListener('DOMContentLoaded', () => document.documentElement.style.setProperty('--window-caption-height', height + 'px'));
      }, caption);
      await page.goto(service.url);
      await page.locator('[data-toast-preview=error]').evaluate(button => button.click());
      await page.locator('#toast-list .toast').first().waitFor();
      await verifyBounds(page, '.topbar');
      await page.getByRole('button', {name:'设置', exact:true}).evaluate(button => button.click());
      await page.locator('dialog[open] > #toast-stack').waitFor();
      await verifyBounds(page, null);
      await page.goto(new URL('logs.html', service.url).href);
      await page.locator('#logs-clear').click();
      await page.locator('#toast-list .toast').first().waitFor();
      await verifyBounds(page, '.clock-drawer');
      await page.close();
    }
  } finally {
    await browser?.close();
    await service.close();
  }
});

test('both log views render structured columns and separate overview from roguelike', async () => {
  const service = await fixture();
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', headless:true});
    const base = {ts:'2026-12-06T15:21:51.597+08:00', lvl:'warn', code:'CAPTURE.READ_FAILED', th:'MainThread'};
    for (const embedded of [true, false]) {
      const page = await browser.newPage({viewport:{width:1280,height:920}});
      const items = [
        {seq:1, text:'历史记录'},
        {seq:2, record:{...base, scope:'overview', msg:'通用采集失败', ctx:{attempt:2}, exc:{stack:'Traceback fixture'}}},
        {seq:3, record:{...base, scope:'roguelike', msg:'肉鸽采集失败'}},
      ];
      await page.route('**/api/command', async route => {
        const {action, params} = route.request().postDataJSON();
        if (action !== 'logs-read') return route.continue();
        await route.fulfill({json:{sessionId:'scoped-log-fixture', nextCursor:items.at(-1).seq,
          items:items.filter(item => item.seq > params.after), logPath:'fixture'}});
      });
      await page.goto(new URL(embedded ? '/' : '/logs.html', service.url).href);
      if (embedded) {
        await page.getByRole('button', {name:'设置', exact:true}).evaluate(button => button.click());
        await page.getByRole('button', {name:'实时日志', exact:true}).click();
      }
      const table = page.locator('#log-table');
      const rows = table.locator('tbody tr');
      await rows.nth(2).waitFor();
      assert.deepEqual(await table.locator('thead th').allTextContents(),
        ['序号','时间','级别','所属区间','错误码','线程','消息']);
      assert.deepEqual(await rows.locator('[data-column-key=scope]').allTextContents(), ['—','通用','肉鸽']);
      assert.equal(await rows.nth(1).locator('[data-column-key=time]').textContent(), '2026-12-06 15:21:51.597');
      await page.locator('#logs-scope').selectOption('overview');
      assert.equal(await rows.count(), 1);
      const summary = rows.locator('summary');
      await summary.click();
      await summary.focus();
      await rows.locator('pre').waitFor();
      assert.match(await rows.locator('pre').textContent(), /Traceback fixture/);
      items.push({seq:4, record:{...base, scope:'overview', msg:'继续采集'}});
      await rows.nth(1).waitFor();
      assert.equal(await summary.evaluate(node => document.activeElement === node && node.parentElement.open), true);
      await page.locator('#logs-scope').selectOption('roguelike');
      assert.deepEqual(await rows.locator('[data-column-key=message]').allTextContents(), ['肉鸽采集失败']);
      await page.close();
    }
  } finally {
    await browser?.close();
    await service.close();
  }
});
