const assert = require('node:assert/strict');
const {test} = require('node:test');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const readline = require('node:readline');
const {_electron} = require('playwright-core');

const repository = path.resolve(__dirname,'../..');
const desktop = path.join(repository,'desktop');
const output = path.join(repository,'.cache/frontend-unification/unified-windows');
const fixtureCode = String.raw`
import json,sys
from pathlib import Path
from backend.app.services.webui_server import WebUiServer
from backend.app.services.webui_stream import LatestStream
from backend.app.services.webui_preferences import WebUiPreferences
root=Path(sys.argv[1]); root.mkdir(parents=True,exist_ok=True)
streams={key:LatestStream() for key in ('clock','modules')}
clock={'fixedFrame':120,'gameTime':4.0,'connected':True,'clockSource':'host',
       'meta':{'sessionId':'unified-test','policyGeneration':0,'sourceFrame':120,'collectionState':'current','captureSource':'emulator'}}
policy={'generation':0,'fields':[{'id':key,'display':True,'collect':True,'publish':False} for key in ('stage_global.fixedFrame','stage_global.gameTime','enemy.name','enemy.hp')]}
columns=[{'key':'name','label':'名称','default':True,'width':200},{'key':'hp','label':'血量','default':True,'width':180}]
enemies={'meta':{'sessionId':'unified-test','policyGeneration':0,'sourceFrame':120,'collectionState':'current'},'items':[{'id':'test-enemy','lifecycle':'active','columns':{'name':'离线测试敌人','hp':'10/20'},'fieldStates':{'enemy.name':{'collectionState':'static','sourceFrame':None},'enemy.hp':{'collectionState':'current','sourceFrame':120}}}]}
commands=[]
def command(action,params):
    commands.append({'action':action,'params':params})
    if action in ('timer','mini'): return {'accepted':True,'window':'addressing' if action=='timer' else 'enemy-mini'}
    if action=='manual-addressing':
        operation=params.get('operation')
        if operation=='processes': return {'processes':[{'pid':4242,'name':'OfflineFixture.exe','recommended':True}]}
        if operation=='status': return {'state':'idle','candidateCount':0,'candidates':[],'progress':0,'requiresAdmin':False}
        if operation=='apply' and params.get('address')=='0x1234': return {'ok':True}
        raise ValueError('Unexpected offline command')
    if action=='logs-read': return {'sessionId':'unified-test','items':[],'nextCursor':0}
    return {'ok':True,'accepted':True}
server=WebUiServer(lambda:{'clock':clock,'enemies':enemies,'columns':{'enemy':columns},'service':{},'options':{},'policyGeneration':0},lambda:policy,lambda *_:policy,command,lambda _:'# Offline fixture',streams=streams,health=lambda:{'status':'ok','logFormat':'jsonl','sessionId':'unified-test','subsystems':{}},pet_root=root/'pet',background_root=root/'backgrounds',preferences=WebUiPreferences(root/'columns.json'))
server.start();streams['clock'].publish('clock',clock);streams['modules'].publish('enemies',enemies)
print(json.dumps({'url':server.url}),flush=True)
try:
    for line in sys.stdin:
        if line.strip()=='counts': print(json.dumps({'streams':server.stream_counts(),'commands':commands}),flush=True)
        elif line.strip() in ('host','guest'):
            clock.update(clockSource=line.strip(),gameTime=5.0,fixedFrame=150)
            clock['meta']['sourceFrame']=150
            streams['clock'].publish('clock',clock)
        elif line.strip()=='close': break
finally: server.stop()
`;

async function fixture(directory) {
  const child = spawn(process.env.BREEZE_PYTHON || 'python',['-u','-c',fixtureCode,directory],{
    cwd:repository,windowsHide:true,stdio:['pipe','pipe','inherit'],
    env:{...process.env,BREEZE_DATA_ROOT:directory,PYTHONIOENCODING:'utf-8'},
  });
  const stopped = new Promise((resolve,reject) => {child.once('error',reject);child.once('close',resolve);});
  const lines = readline.createInterface({input:child.stdout})[Symbol.asyncIterator]();
  const read = async () => {const next=await lines.next();assert.equal(next.done,false,'offline fixture exited');return JSON.parse(next.value);};
  const {url} = await Promise.race([read(),stopped.then(code => {throw Error('Fixture exited: '+code);})]);
  return {url,source:name=>child.stdin.write(name+'\n'),counts:async () => {child.stdin.write('counts\n');return read();},close:async () => {if(child.exitCode===null)child.stdin.end('close\n');await stopped;}};
}

test('production Electron window routes, role checks and native mini appearance work without hooks or capture', {timeout:60000}, async () => {
  await fs.mkdir(output,{recursive:true});
  const run = await fs.mkdtemp(path.join(output,'run-'));
  process.env.TEMP = process.env.TMP = process.env.TMPDIR = run;
  const service = await fixture(path.join(run,'backend-data'));
  let host;
  const errors = [], failedResponses = [];
  try {
    const probe = path.join(run,'ipc-probe.cjs');
    await fs.writeFile(probe,"const {contextBridge,ipcRenderer}=require('electron');contextBridge.exposeInMainWorld('unifiedProbe',{invoke:(channel,...args)=>ipcRenderer.invoke(channel,...args)});");
    const entry = path.join(run,'host-entry.cjs');
    await fs.writeFile(entry,[
      "const electron=require('electron');const {app,session}=electron;const Module=require('node:module');",
      `app.setAppPath(${JSON.stringify(desktop)});`,
      'globalThis.unifiedOs={shortcuts:new Map(),trays:[],errors:[],windows:new Map()};',
      "const safeElectron=Object.create(electron),safeDialog=Object.create(electron.dialog);",
      "Object.defineProperty(safeElectron,'BrowserWindow',{value:new Proxy(electron.BrowserWindow,{construct(Target,args){const win=Reflect.construct(Target,args);const trace={...args[0],topmostRequests:[],showCalls:[],mouseIgnoreRequests:[]};globalThis.unifiedOs.windows.set(win.id,trace);for(const name of ['setAlwaysOnTop','show','showInactive','setIgnoreMouseEvents']){const original=win[name].bind(win);Object.defineProperty(win,name,{value:(...values)=>{if(name==='setAlwaysOnTop')trace.topmostRequests.push(values[0]);else if(name==='setIgnoreMouseEvents')trace.mouseIgnoreRequests.push(values);else trace.showCalls.push(name);return original(...values);}});}return win;}})});",
      "Object.defineProperty(safeElectron,'globalShortcut',{value:{register(key,callback){globalThis.unifiedOs.shortcuts.set(key,callback);return true;},unregister:key=>globalThis.unifiedOs.shortcuts.delete(key)}});",
      "Object.defineProperty(safeElectron,'Tray',{value:class{constructor(){if(globalThis.unifiedOs.failTray)throw Error('Simulated unavailable tray');this.destroyed=false;globalThis.unifiedOs.trays.push(this);}setToolTip(){}setContextMenu(menu){this.menu=menu;}destroy(){this.destroyed=true;}}});",
      "Object.defineProperty(safeDialog,'showErrorBox',{value:(title,message)=>globalThis.unifiedOs.errors.push({title,message})});",
      "Object.defineProperty(safeDialog,'showOpenDialog',{value:async()=>{throw Error('Unexpected native picker in offline test');}});",
      "Object.defineProperty(safeElectron,'dialog',{value:safeDialog});const originalLoad=Module._load;Module._load=function(name,...args){return name==='electron'?safeElectron:Reflect.apply(originalLoad,this,[name,...args]);};",
      `app.whenReady().then(()=>session.defaultSession.registerPreloadScript({type:'frame',filePath:${JSON.stringify(probe)}}));`,
      `require(${JSON.stringify(path.join(desktop,'dist/main/main.js'))});`,
    ].join('\n'));
    host = await _electron.launch({executablePath:require('electron'),
      args:['--user-data-dir='+path.join(run,'profile'),entry],env:{...process.env,
        BREEZE_BACKEND_URL:new URL(service.url).origin,BREEZE_DATA_ROOT:path.join(run,'desktop-data'),TIMELINE_LOG_DIR:path.join(run,'logs')},timeout:20000});
    const main = await host.firstWindow({timeout:15000});
    main.setDefaultTimeout(8000);
    const attach = page => {
      page.setDefaultTimeout(8000);
      page.on('pageerror',error => errors.push(error.message));
      page.on('response',response => {if(response.status()>=400)failedResponses.push([response.status(),response.url()]);});
    };
    attach(main);host.on('window',attach);
    await main.waitForURL(service.url);
    await main.locator('img.dshwv-img').waitFor({state:'visible'});
    const timerWindow = host.waitForEvent('window');
    await main.locator('[data-action=timer]').click();
    const addressing = await timerWindow;
    await addressing.waitForURL('**/addressing/');
    await addressing.locator('#process option').filter({hasText:'OfflineFixture.exe'}).waitFor({state:'attached'});
    await addressing.locator('#addressing-status').filter({hasText:'等待扫描'}).waitFor();
    await addressing.locator('#refresh-processes').click();
    assert.equal(await addressing.evaluate(() => typeof window.breezeDesktop),'undefined');
    const clockOpened = host.waitForEvent('window',{timeout:8000});
    await addressing.locator('#address').fill('0x1234');
    await addressing.locator('#apply').click();
    const clock = await clockOpened;
    await clock.waitForURL('**/addressing/clock.html');
    await clock.locator('#time').filter({hasText:'00:04.00'}).waitFor();
    assert.equal(await clock.locator('#frame').textContent(),'120');
    assert.equal(await clock.evaluate(() => typeof window.breezeDesktop),'undefined');
    assert.match(await addressing.evaluate(() => window.unifiedProbe.invoke('breeze:timer-window','lock',true).catch(e=>e.message)),/计时浮窗/);
    await clock.locator('#opacity').fill('55');
    await clock.waitForFunction(() => document.querySelector('#percent').textContent==='55%');
    await clock.screenshot({path:path.join(output,'timer-clock.png')});
    await clock.locator('#lock').click();
    await clock.locator('#hint').waitFor();
    const clockState = await host.evaluate(({BrowserWindow})=>{
      const win=BrowserWindow.getAllWindows().find(win=>win.webContents.getURL().endsWith('/addressing/clock.html'));
      return [win.isAlwaysOnTop(),win.isFocusable(),Math.round(win.getOpacity()*100),
        globalThis.unifiedOs.windows.get(win.id).mouseIgnoreRequests.at(-1)];
    });
    assert.deepEqual(clockState,[true,false,55,[true]]);
    service.source('guest');
    await clock.locator('#source').filter({hasText:'当前为自动寻址'}).waitFor();
    assert.equal(await clock.locator('#time').textContent(),'—');
    assert.equal(await clock.locator('#frame').textContent(),'—');
    service.source('host');
    await clock.locator('#time').filter({hasText:'00:05.00'}).waitFor();
    assert.equal(await clock.locator('#frame').textContent(),'150');
    await host.evaluate(() => globalThis.unifiedOs.shortcuts.get('Alt+K')());
    await clock.locator('#lock').waitFor();
    await addressing.locator('#open-clock').click();
    assert.equal(host.windows().filter(p=>p.url().endsWith('/addressing/clock.html')).length,1);
    const wrongAddressing = await addressing.evaluate(() => window.unifiedProbe.invoke('breeze:enemy-mini','status').then(()=>false,error=>error.message));
    assert.match(wrongAddressing,/敌人迷你窗口/);

    const enemies = main.locator('#overview-enemies');
    if (!await enemies.evaluate(element => element.open)) await enemies.locator(':scope > summary').click();
    await main.locator('#enemy-table tbody tr').first().waitFor();
    const miniWindow = host.waitForEvent('window');
    await main.locator('[data-action=mini]').click();
    const mini = await miniWindow;
    await mini.waitForURL('**/enemy-mini/');
    await mini.locator('#enemy-mini-table tbody tr').first().waitFor();
    assert.match(await mini.locator('#enemy-mini-table tbody').textContent(),/离线测试敌人/);
    await mini.locator('#enemy-mini-source').filter({hasText:'已连接'}).waitFor();
    await mini.locator('#enemy-mini-opacity').fill('50');
    await mini.locator('#enemy-mini-opacity').dispatchEvent('change');
    await mini.waitForFunction(async () => (await window.breezeDesktop.enemyMini('status')).opacity === .5);
    const appearance = await host.evaluate(({BrowserWindow}) => {
      const win = BrowserWindow.getAllWindows().find(win => win.webContents.getURL().includes('/enemy-mini/'));
      const options = globalThis.unifiedOs.windows.get(win.id);
      return {background:win.getBackgroundColor(),opacity:win.getOpacity(),top:win.isAlwaysOnTop(),focusable:win.isFocusable(),
        transparent:options.transparent,frame:options.frame,requestedBackground:options.backgroundColor,topmostRequested:options.topmostRequests.at(-1)};
    });
    assert.equal(appearance.opacity,1);
    // Electron's getter intentionally omits alpha: https://www.electronjs.org/docs/latest/api/browser-window#wingetbackgroundcolor
    assert.equal(appearance.background,'#000000');
    assert.equal(appearance.requestedBackground,'#00000000');
    assert.equal(appearance.transparent,true);
    assert.equal(appearance.frame,false);
    assert.equal(appearance.topmostRequested,true);
    const text = await mini.locator('#enemy-mini-table td').first().evaluate(cell => ({
      body:getComputedStyle(document.body).backgroundColor,color:getComputedStyle(cell).color,
      opacity:[cell,...function*(node){for(let parent=node.parentElement;parent;parent=parent.parentElement)yield parent;}(cell)].map(node=>getComputedStyle(node).opacity),
    }));
    assert.equal(text.body,'rgba(0, 0, 0, 0)');
    assert.ok(text.opacity.every(value=>value==='1'));
    assert.match(text.color,/^rgb\(/);
    await mini.screenshot({path:path.join(output,'enemy-mini-native.png')});

    const badMain = await main.evaluate(() => window.breezeDesktop.enemyMini('status').then(()=>false,error=>error.message));
    assert.match(badMain,/敌人迷你窗口/);
    assert.match(await addressing.evaluate(() => window.unifiedProbe.invoke('breeze:enemy-mini','status').then(()=>false,error=>error.message)),/敌人迷你窗口/);
    await addressing.close();
    await host.evaluate(() => globalThis.unifiedOs.shortcuts.get('Alt+K')());
    await clock.locator('#hint').waitFor();
    await mini.getByText('已锁定 · Alt+K 解锁',{exact:true}).waitFor();
    await host.evaluate(() => globalThis.unifiedOs.shortcuts.get('Alt+K')());
    await clock.locator('#close').click();
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.shortcuts.has('Alt+K')),true);
    const rejections = await mini.evaluate(async () => {
      const calls = [
        () => window.breezeDesktop.enemyMini('lock','yes'),
        () => window.breezeDesktop.enemyMini('opacity',NaN),
        () => window.breezeDesktop.enemyMini('hit-area',{x:-1,y:0,width:10,height:10}),
        () => window.unifiedProbe.invoke('breeze:pick-adb'),
        () => window.unifiedProbe.invoke('breeze:mini','open'),
        () => window.unifiedProbe.invoke('breeze:data-tools','open'),
      ];
      return Promise.all(calls.map(call=>call().then(()=>false,()=>true)));
    });
    assert.ok(rejections.every(Boolean));

    await mini.locator('#enemy-mini-lock').click();
    await mini.waitForFunction(() => document.querySelector('#enemy-mini-lock').getAttribute('aria-pressed')==='true');
    assert.equal(await host.evaluate(({BrowserWindow}) => BrowserWindow.getAllWindows().find(win=>win.webContents.getURL().includes('/enemy-mini/')).isFocusable()),false);
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.shortcuts.has('Alt+K')),true);
    await mini.getByText('已锁定 · Alt+K 解锁',{exact:true}).waitFor();
    const mouseStyles = () => host.evaluate(({BrowserWindow}) => {
      const win=BrowserWindow.getAllWindows().find(win=>win.webContents.getURL().includes('/enemy-mini/'));
      return globalThis.unifiedOs.windows.get(win.id).mouseIgnoreRequests;
    });
    const lockedMouseStyles = await mouseStyles();
    assert.deepEqual(lockedMouseStyles.at(-1),[true]);
    await mini.evaluate(() => window.breezeDesktop.enemyMini('status'));
    assert.deepEqual(await mouseStyles(),lockedMouseStyles);
    await host.evaluate(() => globalThis.unifiedOs.shortcuts.get('Alt+K')());
    await mini.waitForFunction(() => document.querySelector('#enemy-mini-lock').getAttribute('aria-pressed')==='false');
    assert.equal(await host.evaluate(({BrowserWindow}) => BrowserWindow.getAllWindows().find(win=>win.webContents.getURL().includes('/enemy-mini/')).isFocusable()),true);
    await mini.evaluate(() => window.breezeDesktop.enemyMini('lock',true));
    const closing = mini.waitForEvent('close');
    await host.evaluate(() => globalThis.unifiedOs.trays.at(-1).menu.items.find(item=>item.label==='退出迷你模式').click());
    await closing;
    await main.waitForFunction(() => document.hasFocus());
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.shortcuts.size),0);
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.trays.every(tray=>tray.destroyed)),true);
    // A broken tray must leave the independently registered unlock shortcut usable.
    await host.evaluate(() => {globalThis.unifiedOs.failTray=true;});
    const reopened = host.waitForEvent('window');
    await main.locator('[data-action=mini]').click();
    const locked = await reopened;
    await locked.waitForURL('**/enemy-mini/');
    await locked.waitForFunction(() => document.querySelector('#enemy-mini-lock')?.getAttribute('aria-pressed')==='true');
    const show = await host.evaluate(({BrowserWindow}) => {
      const win=BrowserWindow.getAllWindows().find(win=>win.webContents.getURL().includes('/enemy-mini/'));
      return globalThis.unifiedOs.windows.get(win.id).showCalls;
    });
    assert.ok(show.includes('showInactive'));
    assert.ok(!show.includes('show'));
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.shortcuts.has('Alt+K')),true);
    await host.evaluate(() => globalThis.unifiedOs.shortcuts.get('Alt+K')());
    await locked.waitForFunction(() => document.querySelector('#enemy-mini-lock').getAttribute('aria-pressed')==='false');
    const exited=locked.waitForEvent('close');await locked.locator('#enemy-mini-close').click();await exited;
    await main.waitForFunction(() => document.hasFocus());
    assert.equal(await host.evaluate(() => globalThis.unifiedOs.shortcuts.size),0);
    const observed = await service.counts();
    assert.deepEqual(observed.streams,{clock:1,modules:1});
    assert.ok(observed.commands.filter(item=>item.action==='manual-addressing').every(item=>['status','processes','apply'].includes(item.params.operation)));
    assert.equal(observed.commands.filter(item=>item.params.operation==='apply').length,1);
    assert.ok(observed.commands.some(item=>item.action==='timer'));
    assert.ok(observed.commands.some(item=>item.action==='mini'));
    assert.deepEqual(await host.evaluate(() => globalThis.unifiedOs.errors),[]);
    assert.deepEqual(errors,[]);
    assert.deepEqual(failedResponses,[]);
    await fs.writeFile(path.join(output,'results.json'),JSON.stringify({appearance,text,rejections,observed,errors,failedResponses,
      nativeInputHook:'not installed: attached Connection has no native input methods; OS shortcut/tray replaced with test callbacks'},null,2));
  } catch (error) {
    const startup = await host?.evaluate(() => globalThis.unifiedOs?.errors).catch(()=>null);
    await fs.writeFile(path.join(output,'failure.json'),JSON.stringify({error:error.stack,startup,errors,failedResponses},null,2));
    throw error;
  } finally {
    await host?.close();
    await service.close();
  }
});
