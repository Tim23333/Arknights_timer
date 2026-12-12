const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {stat} = require('node:fs/promises');
const {createServer} = require('node:net');
const path = require('node:path');
const {test} = require('node:test');
const {_electron: electron} = require('playwright-core');
const {createScratch} = require('./scratch.cjs');

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.on('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const {port} = probe.address();
      probe.close(error => error ? reject(error) : resolve(port));
    });
  });
}

function observeWebGL(glbFixture) {
  window.__breezeInspectOriginalStage = true;
  const observedPanels = new Set(['overview-global','global-map-panel','stage-simulator','modules']);
  window.stagePanelTransitions = [];
  new MutationObserver(records => {
    for (const {target, attributeName} of records) {
      if (!observedPanels.has(target.id)) continue;
      const log = window.stagePanelTransitions;
      log.push([Math.round(performance.now()), target.id, attributeName, target.getAttribute(attributeName)]);
      if (log.length > 24) log.shift();
    }
  }).observe(document, {subtree:true, attributes:true, attributeFilter:['open','hidden','aria-hidden']});
  const contexts = new WeakMap();
  const createContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, ...args) {
    const context = createContext.call(this, kind, ...args);
    if (!context || !/^(webgl2?|experimental-webgl)$/.test(kind) || contexts.has(this)) return context;
    const stats = {draws:0, indexed:0, fixtureMeshDraws:0};
    contexts.set(this, stats);
    const indexBuffers = new Map();
    const fixtureBuffers = new WeakSet();
    let activeVao = null;
    const observe = (name, callback) => {
      const original = context[name]?.bind(context);
      if (!original) return;
      context[name] = (...call) => {
        const result = original(...call);
        callback(...call);
        return result;
      };
    };
    observe('bindVertexArray', vao => { activeVao = vao; });
    observe('bindBuffer', (target, buffer) => {
      if (target === context.ELEMENT_ARRAY_BUFFER) indexBuffers.set(activeVao, buffer);
    });
    observe('bufferData', (target, data) => {
      const buffer = indexBuffers.get(activeVao);
      if (target !== context.ELEMENT_ARRAY_BUFFER || !buffer || data?.length !== glbFixture.indexCount) return;
      const hash = data.reduce((value, index) => Math.imul(value ^ index, 16777619), 2166136261) >>> 0;
      if (hash === glbFixture.indexFingerprint) fixtureBuffers.add(buffer);
    });
    for (const name of ['drawArrays', 'drawElements', 'drawArraysInstanced', 'drawElementsInstanced']) {
      const indexed = name.includes('Elements');
      observe(name, (...call) => {
        const count = call[indexed ? 1 : 2];
        if (!count) return;
        stats.draws++;
        if (!indexed) return;
        stats.indexed++;
        if (count === glbFixture.indexCount && fixtureBuffers.has(indexBuffers.get(activeVao))) stats.fixtureMeshDraws++;
      });
    }
    return context;
  };
  window.simulatorDraws = canvas => contexts.get(canvas) ?? null;
}

function isolateLiveStageMessages() {
  const source = EventSource.prototype;
  const messageHandler = Object.getOwnPropertyDescriptor(source, 'onmessage');
  Object.defineProperty(source, 'onmessage', {
    ...messageHandler,
    set(handler) {
      if (typeof handler !== 'function' || !new URL(this.url).pathname.startsWith('/api/stream/')) {
        messageHandler.set.call(this, handler);
        return;
      }
      messageHandler.set.call(this, function (event) {
        let data;
        try { data = JSON.parse(event.data); } catch { return handler.call(this, event); }
        if (data?.topic === 'stage') return;
        if (!Array.isArray(data)) return handler.call(this, event);
        const kept = data.filter(item => item?.topic !== 'stage');
        if (kept.length === data.length) return handler.call(this, event);
        if (kept.length) handler.call(this, new MessageEvent('message', {
          data:JSON.stringify(kept), origin:event.origin, lastEventId:event.lastEventId,
        }));
      });
    },
  });
}

function externalUrl(url) {
  const {hostname, protocol} = new URL(url);
  return /^(https?|wss?):$/.test(protocol) && !['127.0.0.1', '[::1]', 'localhost'].includes(hostname);
}

function stagePanelState(page) {
  return page.locator('#stage-simulator').evaluate(panel => ({
    status:panel.querySelector('[data-simulator-status]').textContent,
    stage:panel.querySelector('[data-stage-picker]').dataset.stageSelection,
    variant:panel.querySelector('[data-simulator-variant]').value,
    mapOpen:panel.closest('details').open,
    globalOpen:document.querySelector('#overview-global').open,
    panelHidden:panel.hidden,
    modulesHidden:document.querySelector('#modules').hidden,
    visibility:document.visibilityState,
    slider:panel.querySelector('[data-simulator-time]').outerHTML,
    canvases:[...panel.querySelectorAll('canvas')].map(node => ({
      width:node.clientWidth, height:node.clientHeight, frame:node.parentElement.dataset.renderedFrames,
    })),
    transitions:window.stagePanelTransitions,
    ...panel.dataset,
  }));
}

async function renderedCanvas(page, canvas) {
  try {
    await canvas.waitFor({timeout:20000});
  } catch (error) {
    const state = await stagePanelState(page);
    throw new Error(`stage simulator did not mount a visible WebGL canvas: ${JSON.stringify(state)}`, {cause:error});
  }
  const handle = await canvas.elementHandle();
  await page.waitForFunction(node => window.simulatorDraws(node)?.indexed > 0, handle, {timeout:8000});
  return handle;
}

async function seekTo(slider, seconds) {
  try {
    await slider.page().waitForFunction(input => !input.disabled, await slider.elementHandle(), {timeout:8000});
  } catch (error) {
    const state = await stagePanelState(slider.page());
    throw new Error(`stage simulator slider could not seek to ${seconds}: ${JSON.stringify(state)}`, {cause:error});
  }
  await slider.evaluate((node, time) => {
    node.value = String(time);
    node.dispatchEvent(new Event('input', {bubbles:true}));
  }, seconds);
  assert.equal(Number(await slider.inputValue()), seconds);
}

async function canvasFingerprint(canvas) {
  await canvas.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  return createHash('sha256').update(await canvas.screenshot()).digest('hex');
}

async function requireRenderedScene(page, canvas, expected) {
  await page.waitForFunction(({keys, glb, time}) => {
    const node = document.querySelector('#stage-simulator .stage-simulator-canvas');
    const scene = node?.parentElement.dataset;
    if (!(Number(scene?.renderedFrames) > 0) || !window.simulatorDraws(node)?.indexed) return false;
    const modelKeys = source => source?.match(/(?:enemy|trap)_[A-Za-z0-9_]+/g) ?? [];
    if (time !== undefined && !(Math.abs(Number(scene.simulationTime) - time) <= 0.2)) return false;
    if (glb) return Number(scene.glbActive) > 0 && modelKeys(scene.glbKeys).includes(glb);
    return Number(scene.spineActive) > 0 && scene.spinePose && keys.every(key => modelKeys(scene.spineKeys).includes(key));
  }, expected, {timeout:18000});
  return canvas.evaluate(node => ({...node.parentElement.dataset}));
}

async function collapseDuringStageLoad(page, mapPanel, stageId) {
  await page.evaluate(id => {
    const fetch = window.fetch.bind(window);
    const probe = window.stageLoadProbe = {started:false, aborted:false};
    window.fetch = (resource, init) => {
      const url = new URL(resource, location.href);
      if (url.pathname !== '/api/stage-simulator/stage' || url.searchParams.get('id') !== id) return fetch(resource, init);
      window.fetch = fetch;
      probe.started = true;
      return new Promise((_, reject) => {
        init.signal.addEventListener('abort', () => {
          probe.aborted = true;
          reject(init.signal.reason);
        }, {once:true});
      });
    };
  }, stageId);
  const panel = page.locator('#stage-simulator');
  const search = panel.getByRole('combobox',{name:'搜索模拟关卡'});
  const results = panel.getByRole('listbox',{name:'匹配的模拟关卡'});
  const first = results.getByRole('option').first();
  await search.fill('guanshuixianzhe');
  await first.waitFor();
  assert.match(await first.textContent(),/灌水贤者/);
  await search.press('Enter');
  assert.equal(await search.inputValue(),'guanshuixianzhe');
  await search.fill(stageId);
  await first.waitFor();
  assert.match(await first.textContent(),/灌水贤者/);
  await search.press('Escape');
  assert.equal(await results.isVisible(),false);
  await search.press('ArrowDown');
  assert.ok(await search.getAttribute('aria-activedescendant'));
  await search.press('Enter');
  await page.waitForFunction(() => window.stageLoadProbe.started, undefined, {timeout:6000});
  await mapPanel.evaluate(details => { details.open = false; });
  await page.waitForFunction(() => window.stageLoadProbe.aborted, undefined, {timeout:6000});
  await mapPanel.evaluate(details => { details.open = true; });
  assert.match(await search.inputValue(), /灌水贤者/);
}

async function verifySimulatorLayout(page, scratch) {
  const layout = page.locator('#enemy-preview-layout');
  const screenshots = {
    desktop:path.join(scratch, 'pc-four-panel-layout.png'),
    narrow:path.join(scratch, 'pc-narrow-layout.png'),
  };
  const measure = () => layout.evaluate(node => {
    const map = node.querySelector('.enemy-preview-map');
    const preview = node.querySelector('#enemy-preview-side');
    const simulator = node.querySelector('#stage-simulator');
    const deployment = node.querySelector('#deployment-planner');
    const bounds = element => element.getBoundingClientRect().toJSON();
    const follows = (first, second) => Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);
    return {map:bounds(map), preview:bounds(preview), simulator:bounds(simulator),
      deployment:bounds(deployment), deploymentHidden:deployment.hidden,
      layoutOverflow:node.scrollWidth - node.clientWidth,
      simulatorOverflow:simulator.scrollWidth - simulator.clientWidth,
      follows:follows(map, preview) && follows(preview, simulator) && follows(simulator,deployment)};
  });
  const aligned = (first, second) => Math.abs(first - second) <= 2;
  const wide = await measure();
  assert.equal(wide.deploymentHidden, false);
  assert.ok(wide.deployment.width > 0 && wide.deployment.height > 0);
  assert.ok(aligned(wide.map.top, wide.preview.top) && aligned(wide.simulator.top, wide.deployment.top));
  assert.ok(aligned(wide.map.left, wide.simulator.left) && aligned(wide.preview.left, wide.deployment.left));
  assert.ok(wide.map.right <= wide.preview.left + 2 && wide.preview.bottom <= wide.simulator.top + 2,
    'desktop preview must stay in the top-right cell');
  await layout.screenshot({path:screenshots.desktop, animations:'disabled'});
  await page.setViewportSize({width:880, height:900});
  const narrow = await measure();
  assert.ok(narrow.follows && narrow.map.bottom <= narrow.preview.top + 2 && narrow.preview.bottom <= narrow.simulator.top + 2,
    'on narrow windows the DOM and visual order must be map, preview, simulator');
  assert.ok(aligned(narrow.map.left, narrow.preview.left) && aligned(narrow.preview.left, narrow.simulator.left));
  assert.ok(narrow.simulator.bottom <= narrow.deployment.top + 2 && aligned(narrow.simulator.left,narrow.deployment.left));
  assert.ok(narrow.layoutOverflow <= 2 && narrow.simulatorOverflow <= 2,
    `narrow horizontal overflow, layout ${narrow.layoutOverflow}px, simulator ${narrow.simulatorOverflow}px`);
  await layout.screenshot({path:screenshots.narrow, animations:'disabled'});
  await page.setViewportSize({width:1440, height:900});
  return screenshots;
}

async function verifyPanelExpansion(page) {
  const layout = page.locator('#enemy-preview-layout');
  const moving = layout.and(page.locator(':is([data-panel-transition],[data-panel-restoring])'));
  const visiblePanes = layout.locator(':scope > [data-map-panel]:visible');
  assert.equal(await visiblePanes.count(),4);
  for (const selector of ['.enemy-preview-map','#enemy-preview-side','#stage-simulator','#deployment-planner']) {
    const pane = layout.locator(selector);
    const button = pane.locator('[data-panel-expand]');
    const initial = await layout.evaluate(node => [node.offsetWidth,node.offsetHeight]);
    assert.equal((await button.textContent()).trim(),'展开');
    await button.click();
    await moving.waitFor({state:'detached'});
    assert.equal(await visiblePanes.count(),1);
    assert.deepEqual(await layout.locator(':scope > [data-panel-suppressed]').evaluateAll(panes =>
      panes.map(pane => pane.inert && pane.offsetWidth > 0)),[true,true,true]);
    assert.equal((await button.textContent()).trim(),'收起');
    assert.equal(await button.getAttribute('aria-expanded'),'true');
    assert.ok(await button.evaluate(node => {
      const box = node.getBoundingClientRect();
      return box.top >= document.querySelector('.workbench-caption').getBoundingClientRect().bottom &&
        node.contains(document.elementFromPoint(box.x + box.width / 2,box.y + box.height / 2));
    }));
    const size = await pane.evaluate(node => [node.offsetWidth,node.offsetHeight]);
    assert.equal(size[0],initial[0]);
    assert.ok(size[1] >= initial[1]);
    assert.match(await button.evaluate(node => getComputedStyle(node,'::after').backgroundImage),/ledger-open\.svg/);
    await button.click();
    await moving.waitFor({state:'detached'});
    assert.equal(await button.getAttribute('aria-expanded'),'false');
    assert.equal(await visiblePanes.count(),4);
    assert.equal(await button.evaluate(node => node === document.activeElement),true);
    const [icon,order] = await button.evaluate(node => {
      const style = getComputedStyle(node,'::after');
      return [style.backgroundImage,style.order];
    });
    assert.match(icon,/ledger-closed\.svg/);
    assert.equal(order,'-1');
  }
  const motion = await layout.evaluate(async node => {
    const start = document.startViewTransition;
    let transition;
    document.startViewTransition = options => {
      transition = start.call(document,options);
      return transition;
    };
    const button = node.querySelector('#deployment-planner [data-panel-expand]');
    const click = () => button.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}));
    const duration = (pseudo, name) =>
      getComputedStyle(document.documentElement,`::view-transition-${pseudo}(${name})`).animationDuration;
    const motionProperties = () =>
      document.getAnimations().find(animation => animation.animationName === 'enemy-preview-panel-move')
        ?.effect.getKeyframes().map(frame => Object.keys(frame)
          .filter(key => !['offset','computedOffset','easing','composite'].includes(key)));
    try {
      click();
      await transition.ready;
      const opening = [duration('group','enemy-preview-deployment'),duration('old','enemy-preview-deployment')];
      const openingProperties = motionProperties();
      click();
      await transition.ready;
      const closing = {
        duration:duration('group','enemy-preview-deployment'),
        pending:node.querySelectorAll('[data-panel-reveal-pending][inert]').length,
      };
      const closingProperties = motionProperties();
      await transition.finished;
      const reveal = [...node.querySelectorAll('[data-map-panel]')].flatMap(item => item.getAnimations())
        .find(animation => animation.effect.getKeyframes()[0]?.opacity === '0');
      return {opening,closing,openingProperties,closingProperties,reveal:reveal?.effect.getTiming().duration};
    } finally {
      document.startViewTransition = start;
    }
  });
  assert.deepEqual(motion,{opening:['0.28s','0.28s'],closing:{duration:'0.24s',pending:3},reveal:100,
    openingProperties:[['transform'],['transform']],closingProperties:[['transform'],['transform']]});
  await moving.waitFor({state:'detached'});
  const radar = await page.locator('.adb-wave').evaluate(node => {
    const animation = node.getAnimations().find(item => item.animationName === 'adb-radar');
    return animation?.effect.getKeyframes().map(frame => [frame.transform,frame.r]);
  });
  assert.deepEqual(radar,[['scale(1)',undefined],['scale(1.75)',undefined],['scale(1.75)',undefined]]);
  assert.deepEqual(await page.locator('.adb-lamp').evaluate(lamp => {
    const wave = lamp.querySelector('.adb-wave');
    const core = lamp.querySelector('.adb-core').ownerSVGElement;
    return [wave.offsetWidth,core.clientWidth,wave.offsetHeight,core.clientHeight,
      wave.querySelector('svg').getAttribute('viewBox') === core.getAttribute('viewBox')];
  }),[12,12,12,12,true]);
  await page.emulateMedia({reducedMotion:'reduce'});
  const deployment = layout.locator('#deployment-planner');
  const reducedTransition = await deployment.evaluate(pane => {
    const button = pane.querySelector('[data-panel-expand]');
    const click = () => button.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}));
    click();
    const frames = pane.parentElement.getAnimations()[0]?.effect.getKeyframes();
    click();
    return {fades:frames?.every(frame => 'opacity' in frame && !('transform' in frame)),
      collapsed:button.getAttribute('aria-expanded') === 'false'};
  });
  assert.deepEqual(reducedTransition,{fades:true,collapsed:true});
  await page.emulateMedia({reducedMotion:'no-preference'});
  assert.equal(await visiblePanes.count(),4);
}

async function verifyOffscreenPanelEffects(page) {
  const previous = page.viewportSize();
  const layout = page.locator('#enemy-preview-layout');
  await page.setViewportSize({...previous,height:300});
  try {
    const effects = await layout.evaluate(async node => {
      const map = node.querySelector('#enemy-preview-map');
      const simulator = node.querySelector('#stage-simulator');
      const button = map.querySelector('[data-panel-expand]');
      const start = document.startViewTransition;
      let transition;
      document.startViewTransition = options => {
        transition = start.call(document,options);
        return transition;
      };
      const click = () => button.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}));
      try {
        button.scrollIntoView({block:'start',behavior:'instant'});
        const before = simulator.getBoundingClientRect().top >= document.documentElement.clientHeight;
        click();
        const captured = simulator.hasAttribute('data-panel-capture');
        await transition.finished;
        click();
        await transition.finished;
        const after = simulator.getBoundingClientRect().top >= document.documentElement.clientHeight;
        const faded = simulator.getAnimations().some(animation => animation.effect.getKeyframes()[0]?.opacity === '0');
        return {before,captured,after,faded};
      } finally {
        document.startViewTransition = start;
      }
    });
    assert.deepEqual(effects,{before:true,captured:false,after:true,faded:false});
    await layout.and(page.locator(':is([data-panel-transition],[data-panel-restoring])')).waitFor({state:'detached'});
  } finally {
    await page.setViewportSize(previous);
  }
}

async function verifySimulatorControls(page, panel) {
  const speed = panel.locator('[data-simulator-speed]');
  const timeline = panel.locator('[data-simulator-timeline]');
  const showSpawnTime = panel.locator('[data-simulator-display="showSpawnTime"]');
  const zoom = panel.locator('[data-simulator-zoom]');
  await panel.locator('[data-panel-expand]').click();
  await page.locator('#enemy-preview-layout[data-panel-transition]').waitFor({state:'detached'});
  assert.equal((await speed.textContent()).trim(), '1×');
  for (const rate of [2, 4, 1]) {
    await speed.click();
    assert.equal((await speed.textContent()).trim(), `${rate}×`);
    await requireNativeScene(page, {speedFactor:String(rate)});
  }
  await timeline.waitFor();
  assert.ok(await timeline.locator('li').count(), 'the native spawn list is populated');
  await showSpawnTime.uncheck();
  assert.equal(await timeline.isVisible(), false);
  await showSpawnTime.check();
  assert.equal(await timeline.isVisible(), true);

  assert.equal(Number(await zoom.inputValue()), 1);
  await zoom.focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(Number(await zoom.inputValue()), 1.05);
  assert.match(await panel.locator('[data-simulator-zoom-value]').textContent(), /1\.05×/);
  await requireNativeScene(page, {frustum:'855'});
}

async function selectScenarioOption(select, value) {
  const segments = select.locator('xpath=../div[@data-simulator-segments]');
  if (await segments.count()) {
    const label = await select.locator('option').evaluateAll((options,target) =>
      options.find(option => option.value === target)?.text,value);
    assert.ok(label, 'the scenario option has a visible label');
    const button = segments.getByRole('button',{name:label,exact:true});
    await button.click();
    assert.equal(await button.getAttribute('aria-pressed'), 'true');
  } else await select.selectOption(value);
}

async function chooseNext(select, initial = null) {
  const previous = await select.inputValue();
  const options = await select.locator('option:not(:disabled)').evaluateAll(nodes => nodes.map(node => node.value));
  const next = options.find(value => value !== previous && value !== initial);
  assert.notEqual(next, undefined, 'the stage should offer another selectable option');
  await selectScenarioOption(select,next);
  assert.equal(await select.inputValue(), next);
  return previous;
}

async function verifySpawnOptions(page, panel, initialCanvas) {
  const counts = panel.locator('[data-simulator-count]');
  const permutations = panel.locator('[data-simulator-permutation]');
  const order = panel.locator('[data-simulator-order]');
  const custom = panel.locator('[data-simulator-custom]');
  const topicOption = panel.locator('[data-simulator-option="shadvr2"]');
  const bonus = panel.locator('[data-simulator-bonus-key="enemy_2001_duckmi"]');
  const timeline = panel.locator('[data-simulator-timeline]');
  const revision = () => initialCanvas.getAttribute('data-scenario-revision');

  assert.equal(await order.inputValue(), 'predefined');
  const pressed = await topicOption.getAttribute('aria-pressed');
  const originalRevision = await revision();
  await topicOption.click();
  assert.equal(await topicOption.getAttribute('aria-pressed'), String(pressed !== 'true'));
  assert.notEqual(await revision(), originalRevision);
  await topicOption.click();
  assert.equal(await topicOption.getAttribute('aria-pressed'), pressed);

  const bonusName = (await bonus.textContent()).trim();
  await bonus.click();
  assert.equal(await bonus.getAttribute('aria-pressed'), 'true');
  const bonusRow = timeline.getByText(bonusName, {exact:true}).or(timeline.getByAltText(bonusName, {exact:true}));
  assert.ok(await bonusRow.count(), 'the selected bonus enemy appears in the timeline');
  await verifyProgressMarker(page, panel, bonusName);
  await panel.locator('[data-simulator-bonus-key=""]').click();
  assert.equal(await bonus.getAttribute('aria-pressed'), 'false');

  const originalCount = await chooseNext(counts);
  const firstPermutation = await revision();
  assert.ok(firstPermutation);
  await chooseNext(permutations);
  assert.notEqual(await revision(), firstPermutation);
  await selectScenarioOption(counts,originalCount);

  await selectScenarioOption(order,'custom');
  await custom.waitFor();
  const group = custom.locator('details[open]').getByRole('group').first();
  const choices = group.locator('[data-simulator-custom-choice]');
  await choices.first().waitFor();
  const pressedStates = await choices.evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-pressed')));
  const originalChoice = pressedStates.indexOf('true');
  const nextChoice = pressedStates.indexOf('false');
  assert.ok(originalChoice >= 0 && nextChoice >= 0, 'the random group should have an active card and an alternative');
  const beforeCustomChoice = await revision();
  await choices.nth(nextChoice).click();
  assert.equal(await choices.nth(nextChoice).getAttribute('aria-pressed'), 'true');
  const firstChoiceRevision = await revision();
  assert.notEqual(firstChoiceRevision, beforeCustomChoice);
  await choices.nth(originalChoice).click();
  assert.equal(await choices.nth(originalChoice).getAttribute('aria-pressed'), 'true');
  assert.notEqual(await revision(), firstChoiceRevision);
  await selectScenarioOption(order,'predefined');
  assert.equal(await custom.isVisible(), false);
}

async function verifyProgressMarker(page, panel, enemyName) {
  const marker = panel.locator('[data-simulator-markers]').getByRole('button', {name:enemyName}).first();
  await marker.waitFor({timeout:10000});
  const [minutes, seconds] = (await marker.getAttribute('aria-label')).split(' ')[0].split(':').map(Number);
  const time = minutes * 60 + seconds;
  assert.ok(time > 0);
  await marker.click();
  await requireNativeScene(page, {simulationTime:time.toFixed(3)});
  await seekTo(panel.locator('[data-simulator-time]'), 0);
}

async function verifySummonMode(page, panel, canvas, initialCanvas) {
  const mode = panel.locator('[data-simulator-mode]');
  const summons = panel.getByRole('complementary',{name:'额外召唤列表'});
  assert.equal(await mode.inputValue(), 'wave_normal');
  await selectScenarioOption(mode,'wave_summons');
  await requireNativeScene(page, {runtimeMode:'wave_summons'});
  await summons.waitFor();
  await summons.locator('[data-simulator-summon-branch="shsbox_1"][data-simulator-summon-phase="-1"]').click();
  await panel.getByRole('button', {name:'播放', exact:true}).click();
  const summon = await requireRenderedScene(page, canvas, {keys:['enemy_2152_shezlc']});
  assert.ok(!summon.spineKeys.includes('enemy_1024_mortar'));
  await panel.getByRole('button', {name:'暂停'}).click();
  await selectScenarioOption(mode,'wave_normal');
  await requireNativeScene(page, {runtimeMode:'wave_normal'});
  assert.equal(await summons.isVisible(), false);
  assert.ok(await initialCanvas.evaluate(node => node === document.querySelector('#stage-simulator .stage-simulator-canvas')));
}

async function verifySimulatorPhases(page, panel, canvas, initialCanvas) {
  const phase = panel.locator('[data-simulator-phase]');
  const mode = panel.locator('[data-simulator-mode]');
  const branch = panel.locator('[data-simulator-summon-group="skzjkl_m1_summon_enemy"]');
  const play = panel.getByRole('button', {name:'播放', exact:true});
  const pause = panel.getByRole('button', {name:'暂停'});
  assert.deepEqual(await phase.locator('option').evaluateAll(nodes => nodes.map(node => node.value)), ['0','1']);
  await phase.selectOption('1');
  await requireNativeScene(page, {stagePhase:'1', cameraX:'800.00'});
  await play.click();
  await requireRenderedScene(page, canvas, {keys:['enemy_2089_skzjkl']});
  await pause.click();
  await phase.selectOption('0');
  await requireNativeScene(page, {stagePhase:'0', cameraX:'-600.00'});

  await selectScenarioOption(mode,'wave_summons');
  await branch.locator('summary').click();
  const branchPhases = branch.locator('[data-simulator-summon-phase]');
  assert.deepEqual(await branchPhases.evaluateAll(nodes => nodes.map(node => node.dataset.simulatorSummonPhase)), ['0','1','2']);
  await branchPhases.nth(1).click();
  await play.click();
  await requireRenderedScene(page, canvas, {keys:['enemy_1209_sfden_2','enemy_1128_spmage_2']});
  await pause.click();
  assert.ok(await initialCanvas.evaluate(node => node === document.querySelector('#stage-simulator .stage-simulator-canvas')));
}

async function verifyPredefinedTrapSeek(page, panel, canvas) {
  // In ro5_n_1_1 this hidden device activates on the first wave update and has four possible tiles.
  const trapKey = 'trap_222_rgdysm';
  const slider = panel.locator('[data-simulator-time]');
  const placements = () => canvas.evaluate(node => JSON.parse(node.parentElement.dataset.predefinedTrapTiles));
  const before = await placements();
  assert.ok(!before.some(trap => trap.key === trapKey));
  await panel.getByRole('button', {name:'播放', exact:true}).click();
  await page.waitForFunction(() => Number(document.querySelector('#stage-simulator canvas')?.parentElement.dataset.simulationTime) >= 1);
  await panel.getByRole('button', {name:'暂停'}).click();
  const second = Math.floor(await canvas.evaluate(node => Number(node.parentElement.dataset.simulationTime)));
  assert.ok(second >= 1);
  const played = await placements();
  const target = played.filter(trap => trap.key === trapKey);
  assert.equal(target.length, 1);
  const [{row,col}] = target;
  assert.ok(['2,2','2,7','1,3','1,6'].includes(`${row},${col}`), 'the emitted tile belongs to the archive placement rule');
  assert.equal(new Set(played.map(({row,col}) => `${row},${col}`)).size, played.length);

  await seekTo(slider, second);
  await requireNativeScene(page, {simulationTime:second.toFixed(3)});
  assert.deepEqual(await placements(), played, 'live and precomputed play use the same randomized tiles');
  await seekTo(slider, 0);
  await requireNativeScene(page, {simulationTime:'0.000'});
  assert.deepEqual(await placements(), before, 'rewinding removes devices that have not yet activated');
  await seekTo(slider, second);
  await requireNativeScene(page, {simulationTime:second.toFixed(3)});
  assert.deepEqual(await placements(), played, 'seeking forward restores exactly the recorded tiles');
  return played;
}

async function nativeCanvasPoint(canvas, tile) {
  return canvas.evaluate((node, key) => {
    const data = node.parentElement.dataset;
    const point = key ? JSON.parse(data.tokenTilePoints || '{}')[key] : JSON.parse(data.roadblockRemovePoint || 'null');
    const label = key || 'roadblock remove button';
    if (!Array.isArray(point) || point.length !== 2 || point.some(value => !Number.isFinite(value))) {
      throw new Error(`no projected canvas point for ${label}`);
    }
    const rect = node.getBoundingClientRect();
    const x = rect.left + rect.width * point[0];
    const y = rect.top + rect.height * point[1];
    if (document.elementFromPoint(x, y) !== node) throw new Error(`canvas point for ${label} is obscured`);
    return {x, y};
  }, tile);
}

async function requireNativeScene(page, conditions) {
  try {
    await page.waitForFunction(expected => {
      const data = document.querySelector('#stage-simulator .stage-simulator-canvas')?.parentElement.dataset;
      return data && Object.entries(expected).every(([key, value]) => data[key] === value);
    }, conditions, {timeout:8000});
  } catch (error) {
    const actual = await page.locator('#stage-simulator canvas').evaluate((node, keys) =>
      Object.fromEntries(keys.map(key => [key, node.parentElement.dataset[key]])), Object.keys(conditions));
    throw new Error(`Expected native scene ${JSON.stringify(conditions)}, got ${JSON.stringify(actual)}`, {cause:error});
  }
}

function nativeObstacleEvents(canvas) {
  return canvas.evaluate(node => JSON.parse(node.parentElement.dataset.obstacleEvents || '[]'));
}

async function verifyRoadblock(page, panel, canvas) {
  const token = panel.getByRole('button', {name:'路障', exact:true});
  const stock = panel.locator('[data-simulator-token-count]');
  await token.waitFor();
  await requireNativeScene(page, {tokenCount:'8', roadblockTiles:''});
  assert.equal((await stock.textContent()).trim(), '8');
  assert.match(await panel.locator('[data-simulator-token-cost]').textContent(), /\b10\b/);

  const play = panel.getByRole('button', {name:'播放', exact:true});
  await play.click();
  await page.waitForFunction(() => Number(document.querySelector('#stage-simulator canvas')?.parentElement.dataset.simulationTime) > 0.3);
  await panel.getByRole('button', {name:'暂停', exact:true}).click();
  const pausedTime = await canvas.evaluate(node => node.parentElement.dataset.simulationTime);
  if (await token.getAttribute('aria-pressed') === 'true') {
    await token.click();
    await requireNativeScene(page, {tokenSelected:'false'});
  }
  await token.click();
  assert.equal(await token.getAttribute('aria-pressed'), 'true');
  await requireNativeScene(page, {tokenSelected:'true'});
  await canvas.scrollIntoViewIfNeeded();
  await canvas.focus();
  assert.ok(await canvas.evaluate(node => node === document.activeElement));
  await page.keyboard.press('Escape');
  await requireNativeScene(page, {tokenSelected:'false', tokenCount:'8', roadblockTiles:''});
  assert.equal(await token.getAttribute('aria-pressed'), 'false');
  await page.keyboard.press('r');
  await requireNativeScene(page, {tokenSelected:'true', tokenCount:'8', roadblockTiles:''});
  assert.equal(await token.getAttribute('aria-pressed'), 'true');
  assert.deepEqual(await nativeObstacleEvents(canvas), []);

  const endpoint = await nativeCanvasPoint(canvas, '3,7');
  await page.mouse.move(endpoint.x, endpoint.y);
  await requireNativeScene(page, {tokenHoverTile:'3,7', tokenHoverValid:'false'});
  await page.mouse.click(endpoint.x, endpoint.y);
  await requireNativeScene(page, {tokenCount:'8', roadblockTiles:'', simulationTime:pausedTime});

  const road = await nativeCanvasPoint(canvas, '3,4');
  await page.mouse.move(road.x, road.y);
  await requireNativeScene(page, {tokenHoverTile:'3,4', tokenHoverValid:'true'});
  const beforeRight = await canvas.evaluate(node => Number(node.parentElement.dataset.renderedFrames));
  await page.mouse.click(road.x, road.y, {button:'right'});
  await page.mouse.move(road.x + 1, road.y);
  await page.waitForFunction(frame => Number(document.querySelector('#stage-simulator canvas')?.parentElement.dataset.renderedFrames) > frame,
    beforeRight);
  await requireNativeScene(page, {tokenCount:'8', roadblockTiles:'', simulationTime:pausedTime});
  assert.deepEqual(await nativeObstacleEvents(canvas), []);
  await page.mouse.click(road.x, road.y);
  await requireNativeScene(page, {tokenCount:'7', roadblockTiles:'3,4', simulationTime:pausedTime});
  assert.equal((await stock.textContent()).trim(), '7');
  assert.match(await panel.locator('[data-simulator-token-cooldown]').textContent(), /\b5\b/);
  const [placement] = await nativeObstacleEvents(canvas);
  assert.equal(placement.action, 'place');
  assert.equal(placement.trapKey, 'trap_001_crate');
  assert.deepEqual(placement.position, {row:3, col:4});
  assert.ok(placement.placementId);
  await play.waitFor();

  const slider = panel.locator('[data-simulator-time]');
  await page.waitForFunction(() => !document.querySelector('[data-simulator-time]').disabled);
  await seekTo(slider, 0);
  await requireNativeScene(page, {tokenCount:'8', roadblockTiles:''});
  await seekTo(slider, Math.ceil(placement.time));
  await requireNativeScene(page, {tokenCount:'7', roadblockTiles:'3,4'});
  const placedRoad = await nativeCanvasPoint(canvas, '3,4');
  await page.mouse.click(placedRoad.x, placedRoad.y);
  await page.waitForFunction(() => Array.isArray(JSON.parse(
    document.querySelector('#stage-simulator canvas')?.parentElement.dataset.roadblockRemovePoint || 'null')));
  const remove = await nativeCanvasPoint(canvas, null);
  await page.mouse.click(remove.x, remove.y);
  await requireNativeScene(page, {tokenCount:'7', roadblockTiles:''});
  assert.equal((await stock.textContent()).trim(), '7');
  const [, removal] = await nativeObstacleEvents(canvas);
  assert.equal(removal.action, 'remove');
  assert.equal(removal.placementId, placement.placementId);

  await panel.getByRole('button', {name:'回到开头'}).click();
  await requireNativeScene(page, {tokenCount:'8', roadblockTiles:''});
  assert.deepEqual(await nativeObstacleEvents(canvas), []);
  assert.equal((await stock.textContent()).trim(), '8');
  assert.equal(await slider.inputValue(), '0');
}

test('Electron controls and renders original stage playback with offline WebGL assets', {timeout:120000}, async t => {
  const desktop = path.resolve(__dirname, '..');
  const root = path.resolve(desktop, '..');
  const executablePath = process.env.BREEZE_SIMULATOR_TEST_EXE;
  const {directory:scratch,remove} = await createScratch('stage-simulator-');
  t.after(remove);
  const file = path.join(executablePath ? path.join(path.dirname(executablePath), 'resources/art') :
    path.join(root, 'resources'), 'simulator/tomimi.zip');
  const port = await freePort();
  const origin = `http://127.0.0.1:${port}`;
  const unpacked = await stat(file);
  const app = await electron.launch({executablePath,
    cwd:desktop, args:[...(executablePath ? [] : [desktop]), `--user-data-dir=${path.join(scratch, 'electron')}`,
      '--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
    env:{...process.env, BREEZE_BACKEND_URL:'', BREEZE_PORT:String(port), BREEZE_PORTABLE_ROOT:scratch,
      BREEZE_DATA_ROOT:path.join(scratch, 'data'), BREEZE_SETTINGS_FILE:path.join(scratch, 'settings.ini')},
  });
  try {
    const page = await app.firstWindow();
    // Original trap_097_hstone.glb's index accessor contains 207 indices.
    // Fingerprint the integer values so a matching GPU draw proves mesh use.
    await page.addInitScript(observeWebGL, {indexCount:207, indexFingerprint:4244136495});
    // A live non-rogue battle on the same PC hides the roguelike panel. Omit only
    // that capture evidence while exercising the real archive, assets and engine.
    await page.addInitScript(isolateLiveStageMessages);
    await page.setViewportSize({width:1440, height:900});
    const failures = [];
    const materials = [];
    const external = new Set();
    page.on('pageerror', error => failures.push(error.message));
    await page.route('**/*', route => {
      const url = route.request().url();
      if (!externalUrl(url)) return route.continue();
      external.add(url);
      return route.abort();
    });
    await page.route('**/api/ui/workbench-toggles', async route => {
      if (route.request().method() !== 'GET') return route.fallback();
      const response = await route.fetch();
      if (!response.ok()) return route.fulfill({response});
      return route.fulfill({response,json:{...await response.json(),showStartupAnnouncement:false}});
    });
    await page.route(url => url.origin === origin && url.pathname === '/api/state', async route => {
      const response = await route.fetch();
      if (!response.ok()) { await route.fulfill({response}); return; }
      const state = await response.json();
      delete state.stage;
      const headers = response.headers();
      delete headers['content-length'];
      delete headers['content-encoding'];
      await route.fulfill({response, headers, json:state});
    });
    page.on('websocket', socket => { if (externalUrl(socket.url())) external.add(socket.url()); });
    page.on('response', response => {
      if (response.url().includes('/api/stage-simulator/asset/')) materials.push(response);
    });
    await page.goto(`${origin}/?view=roguelike`, {waitUntil:'domcontentloaded'});
    await page.getByText('局内状态', {exact:true}).waitFor({state:'attached'});
    await page.locator('#modules[data-rogue-offline]').waitFor();
    await page.locator('#overview-global').evaluate(details => {details.open = true;});
    const mapPanel = page.locator('#global-map-panel');
    await mapPanel.evaluate(details => {details.open = true;});
    const simulator = page.locator('#stage-simulator');
    const stage = simulator.getByRole('combobox', {name:'搜索模拟关卡'});
    const stageToggle = simulator.getByRole('button',{name:'模拟关卡列表'});
    const stageOptions = simulator.getByRole('listbox',{name:'匹配的模拟关卡'});
    async function openStage(id) {
      await stage.fill(id);
      await stage.press('Enter');
    }
    const stageId = 'level_rogue6_1-4.json:0';
    await stageToggle.click();
    await stageOptions.locator(`[data-stage-option="${stageId}"]`).waitFor();
    const count = await stageOptions.getByRole('option').count();
    assert.equal(count - 1, 482);
    assert.equal(await stage.getAttribute('aria-expanded'),'true');
    await stageToggle.click();
    await stageOptions.waitFor({state:'hidden'});
    await collapseDuringStageLoad(page, mapPanel, stageId);
    const panel = page.locator('#stage-simulator');
    const canvas = panel.locator('.stage-simulator-canvas');
    const initialCanvas = await renderedCanvas(page, canvas);
    const offlineMap = page.locator('#global-perspective-map');
    await offlineMap.locator('[data-key="tile_start"]').first().waitFor();
    assert.equal(await offlineMap.locator('[data-key^="tile_"]').count(), 60);
    assert.ok(await offlineMap.locator('.preview-route').count() > 0);
    const deploymentStage = page.locator('[data-deploy-stage]');
    assert.equal(await deploymentStage.inputValue(),'');
    const deployment = page.locator('#deployment-planner');
    const deploymentToggle = deployment.getByRole('button',{name:'部署关卡列表'});
    const deploymentOptions = deployment.getByRole('listbox',{name:'匹配的部署关卡'});
    await deploymentToggle.click();
    assert.ok(await deploymentOptions.getByRole('option').count() > 1000);
    const matchingStage = deploymentOptions.getByRole('option',{name:/灌水贤者/}).first();
    await matchingStage.click();
    await deploymentOptions.waitFor({state:'hidden'});
    await page.waitForFunction(() => document.querySelector('[data-deploy-status]').textContent.includes('离线部署预设'));
    assert.match(await deploymentStage.inputValue(),/灌水贤者/);
    await deploymentStage.fill('ro4_n_1_1');
    await deploymentStage.press('Enter');
    const duplicateStages = deployment.getByRole('listbox',{name:'匹配的部署关卡'}).getByRole('option');
    const duplicateLabels = (await duplicateStages.allTextContents()).slice(0,3);
    assert.equal(duplicateLabels.length,3);
    assert.ok(duplicateLabels.every(label => label.includes('ro4_n_1_1')));
    assert.equal(new Set(duplicateLabels).size,3);
    await deploymentStage.press('ArrowDown');
    await deploymentStage.press('Enter');
    assert.equal(await deploymentStage.inputValue(),'ro4_n_1_1');
    await deploymentStage.press('Escape');
    await deploymentStage.fill('灌水贤者');
    await deploymentStage.press('Enter');
    await page.waitForFunction(() => document.querySelector('[data-deploy-status]').textContent.includes('离线部署预设'));
    assert.equal(await page.locator('#deployment-planner [data-cell]').count(),60,
      'the deployment planner should open its own stage');
    const offlinePreview = page.locator('#enemy-preview-side');
    await offlinePreview.getByText('离线关卡配置 · 灌水贤者', {exact:true}).waitFor();
    const offlineEnemy = offlinePreview.getByRole('row').filter({hasText:'颂水贤者'}).first();
    await offlineEnemy.waitFor();
    assert.equal(await offlineEnemy.locator('[data-column-key="type"]').textContent(), '普通');
    assert.equal(await offlinePreview.getByRole('button', {name:'出场实测'}).count(), 0);
    const play = panel.getByRole('button', {name:'播放', exact:true});
    const slider = panel.locator('[data-simulator-time]');
    const variant = panel.locator('[data-simulator-variant]');
    await page.waitForFunction(() => document.getElementById('stage-simulator').dataset.assetsMs);
    const metrics = await panel.evaluate(element => ({playableMs:Number(element.dataset.loadMs),
      texturesMs:Number(element.dataset.assetsMs), texturesLoaded:Number(element.dataset.assetsLoaded),
      texturesTotal:Number(element.dataset.assetsTotal)}));
    assert.ok(metrics.playableMs > 0 && metrics.texturesMs > 0, JSON.stringify(metrics));
    assert.ok(metrics.texturesTotal >= 9, JSON.stringify(metrics));
    assert.equal(metrics.texturesLoaded, metrics.texturesTotal);
    const loadedAsset = (suffix, contentType) => materials.some(response => response.ok() &&
      new URL(response.url()).pathname.endsWith(suffix) && response.headers()['content-type'] === contentType);
    assert.ok(materials.some(response => response.ok() && response.headers()['content-type'] === 'image/webp'));
    const resources = await page.evaluate(async () => {
      const rawPack = await fetch('/resources/simulator/tomimi.zip');
      const intelligence = await fetch('/api/resources/enemy-preview?id=enemy_1024_mortar');
      return {rawStatus:rawPack.status, intelligenceStatus:intelligence.status, details:await intelligence.json()};
    });
    assert.equal(resources.rawStatus, 404);
    assert.equal(resources.intelligenceStatus, 200);
    assert.ok(resources.details.intelligence.sections.length);
    await offlineEnemy.getByRole('button', {name:'颂水贤者 · 情报', exact:true}).evaluate(button => button.click());
    const drawer = page.locator('#overlay[open] .enemy-preview-drawer');
    const intelligence = drawer.locator('.enemy-preview-drawer-intelligence');
    await intelligence.locator('.enemy-preview-intelligence-text').first().waitFor();
    assert.deepEqual(await drawer.evaluate(element => {
      const [summary, remarks] = [...element.children].map(child => child.getBoundingClientRect());
      return [element.children.length, summary.right < remarks.left, summary.top === remarks.top];
    }), [2, true, true]);
    assert.equal(await drawer.locator('.enemy-preview-drawer-summary img').count(), 1);
    assert.equal(await drawer.getByText(/关卡配置|数值修正|Tomimi 情报来源|能力与特性/).count(), 0);
    await page.getByRole('button', {name:'关闭详情'}).click();
    const hud = await panel.locator('[data-simulator-hud-count], [data-simulator-hud-wave-time], [data-simulator-hud-cost]')
      .evaluateAll(nodes => nodes.map(node => node.textContent.trim()));
    assert.ok(['16','17','18'].includes(hud[0]));
    assert.deepEqual(hud.slice(1), ['0:00','10']);
    await page.waitForFunction(() => !document.querySelector('[data-simulator-time]').disabled);
    await page.getByText(/^已切换至\s*PC端$/).waitFor({state:'hidden',timeout:10000});
    const screenshots = await verifySimulatorLayout(page, scratch);
    await verifyPanelExpansion(page);
    await verifyOffscreenPanelEffects(page);
    await verifySimulatorControls(page, panel);
    await verifySpawnOptions(page, panel, initialCanvas);
    assert.equal(await variant.inputValue(), 'normal');
    await page.waitForFunction(() => !document.querySelector('[data-simulator-time]').disabled);
    await play.click();
    await page.waitForFunction(() => Number(document.querySelector('[data-simulator-time]').value) > 0.1);
    const pausedIcon = panel.getByRole('img', {name:'已暂停'});
    assert.equal(await pausedIcon.count(),0);
    await panel.getByRole('button', {name:'暂停'}).click();
    await pausedIcon.waitFor();
    assert.equal(await pausedIcon.locator('rect').count(),2);
    assert.equal(await pausedIcon.evaluate(icon => getComputedStyle(icon).backgroundColor),'rgba(0, 0, 0, 0)');
    await seekTo(slider, 6);
    const firstSpine = await requireRenderedScene(page, canvas, {keys:['enemy_2134_shrshep','enemy_1024_mortar'], time:6});
    const firstFrame = await canvasFingerprint(canvas);
    const sheep = 'enemy_2134_shrshep:';
    const oldPose = firstSpine.spinePose.split(';').find(value => value.startsWith(sheep));
    assert.ok(oldPose?.split(':')[3]?.includes(','), 'the visible skeleton reports transformed bones');
    await play.click();
    await page.waitForFunction(({key, previous}) => {
      const scene = document.querySelector('#stage-simulator .stage-simulator-canvas')?.parentElement.dataset;
      const pose = scene?.spinePose?.split(';').find(value => value.startsWith(key));
      return Number(scene?.simulationTime) > 6.2 && Boolean(pose && pose !== previous);
    }, {key:sheep, previous:oldPose});
    await panel.getByRole('button', {name:'暂停'}).click();
    await seekTo(slider, 7);
    const nextSpine = await requireRenderedScene(page, canvas, {keys:['enemy_2134_shrshep'], time:7});
    assert.notEqual(nextSpine.spinePose.split(';').find(value => value.startsWith(sheep)), oldPose,
      'reports a changed native Spine pose for the same enemy after seeking');
    assert.notEqual(await canvasFingerprint(canvas), firstFrame, 'seeking must repaint the rendered scene');
    await panel.getByRole('button', {name:'回到开头'}).click();
    assert.equal(await slider.inputValue(), '0');
    assert.ok(loadedAsset('/spine/2134_shrshep/enemy_2134_shrshep.skel', 'application/octet-stream'));

    await seekTo(slider, 4);
    await requireNativeScene(page, {simulationTime:'4.000'});
    await selectScenarioOption(variant,'elite');
    await requireNativeScene(page, {simulationTime:'0.000', frustum:'855'});
    assert.ok(await initialCanvas.evaluate(node => node === document.querySelector('#stage-simulator .stage-simulator-canvas')),
      'ordinary and elite must reuse the same canvas for one stage');
    assert.equal(await canvas.count(), 1);
    assert.equal(Number(await panel.locator('[data-simulator-zoom]').inputValue()), 1.05);
    const eliteCanvas = await renderedCanvas(page, canvas);
    await slider.waitFor({state:'visible'});
    await page.waitForFunction(() => !document.querySelector('[data-simulator-time]').disabled);
    await seekTo(slider, 6);
    assert.equal(await variant.inputValue(), 'elite');
    const eliteSpine = await requireRenderedScene(page, canvas, {keys:['enemy_1024_mortar_2'], time:6});
    assert.ok(!eliteSpine.spineKeys.match(/(?:^|[^A-Za-z0-9_])enemy_1024_mortar(?:$|[^A-Za-z0-9_])/));
    assert.ok(loadedAsset('/spine/1024_mortar_2/enemy_1024_mortar_2.skel', 'application/octet-stream'));
    await verifySummonMode(page, panel, canvas, initialCanvas);
    await panel.locator('[data-simulator-zoom]').press('ArrowLeft');
    await panel.locator('[data-simulator-fit]').click();
    await requireNativeScene(page, {frustum:'900'});

    const tokenStage = 'level_rogue6_c-2.json:0';
    await openStage(tokenStage);
    await page.waitForFunction(node => !node.isConnected, eliteCanvas);
    const tokenCanvas = await renderedCanvas(page, canvas);
    await verifyRoadblock(page, panel, canvas);
    assert.ok(loadedAsset('/models/trap_001_crate.glb', 'model/gltf-binary'));

    await openStage('level_rogue6_c-4.json:0');
    await page.waitForFunction(node => !node.isConnected, tokenCanvas);
    const glbCanvas = await renderedCanvas(page, canvas);
    await page.waitForFunction(node => window.simulatorDraws(node)?.fixtureMeshDraws > 0, glbCanvas);
    const glbScene = await requireRenderedScene(page, canvas, {glb:'trap_097_hstone'});
    assert.equal(await variant.inputValue(), 'normal');
    assert.equal(await panel.locator('[data-simulator-token]').isVisible(), false);
    assert.ok(loadedAsset('/models/trap_097_hstone.glb', 'model/gltf-binary'));
    const phaseStage = 'level_rogue4_b-7.json:0';
    await openStage(phaseStage);
    await page.waitForFunction(node => !node.isConnected, glbCanvas);
    const phaseCanvas = await renderedCanvas(page, canvas);
    await verifySimulatorPhases(page, panel, canvas, phaseCanvas);
    const randomTrapStage = 'level_rogue5_1-1.json:0';
    await openStage(randomTrapStage);
    await page.waitForFunction(node => !node.isConnected, phaseCanvas);
    await renderedCanvas(page, canvas);
    const predefinedTrapTiles = await verifyPredefinedTrapSeek(page, panel, canvas);
    assert.equal(await canvas.count(), 1);
    assert.deepEqual([...external], []);
    assert.deepEqual(failures, []);
    console.log(JSON.stringify({stage:'ro6_n_1_4', mapConfigurations:count-1, packBytes:unpacked.size,
      assetRequests:materials.length, normalSpine:firstSpine.spineKeys, eliteSpine:eliteSpine.spineKeys, tokenStage,
      glbStage:'ro6_c_4', glbKeys:glbScene.glbKeys, phaseStage, randomTrapStage, predefinedTrapTiles,
      glbDraws:await glbCanvas.evaluate(node => window.simulatorDraws(node).fixtureMeshDraws),
      externalRequests:external.size, screenshots, ...metrics}));
    await stageToggle.click();
    await stageOptions.getByRole('option',{name:'清除关卡选择'}).click();
    await canvas.waitFor({state:'detached'});
    assert.equal(await play.isDisabled(),true);
  } finally {
    await app.close();
  }
});
