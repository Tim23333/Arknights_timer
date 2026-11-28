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
      await page.locator('[data-action=settings]').evaluate(button => button.click());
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
