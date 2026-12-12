const assert = require('node:assert/strict');
const {test} = require('node:test');
const path = require('node:path');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

const renderer = path.resolve(__dirname, '../src/renderer');
const panel = '#overview-enemies';
const grip = `${panel} .floating-note-grip`;
const harnessPage = '/floating-note-spec.html';
const harnessMarkup = `<!doctype html><html lang="zh-CN"><head>
  <link rel="stylesheet" href="/shared/components/indexNote.css">
  <link rel="stylesheet" href="/shared/components/floatingNote.css">
  <style>body{margin:20px}.index-note{width:420px}.sample{height:120px;overflow:auto}.rows{height:640px}</style>
</head><body>
  <details class="index-note" id="overview-enemies">
    <summary><strong>敌人监控</strong></summary>
    <input id="fixture-filter" type="search" aria-label="筛选">
    <button type="button" id="fixture-operation">样本操作</button>
    <div class="sample"><div class="rows">样本内容</div></div>
  </details>
  <script type="module">
    import {createFloatingNotes} from '/shared/components/floatingNote.mjs';
    window.fixturePanel = document.getElementById('overview-enemies');
    window.fixtureInput = document.getElementById('fixture-filter');
    window.fixtureReturns = 0;
    window.fixtureActions = [];
    window.fixtureNotes = createFloatingNotes(window, {
      onError: error => window.fixtureErrors.push(error.message),
      onReturn: () => window.fixtureReturns++,
      onAction: (event, id) => {
        if (event.target.id === 'fixture-operation') window.fixtureActions.push([event.target.id, id]);
      },
    });
  </script>
</body></html>`;

test('floating note keeps its signhead controls, live node and filters through a detached popup', async t => {
  const service = await fixture({rendererRoot:renderer});
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome', headless:true});
  t.after(() => browser.close());
  const context = await browser.newContext({viewport:{width:900, height:720}});
  const url = new URL(harnessPage, service.url).href;
  await context.route(url, route => route.fulfill({contentType:'text/html; charset=utf-8', body:harnessMarkup}));
  await context.addInitScript(harnessPage => {
    if (location.pathname !== harnessPage) return;
    window.fixtureCalls = [];
    window.fixtureErrors = [];
    const children = new Map();
    let onState = () => {};
    const open = window.open.bind(window);
    window.open = (...args) => {
      const token = new URL(args[0]).searchParams.get('key');
      if (window.fixtureNoActivate) {
        // Chromium tabs activate their popup. A same-origin frame exercises
        // the identical WindowProxy handshake without interrupting pointer capture.
        const frame = document.createElement('iframe');
        frame.srcdoc = `<!doctype html><main id="floating-note-root"></main><script>
          parent.postMessage({kind:'breeze-floating-note-ready', key:${JSON.stringify(token)}}, location.origin === 'null' ? parent.location.origin : location.origin);
        </script>`;
        frame.hidden = true;
        document.body.append(frame);
        children.set(token, {frame});
        return frame.contentWindow;
      }
      const child = open(...args);
      children.set(token, {child});
      return child;
    };
    window.fixtureState = state => onState(state);
    window.breezeDesktop = {
      async floatingNote(action, input) {
        window.fixtureCalls.push({action, ...input});
        if (action === 'drop') return window.fixtureDrop;
        const entry = children.get(input.token);
        if (action === 'commit' && window.fixtureFailCommit) throw new Error('fixture commit failed');
        if (action === 'commit' && entry?.frame) entry.frame.hidden = false;
        if (action === 'dispose') {
          entry?.frame?.remove();
          entry?.child?.close();
          children.delete(input.token);
        }
        return true;
      },
      onFloatingNoteState(callback) {
        onState = callback;
        return () => { onState = () => {}; };
      },
    };
  }, harnessPage);

  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  await page.goto(url);
  await page.locator(grip).waitFor();
  const title = page.locator(`${panel} > summary > strong`);
  await title.click();
  assert.equal(await page.locator(panel).evaluate(note => note.open), true);
  await page.getByRole('searchbox', {name:'筛选'}).fill('保留我的筛选');
  await page.locator(grip).click();
  assert.equal(await page.locator(panel).evaluate(note => note.open), true);
  assert.equal(await page.locator(grip).textContent(), '');
  assert.deepEqual(await page.evaluate(() => window.fixtureCalls), []);

  const popupPromise = page.waitForEvent('popup');
  await page.locator(grip).press('Enter');
  const popup = await popupPromise;
  const floating = popup.locator(panel);
  await floating.waitFor();
  assert.equal(await floating.evaluate(note => note.open), false);
  assert.equal(await page.locator(panel).count(), 0);
  assert.equal(await page.evaluate(() =>
    window.fixtureNotes.find('overview-enemies') === window.fixturePanel &&
    window.fixtureNotes.find('fixture-filter') === window.fixtureInput), true);
  await popup.locator(`${panel} > summary > strong`).click();
  assert.equal(await popup.getByRole('searchbox', {name:'筛选'}).inputValue(), '保留我的筛选');
  assert.equal(await popup.locator('.floating-note-resize').count(),8);
  const edgeBox = await popup.locator('.floating-note-resize[data-edge="se"]').boundingBox();
  assert.ok(edgeBox);
  await popup.mouse.move(edgeBox.x + edgeBox.width / 2,edgeBox.y + edgeBox.height / 2);
  await popup.mouse.down();
  await popup.mouse.move(edgeBox.x + edgeBox.width / 2 + 10,edgeBox.y + edgeBox.height / 2 + 8);
  await popup.mouse.up();
  await page.waitForFunction(() => fixtureCalls.some(call => call.action === 'resize-end'));
  assert.equal(await page.evaluate(() => fixtureCalls.find(call => call.action === 'resize-start')?.edge),'se');
  await popup.getByRole('searchbox', {name:'筛选'}).fill('悬浮后修改');
  await popup.getByRole('button', {name:'样本操作'}).click();
  await page.waitForFunction(() => fixtureCalls.some(call => call.action === 'layout' && call.open && call.height > 51));
  assert.deepEqual(await page.evaluate(() => fixtureActions), [['fixture-operation', 'overview-enemies']]);

  const box = await popup.locator(grip).boundingBox();
  assert.ok(box);
  const start = {x:box.x + box.width / 2, y:box.y + box.height / 2};
  await popup.mouse.move(start.x, start.y);
  await popup.mouse.down();
  await popup.mouse.move(start.x + 16, start.y);
  await page.waitForFunction(() => fixtureCalls.some(call => call.action === 'start'));
  const started = await page.evaluate(() => fixtureCalls.find(call => call.action === 'start'));
  assert.equal(started.target?.width, 412);
  assert.equal(started.target?.cut, 18);
  const zone = page.locator('.floating-note-dock');
  const card = zone.locator('.floating-note-dock-target');
  const idle = await card.boundingBox();
  assert.ok(idle);
  assert.equal(idle.x + idle.width / 2, 450);
  assert.equal(idle.y + idle.height / 2, 360);
  assert.equal(await card.getByText('拖回此处关闭独立显示', {exact:true}).count(), 1);
  assert.equal(await card.evaluate(node => getComputedStyle(node).pointerEvents), 'none');
  assert.match(await card.evaluate(node => getComputedStyle(node).cornerShape), /^(bevel|superellipse\(0\))$/);
  assert.equal(await card.locator('.floating-note-dock-ornament').count(), 2);
  const oldMessage = await page.evaluate(({id, token}) => {
    fixtureState({id, token, state:'dock-target', gestureId:'old-gesture', phase:'armed', pulse:true});
    return document.querySelector('.floating-note-dock').dataset.phase;
  }, started);
  assert.equal(oldMessage, 'hidden');
  const armed = await page.evaluate(({id, token, gestureId}) => {
    fixtureState({id, token, state:'dock-target', gestureId, phase:'armed', pulse:true});
    const zone = document.querySelector('.floating-note-dock');
    const target = zone.querySelector('.floating-note-dock-target');
    const light = target.querySelector('.floating-note-dock-light');
    const effect = light.getAnimations()[0]?.effect;
    const arrow = target.querySelector('.floating-note-dock-arrow');
    const letters = [...target.querySelector('.floating-note-dock-label').children];
    return {
      phase:zone.dataset.phase,
      sameArea:light.offsetWidth === target.offsetWidth && light.offsetHeight === target.offsetHeight,
      duration:effect?.getTiming().duration,
      opacity:effect?.getKeyframes().map(frame => Number(frame.opacity)),
      fixedShape:effect?.getKeyframes().every(frame => !('transform' in frame)),
      stillSlot:arrow.previousElementSibling.getAnimations().length === 0,
      arrowDuration:arrow.getAnimations()[0]?.effect.getTiming().duration,
      letterDelays:letters.map(letter => letter.getAnimations()[0]?.effect.getTiming().delay),
      jump:letters[0]?.getAnimations()[0]?.effect.getKeyframes()[1]?.transform,
    };
  }, started);
  assert.equal(armed.phase, 'armed');
  assert.equal(armed.sameArea, true);
  assert.equal(armed.duration, 1100);
  assert.deepEqual(armed.opacity, [0, 0.72, 0]);
  assert.equal(armed.fixedShape, true);
  assert.equal(armed.stillSlot, true);
  assert.equal(armed.arrowDuration, 180);
  assert.deepEqual(armed.letterDelays, [180, 210, 240, 270, 300, 330, 360, 390, 420, 450]);
  assert.equal(armed.jump, 'translateY(-2px)');
  assert.deepEqual(await card.boundingBox(), idle);
  const afterLeave = await page.evaluate(({id, token, gestureId}) => {
    fixtureState({id, token, state:'dock-target', gestureId, phase:'visible'});
    return document.querySelector('.floating-note-dock-target').getAnimations({subtree:true}).length;
  }, started);
  assert.equal(afterLeave, 0);
  const reduced = await page.evaluate(({id, token, gestureId}) => {
    fixtureState({id, token, state:'dock-target', gestureId, phase:'hidden'});
    const matchMedia = window.matchMedia;
    window.matchMedia = () => ({matches:true});
    fixtureState({id, token, state:'dock-target', gestureId, phase:'armed', pulse:true});
    window.matchMedia = matchMedia;
    return document.querySelector('.floating-note-dock-target').getAnimations({subtree:true}).length;
  }, started);
  assert.equal(reduced, 0);
  await popup.keyboard.press('Escape');
  await popup.mouse.up();
  await page.waitForFunction(() => fixtureCalls.some(call => call.action === 'cancel'));
  assert.equal(await floating.count(), 1);
  assert.equal(await zone.count(), 0);

  assert.equal(await popup.getByRole('button', {name:'关闭独立便签', exact:true}).count(), 0);
  const popupClosed = popup.waitForEvent('close');
  await popup.locator(grip).press('Enter').catch(error => {
    if (!popup.isClosed()) throw error;
  });
  await popupClosed;
  await page.locator(panel).waitFor();
  assert.equal(await page.locator(panel).evaluate(note => note === window.fixturePanel && note.open), true);
  assert.equal(await page.getByRole('searchbox', {name:'筛选'}).inputValue(), '悬浮后修改');
  assert.deepEqual(await page.evaluate(() => ({returns:fixtureReturns, errors:fixtureErrors})), {returns:1, errors:[]});
  await page.waitForFunction(() => fixtureCalls.some(call => call.action === 'dispose'));

  await page.evaluate(() => window.fixtureDrop = 'dock');
  const reopenedPromise = page.waitForEvent('popup');
  await page.locator(grip).press('Enter');
  const reopened = await reopenedPromise;
  await reopened.locator(grip).waitFor();
  const reopenedBox = await reopened.locator(grip).boundingBox();
  assert.ok(reopenedBox);
  const reopenedStart = {x:reopenedBox.x + reopenedBox.width / 2, y:reopenedBox.y + reopenedBox.height / 2};
  await reopened.mouse.move(reopenedStart.x, reopenedStart.y);
  await reopened.mouse.down();
  await reopened.mouse.move(reopenedStart.x + 16, reopenedStart.y);
  await page.waitForFunction(() => fixtureCalls.filter(call => call.action === 'start').length === 2);
  const draggedClosed = reopened.waitForEvent('close');
  await reopened.mouse.up().catch(error => {
    if (!reopened.isClosed()) throw error;
  });
  await draggedClosed;
  assert.equal(await page.locator(panel).evaluate(note => note === window.fixturePanel), true);
  assert.equal(await page.getByRole('searchbox', {name:'筛选'}).inputValue(), '悬浮后修改');
  assert.deepEqual(await page.evaluate(() => ({returns:fixtureReturns, errors:fixtureErrors})), {returns:2, errors:[]});

  const doubleCandidate = page.waitForEvent('popup');
  await page.locator(grip).press('Enter');
  const doublePopup = await doubleCandidate;
  const signhead = doublePopup.locator(grip);
  await signhead.click();
  assert.equal(doublePopup.isClosed(),false);
  assert.equal(await doublePopup.locator(panel).evaluate(note => note.open),false);
  const doubleClosed = doublePopup.waitForEvent('close');
  await signhead.dblclick().catch(error => {
    if (!doublePopup.isClosed()) throw error;
  });
  await doubleClosed;
  assert.equal(await page.locator(panel).evaluate(note => note === window.fixturePanel && note.open),true);
  assert.equal(await page.getByRole('searchbox', {name:'筛选'}).inputValue(),'悬浮后修改');
  assert.deepEqual(await page.evaluate(() => ({returns:fixtureReturns, errors:fixtureErrors})), {returns:3, errors:[]});

  await page.evaluate(() => window.fixtureFailCommit = true);
  const failedCandidate = page.waitForEvent('popup');
  await page.locator(grip).press('Enter');
  const failedPopup = await failedCandidate;
  if (!failedPopup.isClosed()) await failedPopup.waitForEvent('close');
  await page.locator(panel).waitFor();
  assert.deepEqual(await page.evaluate(() => ({returns:fixtureReturns, errors:fixtureErrors})),
    {returns:4, errors:['fixture commit failed']});
  assert.equal(await page.getByRole('searchbox', {name:'筛选'}).inputValue(), '悬浮后修改');

  await page.evaluate(() => {
    window.fixtureFailCommit = false;
    window.fixtureNoActivate = true;
    window.fixtureDrop = 'float';
  });
  const dockedBox = await page.locator(grip).boundingBox();
  assert.ok(dockedBox);
  const dockedStart = {x:dockedBox.x + dockedBox.width / 2, y:dockedBox.y + dockedBox.height / 2};
  await page.mouse.move(dockedStart.x, dockedStart.y);
  await page.mouse.down();
  await page.mouse.move(dockedStart.x + 18, dockedStart.y);
  await page.waitForFunction(() => fixtureCalls.filter(call => call.action === 'start').length === 3);
  assert.equal(await page.locator(panel).evaluate(note => note === window.fixturePanel), true);
  await page.mouse.up();
  await page.frameLocator('iframe').locator(panel).waitFor();
  assert.equal(await page.evaluate(() => fixtureNotes.find('fixture-filter') === fixtureInput), true);
  assert.equal(await page.locator(panel).count(), 0);
});
