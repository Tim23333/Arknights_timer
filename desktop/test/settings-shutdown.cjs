const assert=require('node:assert/strict');
const {test}=require('node:test');
const fs=require('node:fs/promises');
const http=require('node:http');
const path=require('node:path');
const {_electron}=require('playwright-core');

test('quit waits for the final queued mini setting rename with an attached backend and disposes once',{timeout:20000},async()=>{
  const desktop=path.resolve(__dirname,'..'),root=path.dirname(desktop);
  const output=path.join(root,'.cache/frontend-unification/settings-shutdown');
  await fs.mkdir(output,{recursive:true});
  const run=await fs.mkdtemp(path.join(output,'run-'));
  process.env.TEMP=process.env.TMP=process.env.TMPDIR=run;
  const server=http.createServer((request,response)=>{
    if(request.url==='/api/health'){
      response.setHeader('Content-Type','application/json');response.end(JSON.stringify({status:'ok',subsystems:{},logFormat:'jsonl',sessionId:'settings-shutdown'}));
    }else if(request.url==='/api/diagnostics/event'){
      response.setHeader('Content-Type','application/json');response.end('{"ok":true}');
    }else{
      response.setHeader('Content-Type','text/html');response.end('<!doctype html><title>Settings shutdown fixture</title><a id="mini" target="_blank" href="/enemy-mini/">Mini</a>');
    }
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  const proof=path.join(run,'proof.json'),entry=path.join(run,'entry.cjs');
  await fs.writeFile(entry,[
    "const electron=require('electron'),Module=require('node:module'),disk=require('node:fs'),nativeFs=require('node:fs/promises');const {app}=electron;",
    `app.setAppPath(${JSON.stringify(desktop)});`,
    "const state=globalThis.shutdownProof={shortcuts:new Map(),unregisters:0,disposeCalls:0,backendStopCalls:0};",
    `const record=()=>disk.writeFileSync(${JSON.stringify(proof)},JSON.stringify({...state,shortcuts:undefined}));`,
    "const safeElectron=Object.create(electron),safeDialog=Object.create(electron.dialog),safeFs=Object.create(nativeFs);",
    "Object.defineProperty(safeElectron,'globalShortcut',{value:{register(key,fn){state.shortcuts.set(key,fn);return true;},unregister(key){state.unregisters++;state.shortcuts.delete(key);}}});",
    "Object.defineProperty(safeElectron,'Tray',{value:class{setToolTip(){}setContextMenu(){}destroy(){}}});",
    "Object.defineProperty(safeDialog,'showErrorBox',{value:(title,message)=>{state.error={title,message};record();}});Object.defineProperty(safeElectron,'dialog',{value:safeDialog});",
    "Object.defineProperty(safeFs,'rename',{value:async(source,target)=>{if(String(target).endsWith('enemy-mini-window.json')){state.renameStartedAt=Date.now();record();await new Promise(resolve=>setTimeout(resolve,600));await nativeFs.rename(source,target);state.committedAt=Date.now();record();}else await nativeFs.rename(source,target);}});",
    "const originalLoad=Module._load;Module._load=function(name,parent,...rest){if(name==='electron')return safeElectron;if(name==='node:fs/promises')return safeFs;const loaded=Reflect.apply(originalLoad,this,[name,parent,...rest]);",
    "if(name==='./windows'&&parent?.filename.endsWith('main.js'))return {...loaded,createWindows(...args){const windows=loaded.createWindows(...args),dispose=windows.dispose;windows.dispose=()=>{state.disposeCalls++;const before=state.unregisters;const first=dispose(),second=dispose();state.sameDisposePromise=Boolean(first?.then)&&first===second;record();Promise.resolve(first).then(()=>{state.cleanupCalls=state.unregisters-before;state.disposedAt=Date.now();record();});return first;};return windows;}};",
    "if(name==='./backend'&&parent?.filename.endsWith('main.js'))return {...loaded,async connectBackend(...args){const connection=await loaded.connectBackend(...args);state.owned=connection.ownsProcess;return {...connection,async stop(){state.backendStopCalls++;state.backendStopAt=Date.now();record();return connection.stop();}};}};return loaded;};",
    "app.on('before-quit',()=>{state.beforeQuitCalls=(state.beforeQuitCalls||0)+1;record();});",
    `require(${JSON.stringify(path.join(desktop,'dist/main/main.js'))});`,
  ].join('\n'));
  let host;
  try{
    host=await _electron.launch({executablePath:require('electron'),args:['--user-data-dir='+path.join(run,'profile'),entry],
      env:{...process.env,BREEZE_BACKEND_URL:origin,BREEZE_DATA_ROOT:path.join(run,'data'),TIMELINE_LOG_DIR:path.join(run,'logs')},timeout:10000});
    const main=await host.firstWindow({timeout:8000});await main.waitForURL(origin+'/');
    const opened=host.waitForEvent('window');await main.locator('#mini').click();const mini=await opened;await mini.waitForURL('**/enemy-mini/');
    await host.evaluate(async()=>{
      while(!globalThis.shutdownProof.shortcuts.has('Alt+K'))await new Promise(resolve=>setTimeout(resolve,5));
      globalThis.shutdownProof.shortcuts.get('Alt+K')();
      while(!globalThis.shutdownProof.renameStartedAt)await new Promise(resolve=>setTimeout(resolve,5));
    });
    const closed=host.waitForEvent('close');
    await host.evaluate(({app})=>{app.quit();app.quit();}).catch(()=>{});
    await closed;host=undefined;
    const observed=JSON.parse(await fs.readFile(proof,'utf8'));
    const saved=await fs.readFile(path.join(run,'data/config/enemy-mini-window.json'),'utf8').then(JSON.parse).catch(()=>null);
    assert.equal(observed.owned,false);
    assert.equal(observed.sameDisposePromise,true);
    assert.equal(observed.disposeCalls,1);
    assert.equal(observed.cleanupCalls,1);
    assert.equal(observed.backendStopCalls,1);
    assert.ok(observed.committedAt>=observed.renameStartedAt+550);
    assert.ok(observed.disposedAt>=observed.committedAt);
    assert.ok(observed.backendStopAt>=observed.committedAt);
    assert.equal(saved?.locked,true);
    assert.equal(observed.error,undefined);
    await fs.writeFile(path.join(output,'results.json'),JSON.stringify({observed,saved,fixture:'attached backend stop is a no-op; delayed actual filesystem rename'},null,2));
  }finally{
    await host?.close();
    await new Promise(resolve=>server.close(resolve));
  }
});
