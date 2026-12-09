// Built workbench, real local SSE, and Chromium's native horizontal scrollbar.
// Run through with-dev-scratch.cjs and pass an optional JSON output path.
// BREEZE_PROFILE_RENDERER selects an archived build; BREEZE_PROFILE_STATIC=1
// keeps the initial snapshot fixed during the same native drag.
const assert = require('node:assert/strict');
const {writeFile} = require('node:fs/promises');
const {setTimeout: wait} = require('node:timers/promises');
const {chromium} = require('playwright-core');
const {fixture, quantiles} = require('./harness.cjs');

const hz = 100;
const ticks = 210;
const initialFrame = 1000;
const viewport = {width:1120,height:850};
const enemies = 120;
const characters = 48;
const kinds = ['enemy', 'character'];
const wideColumns = ['atk','def','magic_resistance','attack_time','move_speed','mass','range','cost',
  'block_count','hp_recovery','sp_recovery','attack_speed','taunt','vision','dodge','global_total_damage',
  'skill','speed','state','level','position_mode','attack_type','shield','damage_scale','attack_down','damage_up'];
const columns = Object.fromEntries(kinds.map(kind => [kind, [
  {key:'row',label:'#',width:45}, {key:'name',label:'名称',width:175}, {key:'hp',label:'生命',width:110},
  {key:'pos',label:'位置',width:125}, ...wideColumns.map(key => ({key,label:key,width:112})),
]]));

const evidence = (collectionState, sourceFrame) => ({collectionState,sourceFrame});
function sample(kind, count, frame, sessionId, fast = false) {
  const key = kind === 'enemy' ? 'lifecycle' : 'kind';
  const items = Array.from({length:count}, (_, id) => {
    const row = {id:String(id),[key]:kind === 'enemy' ? 'active' : 'operator',
      hp:20000 + id + frame, position:{x:((frame % 53) + id) / 12,y:id % 6},
      fieldStates:{[kind + '.hp']:evidence('current',frame),[kind + '.pos']:evidence('current',frame)}};
    if (!fast) {
      row.name = kind + '-' + id;
      row.fieldStates[kind + '.name'] = evidence('static',null);
      row.columns = Object.fromEntries(wideColumns.map((name,i) => [name,(id * 13 + i) % 211]));
    }
    return row;
  });
  return {items,meta:{sessionId,policyGeneration:0,captureSource:'pc',collectionState:'current',
    sourceFrame:frame,latestKnownFrame:frame}};
}

function packets(sessionId) {
  return Array.from({length:ticks}, (_, index) => {
    const frame = initialFrame + index + 1;
    const values = {enemy_fast:sample('enemy',enemies,frame,sessionId,true)};
    if (frame % 10 === 0) values.enemies = sample('enemy',enemies,frame,sessionId);
    if (frame % 2 === 0) values.characters = sample('character',characters,frame,sessionId);
    return 'table-replay ' + JSON.stringify(values);
  });
}

async function sendStream(service, stream) {
  const start = performance.now();
  for (let index = 0; index < stream.length; index++) {
    const timeLeft = start + index * 1000 / hz - performance.now();
    if (timeLeft > 1) await wait(timeLeft);
    service.command(stream[index]);
  }
  return performance.now() - start;
}

async function setup(page, service, sessionId) {
  service.command('table-replay ' + JSON.stringify({columns, captureEngines:{source:'pc', general_enabled:true},
    enemies:sample('enemy',enemies,initialFrame,sessionId),
    characters:sample('character',characters,initialFrame,sessionId),
    enemy_fast:sample('enemy',enemies,initialFrame,sessionId,true)}));
  await page.goto(service.url);
  for (const id of ['overview-enemies','overview-characters']) {
    const panel = page.locator('#' + id);
    if (!await panel.evaluate(node => node.open)) await panel.locator(':scope > summary').click();
  }
  await page.waitForFunction(() => ['enemy','character'].every(kind => {
    const cell = document.querySelector('#' + kind + '-table td[data-column-key="hp"]');
    return cell?.textContent === '21000';
  }));
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
}

async function track(page, kind) {
  return page.evaluate(kind => {
    const table = document.getElementById(kind + '-table');
    const scroll = table.parentElement;
    scroll.scrollIntoView({block:'end',behavior:'instant'});
    scroll.scrollLeft = 0;
    const box = scroll.getBoundingClientRect();
    const height = scroll.offsetHeight - scroll.clientHeight;
    const width = scroll.clientWidth;
    const total = scroll.scrollWidth;
    return {x:box.left + width * width / total / 2, y:box.bottom - height / 2,
      distance:width - width * width / total, width, total, height};
  },kind);
}

async function measure(page) {
  await page.evaluate(kinds => {
    const state = {running:true, intervals:[], scrolls:0, changes:{}, dispose:[]};
    let previous;
    function tick(now) {
      if (!state.running) return;
      if (previous !== undefined) state.intervals.push(now - previous);
      previous = now;
      requestAnimationFrame(tick);
    }
    for (const kind of kinds) {
      const table = document.getElementById(kind + '-table');
      const counts = state.changes[kind] = {text:0,attributes:0,children:0};
      const observer = new MutationObserver(records => {
        for (const {type} of records) {
          if (type === 'characterData') counts.text++;
          else if (type === 'attributes') counts.attributes++;
          else counts.children++;
        }
      });
      observer.observe(table.tBodies[0],{characterData:true,attributes:true,childList:true,subtree:true});
      const onScroll = () => { state.scrolls++; };
      table.parentElement.addEventListener('scroll',onScroll,{passive:true});
      state.dispose.push(() => { observer.disconnect(); table.parentElement.removeEventListener('scroll',onScroll); });
    }
    window.liveTableProfile = state;
    requestAnimationFrame(tick);
  },kinds);
}

async function metrics(cdp) {
  return Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map(({name,value}) => [name,value]));
}

async function trial(page, cdp, service, stream, kind) {
  const bounds = await track(page,kind);
  assert.ok(bounds.height >= 6 && bounds.distance >= 250,'expected a real horizontal scrollbar and ample drag range');
  await cdp.send('Input.dispatchMouseEvent',{type:'mouseMoved',x:bounds.x,y:bounds.y,button:'none',buttons:0});
  await cdp.send('Input.dispatchMouseEvent',{type:'mousePressed',x:bounds.x,y:bounds.y,button:'left',buttons:1,
    clickCount:1});
  await measure(page);
  const before = await metrics(cdp);
  const sender = stream.length ? sendStream(service,stream) : wait((ticks - 1) * 1000 / hz,0);
  const start = performance.now();
  const moves = [];
  for (let step = 1; step <= 100; step++) {
    const timeLeft = start + 20 * step - performance.now();
    if (timeLeft > 1) await wait(timeLeft);
    const move = cdp.send('Input.dispatchMouseEvent',{type:'mouseMoved',button:'left',buttons:1,
      x:bounds.x + bounds.distance * step / 100, y:bounds.y});
    moves.push(move);
  }
  const injectedInMs = performance.now() - start;
  await Promise.all(moves);
  await cdp.send('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',buttons:0,clickCount:1,
    x:bounds.x + bounds.distance,y:bounds.y});
  const sentInMs = await sender;
  const after = await metrics(cdp);
  const measured = await page.evaluate(kind => {
    const state = window.liveTableProfile;
    state.running = false;
    for (const dispose of state.dispose) dispose();
    const table = document.getElementById(kind + '-table');
    return {intervals:state.intervals,scrolls:state.scrolls,changes:state.changes,
      width:table.parentElement.clientWidth,total:table.parentElement.scrollWidth,scrollLeft:table.parentElement.scrollLeft};
  },kind);
  assert.equal(measured.width,bounds.width);
  assert.equal(measured.total,bounds.total);
  assert.ok(measured.scrollLeft >= (bounds.total - bounds.width) * .8,
    'native thumb did not advance: ' + JSON.stringify({scrollLeft:measured.scrollLeft,bounds}));
  assert.ok(measured.scrolls > 1, 'expected more than a single scrollbar jump');
  const endFrame = initialFrame + stream.length;
  await page.waitForFunction(frame => ['enemy','character'].every(kind => {
    const data = document.querySelector('#' + kind + '-table td[data-column-key="hp"]');
    const source = document.querySelector('#' + kind + '-meta [aria-label="来源帧"]');
    return data?.textContent === String(20000 + frame) && source?.textContent === String(frame);
  }),endFrame);
  const durations = Object.fromEntries(['TaskDuration','ScriptDuration','LayoutDuration','RecalcStyleDuration']
    .map(key => [key,+(1000 * (after[key] - before[key])).toFixed(2)]));
  const frame = quantiles(measured.intervals);
  const slowFrames = measured.intervals.filter(value => value > 33.4).length;
  return {kind,...measured,frame,slowFrames,durations,injectedInMs:+injectedInMs.toFixed(2),
    sentInMs:+sentInMs.toFixed(2),acceptedFinalFrame:endFrame};
}

async function main() {
  const staticControl = process.env.BREEZE_PROFILE_STATIC === '1';
  const service = await fixture({rendererRoot:process.env.BREEZE_PROFILE_RENDERER});
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',headless:true,ignoreDefaultArgs:['--hide-scrollbars']});
    const page = await browser.newPage({viewport,deviceScaleFactor:1});
    const errors = [];
    page.on('pageerror',error => errors.push(error.message));
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    const trials = [];
    for (let pass = 0; pass < (staticControl ? 2 : 3); pass++) {
      for (const kind of kinds) {
        const sessionId = 'table-replay-' + pass + '-' + kind;
        const stream = staticControl ? [] : packets(sessionId);
        await setup(page,service,sessionId);
        const result = await trial(page,cdp,service,stream,kind);
        trials.push(result);
        const {intervals,...printable} = result;
        console.log(JSON.stringify({pass:pass + 1,...printable}));
      }
    }
    assert.deepEqual(errors,[]);
    const out = process.argv[2];
    if (out) await writeFile(out,JSON.stringify({browser:browser.version(),viewport,hz,ticks,enemies,characters,staticControl,
      columns:columns.enemy.length,trials},null,2));
  } finally {
    try { await browser?.close(); } finally { await service.close(); }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
