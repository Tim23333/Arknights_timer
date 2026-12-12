const test = require('node:test');
const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');
const {approveModeSwitch, fixture, open} = require('./harness.cjs');

async function settle(stack) {
  await stack.evaluate(async node => {
    const frame = () => new Promise(requestAnimationFrame);
    await frame();
    await frame();
    for (let pass = 0; pass < 5; pass++) {
      const running = node.getAnimations({subtree:true}).filter(a => a.playState === 'running');
      if (!running.length) return;
      await Promise.allSettled(running.map(animation => animation.finished));
      await frame();
    }
    throw new Error('notification stack kept animating');
  });
}

async function openJournalPage(t, snapshot, state = {}) {
  const service = await fixture();
  let browser;
  t.after(async () => {
    try { await browser?.close(); } finally { await service.close(); }
  });
  browser = await chromium.launch({channel:'chrome', headless:true});
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  await page.route('**/api/state', async route => {
    const response = await route.fetch();
    await route.fulfill({response, json:{...await response.json(), ...state, notifications:snapshot()}});
  });
  await page.addInitScript(() => {
    window.EventSource = class extends EventSource {
      constructor(url, options) {
        super(url, options);
        if (url.includes('/stream/modules')) window.testModuleStream = this;
      }
    };
  });
  await page.goto(service.url);
  const notes = page.locator('#toast-list .toast');
  const send = (sequence, reconnect = false) => page.evaluate(({sequence, data, reconnect}) => {
    const stream = window.testModuleStream;
    if (reconnect) {
      stream.dispatchEvent(new Event('error'));
      stream.dispatchEvent(new Event('open'));
    }
    stream.dispatchEvent(new MessageEvent('message', {
      data:JSON.stringify({streamId:'fixture', sequence, topic:'notifications', data}),
    }));
  }, {sequence, data:snapshot(), reconnect});
  await page.waitForFunction(() => window.testModuleStream?.readyState === EventSource.OPEN);
  return {page, notes, send};
}

test('the workbench consumes a live startup status once across SSE replay and reload', async t => {
  const items = [{seq:1, text:'Earlier operation', duration:60000, level:'info'},
    {seq:2, key:'garrison-engine', text:'Connecting', duration:60000, level:'info', expiresAt:Date.now() + 60000}];
  let sessionId = 'notification-test';
  const snapshot = () => ({sessionId, lastSeq:items.at(-1)?.seq ?? 0, items});
  const {page, notes, send} = await openJournalPage(t, snapshot);
  await notes.filter({hasText:'Connecting'}).waitFor();
  assert.deepEqual(await notes.locator('p').allTextContents(), ['Connecting']);
  const original = await notes.first().elementHandle();
  items.push({...items[1], seq:3, text:'Connected', semantic:'success'});
  await send(1);
  await notes.filter({hasText:'Connected'}).waitFor();
  assert.equal(await original.evaluate(note => note === document.querySelector('#toast-list .success')), true);
  assert.equal(await notes.count(), 1);

  await page.reload();
  await page.waitForFunction(() => window.testModuleStream?.readyState === EventSource.OPEN);
  await send(2, true);
  await settle(page.locator('#toast-stack'));
  assert.equal(await notes.count(), 0, 'F5 and the replayed snapshot must not repeat Connected');

  items.push({...items[1], seq:4, text:'Expired status', expiresAt:Date.now() - 1000},
    {seq:5, text:'New operation', duration:60000, level:'info'});
  await send(3);
  await notes.filter({hasText:'New operation'}).waitFor();
  assert.deepEqual(await notes.locator('p').allTextContents(), ['New operation']);

  items.push({...items[1], seq:6, text:'Connecting again'});
  await send(4);
  const connecting = notes.filter({hasText:'Connecting again'});
  await connecting.locator('button').focus();
  items.push({...items[1], seq:7, text:'Expired completion', expiresAt:Date.now() - 1000});
  await send(5, true);
  await settle(page.locator('#toast-stack'));
  assert.deepEqual(await notes.locator('p').allTextContents(), ['New operation'],
    'expired progress withdraws an obsolete focused status on reconnect');
  items.push({...items[1], seq:8, text:'Restored status'});
  await send(6);
  await notes.filter({hasText:'Restored status'}).waitFor();
  assert.deepEqual(await notes.locator('p').allTextContents(), ['New operation', 'Restored status']);

  const close = notes.filter({hasText:'Restored status'}).locator('button');
  await close.focus();
  const focused = await close.elementHandle();
  sessionId = 'new-backend';
  items.splice(0, items.length, {...items.at(-1), seq:1, text:'Connecting to new backend'});
  await send(7, true);
  await notes.filter({hasText:'Connecting to new backend'}).waitFor();
  assert.equal(await focused.evaluate(button => button === document.activeElement), true);
  sessionId = 'empty-backend';
  items.length = 0;
  await send(8, true);
  await settle(page.locator('#toast-stack'));
  assert.deepEqual(await notes.locator('p').allTextContents(), ['New operation'],
    'a replacement backend with no current status retires the old backend card');
});

test('switching the workbench filters existing and incoming notices by feature mode', async t => {
  const items = [];
  const snapshot = () => ({sessionId:'scoped', lastSeq:items.length, items});
  const {page, notes, send} = await openJournalPage(t, snapshot);
  const publish = (text, scope, key) => items.push({
    seq:items.length+1, text, scope, key, level:'warn', duration:60000, expiresAt:Date.now()+60000,
  });
  const messages = () => notes.locator('p').allTextContents();
  const select = async mode => {
    await page.locator(`#pet-menu [data-page=${mode}]`).evaluate(button => button.click());
    await approveModeSwitch(page, mode);
    await page.locator(`#page-${mode}.active`).waitFor();
  };

  publish('Shared setting', 'global');
  publish('General scanner', 'overview');
  publish('General battle', 'overview');
  publish('Hidden garrison warning', 'garrison', 'garrison-engine');
  await send(1);
  await notes.filter({hasText:'General battle'}).waitFor();
  assert.deepEqual(await messages(), ['Shared setting','General scanner','General battle']);
  await notes.filter({hasText:'General scanner'}).locator('button').focus();

  await select('roguelike');
  assert.deepEqual(await messages(), ['Shared setting']);
  publish('Exploration', 'roguelike');
  await send(2);
  await notes.filter({hasText:'Exploration'}).waitFor();

  await select('garrison');
  assert.deepEqual(await messages(), ['Shared setting']);
  publish('Late exploration', 'roguelike');
  publish('Current garrison warning', 'garrison', 'garrison-engine');
  await send(3);
  await notes.filter({hasText:'Current garrison warning'}).waitFor();
  assert.deepEqual(await messages(), ['Shared setting','Current garrison warning']);
});

test('a muted recovery retires its visible error even while the card has focus', async t => {
  const items = [];
  const snapshot = () => ({sessionId:'muted', lastSeq:items.length, items});
  const {page, notes, send} = await openJournalPage(t, snapshot);
  await page.locator('#toast-enabled').evaluate(input => { input.checked = false; });
  const status = {key:'garrison-engine', duration:60000, expiresAt:Date.now()+60000};
  items.push({...status, seq:1, text:'Disconnected', level:'error'});
  await send(1);
  await notes.filter({hasText:'Disconnected'}).locator('button').focus();
  items.push({...status, seq:2, text:'Connected', level:'info'});
  await send(2);
  await notes.waitFor({state:'detached'});
});

test('the Root offer handles only its own device diagnostic and retains its skip feedback', async t => {
  const state = {service:{adb:{serial:'offline-fixture'}}, garrison:{meta:{code:'ADB.ROOT_MISSING'}}};
  const items = [];
  const snapshot = () => ({sessionId:'root-offer-test', lastSeq:items.at(-1)?.seq ?? 0, items});
  const {page, notes, send} = await openJournalPage(t, snapshot, state);
  const root = {key:'garrison-engine', code:'ADB.ROOT_MISSING', text:'Root diagnostic',
    duration:60000, level:'error', expiresAt:Date.now() + 60000};
  items.push({key:root.key, seq:1, text:'Previous status', duration:60000, level:'info', expiresAt:root.expiresAt});
  await send(1);
  await notes.filter({hasText:'Previous status'}).waitFor();
  items.push({...root, seq:2}, {seq:3, code:'ADB.DEVICE_OFFLINE', text:'Other cause', duration:60000, level:'error'},
    {seq:4, text:'Ordinary notice', duration:60000, level:'info'});
  await send(2);
  await notes.filter({hasText:'Ordinary notice'}).waitFor();
  await settle(page.locator('#toast-stack'));
  assert.deepEqual(await notes.locator('p').allTextContents(), ['Other cause', 'Ordinary notice']);
  await page.getByRole('button', {name:'暂不', exact:true}).click();
  await notes.filter({hasText:'已跳过'}).waitFor();

  for (const [serial, code] of [['', 'ADB.ROOT_MISSING'], ['offline-fixture', 'ADB.DEVICE_OFFLINE']]) {
    state.service.adb.serial = serial;
    state.garrison.meta.code = code;
    await page.reload();
    await page.waitForFunction(() => window.testModuleStream?.readyState === EventSource.OPEN);
    items.push({...root, seq:items.length + 1});
    await send(items.length);
    await notes.filter({hasText:'Root diagnostic'}).waitFor();
  }
});

test('a changed device retires the old Root offer and an obsolete confirmation sends no command', async t => {
  const state = {service:{adb:{serial:'fixture-A'}}, garrison:{meta:{code:'ADB.ROOT_MISSING'}}};
  const {page} = await openJournalPage(t, () => ({sessionId:'device-change',lastSeq:0,items:[]}), state);
  const commands = [];
  await page.route('**/api/command', async route => {
    commands.push(route.request().postDataJSON().action);
    await route.fulfill({json:{status:'done',message:'fixture',result:{}}});
  });
  const switchTo = (serial, sequence) => page.evaluate(async ({serial,sequence}) => {
    window.testModuleStream.dispatchEvent(new MessageEvent('message', {data:JSON.stringify({
      streamId:'device-check', sequence, topic:'service', data:{adb:{serial}},
    })}));
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
  }, {serial,sequence});
  await switchTo('fixture-B',1);
  await page.getByText(/模拟器 fixture-B 的 adb/).waitFor();
  await switchTo('fixture-C',2);
  await page.getByRole('button',{name:'允许并获取'}).click();
  await page.getByText(/模拟器 fixture-C 的 adb/).waitFor();
  assert.deepEqual(commands.filter(action => action === 'adb-root'), []);
  await page.getByRole('button',{name:'暂不',exact:true}).click();
});

// Sample the actual painted opacity/translation at equal points in time.
async function verifyLinearDismissal(note, wholeStack) {
  const samples = await note.evaluate(async (item, whole) => {
    const surface = whole ? item.closest('.toast-stack') : item;
    const following = item.parentElement.nextElementSibling;
    const before = surface.getBoundingClientRect();
    const nextTop = following?.getBoundingClientRect().top;
    item.querySelector('button').click();
    await new Promise(requestAnimationFrame);
    const exit = surface.getAnimations()[0];
    const readings = [.25, .5, .75, .99, 1].map(fraction => {
      exit.currentTime = exit.effect.getTiming().duration * fraction;
      const style = getComputedStyle(surface);
      const rect = surface.getBoundingClientRect();
      return {fraction, opacity:Number(style.opacity), dx:rect.x-before.x, dy:rect.y-before.y,
        shift:following ? following.getBoundingClientRect().top-nextTop : 0};
    });
    return readings;
  }, wholeStack);
  for (const {fraction, opacity, dx, dy, shift} of samples) {
    assert.ok(Math.abs(opacity - (1 - fraction)) < .01, 'equal time intervals fade equal amounts');
    assert.ok(Math.max(Math.abs(dx), Math.abs(dy), Math.abs(shift)) < .01, 'the paper stays still through its last visible frame');
  }
}

async function verifyNotifications(name) {
  const service = await fixture();
  let host;
  try {
    host = await open(name, service, {width:1280, height:800}, 1);
    const page = host.p;
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.locator('img.dshwv-img').hover();
    await page.locator('.dshwv-timeline-settings').click();
    await page.locator('#pet-menu [data-action=settings]').click();
    const list = page.locator('#toast-list');
    const stack = page.locator('#toast-stack');
    const notes = list.locator('.toast');
    const info = page.getByRole('button', {name:'预览普通提示'});
    const warn = page.getByRole('button', {name:'预览警告提示'});
    const error = page.getByRole('button', {name:'预览错误提示'});
    await info.click();
    await notes.first().waitFor();
    assert.equal(await notes.first().evaluate(note => {
      note.querySelector('button').click();
      return note.isConnected;
    }), true, 'the last paper remains mounted while its exit plays');
    await notes.first().waitFor({state:'detached'});

    // The final exit can be interrupted. Its old callback must never remove
    // the new notification or leave the entire paper transparent.
    await info.click();
    await settle(stack);
    const resumedAt = await notes.first().evaluate(async note => {
      const paper = document.querySelector('#toast-stack');
      note.querySelector('button').click();
      const started = performance.now();
      while (performance.now() - started < 1000) {
        await new Promise(requestAnimationFrame);
        const opacity = Number(getComputedStyle(paper).opacity);
        if (opacity >= .99 || opacity <= .05) continue;
        document.querySelector('[data-toast-preview=warn]').click();
        return opacity;
      }
      return null;
    });
    assert.notEqual(resumedAt, null, 'the replacement arrives during the outgoing fade');
    await settle(stack);
    assert.equal(await notes.count(), 1);
    assert.equal(await notes.first().evaluate(n => n.classList.contains('warn')), true);
    assert.equal(await stack.evaluate(n => Number(getComputedStyle(n).opacity)), 1);

    await info.click();
    await error.click();
    await settle(stack);
    const positions = () => notes.evaluateAll(rows => rows.map(row => row.getBoundingClientRect().top));
    const before = await positions();
    await verifyLinearDismissal(notes.nth(1), false);
    await settle(stack);
    assert.equal(await notes.count(), 2);
    const after = await positions();
    assert.ok(Math.abs(before[0] - after[0]) < 1, 'earlier paper stays in place');
    assert.ok(Math.abs(before[1] - after[1]) < 1, 'next notification fills the middle slot');
    await notes.first().locator('button').click();
    await settle(stack);
    await verifyLinearDismissal(notes.first(), true);
    await notes.first().waitFor({state:'detached'});

    // An entire burst can arrive in a single frame.
    await page.evaluate(() => {
      for (const type of ['warn','error','info','warn','error','info']) {
        document.querySelector('[data-toast-preview=' + type + ']').click();
      }
    });
    await settle(stack);
    const levels = await notes.evaluateAll(rows => rows.map(row =>
      ['info','warn','error'].find(type => row.classList.contains(type))));
    assert.deepEqual(levels, ['error','info','warn','error','info']);
    await notes.locator('button').evaluateAll(buttons => buttons.forEach(button => button.click()));
    await notes.first().waitFor({state:'detached'});

    await page.locator('#toast-info-time').fill('600');
    await info.click();
    // Move the real pointer onto the paper during its entrance. Playwright's
    // default hover waits for motion to stop, consuming the short dwell timer.
    await notes.first().hover({force:true});
    await page.waitForTimeout(850);
    assert.equal(await notes.count(), 1, 'hover pauses this timer');
    await notes.locator('button').focus();
    assert.equal(await notes.locator('button').evaluate(button => button === document.activeElement), true,
      'the notification close button receives keyboard focus in the settings dialog');
    await page.mouse.move(2,2);
    await page.waitForTimeout(850);
    assert.equal(await notes.count(), 1, 'keyboard focus independently pauses this timer');
    await info.focus();
    await notes.first().waitFor({state:'detached'});

    // The shortest supported timeout expires during paper entry. Observe the
    // real DOM from before the click so a very short appearance is not missed.
    await page.locator('#toast-info-time').fill('10');
    const lifecycle = await info.evaluate(button => new Promise(resolve => {
      const list = document.querySelector('#toast-list');
      let appeared = false;
      const deadline = setTimeout(() => { observer.disconnect(); resolve(false); }, 1800);
      const observer = new MutationObserver(() => {
        if (list.querySelector('.toast')) appeared = true;
        else if (appeared) {
          clearTimeout(deadline);
          observer.disconnect();
          resolve(true);
        }
      });
      observer.observe(list, {childList:true, subtree:true});
      button.click();
    }));
    assert.equal(lifecycle, true, '10 ms is supported during entrance');
    await warn.click();
    await settle(stack);
    // Leave a long-lived note in place and suspend the painting callback, as
    // can happen when the window is minimized. Run with the expiry callback
    // both on time and throttled until after the first resumed paint.
    for (const throttleTimeout of [false, true]) {
      const resumed = await info.evaluate(async (button, throttle) => {
        const frames = [];
        const nativeFrame = window.requestAnimationFrame;
        const nativeTimeout = window.setTimeout;
        window.requestAnimationFrame = callback => -frames.push(callback);
        if (throttle) {
          window.setTimeout = (fn, delay, ...args) => nativeTimeout(fn, delay === 10 ? 400 : delay, ...args);
        }
        try {
          button.click();
          await new Promise(resolve => nativeTimeout(resolve, 65));
        } finally {
          window.requestAnimationFrame = nativeFrame;
          window.setTimeout = nativeTimeout;
        }
        for (const callback of frames) callback(performance.now());
        return {frames:frames.length, staleVisible:!!document.querySelector('#toast-list .info')};
      }, throttleTimeout);
      assert.ok(resumed.frames > 0, 'notification work was actually queued');
      assert.equal(resumed.staleVisible, false, 'an expired notification must not flash on the resumed frame');
      await settle(stack);
    }
    await notes.locator('button').click();
    await notes.first().waitFor({state:'detached'});
    await page.emulateMedia({reducedMotion:'reduce'});
    await warn.click();
    const hasMovingFrames = await stack.evaluate(node => node.getAnimations({subtree:true}).some(a =>
      a.effect.getKeyframes().some(frame => frame.transform && frame.transform !== 'none')));
    assert.equal(hasMovingFrames, false, 'reduced motion uses only opacity');
    await settle(stack);
    const survivor = await notes.first().elementHandle();
    await page.getByRole('button', {name:'关闭运行设置'}).click();
    await page.waitForFunction(() => document.querySelector('body > #toast-stack'));
    assert.equal(await survivor.evaluate(node => node === document.querySelector('#toast-list .toast')), true);
    await survivor.dispose();

    await page.goto(new URL('logs.html', service.url).href);
    await page.locator('#logs-clear').click();
    const logNote = notes.filter({hasText:'已清空列表'});
    await logNote.waitFor();
    await settle(stack);
    assert.equal(await logNote.evaluate(note => {
      note.querySelector('button').click();
      return note.isConnected;
    }), true, 'log notifications have the same exit lifetime');
    await logNote.waitFor({state:'detached'});
  } finally {
    if (host) await host.close();
    await service.close();
  }
}

for (const name of ['Chrome', 'Electron']) {
  test(`notification paper enters, rearranges and exits in ${name}`, {timeout:45000}, () => verifyNotifications(name));

  test(`keyed notifications update in place in ${name}`, {timeout:30000}, async () => {
    const service = await fixture();
    let host;
    try {
      host = await open(name, service, {width:1280, height:800}, 1);
      const page = host.p;
      const stack = page.locator('#keyed-toast-test');
      const notes = stack.locator('.toast');
      const state = await page.evaluateHandle(async () => {
        const {createToastStack} = await import('./shared/components/toastStack.mjs');
        const stack = document.createElement('aside');
        stack.id = 'keyed-toast-test';
        stack.className = 'toast-stack';
        stack.innerHTML = '<div class="toast-list"></div>';
        document.body.append(stack);
        const show = createToastStack(stack);
        const update = options => show({key:'garrison-engine', ...options});
        update({title:'Starting', message:'Connecting', level:'info', duration:50});
        const first = stack.querySelector('.toast');
        show({message:'Other notice', duration:60000});
        update({title:'Offline', message:'Retrying', level:'error', duration:60000});
        return {update, first};
      });
      await settle(stack);
      assert.deepEqual(await notes.locator('p').allTextContents(), ['Retrying', 'Other notice']);
      assert.equal(await state.evaluate(({first}) => first === document.querySelector('#keyed-toast-test .toast')), true);
      const engine = notes.first();
      assert.equal(await engine.locator('strong').innerText(), 'Offline');
      assert.equal(await engine.getAttribute('role'), 'alert');
      assert.equal(await engine.evaluate(note => note.matches('.error:not(.info)')), true);
      // The first lifetime has elapsed during entrance. The updated card still accepts dismissal.
      assert.equal(await engine.locator('button').evaluate(button => !!button.closest('[inert]')), false);
      await engine.locator('button').press('Enter');
      await page.waitForFunction(({first}) => !first.isConnected, state);
      assert.deepEqual(await notes.locator('p').allTextContents(), ['Other notice']);

      await state.evaluate(({update}) => update({message:'Recovered', duration:60000}));
      const recovered = notes.filter({hasText:'Recovered'});
      await recovered.waitFor();
      const overlap = await recovered.evaluateHandle(async (note, {update}) => {
        const stack = note.closest('.toast-stack');
        const count = () => stack.querySelectorAll('.toast').length;
        const samples = [count()];
        const observer = new MutationObserver(() => samples.push(count()));
        observer.observe(stack, {childList:true, subtree:true});
        note.querySelector('button').click();
        await new Promise(requestAnimationFrame);
        update({message:'Retry resumed', duration:60000});
        return {samples, observer};
      }, state);
      await settle(stack);
      assert.ok(await overlap.evaluate(({samples, observer}) => {
        observer.disconnect();
        return Math.max(...samples) <= 2;
      }), 'an update during exit never mounts a duplicate beside the ordinary notice');
      assert.deepEqual(await notes.locator('p').allTextContents(), ['Other notice', 'Retry resumed']);
      await state.evaluate(({update}) => update({message:'Done', duration:500}));
      const done = notes.filter({hasText:'Done'});
      await done.waitFor();
      await done.waitFor({state:'detached'});
      assert.deepEqual(await notes.locator('p').allTextContents(), ['Other notice']);
      await state.evaluate(({update}) => update({message:'New session', duration:60000}));
      await notes.filter({hasText:'New session'}).waitFor();
    } finally {
      if (host) await host.close();
      await service.close();
    }
  });
}
