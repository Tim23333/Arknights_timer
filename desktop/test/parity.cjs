const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const {approveModeSwitch,  fixture, open, quantiles, desktop, python } = require('./harness.cjs');
const {evaluate} = require('./evaluate-parity.cjs');
const {normalizeHorizontalScroll} = require('./parity-scroll.cjs');
const out = path.join(desktop, 'out', 'qa', 'parity');

const metrics = {};
async function snap(p, host, view, label, {directory=out} = {}) {
  await p.bringToFront();
  await p.evaluate(async () => {
    await document.fonts.ready;
    await Promise.allSettled(
      [...document.images]
        .filter((image) => image.currentSrc && image.getClientRects().length)
        .map((image) => image.decode())
    );
  });
  await p.mouse.move(1, 1);
  const geometry=await normalizeHorizontalScroll(p);
  assert.ok(geometry.after.every(node=>Math.abs(node.scrollLeft)<.1),'Screenshot horizontal scroll did not normalize');
  const file = path.join(directory, view + '-' + host + '-' + label + '.png');
  await fs.mkdir(directory,{recursive:true});
  await fs.writeFile(file.replace(/\.png$/,'.capture.json'),JSON.stringify(geometry,null,2));
  // Native capture uses the measured DPR in both hosts. Playwright's Electron
  // screenshot helper otherwise rescales to CSS pixels when no context exists.
  await p.evaluate(async () => {
    const animations = () => {
      const found = new Set();
      const visit = root => {
        for (const animation of root.getAnimations()) found.add(animation);
        for (const node of root.querySelectorAll('*')) if (node.shadowRoot) visit(node.shadowRoot);
      };
      visit(document);
      return [...found];
    };
    const transientAnimations = animations()
      .filter(
        (a) =>
          Number.isFinite(a.effect?.getTiming().iterations) &&
          a.playState === 'running'
      );
    await Promise.race([
      Promise.allSettled(transientAnimations.map((a) => a.finished)),
      new Promise((resolve) => setTimeout(resolve, 500))
    ]);
    window.__qaAnimations = animations()
      .filter(
        (a) =>
          a.effect?.getTiming().iterations === Infinity &&
          a.playState === 'running'
      )
      .map((animation) => {
        const time = animation.currentTime;
        animation.pause();
        animation.currentTime = 0;
        return { animation, time };
      });
    await new Promise(requestAnimationFrame);
  });
  const cdp = await p.context().newCDPSession(p);
  try {
    const { data } = await cdp.send('Page.captureScreenshot', {
      format: 'png'
    });
    await fs.writeFile(file, Buffer.from(data, 'base64'));
  } finally {
    await cdp.detach();
    await p.evaluate(() => {
      for (const { animation, time } of window.__qaAnimations) {
        animation.currentTime = time;
        animation.play();
      }
      delete window.__qaAnimations;
    });
  }
  console.log(host, view, label);
}
async function clockRun(p, s) {
  await p.evaluate(() => {
    window.__qaClock.samples = [];
  });
  s.command('start');
  try {
    await p.waitForFunction(() => window.__qaClock.samples.length >= 80, null, {
      timeout: 12000
    });
  } finally {
    s.command('pause');
  }
  const a = await p.evaluate(() => window.__qaClock.samples);
  return {
    sourceToDomMs: quantiles(a.map((x) => x.total)),
    receiveToDomMs: quantiles(a.map((x) => x.dom))
  };
}
async function tableRun(p) {
  return p.evaluate(async () => {
    const { createTableRenderer } = await import('/shared/components/tableRenderer.mjs');
    const panel = document.querySelector('#page-overview');
    const table = document.createElement('table');
    table.className = 'data-table';
    panel.prepend(table);
    table.createTHead();
    table.createTBody();
    try {
      const renderer = createTableRenderer(table);
      const cols = Array.from({ length: 12 }, (_, i) => ({
        key: 'v' + i,
        label: '数值' + i,
        width: 72
      }));
      const rows = Array.from({ length: 120 }, (_, id) =>
        Object.fromEntries([
          ['id', id + 1],
          ...cols.map((c, j) => [c.key, id * 12 + j])
        ])
      );
      const samples = [];
      let last = 0;
      for (let i = 0; i < 110; i++) {
        const f = await new Promise(requestAnimationFrame);
        for (let j = i % 10; j < 120; j += 10) rows[j].v3++;
        const start = performance.now();
        renderer.update(cols, rows, (r, c) => r[c.key]);
        table.getBoundingClientRect();
        if (i >= 20)
          samples.push({ ms: performance.now() - start, interval: f - last });
        last = f;
      }
      return samples;
    } finally {
      table.remove();
    }
  });
}
async function runHost(name, view, size, scale) {
  const s = await fixture();
  let host;
  const errors = [];
  try {
    host = await open(name, s, size, scale);
    const p = host.p;
    p.on('pageerror', (e) => errors.push(e.message));
    const wb = async () => {
      await p.locator('img.dshwv-img').hover();
      await p.locator('.dshwv-timeline-settings').click();
    };
    await p.addInitScript(() => {
      let seed = 2407;
      Math.random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2**32);
      const Native = window.EventSource,
        pending = new Map();
      window.__qaClock = { samples: [] };
      window.EventSource = class extends Native {
        constructor(...a) {
          super(...a);
          if (String(a[0]).includes('/stream/clock'))
            this.addEventListener('message', (e) => {
              const { data } = JSON.parse(e.data);
              if (data?.qaMs) {
                pending.set(data.fixedFrame, {
                  stamp: data.qaMs,
                  rx: performance.now()
                });
                if (pending.size > 100)
                  pending.delete(pending.keys().next().value);
              }
            });
        }
      };
      window.addEventListener('DOMContentLoaded', () => {
        const el = document.querySelector('#global-frame');
        if (!el) return;
        new MutationObserver(() => {
          const frame = Number(el.textContent.match(/\d+$/)?.[0]);
          const mark = pending.get(frame);
          if (mark) {
            window.__qaClock.samples.push({
              total: Date.now() - mark.stamp,
              dom: performance.now() - mark.rx
            });
            pending.delete(frame);
          }
        }).observe(el, { childList: true, characterData: true, subtree: true });
      });
    });
    await p.goto(new URL('?preview=1', s.url).href);
    await p.locator('img.dshwv-img').waitFor();
    await p.waitForFunction(() =>
      document.querySelector('#global-frame')?.textContent.includes('120')
    );
    await snap(p, name, view, 'overview');
    await wb();
    await p.getByRole('group', { name: '模式切换' }).waitFor();
    await snap(p, name, view, 'workbench');
    await p.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(p, 'garrison');
    await p.locator('#page-garrison.active').waitFor();
    const map = p.locator('#garrison-map-panel');
    if (!await map.evaluate(panel => panel.open)) await map.locator(':scope > summary').click();
    await p.waitForFunction(() => {
      const root = document.querySelector('#garrison-map').shadowRoot;
      return (
        root?.querySelector('.scene')?.children.length &&
        [...root.querySelectorAll('link')].every((link) => link.sheet)
      );
    });
    await p.evaluate(async () => {
      const root = document.querySelector('#garrison-map').shadowRoot;
      await Promise.allSettled(
        [...root.querySelectorAll('img')]
          .filter((image) => image.currentSrc)
          .map((image) => image.decode())
      );
      // Map tiles enter perspective over 400 ms; transitionend then refits the board.
      for (let pass = 0; pass < 2; pass++) {
        await new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(resolve))
        );
        const finite = root
          .getAnimations()
          .filter((a) => Number.isFinite(a.effect?.getTiming().iterations));
        await Promise.allSettled(finite.map((a) => a.finished));
      }
    });
    await snap(p, name, view, 'garrison');
    const report = p.locator('#garrison-analytics');
    await report.locator(':scope > summary').click();
    const matrix = p.locator('#beta-rounds-table-host table tbody tr');
    await matrix.first().waitFor();
    assert.equal(await matrix.count(), 16); // Fifteen rounds plus the totals row.
    const boss = p.locator('.beta-round-disclosure[data-round="14"]');
    await boss.click();
    await p.getByRole('heading',{name:'官方排行'}).waitFor();
    await p.locator('#beta-expanded-round').scrollIntoViewIfNeeded();
    await snap(p, name, view, 'boss');
    await boss.click();
    await p.locator('#beta-tab-rounds').click();
    await matrix
      .first()
      .evaluate((el) =>
        el.scrollIntoView({ block: 'center', behavior: 'instant' })
      );
    await snap(p, name, view, 'report');
    await wb();
    await p.locator('#pet-menu [data-page=overview]').click();
    await approveModeSwitch(p, 'overview');
    await wb();
    await p.locator('#pet-menu [data-action=settings]').click();
    await p.locator('#settings-dialog[open]').waitFor();
    await snap(p, name, view, 'settings');
    await p.locator('button[data-dismiss-settings]').click();
    await p.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await wb();
    await p.locator('#pet-menu [data-action=settings]').click();
    await p.locator('[data-settings-view=logs]').click();
    await p.locator('#logs-search').fill('验收');
    const owner = name === 'Electron' ? host.browser : p.context();
    const popup = owner.waitForEvent(name === 'Electron' ? 'window' : 'page');
    await p.locator('#logs-window').click();
    const logs = await popup;
    await logs.waitForURL('**/logs.html');
    await logs.locator('#logs-search').fill('检索');
    await logs.close();
    assert.deepEqual(await s.counts(), { clock: 1, modules: 1 });
    await p.locator('button[data-dismiss-settings]').click();
    await p.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await p.locator('img.dshwv-img').click();
    await p.locator('.dshwv-timeline-clock:visible').waitFor();
    await snap(p, name, view, 'clock');
    const a = await p.locator('img.dshwv-img').boundingBox();
    await p.mouse.move(a.x + a.width * 0.6, a.y + a.height * 0.6);
    await p.mouse.down();
    await p.mouse.move(a.x + a.width * 0.6 - 45, a.y + a.height * 0.6 - 75, {
      steps: 12
    });
    await p.mouse.up();
    await p.waitForFunction(
      (old) =>
        Math.abs(
          document.querySelector('img.dshwv-img').getBoundingClientRect().y -
            old
        ) > 10,
      a.y
    );
    if (view === '1280-100') {
      await p.bringToFront();
      await p.locator('#overview-global > summary').click();
      const interactionMs = [];
      s.command('start');
      for (let i = 0; i < 12; i++) {
        await p.evaluate(() => {
          window.__qaInput = null;
          const button = document.querySelector('.dshwv-timeline-settings');
          button.addEventListener(
            'pointerdown',
            () => {
              const start = performance.now();
              const after = () => {
                if (
                  document.querySelector('#pet-menu')?.getClientRects().length
                ) {
                  requestAnimationFrame(() => {
                    window.__qaInput = performance.now() - start;
                  });
                } else {
                  requestAnimationFrame(after);
                }
              };
              requestAnimationFrame(after);
            },
            { once: true }
          );
        });
        await wb();
        await p.waitForFunction(() => typeof window.__qaInput === 'number');
        interactionMs.push(await p.evaluate(() => window.__qaInput));
        await p.keyboard.press('Escape');
        await p.locator('#pet-menu').waitFor({ state: 'hidden' });
      }
      s.command('pause');
      const runs = [];
      for (let i = 0; i < 5; i++) {
        console.log(name, 'clock run', i + 1);
        const clock = await clockRun(p, s);
        console.log(name, 'table run', i + 1);
        const data = await tableRun(p);
        runs.push({
          ...clock,
          tableMs: quantiles(data.map((x) => x.ms)),
          rafMs: quantiles(data.map((x) => x.interval)),
          over33: data.filter((x) => x.interval > 33).length,
          over50: data.filter((x) => x.interval > 50).length
        });
      }
      metrics[name] = { runs, workbenchInputMs: quantiles(interactionMs) };
    }
    assert.deepEqual(errors, []);
    if (name === 'Chrome' && view === '1280-100') {
      const regression = await fixture({regressions:true});
      try {
      for (const file of ['refresh', 'clockRelay']) {
        await p.goto(new URL('/test/renderer/' + file + '.html', regression.url).href);
        await p.locator('#run').click();
        await p.waitForFunction(() =>
          document.querySelector('#result')?.textContent.includes('passed')
        );
        const result = JSON.parse(await p.locator('#result').textContent());
        assert.ok(result.passed, JSON.stringify(result));
        metrics[name][file] = result;
      }
      } finally { await regression.close(); }
    }
    console.log(
      name,
      view,
      'modes, settings, logs, shared subscriptions, clock and drag passed'
    );
  } finally {
    if (host) await host.close();
    await s.close();
  }
}
module.exports={snap};
if(require.main===module)(async () => {
  const baseline = process.env.BREEZE_PARITY_BASELINE;
  assert.ok(baseline, 'Set BREEZE_PARITY_BASELINE to the reviewed pre-change screenshots');
  await fs.mkdir(out, { recursive: true });
  for (const [view, size, scale] of [
    ['1280-100', { width: 1280, height: 800 }, 1],
    ['960-125', { width: 960, height: 720 }, 1.25],
    ['840-150', { width: 840, height: 660 }, 1.5]
  ])
    for (const name of ['Chrome', 'Electron'])
      await runHost(name, view, size, scale);
  await fs.writeFile(
    path.join(out, 'timings.json'),
    JSON.stringify(metrics, null, 2)
  );
  await evaluate(out, baseline, python);
  console.log(path.join(out, 'results.json'));
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
