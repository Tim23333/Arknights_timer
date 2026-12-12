// Headless production workbench profiling with repeatable, renderer-only PC snapshots.
// Run through with-dev-scratch.cjs. Optional arguments: output JSON, built renderer directory.
const assert = require('node:assert/strict');
const {writeFile} = require('node:fs/promises');
const {setTimeout: wait} = require('node:timers/promises');
const {chromium} = require('playwright-core');
const {fixture, quantiles} = require('./harness.cjs');

const width = 1240;
const height = 880;
const rows = 11;
const cols = 13;
const enemies = 36;
const ticks = 144;
const hz = 60;
const session = 'workbench-map-profile';
const levelId = 'Obt/Roguelike/RO1/level_rogue1_1-4';
const tracked = ['captureEngines','clock','stage','stage_global','stage_map','stage_units','stage_enemy_preview','roguelike'];

function replayStreams(topics) {
  const streams = new Map();
  const property = Object.getOwnPropertyDescriptor(EventSource.prototype, 'onmessage');
  let sequence = 1000;
  Object.defineProperty(EventSource.prototype, 'onmessage', {...property,set(handler) {
    const channel = new URL(this.url).pathname.split('/').at(-1);
    streams.set(channel,{source:this,handler});
    property.set.call(this,function(event) {
      if (!topics.includes(JSON.parse(event.data)?.topic)) handler.call(this,event);
    });
  }});
  window.mapProfileReady = () => ['clock','modules'].every(channel =>
    streams.get(channel)?.source.readyState === EventSource.OPEN);
  window.sendMapProfile = values => {
    for (const [topic,data] of Object.entries(values)) {
      const channel = topic === 'clock' ? 'clock' : 'modules';
      const {source,handler} = streams.get(channel);
      handler.call(source,new MessageEvent('message',{data:JSON.stringify({
        streamId:`${channel}-map-profile`,sequence:++sequence,topic,data,
      })}));
    }
  };
}

const meta = frame => ({
  captureSource:'pc', sessionId:session, policyGeneration:0, collectionState:'current', sourceFrame:frame,
});
const record = (frame, collectionState = 'current') => ({collectionState, sourceFrame:frame, generation:0});
const fields = (frame, names) => Object.fromEntries(names.map(name => ['stage_global.' + name,record(frame)]));
const allyLayout = [
  {id:'a1',kind:'operator',name:'能天使',characterId:'char_103_angel',grid:{col:2,row:4},direction:1},
  {id:'a2',kind:'operator',name:'阿米娅',characterId:'char_002_amiya',grid:{col:6,row:3},direction:0},
  {id:'a3',kind:'operator',name:'阿消',characterId:'char_277_sqrrel',grid:{col:8,row:5},direction:3},
];
const tileKeys = ['tile_floor','tile_road','tile_grass','tile_wall','tile_empty','tile_fence'];

function seed() {
  const frame = 2000;
  return {
    captureEngines:{source:'pc', general_enabled:true, garrison_enabled:false},
    stage:{meta:meta(frame),stage:{levelId,stageId:'ro1_n_1_4',name:'意外'},squad:[]},
    stage_global:{meta:meta(frame),identity:{levelId,stageName:'意外'},runtime:{state:'PLAYING',currentCost:18,totalEnemies:64},
      fieldStates:fields(frame,['stageName','state','currentCost','totalEnemies'])},
    stage_map:{meta:meta(frame),map:{rows,cols,revision:1,tiles:Array.from({length:rows}, (_, row) =>
      Array.from({length:cols}, (_, col) => ({tileKey:col === 0 && row === 2 ? 'tile_start'
        : col === cols - 1 && row === 8 ? 'tile_end' : tileKeys[(row + 3 * col) % tileKeys.length],
        heightType:row % 5 === 3 ? 1 : 0,buildableType:row % 5 === 3 ? 'RANGED' : 'MELEE'})))},
      fieldStates:{'stage_global.map':record(frame,'static')}},
    stage_enemy_preview:{meta:meta(frame),levelId,
      enemies:Array.from({length:18}, (_, index) => ({key:`enemy_profile_${index}`,name:`回放敌人 ${index}`,
        stats:{hp:4000 + 100 * index,atk:300,def:100}})),routes:[]},
    ...sample(frame),
  };
}

function sample(frame) {
  const clock = {meta:meta(frame),clockSource:'pc',connected:true,gameTime:frame / 30,fixedFrame:frame,realPlayTime:frame / 60};
  if (frame % 2) return {clock};
  return {clock,stage_units:{
    meta:meta(frame),allyLayout,
    enemyLayout:Array.from({length:enemies}, (_, index) => ({
      id:`enemy-${index}`,name:`回放敌人 ${index}`,position:{x:((index * 53 + frame) % 1110) / 100,y:index % 10 + .25},
    })),
    fieldStates:fields(frame,['allyLayout','enemyLayout']),
  }};
}

async function metrics(cdp) {
  return Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map(({name,value}) => [name,value]));
}

async function trial(browser, base, visible, pass) {
  const page = await browser.newPage({viewport:{width,height},deviceScaleFactor:1});
  const errors = [];
  page.on('pageerror',error => errors.push(error.message));
  try {
    await page.addInitScript(replayStreams,tracked);
    await page.goto(new URL('?view=roguelike',base).href);
    await page.waitForFunction(() => window.mapProfileReady());
    const group = page.locator('#global-map-panel');
    await page.locator('#overview-global').evaluate(panel => { panel.open = true; });
    // Warm every trial with the same mounted controls and loaded map assets.
    await group.evaluate(panel => { panel.open = true; });
    await page.evaluate(values => window.sendMapProfile(values),seed());
    await page.waitForFunction(() => document.getElementById('global-frame').textContent.includes('2000')
      && !document.getElementById('global-perspective-map').hidden);
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    await page.waitForFunction(() => document.querySelector('#enemy-preview-side tbody')?.rows.length > 0);
    const realTime = group.getByRole('switch',{name:'实时渲染'});
    if (await realTime.count()) await realTime.check();
    await group.evaluate(panel => { panel.scrollIntoView({block:'start',behavior:'instant'}); });
    if (!visible) await group.evaluate(panel => { panel.open = false; });
    await wait(300);

    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    await page.evaluate(() => {
      const state = {running:true,frameTimes:[],repaints:0,scrolls:0,clockChanges:0,scrollDistance:0};
      const map = document.getElementById('global-perspective-map').shadowRoot;
      const clock = document.getElementById('global-frame');
      const mapObserver = new MutationObserver(records => { state.repaints += records.length; });
      mapObserver.observe(map,{attributes:true,characterData:true,childList:true,subtree:true});
      const clockObserver = new MutationObserver(() => { state.clockChanges++; });
      clockObserver.observe(clock,{attributes:false,characterData:true,childList:true,subtree:true});
      let lastY = scrollY;
      const scroll = () => {
        state.scrolls++;
        state.scrollDistance += Math.abs(scrollY - lastY);
        lastY = scrollY;
      };
      addEventListener('scroll',scroll,{passive:true});
      let lastFrame;
      function frame(now) {
        if (!state.running) return;
        if (lastFrame !== undefined) state.frameTimes.push(now-lastFrame);
        lastFrame = now;
        requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
      window.finishMapProfile = () => {
        state.running = false;
        removeEventListener('scroll',scroll);
        mapObserver.disconnect();
        clockObserver.disconnect();
        return state;
      };
    });
    const before = await metrics(cdp);
    const start = performance.now();
    const inFlight = [];
    for (let index = 0; index < ticks; index++) {
      const delay = start + index * 1000 / hz - performance.now();
      if (delay > 1) await wait(delay);
      const values = sample(2001 + index);
      inFlight.push(cdp.send('Runtime.evaluate',{expression:`window.sendMapProfile(${JSON.stringify(values)})`}));
      if (index % 3 === 0) {
        const step = Math.floor(index / 3);
        inFlight.push(cdp.send('Input.dispatchMouseEvent',{
          type:'mouseWheel',x:65,y:height-130,deltaX:0,deltaY:step % 12 < 6 ? 33 : -33,
        }));
      }
    }
    await Promise.all(inFlight);
    await page.waitForFunction(expected => document.getElementById('global-frame').textContent.includes(String(expected)),2000+ticks);
    const after = await metrics(cdp);
    const {frameTimes,...observed} = await page.evaluate(() => window.finishMapProfile());
    assert.deepEqual(errors,[]);
    assert.ok(observed.scrolls > 5 && observed.scrollDistance > 180,JSON.stringify(observed));
    assert.ok(observed.clockChanges > 10,JSON.stringify(observed));
    return {pass,visible,...observed,frame:quantiles(frameTimes),slowFrames:frameTimes.filter(ms => ms > 33.4).length,
      durations:Object.fromEntries(['TaskDuration','ScriptDuration','LayoutDuration','RecalcStyleDuration']
        .map(key => [key,+(1000 * (after[key]-before[key])).toFixed(2)]))};
  } finally {
    await page.close();
  }
}

async function main() {
  const [output,rendererRoot] = process.argv.slice(2);
  const service = await fixture({rendererRoot});
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',headless:true});
    const trials = [];
    for (let pass = 0; pass < 3; pass++) {
      for (const visible of pass % 2 ? [false,true] : [true,false]) {
        const result = await trial(browser,service.url,visible,pass + 1);
        trials.push(result);
        console.log(JSON.stringify(result));
      }
    }
    if (output) await writeFile(output,JSON.stringify({browser:browser.version(),width,height,rows,cols,enemies,ticks,hz,trials},null,2));
  } finally {
    try { await browser?.close(); } finally { await service.close(); }
  }
}

main().catch(error => {console.error(error);process.exitCode=1;});
