const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('the home wordmark sweeps only its lettering and respects reduced motion', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome'});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.goto(new URL('?preview=1&view=garrison', service.url).href);
  const home = page.getByRole('button', {name:'微风的工具包', exact:true});
  const ink = home.locator('.gold-foil');
  await ink.waitFor({timeout:5000});
  const image = ink.locator('img');
  assert.equal(await image.getAttribute('alt'), '微风的工具包');
  const mask = await ink.evaluate(el => getComputedStyle(el, '::after').maskImage);
  assert.ok(mask.includes(await image.evaluate(el => el.currentSrc)));
  assert.equal(await home.locator('.gold-foil img').count(), 1);
  const duration = el => getComputedStyle(el, '::after').animationDuration;
  assert.equal(await home.locator('.gold-foil:not([data-foil-rest])').evaluate(duration), '2s');

  await home.locator('.gold-foil[data-foil-rest]').waitFor({timeout:5000});
  const pause = await ink.evaluate(el => parseFloat(el.style.getPropertyValue('--foil-rest')));
  assert.ok(pause >= 1 && pause <= 4);
  await home.locator('.gold-foil:not([data-foil-rest])').waitFor({timeout:5000});

  await page.locator('#garrison-analytics > summary').click();
  const you = page.locator('.beta-self-badge .gold-foil').first();
  await you.waitFor();
  const gradient = el => getComputedStyle(el, '::after').backgroundImage;
  assert.equal(await you.evaluate(gradient), await ink.evaluate(gradient));
  assert.equal(await page.locator('.beta-self-badge .gold-foil:not([data-foil-rest])').first().evaluate(duration), '1s');
  await page.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await ink.evaluate(el => getComputedStyle(el, '::after').animationName), 'none');
  assert.equal(await you.evaluate(el => getComputedStyle(el, '::after').animationName), 'none');
  assert.equal(await image.isVisible(), true);
  await home.click();
  await page.locator('#page-overview.active').waitFor();
});
