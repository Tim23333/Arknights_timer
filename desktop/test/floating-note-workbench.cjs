const assert = require('node:assert/strict');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {pathToFileURL} = require('node:url');
const path = require('node:path');
const {approveModeSwitch, fixture} = require('./harness.cjs');

const panelsByMode = {
  overview: ['overview-global', 'overview-enemies', 'overview-characters', 'overview-deploy', 'overview-rng'],
  roguelike: ['roguelike-overview'],
  garrison: ['garrison-shop', 'garrison-hand', 'garrison-lineup', 'garrison-map-panel',
    'garrison-preview-panel', 'garrison-battle-panel', 'garrison-analytics', 'garrison-record'],
};

test('all primary workbench notes float and dock with their original controls', async t => {
  const service = await fixture({archive:true});
  t.after(() => service.close());
  const engines = {source:'pc', general_enabled:true, garrison_enabled:true, protocol_tool:'enhanced',
    protocol_status:'capturing'};
  service.command('operations ' + JSON.stringify({engines, history:{sessionId:'floating-workbench', revision:1}}));
  const map = {scope:'current', rows:5, cols:8, originX:4, originY:6, layer:'base',
    tiles:Array.from({length:40}, (_, index) => ({
      row:Math.floor(index / 8), col:index % 8, tileKey:'tile_road', heightType:0,
    }))};
  const {exampleReport} = await import(pathToFileURL(path.join(__dirname,
    '../src/renderer/features/garrison/analytics/preview.mjs')));
  const battle = {captureSessionId:'floating-map', stageId:'stage', stageSeed:42, modeId:'mode_multi_normal',
    selfSeat:1, observedSeatCode:1, status:'active', round:1, phase:3, phaseLabel:'战备',
    meta:{captureMode:'enhanced', transport:'pc_memory', collectionState:'current'},
    fieldStates:{map:{collectionState:'current'}, betaReport:{collectionState:'current'}}, map,
    betaReport:{...exampleReport, captureSessionId:'floating-map', capture:{...exampleReport.capture, round:1},
      rounds:{...exampleReport.rounds, 1:{phase:'prep'}, 4:{phase:'settle', hp_costs:{1:1}}}}};
  service.command('garrison-replay ' + JSON.stringify(['initial', {captureEngines:engines, garrison:battle}]));
  await service.counts();

  const browser = await chromium.launch({channel:'chrome', headless:true});
  t.after(() => browser.close());
  const context = await browser.newContext({viewport:{width:1360, height:900}});
  const pageErrors = [];
  context.on('page', popup => popup.on('pageerror', error => pageErrors.push(error.message)));
  await context.addInitScript(() => {
    if (location.pathname !== '/') return;
    sessionStorage.setItem('breeze.announcement.startup-handled', '1');
    const open = window.open.bind(window);
    const children = new Map();
    const actions = [];
    window.noteQa = {actions};
    window.open = (...args) => {
      const child = open(...args);
      const token = new URL(args[0], location.href).searchParams.get('key');
      if (child && token) children.set(token, child);
      return child;
    };
    window.breezeDesktop = {
      async dataTools(action) {
        if (action === 'status') return {version:'4.0.0'};
        if (action === 'notes') return '';
        return {};
      },
      async floatingNote(action, values) {
        actions.push({action, ...values});
        if (action === 'dispose') {
          children.get(values.token)?.close();
          children.delete(values.token);
        }
        return true;
      },
      onFloatingNoteState() { return () => {}; },
    };
  });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  await page.goto(service.url);
  await page.locator('#overview-global > summary > .floating-note-grip').waitFor();
  const registered = await page.locator('details.index-note[id] > summary > .floating-note-grip').evaluateAll(
    grips => grips.map(grip => grip.closest('details').id).sort());
  assert.deepEqual(registered, Object.values(panelsByMode).flat().sort());

  async function checkRoguelikeControls(popup) {
    await popup.locator('[data-rogue=item-section] > summary').click();
    const special = popup.locator('[data-rogue-kind=special]');
    await special.click();
    assert.equal(await special.getAttribute('aria-pressed'), 'true');
    assert.equal(await popup.locator('[data-rogue-kind=relic]').getAttribute('aria-pressed'), 'false');
  }

  async function checkReportTabs(popup) {
    const history = popup.locator('#beta-tab-history');
    await history.click();
    assert.equal(await history.getAttribute('aria-selected'), 'true');
    await popup.locator('#beta-history').waitFor();
    await history.press('ArrowLeft');
    assert.equal(await popup.locator('#beta-tab-rounds').getAttribute('aria-selected'), 'true');
    await popup.locator('#beta-rounds').waitFor();
  }

  async function checkRoundMotion(view) {
    const frame = view.locator('.beta-round-frame');
    await frame.scrollIntoViewIfNeeded();
    await view.waitForFunction(() => {
      const frame = document.querySelector('.beta-round-frame');
      const animation = frame?.querySelector('.beta-meteor-star').getAnimations()[0];
      return !frame?.hasAttribute('data-paused') && animation?.timeline === document.timeline &&
        animation.playState === 'running' && animation.currentTime > 0;
    });
    assert.equal(await frame.evaluate(async node => {
      const animation = node.querySelector('.beta-meteor-star').getAnimations()[0];
      const before = animation.currentTime;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return animation.currentTime > before;
    }), true);
  }

  const terrain = '[data-map-layer=terrain]';
  const canvasIn = view => view.locator('#garrison-map').locator(terrain);
  async function waitForMapPaint(view) {
    await view.waitForFunction(selector => {
      const canvas = document.getElementById('garrison-map')?.shadowRoot?.querySelector(selector);
      return canvas?.width > 0 && canvas.getBoundingClientRect().width > 0;
    }, terrain);
  }

  async function setCoordinates(view, enabled) {
    const canvas = canvasIn(view);
    const coordinates = view.locator('#garrison-map').getByRole('switch', {name:'显示坐标'});
    const pixels = await canvas.evaluate(element => element.toDataURL());
    await coordinates.setChecked(enabled);
    await view.waitForFunction(({selector, pixels}) =>
      document.getElementById('garrison-map').shadowRoot.querySelector(selector).toDataURL() !== pixels,
    {selector:terrain, pixels});
    assert.equal(await coordinates.isChecked(), enabled);
  }

  async function roundTrip(id, mode) {
    const panel = page.locator('#' + id);
    const grip = panel.locator(':scope > summary > .floating-note-grip');
    if (id === 'garrison-analytics') {
      await panel.locator(':scope > summary > strong').click();
      await checkRoundMotion(page);
    }
    if (id === 'garrison-map-panel') {
      await panel.locator(':scope > summary > strong').click();
      await waitForMapPaint(page);
      await canvasIn(page).evaluate(element => { window.noteQa.mapCanvas = element; });
    }
    const wasOpen = await panel.evaluate(note => {
      window.noteQa.original = note;
      return note.open;
    });
    const candidate = page.waitForEvent('popup');
    await grip.press('Enter');
    const popup = await candidate;
    const floating = popup.locator('#' + id);
    popup.setDefaultTimeout(8000);
    await floating.waitFor();
    assert.equal(await floating.evaluate(note => note === window.opener.noteQa.original && !note.open), true, id);
    assert.equal(await floating.evaluate(note => note.closest('[data-note-mode]')?.dataset.noteMode), mode, id);
    assert.equal(await panel.count(), 0, id);

    await floating.locator(':scope > summary > strong').first().click();
    assert.equal(await floating.evaluate(note => note.open), true, id);
    if (id === 'roguelike-overview') await checkRoguelikeControls(popup);
    if (id === 'garrison-analytics') {
      await checkReportTabs(popup);
      const settled = popup.locator('.beta-round-matrix tbody tr').filter({
        has:popup.locator('.beta-round-disclosure[data-round="4"]'),
      });
      assert.deepEqual(await settled.locator('td[data-column-key="seat1"] dd').allTextContents(),
        ['—','—','—','-1']);
      await page.evaluate(() => {
        Object.defineProperty(document, 'hidden', {configurable:true, value:true});
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await checkRoundMotion(popup);
      await page.evaluate(() => {
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
      });
    }
    if (id === 'garrison-map-panel') {
      await waitForMapPaint(popup);
      assert.equal(await canvasIn(popup).evaluate(element =>
        element === window.opener.noteQa.mapCanvas && element.ownerDocument === document), true);
      await setCoordinates(popup, false);
    }

    const closing = popup.waitForEvent('close');
    await floating.locator(':scope > summary > .floating-note-grip').press('Enter').catch(error => {
      if (!popup.isClosed()) throw error;
    });
    await closing;
    await panel.waitFor();
    assert.deepEqual(await panel.evaluate(note => [note === window.noteQa.original, note.open]), [true, wasOpen], id);
    if (id === 'roguelike-overview') {
      assert.equal(await panel.locator('[data-rogue-kind=special]').getAttribute('aria-pressed'), 'true');
    }
    if (id === 'garrison-analytics') await checkRoundMotion(page);
    if (id === 'garrison-map-panel') {
      await waitForMapPaint(page);
      assert.equal(await canvasIn(page).evaluate(element =>
        element === window.noteQa.mapCanvas && element.ownerDocument === document), true);
      await setCoordinates(page, true);
    }
    t.diagnostic(`${mode} ${id}`);
  }

  for (const [mode, ids] of Object.entries(panelsByMode)) {
    if (mode !== 'overview') {
      await page.locator(`#pet-menu [data-page=${mode}]`).evaluate(button => button.click());
      await approveModeSwitch(page, mode);
    }
    for (const id of ids) await roundTrip(id, mode);
    if (mode === 'roguelike') {
      // The battle modules are relocated into this workspace, not cloned.
      for (const id of panelsByMode.overview) await roundTrip(id, mode);
    }
  }
  assert.deepEqual(pageErrors, []);
});
