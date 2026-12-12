// Real HTTP/SSE backed, low-rate, headless workbench resource soak.
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');
const {setTimeout:wait} = require('node:timers/promises');
const {chromium} = require('playwright-core');
const {approveModeSwitch,fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

const MiB = 1048576;
const repo = path.resolve(__dirname,'../..');
const sourceFiles = ['backend/app/services/webui_server.py','backend/app/services/webui_stream.py',
  'backend/app/services/resource_versions.py','backend/app/resource_control/weighted_cache.py'];
const session = 'resource-soak-fixed-session';
const garrisonIdentity = {captureSessionId:'a'.repeat(32),stageId:'offline',round:2,phase:4,
  observedSeatCode:1,selfSeat:1,_clockEpoch:1};
const clockGeneration = 1;
const modeNames = ['overview','roguelike','garrison'];
const topicId = 'rogue_1';
const stage = {levelId:'Obt/Roguelike/RO1/level_rogue1_1-4',stageId:'ro1_n_1_4',name:'意外'};
const engines = {source:'pc',general_enabled:true,garrison_enabled:true,protocol_tool:'enhanced',protocol_status:'capturing'};
const tiles = Array.from({length:9},(_,row)=>Array.from({length:12},(_,col)=>({
  tileKey:row === 3 && col === 0 ? 'tile_start' : row === 3 && col === 11 ? 'tile_end'
    : row === 3 ? 'tile_road' : 'tile_floor',heightType:row % 4 === 1 ? 1 : 0,buildableType:'MELEE',
})));
const meta = frame => ({captureSource:'pc',sessionId:session,policyGeneration:0,collectionState:'current',sourceFrame:frame});
const field = frame => ({collectionState:'current',sourceFrame:frame,generation:0});
const statistics = {hp:4000,atk:300,def:100};
const preview = Array.from({length:16},(_,i)=>({key:`enemy_soak_${i}`,name:`回放敌人 ${i}`,stats:statistics}));
const garrisonMap = {scope:'current',rows:9,cols:12,originX:0,originY:0,layer:'base',tiles:tiles.flatMap(
  (row,y)=>row.map((tile,x)=>({...tile,row:y,col:x}))
)};

function sample(frame, includeStatic = false) {
  const stamp = meta(frame);
  const battleClock = {sourceFrame:frame,seconds:frame/30};
  const garrisonEnemySample = {battleEnemies:{sourceFrame:frame,items:[{
    id:'enemy-1',enemyId:'offline',name:'卫戍回放敌人',hp:30,maxHp:30,position:{x:frame % 11,y:3},
  }]},fieldStates:{battleEnemies:field(frame)}};
  const values = {
    stage_global:{meta:stamp,identity:{levelId:stage.levelId,stageName:stage.name},
      runtime:{state:'PLAYING',currentCost:18,totalEnemies:64},
      fieldStates:Object.fromEntries(['stageName','state','currentCost','totalEnemies']
        .map(name=>['stage_global.'+name,field(frame)]))},
    stage_units:{meta:stamp,allyLayout:[],enemyLayout:preview.map((row,index)=>({
      id:row.key,name:row.name,position:{x:((index*53+frame)%1100)/100,y:index%8+.25},
    })),fieldStates:{'stage_global.allyLayout':field(frame),'stage_global.enemyLayout':field(frame)}},
  };
  if (includeStatic) Object.assign(values,{
    captureEngines:engines, stage:{meta:stamp,stage,squad:[]},
    stage_map:{meta:stamp,map:{rows:9,cols:12,revision:1,tiles},fieldStates:{'stage_global.map':field(frame)}},
    stage_enemy_preview:{meta:stamp,levelId:stage.levelId,enemies:preview,routes:[]},
    roguelike:{runId:'resource-soak-run',topicId,difficulty:6,meta:stamp},
    garrison:{...garrisonIdentity,clockGeneration,status:'active',phaseLabel:'自战',
      meta:{target:'pc',captureMode:'enhanced',collectionState:'current'},...garrisonEnemySample,
      fieldStates:{...garrisonEnemySample.fieldStates,map:field(frame)},map:garrisonMap},
  });
  return Object.assign(values,{
    garrison_clock:{captureSessionId:garrisonIdentity.captureSessionId,clockGeneration,battleClock},
    garrison_enemies:{...garrisonIdentity,latestKnownFrame:frame,...garrisonEnemySample},
  });
}

async function main() {
  const [out,rendererRoot] = process.argv.slice(2);
  assert.ok(out && rendererRoot,'Usage: resource-governance-soak.cjs evidence.json renderer-root');
  const total = Number(process.env.BREEZE_SOAK_SECONDS ?? 7200) * 1000;
  assert.ok(Number.isFinite(total) && total > 0,'The soak duration must be positive');
  const checkpoint = Math.min(total / 2,1800000);
  const interval = total < 60000 ? 1500 : 15000;
  const renderCopy = await createScratch('resource-soak-renderer-');
  const evidence = {schema:1,requestedSeconds:total / 1000,driverPid:process.pid,rendererRoot:path.resolve(rendererRoot),
    stage:stage.stageId,state:'starting',samples:[],errors:{},errorCount:0};
  let browser, service, loop, started, actualFrame = 2000, switches = 0, mapToggles = 0, versionReads = 0;
  let workerStarts = 0, workerCloses = 0, workerPeak = 0;
  const modeFrameMax = {};
  const activeWorkers = new Set();
  const save = async () => {
    const temp = out + '.tmp';
    await fs.writeFile(temp,JSON.stringify(evidence,null,2));
    await fs.rename(temp,out);
  };
  function error(kind, message) {
    evidence.errorCount++;
    const key = `${kind}: ${String(message).slice(0,240)}`;
    if (Object.hasOwn(evidence.errors,key) || Object.keys(evidence.errors).length < 32) {
      evidence.errors[key] = (evidence.errors[key] ?? 0) + 1;
    }
  }
  try {
    // Worker modules are requested again after each remount. Snapshot the formal
    // renderer so a later local rebuild cannot change an in-flight experiment.
    await fs.cp(evidence.rendererRoot,renderCopy.directory,{recursive:true});
    const digest = bytes=>createHash('sha256').update(bytes).digest('hex');
    evidence.rendererIndexSha256 = digest(await fs.readFile(path.join(renderCopy.directory,'index.html')));
    const manifest = await fs.readFile(path.join(evidence.rendererRoot,'..','build-manifest.json')).catch(error=>{
      if (error.code !== 'ENOENT') throw error;
    });
    if (manifest) {
      evidence.buildManifestSha256 = digest(manifest);
      const prefix = path.relative(repo,evidence.rendererRoot).split(path.sep).join('/') + '/';
      for (const [file,hash] of Object.entries(JSON.parse(manifest).outputs)) {
        if (file.startsWith(prefix)) assert.equal(digest(await fs.readFile(path.join(renderCopy.directory,file.slice(prefix.length)))),hash,file);
      }
    }
    evidence.backendSourceSha256 = Object.fromEntries(await Promise.all(sourceFiles.map(async file=>
      [file,digest(await fs.readFile(path.join(repo,file)))])));
    service = await fixture({rendererRoot:renderCopy.directory});
    const origin = new URL(service.url).origin;
    Object.assign(evidence,{backendPid:service.pid,origin});
    browser = await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--no-first-run']});
    const bcdp = await browser.newBrowserCDPSession();
    const procList = () => bcdp.send('SystemInfo.getProcessInfo').then(value =>
      value.processInfo.map(({type,id,cpuTime})=>({type,pid:id,cpuTime})));
    evidence.browserPid = (await procList()).find(row=>row.type === 'browser')?.pid;
    const page = await browser.newPage({viewport:{width:1280,height:920},deviceScaleFactor:1});
    await page.route('**/*',route=>new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    page.on('pageerror',failure=>error('pageerror',failure.message));
    page.on('response',response=>{
      if (response.status() >= 400) error('HTTP '+response.status(),new URL(response.url()).pathname);
    });
    page.on('requestfailed',request=>{
      const type = request.failure()?.errorText;
      if (type && !/ERR_ABORTED/.test(type)) error('request',type+' '+new URL(request.url()).pathname);
    });
    page.on('worker',worker=>{
      activeWorkers.add(worker);
      workerStarts++;
      workerPeak = Math.max(workerPeak,activeWorkers.size);
      worker.on('close',()=>{workerCloses++;activeWorkers.delete(worker);});
    });
    page.on('crash',()=>error('browser','renderer crashed'));
    const publish = data=>service.command('soak-replay '+JSON.stringify(data));
    publish({...sample(actualFrame,true),enemyFastStream:true,clock:{meta:meta(actualFrame),clockSource:'pc',
      fixedFrame:actualFrame,gameTime:actualFrame/30}});
    await service.counts();
    await page.goto(service.url,{waitUntil:'domcontentloaded'});
    await page.locator('#page-overview.active').waitFor();
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    service.command('start');
    loop = setInterval(()=>{
      actualFrame += 6;
      publish(sample(actualFrame));
    },200);
    const capture = async kind => {
      const elapsedMs = Math.round(performance.now()-started);
      const [stats,metric,dom,processes,ui] = await Promise.all([
        service.soakStats(),cdp.send('Performance.getMetrics'),cdp.send('Memory.getDOMCounters'),procList(),
        page.evaluate(()=>{
          const visit = root=>{
            const list = [...root.querySelectorAll('canvas')];
            for (const element of root.querySelectorAll('*')) if (element.shadowRoot) list.push(...visit(element.shadowRoot));
            return list;
          };
          const canvases = visit(document), value = selector=>document.querySelector(selector)?.textContent?.trim();
          return {mode:document.querySelector('[id^="page-"].active')?.id,
            canvases:canvases.length,canvasPixels:canvases.reduce((sum,c)=>sum+c.width*c.height,0),
            frame:value('#global-frame'),time:value('#global-time'),floatingFrame:value('#pet-floating-clock .clock-frame b'),
            garrisonEnemyFrame:value('#garrison-enemy-meta [aria-label="来源帧"]')};
        }),
      ]);
      const perf = Object.fromEntries(metric.metrics.filter(value=>['JSHeapUsedSize','JSHeapTotalSize','Nodes',
        'Documents','JSEventListeners','TaskDuration','ScriptDuration'].includes(value.name)).map(({name,value})=>[name,value]));
      const report = {kind,time:new Date().toISOString(),elapsedMs,stats,perf,dom,processes,ui,
        workerStarts,workerCloses,workerPeak,activeWorkers:activeWorkers.size,switches,mapToggles,versionReads,
        syntheticSourceFrame:actualFrame,modeFrameMax:{...modeFrameMax},errorCount:evidence.errorCount};
      evidence.samples.push(report);
      evidence.state = kind === 'complete' ? 'complete' : 'running';
      await save();
      console.log(JSON.stringify({evidence:out,kind,...report}));
    };
    const currentFrame = async mode => {
      const handle = await page.waitForFunction(([watched,previous])=>{
        const selector = watched === 'garrison' ? '#pet-floating-clock .clock-frame b' : '#global-frame';
        const frame = Number(document.querySelector(selector)?.textContent.match(/\d+$/)?.[0]);
        return frame > previous ? frame : false;
      },[mode,modeFrameMax[mode] ?? 0],{timeout:8000});
      try {return await handle.jsonValue();} finally {await handle.dispose();}
    };
    await currentFrame('overview');
    started = performance.now();
    evidence.start = new Date().toISOString();
    await capture('initial');
    let index = 0, nextSample = Math.min(60000,checkpoint), didCheckpoint = false;
    while (performance.now()-started < total) {
      const mode = modeNames[index % modeNames.length];
      try {
        if (index > 0) {
          await page.locator(`#pet-menu [data-page=${mode}]`).evaluate(button=>button.click());
          await approveModeSwitch(page,mode);
          await page.locator(`#page-${mode}.active`).waitFor({timeout:8000});
          switches++;
        }
        publish(sample(actualFrame,true));
        if (mode !== 'garrison') await page.locator('#overview-global').evaluate(panel=>{panel.open=true;});
        else await page.locator('#garrison-battle-panel').evaluate(panel=>{panel.open=true;});
        const map = page.locator(mode === 'garrison' ? '#garrison-map-panel' : '#global-map-panel');
        await map.evaluate(panel=>{panel.open=true;});
        mapToggles++;
        const realtime = map.getByRole('switch',{name:'实时渲染'});
        await realtime.waitFor({state:'attached',timeout:8000});
        await realtime.scrollIntoViewIfNeeded({timeout:4000});
        await realtime.evaluate((control,enabled)=>{if (control.checked !== enabled) control.click();},index % 2 === 1);
        modeFrameMax[mode] = await currentFrame(mode);
        if (index % 2) {
          await map.evaluate(panel=>{panel.open=false;});
          mapToggles++;
        }
        const statuses = await page.evaluate(async()=>Promise.all(['/api/resources/versions','/api/storage/status'].map(async url=>{
          const response = await fetch(url,{signal:AbortSignal.timeout(15000)});
          const value = await response.json();
          return [response.status,value.schema ?? null];
        })));
        if (statuses[0][0] !== 200 || statuses[1][0] !== 200 || statuses[1][1] !== 1) {
          throw Error('storage/resource version contract could not be read');
        }
        versionReads += 2;
      } catch (failure) {error('workload',failure.message);}
      index++;
      const elapsed = performance.now()-started;
      if (!didCheckpoint && elapsed >= checkpoint) {
        await capture('checkpoint');
        didCheckpoint = true;
        nextSample = elapsed + 300000;
      } else if (elapsed >= nextSample && elapsed < total) {
        await capture('sample');
        nextSample = Math.min(didCheckpoint ? total : checkpoint,elapsed + 300000);
      }
      await wait(Math.max(1,Math.min(total-elapsed,checkpoint-elapsed > 0 ? checkpoint-elapsed : total,
        nextSample-elapsed > 0 ? nextSample-elapsed : total,interval)));
    }
    await capture('complete');
    evidence.finish = new Date().toISOString();
    assert.ok(switches > 0 && mapToggles > 0 && versionReads > 0 && actualFrame > 2000);
    assert.equal(Object.keys(modeFrameMax).length,modeNames.length,'all modes must display a matching source frame');
    assert.equal(evidence.errorCount,0,JSON.stringify(evidence.errors));
    evidence.heapObservation = evidence.samples.at(-1).perf.JSHeapUsedSize / MiB;
    await save();
  } catch (failure) {
    evidence.state = 'failed';
    error('fatal',failure.stack ?? failure);
    await save();
    throw failure;
  } finally {
    clearInterval(loop);
    try {await browser?.close();} finally {
      try {await service?.close();} finally {await renderCopy.remove();}
    }
  }
}

main().catch(error=>{console.error(error);process.exitCode=1;});
