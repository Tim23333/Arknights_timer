// Production HTTP entry and emitted renderer files, with an isolated offline SSE backend.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('playwright-core');
const {approveModeSwitch, fixture, desktop} = require('./harness.cjs');

const directory = path.resolve(desktop,'../.cache/frontend-unification/browser');
const temporary = path.join(directory,'temporary');
const summary = {screenshots:[], errors:[], failedResponses:[], requests:[], checks:[]};

async function snapshot(page, name) {
  await page.mouse.move(1,1);
  await page.evaluate(async () => {
    await document.fonts.ready;
    const roots = [document,...[...document.querySelectorAll('*')].map(node => node.shadowRoot).filter(Boolean)];
    await Promise.allSettled(roots.flatMap(root => [...root.querySelectorAll('img')]).filter(image => image.currentSrc && image.getClientRects().length).map(image => image.decode()));
    for (let pass = 0; pass < 2; pass++) {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      await Promise.allSettled(roots.flatMap(root => root.getAnimations()).filter(animation => Number.isFinite(animation.effect?.getTiming().iterations)).map(animation => animation.finished));
    }
    for (const animation of roots.flatMap(root => root.getAnimations())) {
      if (animation.effect?.getTiming().iterations === Infinity) { animation.pause(); animation.currentTime = 0; }
    }
    await new Promise(requestAnimationFrame);
  });
  const file = path.join(directory,name+'.png');
  await page.screenshot({path:file});
  summary.screenshots.push(file);
}

async function openWorkbench(page) {
  await page.locator('img.dshwv-img').hover();
  await page.locator('.dshwv-timeline-settings').click();
  await page.locator('#pet-menu:popover-open').waitFor();
}

(async () => {
  await fs.mkdir(temporary,{recursive:true});
  process.env.TEMP = process.env.TMP = process.env.TMPDIR = temporary;
  const service = await fixture();
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', headless:true, downloadsPath:temporary,
      env:{...process.env,TEMP:temporary,TMP:temporary,TMPDIR:temporary}});
    const context = await browser.newContext({viewport:{width:1280,height:800},deviceScaleFactor:1});
    await context.addInitScript(() => {
      const Original = window.EventSource;
      window.testStreamConstructors = [];
      window.EventSource = class extends Original {
        constructor(...args) { super(...args); window.testStreamConstructors.push(String(args[0])); }
      };
    });
    const page = await context.newPage();
    page.setDefaultTimeout(7000);
    const attach = target => {
      target.on('pageerror',error => summary.errors.push(error.message));
      target.on('response',response => {
        if (response.status() >= 400) summary.failedResponses.push([response.status(),response.url()]);
      });
    };
    context.on('page',attach);
    attach(page);
    page.on('request',request => summary.requests.push(new URL(request.url()).pathname));
    await page.goto(new URL('?preview=1',service.url).href);
    await page.locator('img.dshwv-img').waitFor({state:'visible'});
    await page.waitForFunction(() => document.querySelector('#global-frame')?.textContent.includes('120'));
    await snapshot(page,'1280-100-Chrome-overview');
    assert.equal(await page.locator('.dshwv-root').count(),1);
    const sheets = await page.locator('link[data-breeze-plugin="style"]').evaluateAll(links => links.map(link => new URL(link.href).pathname));
    assert.equal(sheets.length,4);
    assert.equal(new Set(sheets).size,4);
    assert.ok(sheets.every(value => value.startsWith('/plugins/breeze/src/')));
    summary.checks.push('production entry mounts one independent companion and four unique plugin styles');

    await openWorkbench(page);
    await snapshot(page,'1280-100-Chrome-workbench');
    await page.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(page, 'garrison');
    await page.locator('#page-garrison.active').waitFor();
    const map = page.locator('#garrison-map-panel');
    if (!await map.evaluate(panel => panel.open)) await map.locator(':scope > summary').click();
    await page.waitForFunction(() => {
      const root = document.querySelector('#garrison-map').shadowRoot;
      return root?.querySelector('.scene')?.children.length && [...root.querySelectorAll('link')].every(link => link.sheet);
    });
    await snapshot(page,'1280-100-Chrome-garrison');
    const report = page.locator('#garrison-analytics');
    await report.locator(':scope > summary').click();
    await page.locator('#beta-rounds-table-host table tbody tr').first().waitFor();
    assert.equal(await page.locator('#beta-rounds-table-host table tbody tr').count(),16);
    summary.checks.push('garrison map and preview report use the consolidated renderer and resource catalog');

    await openWorkbench(page);
    await page.locator('#pet-menu [data-page=overview]').click();
    await approveModeSwitch(page, 'overview');
    await openWorkbench(page);
    await page.locator('#pet-menu [data-action=settings]').click();
    await page.locator('#settings-dialog[open]').waitFor();
    await snapshot(page,'1280-100-Chrome-settings');
    await page.locator('[data-settings-view=logs]').click();
    const popup = context.waitForEvent('page');
    await page.locator('#logs-window').click();
    const logs = await popup;
    logs.setDefaultTimeout(7000);
    await logs.waitForURL('**/logs.html');
    await logs.locator('#logs-search').fill('统一前端');
    assert.deepEqual(await logs.evaluate(() => testStreamConstructors),[]);
    await logs.close();
    await page.locator('button[data-dismiss-settings]').click();
    await page.locator('#settings-dialog').waitFor({state:'hidden'});

    await page.locator('img.dshwv-img').click();
    await page.locator('.dshwv-timeline-clock:visible').waitFor();
    await snapshot(page,'1280-100-Chrome-clock');
    const counts = await service.counts();
    assert.deepEqual(counts,{clock:1,modules:1});
    assert.equal(await page.evaluate(() => testStreamConstructors.filter(url => url.includes('/stream/clock')).length),1);
    assert.equal(await page.evaluate(() => testStreamConstructors.filter(url => url.includes('/stream/modules')).length),1);
    summary.checks.push('shared clock and logs do not create duplicate SSE subscriptions');

    const timeline = await context.newPage();
    timeline.setDefaultTimeout(7000);
    await timeline.goto(new URL('/timeline-tool/',service.url).href);
    await timeline.locator('.app-header h1').waitFor();
    const stage = timeline.getByPlaceholder('例如 1-7');
    await stage.fill('TEST-1');
    await timeline.waitForFunction(() => localStorage.getItem('ak_strategy_workspace_v1')?.includes('TEST-1'));
    await timeline.reload();
    assert.equal(await timeline.getByPlaceholder('例如 1-7').inputValue(),'TEST-1');
    assert.deepEqual(await timeline.evaluate(() => testStreamConstructors),[]);
    await timeline.close();
    summary.checks.push('Vue timeline editor loads from the same production server and persists its workspace');

    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
    assert.equal(await page.locator('.dshwv-root').count(),0);
    await Promise.all([page.waitForEvent('load'), page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})))]);
    await page.locator('img.dshwv-img').waitFor({state:'visible'});
    assert.equal(await page.locator('.dshwv-root').count(),1);
    assert.equal(await page.locator('link[data-breeze-plugin="style"]').count(),4);
    summary.checks.push('pagehide unload and persisted pageshow restore exactly one companion');

    assert.deepEqual(summary.errors,[]);
    assert.deepEqual(summary.failedResponses,[]);
    summary.requests = [...new Set(summary.requests)];
    await fs.writeFile(path.join(directory,'results.json'),JSON.stringify(summary,null,2));
    console.log(JSON.stringify({checks:summary.checks,screenshots:summary.screenshots.length,errors:summary.errors.length,failedResponses:summary.failedResponses.length},null,2));
  } finally {
    await browser?.close();
    await service.close();
  }
})().catch(async error => {
  summary.failure = error.stack;
  await fs.mkdir(directory,{recursive:true});
  await fs.writeFile(path.join(directory,'results.json'),JSON.stringify(summary,null,2));
  console.error(error);
  process.exitCode = 1;
});
