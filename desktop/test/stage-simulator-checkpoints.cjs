const assert = require('node:assert/strict');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('sparse and cold rebuilt checkpoints reproduce original native snapshots across themes', {timeout:180000},async t => {
  const service = await fixture();
  let browser;
  t.after(async () => {try {await browser?.close();} finally {await service.close();}});
  browser = await chromium.launch({channel:'chrome',headless:true,args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  const page = await browser.newPage({viewport:{width:1200,height:830}});
  await page.route('**/checkpoint-replay',route => route.fulfill({contentType:'text/html',
    body:'<!doctype html><meta charset=utf-8><main></main>'}));
  await page.goto(new URL('/checkpoint-replay',service.url).href);
  const choices = Array.from({length:6},(_,i) => ({id:`level_rogue${i+1}_1-1.json:0`,variant:'normal'}));
  choices.push({id:'level_rogue6_1-4.json:0',variant:'elite',battleInputs:{difficulty:15,floor:3,effects:['rogue_6_variation_7'],gold:12}},
    {id:'level_rogue6_c-2.json:0',variant:'normal',obstacles:true},
    {id:'level_rogue4_b-7.json:0',variant:'normal'}, {id:'level_rogue4_b-7.json:0',variant:'normal',phase:1});
  for (const choice of choices) {
    const parity = await page.evaluate(async ({id,variant,battleInputs,obstacles,phase}) => {
      const api = await import('/features/stage-simulator/original/entry.mjs');
      const response = await fetch('/api/stage-simulator/stage?id=' + encodeURIComponent(id));
      if (!response.ok) throw new Error(`${id}: HTTP ${response.status}`);
      const stage = await response.json();
      const host = document.querySelector('main');
      window.__breezeInspectOriginalStage = true;
      const stringify = value => JSON.stringify(value,(key,item) => {
        if (key === 'pathFinder') return undefined;
        if (item instanceof Map) return [...item.entries()];
        if (item instanceof Set) return [...item];
        if (typeof item === 'number' && !Number.isFinite(item)) return String(item);
        return item;
      });
      const run = async legacy => {
        window.__breezeOriginalSeekComparison = legacy;
        const options = {variant,seed:0x17335,battleInputs};
        let playback = await api.createStagePlayback(host,stage,options);
        if (obstacles || phase) {
          const draft = playback.manualDraft();
          playback.destroy();
          if (phase) draft.model.setPhase(phase);
          if (obstacles) draft.obstacles.events = [
            {action:'place',time:6.5,position:{row:3,col:4},trapKey:'trap_001_crate',placementId:'obstacle-1'},
            {action:'remove',time:8.5,position:{row:3,col:4},trapKey:'trap_001_crate',placementId:'obstacle-1'},
          ];
          playback = await api.createStagePlayback(host,stage,{...options,draft});
        }
        try {
          const duration = await playback.durationReady;
          if (duration == null) return {duration:null,observed:[],markers:'[]',phase:Number(host.dataset.stagePhase),retained:0,count:0};
          const observed = [];
          const times = [0,7,8,9,6,16,1,0].map(second => Math.min(second,duration));
          let snapshot;
          window.__breezeOnStageSeek = record => {snapshot = stringify(record);};
          for (const second of times) {
            snapshot = undefined;
            playback.frameAt(second);
            const start = performance.now();
            while (playback.seekState.rebuilding && performance.now() - start < 10000) {
              await new Promise(resolve => setTimeout(resolve,10));
            }
            if (Math.abs(playback.time-second)>1e-9 || !snapshot) throw new Error(`${id} failed at ${second}`);
            observed.push([snapshot,host.dataset.spinePose,host.dataset.roadblockTiles,host.dataset.predefinedTrapTiles]);
          }
          return {duration,observed,markers:stringify(playback.markers),phase:Number(host.dataset.stagePhase),
            retained:Number(host.dataset.seekCheckpointBytes),count:Number(host.dataset.seekCheckpointCount)};
        } finally {playback.destroy();}
      };
      const baseline = await run(true);
      const candidate = await run(false);
      function firstDifference(left,right,path = '') {
        if (left === right) return;
        if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return [path,left,right];
        for (const key of new Set([...Object.keys(left),...Object.keys(right)])) {
          const result = firstDifference(left[key],right[key],path + '.' + key);
          if (result) return result;
        }
      }
      const differing = candidate?.observed.findIndex((result,index) => stringify(result) !== stringify(baseline?.observed[index]));
      const mismatch = differing >= 0 ? firstDifference(candidate.observed[differing].map((item,index) => index ? item : JSON.parse(item)),
        baseline.observed[differing].map((item,index) => index ? item : JSON.parse(item))) : null;
      return {duration:candidate?.duration,retained:candidate?.retained,count:candidate?.count,phase:candidate?.phase,
        observedRoadblock:candidate?.observed.some(result => result[2] === '3,4'),
        differing,mismatch:mismatch?.map(value => typeof value === 'object' ? stringify(value).slice(0,120) : value),
        equal:Boolean(candidate && baseline && baseline.duration === candidate.duration &&
          baseline.markers === candidate.markers && stringify(baseline.observed) === stringify(candidate.observed))};
    },choice);
    assert.ok(parity.equal,JSON.stringify({choice,parity}));
    if (parity.duration !== null) assert.ok(parity.count < parity.duration + 1,JSON.stringify({choice,parity}));
    assert.ok(parity.retained < 96 * 1024 * 1024);
    if (choice.obstacles) assert.equal(parity.observedRoadblock,true,JSON.stringify(parity));
    if (choice.phase) assert.equal(parity.phase,choice.phase);
    console.log(JSON.stringify({choice,parity}));
  }
});

test('a replaced simulator instance releases stalled Spine requests before its replacement loads', {timeout:30000},async t => {
  const server = await fixture();
  let browser;
  t.after(async () => {try {await browser?.close();} finally {await server.close();}});
  browser = await chromium.launch({channel:'chrome',headless:true,args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  const page = await browser.newPage();
  await page.route('**/checkpoint-replace',route => route.fulfill({contentType:'text/html',body:'<main></main>'}));
  await page.goto(new URL('/checkpoint-replace',server.url).href);
  const stall = Promise.withResolvers(),request = Promise.withResolvers();
  let held = false;
  await page.route('**/spine/**/*.skel',async route => {
    if (!held) {
      held = true;
      request.resolve();
      await stall.promise;
    }
    await route.continue().catch(() => {});
  });
  t.after(() => stall.resolve());
  await page.evaluate(async () => {
    const player = await import('/features/stage-simulator/original/entry.mjs');
    const targets = ['level_rogue1_1-1.json:0','level_rogue2_1-1.json:0'];
    const stages = await Promise.all(targets.map(id => fetch('/api/stage-simulator/stage?id=' + encodeURIComponent(id))
      .then(response => response.json())));
    const host = document.querySelector('main');
    const controller = new AbortController();
    const first = player.createStagePlayback(host,stages[0],{signal:controller.signal})
      .then(playback => {playback.destroy();return 'mounted';},error => error.name);
    window.replaceStage = async () => {
      controller.abort();
      const second = await player.createStagePlayback(host,stages[1]);
      const result = {first:await first,canvases:host.querySelectorAll('canvas').length};
      second.destroy();
      return result;
    };
  });
  try {
    await request.promise;
    assert.deepEqual(await page.evaluate(() => window.replaceStage()),{first:'AbortError',canvases:1});
  } finally {stall.resolve();}
});
