// Isolate board painting from game capture and the rest of the workbench.
// Run with node desktop/test/garrison-map-profile.cjs. No live PC game required.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('playwright-core');
const {desktop, fixture, quantiles} = require('./harness.cjs');

const viewport = {width:1280, height:900};
const frames = 90;
const hz = 30;
const modes = ['normal', 'frozen', 'markers'];

async function setupBoard(page) {
  return page.evaluate(async ({frames}) => {
    const {createMapRenderer} = await import('/shared/map/renderer.mjs');
    const {previewScene, previewMap} = await import('/features/garrison/previewData.mjs');
    const {mapVisuals} = await import('/shared/map/visuals.mjs');
    const host = document.getElementById('board');
    const base = previewMap(previewScene('battle'), 'battle');
    // Each branch consumes identical deserialized snapshots. The accelerated
    // branch retains the verified terrain while these frames update only units.
    const stream = Array.from({length:frames}, (_, i) => JSON.stringify({
      ...base,
      markers:base.markers.map((unit, index) => unit.kind === 'ally' ? unit : {
        ...unit, x:unit.x - i * .015, y:unit.y + .2 * Math.sin(i / 12 + index),
      }),
      sources:{...base.sources,enemyLayout:{...base.sources.enemyLayout,sourceFrame:725 + i}},
    }));
    await mapVisuals(base.snapshotId);
    const board = createMapRenderer(host, {deferOffscreen:true, preferPortrait:true});
    board.update(base, base.key);
    window.mapProfile = {base, stream, board, host};
    return {tiles:base.tiles.length, markers:base.markers.length, rows:base.rows, cols:base.cols};
  }, {frames});
}

async function runSample(page, cdp, mode) {
  const trace = [];
  const collect = ({value}) => trace.push(...value);
  const metrics = async () => Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics
    .map(({name,value}) => [name,value]));
  await page.evaluate(() => {
    const {board, base} = window.mapProfile;
    board.update(base, base.key);
    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  await cdp.send('Tracing.start', {categories:'devtools.timeline,cc',transferMode:'ReportEvents'});
  cdp.on('Tracing.dataCollected', collect);
  const before = await metrics();
  const result = await page.evaluate(async ({mode,hz}) => {
    const {base, stream, board, host} = window.mapProfile;
    const root = host.shadowRoot;
    const signature = () => root.querySelector('[data-map-layer="units"]')?.toDataURL() ??
      Array.from(root.querySelectorAll('.live-unit'), node =>
        [node.parentElement.dataset.cell, node.title, node.style.transform]);
    const startState = signature();
    const times = [], draws = [];
    let next = 0, start, last;
    await new Promise(resolve => {
      function tick(now) {
        if (last !== undefined) times.push(now - last);
        start ??= now;
        last = now;
        if (next < stream.length && now - start >= next * 1000 / hz) {
          const view = JSON.parse(stream[next++]);
          if (mode === 'markers') view.tiles = base.tiles;
          const t = performance.now();
          if (mode !== 'frozen') board.update(view, base.key);
          draws.push(performance.now() - t);
        }
        if (next < stream.length) requestAnimationFrame(tick);
        else requestAnimationFrame(end => { times.push(end - last); resolve(); });
      }
      requestAnimationFrame(tick);
    });
    const rect = host.getBoundingClientRect();
    return {times, draws, startState, endState:signature(), size:[rect.width,rect.height]};
  }, {mode,hz});
  const after = await metrics();
  const done = new Promise(resolve => cdp.once('Tracing.tracingComplete', resolve));
  await cdp.send('Tracing.end');
  await done;
  cdp.off('Tracing.dataCollected', collect);
  const duration = {};
  for (const name of ['TaskDuration','ScriptDuration','LayoutDuration','RecalcStyleDuration'])
    duration[name] = +(1000 * (after[name] - before[name])).toFixed(3);
  // Durations are accumulated per event, across threads. They may overlap.
  const paint = {};
  for (const name of ['Paint','RasterTask','Layerize']) {
    const events = trace.filter(e => e.name === name && e.ph === 'X');
    paint[name] = {count:events.length, ms:+(events.reduce((n,e) => n+e.dur,0)/1000).toFixed(3)};
  }
  return {...result, mode, draws:quantiles(result.draws), frame:quantiles(result.times),
    slowFrames:result.times.filter(t => t>33.4).length, duration, paint};
}

async function main() {
  const service = await fixture({rendererRoot:path.join(desktop,'src/renderer')});
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',headless:true});
    const page = await browser.newPage({viewport,deviceScaleFactor:1});
    await page.route('**/map-profile', route => route.fulfill({
      contentType:'text/html; charset=utf-8',
      body:'<!doctype html><meta charset=utf-8><div id="board" style="width:560px"></div>',
    }));
    await page.goto(new URL('/map-profile',service.url).href);
    const workload = await setupBoard(page);
    await page.waitForFunction(() => {
      const root = document.getElementById('board').shadowRoot;
      return [...root.querySelectorAll('link')].every(link => link.sheet)
        && [...root.querySelectorAll('img')].every(img => img.complete)
        && root.querySelector('.scene.map_render_hover')?.getBoundingClientRect().height > 250;
    });
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    const trials = [];
    let activeEnd, size;
    for (let pass=0; pass<modes.length; pass++) {
      for (let j=0; j<modes.length; j++) {
        const mode = modes[(pass + j) % modes.length];
        const {times, startState, endState, ...sample} = await runSample(page,cdp,mode);
        assert.equal(sample.draws.count, frames);
        size ??= sample.size;
        assert.deepEqual(sample.size, size, 'constant dimensions including frozen pass');
        if (mode === 'frozen') assert.deepEqual(endState,startState);
        else {
          assert.notDeepEqual(endState,startState);
          activeEnd ??= endState;
          assert.deepEqual(endState,activeEnd,'identical final map output');
        }
        trials.push({pass:pass+1,...sample});
      }
    }
    const results = {browser:browser.version(),headless:true,viewport,hz,frames,
      input:'offline garrison battle preview with deterministic enemy movement',workload,trials};
    const out = process.argv[2] ?? path.join(desktop,'out/qa/garrison/map-profile.json');
    await fs.mkdir(path.dirname(out),{recursive:true});
    await fs.writeFile(out,JSON.stringify(results,null,2));
    for (const mode of modes) {
      const samples = trials.filter(s => s.mode === mode);
      const median = get => quantiles(samples.map(get)).p50;
      console.log(mode, {frameP95:median(s=>s.frame.p95),updateP95:median(s=>s.draws.p95),
        taskMs:median(s=>s.duration.TaskDuration),paintMs:median(s=>s.paint.Paint.ms),
        rasterMs:median(s=>s.paint.RasterTask.ms)});
    }
    console.log(out);
  } finally {
    try { await browser?.close(); } finally { await service.close(); }
  }
}

main().catch(error => {console.error(error); process.exitCode=1;});
