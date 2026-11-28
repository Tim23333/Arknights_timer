const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const {EventEmitter}=require('node:events');
const desktop=path.resolve(__dirname,'..');
const ts=require(require.resolve('typescript',{paths:[desktop]}));
const source=ts.transpileModule(fs.readFileSync(path.join(desktop,'src/main/windows.ts'),'utf8'),{
  compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS},
}).outputText;

async function scenario(shortcutAvailable,cleanup=()=>{}){
  const windows=[],handlers=new Map(),shortcuts=new Map(),reports=[],writes=[];
  class Contents extends EventEmitter{
    constructor(){super();this.mainFrame={url:''};}
    getZoomFactor(){return 1;}setWindowOpenHandler(fn){this.opener=fn;}isDestroyed(){return false;}send(){}
  }
  class Window extends EventEmitter{
    constructor(){super();this.webContents=new Contents();windows.push(this);}
    isDestroyed(){return this.destroyed===true;}isMinimized(){return false;}removeMenu(){}
    loadURL(url){this.webContents.mainFrame.url=url;return Promise.resolve();}
    setOpacity(){}setFocusable(value){this.focusable=value;}setIgnoreMouseEvents(value){this.ignored=value;}setAlwaysOnTop(){}
    getNativeWindowHandle(){return Buffer.from('3412000000000000','hex');}getBounds(){return{x:0,y:0,width:800,height:420};}
    show(){}showInactive(){}focus(){}restore(){}
    close(){this.emit('close');this.destroyed=true;this.emit('closed');}
  }
  const session=new EventEmitter();Object.assign(session,{getUserAgent:()=>'',setUserAgent(){},setPermissionCheckHandler(){},setPermissionRequestHandler(){}});
  const electron={app:{isPackaged:false,getAppPath:()=>desktop,getPath:()=>desktop},BrowserWindow:Window,dialog:{},
    ipcMain:{handle:(name,fn)=>handlers.set(name,fn)},session:{defaultSession:session},shell:{},
    globalShortcut:{register(key,fn){if(shortcutAvailable)shortcuts.set(key,fn);return shortcutAvailable;},unregister:key=>shortcuts.delete(key)},
    Menu:{buildFromTemplate:value=>value},Tray:class{constructor(){throw Error('Tray unavailable');}},screen:{getDisplayMatching:()=>({scaleFactor:1})}};
  const fakeFs={readFile:async()=>JSON.stringify({locked:true,opacity:.6}),mkdir:async()=>{},
    writeFile:async(file,value)=>writes.push(JSON.parse(value)),rename:async()=>{}};
  const box={exports:{},__dirname:path.join(desktop,'src/main'),process,Buffer,URL,console,
    require:name=>name==='electron'?electron:name==='node:fs/promises'?fakeFs:name==='./dataTools'?{registerDataTools(){}}:require(name)};
  vm.runInNewContext(source,box,{filename:'windows-unlock-test.js'});
  const host=box.exports.createWindows('http://127.0.0.1:12345',()=>{},{current:desktop},
    {report:async(action,error)=>reports.push({action,message:error.message})},{onMiniInput:()=>()=>cleanup(host)});
  host.openMain();
  const openMini=async()=>{
    windows[0].webContents.opener({url:'http://127.0.0.1:12345/enemy-mini/'});
    await new Promise(setImmediate);windows.at(-1).emit('ready-to-show');await new Promise(setImmediate);
  };
  await openMini();
  return {host,get mini(){return windows.at(-1);},shortcuts,reports,writes,openMini,
    setShortcutAvailable:value=>{shortcutAvailable=value;},invoke:(action,value)=>{
      const mini=windows.at(-1),event={sender:mini.webContents,senderFrame:mini.webContents.mainFrame};
      return handlers.get('breeze:enemy-mini')(event,action,value);
    }};
}

test('failure of both unlock mechanisms restores interaction and prevents relocking without an escape path',async()=>{
  const value=await scenario(false);
  assert.equal(value.mini.ignored,false);assert.equal(value.mini.focusable,true);
  assert.equal((await value.invoke('status')).locked,false);
  await assert.rejects(value.invoke('lock',true),/解锁/);
  assert.equal((await value.invoke('status')).locked,false);
  await value.host.dispose();assert.equal(value.writes.at(-1).locked,false);
  assert.ok(value.reports.some(report=>report.action==='mini'&&report.message.includes('解锁')));
});

test('a failed tray retains saved locking when the independent shortcut is available',async()=>{
  const value=await scenario(true);
  assert.equal(value.mini.ignored,true);assert.equal(value.mini.focusable,false);
  assert.equal((await value.invoke('status')).locked,true);
  await value.invoke('lock',false);assert.equal((await value.invoke('lock',true)).locked,true);
  value.shortcuts.get('Alt+K')();await value.host.dispose();
  assert.equal(value.mini.ignored,false);assert.equal(value.writes.at(-1).locked,false);
});

test('reopening checks fresh unlock availability before allowing another lock',async()=>{
  const value=await scenario(true);
  value.mini.close();value.setShortcutAvailable(false);await value.openMini();
  assert.equal((await value.invoke('status')).locked,false);
  await assert.rejects(value.invoke('lock',true),/解锁/);
  value.mini.close();value.setShortcutAvailable(true);await value.openMini();
  assert.equal((await value.invoke('lock',true)).locked,true);
  await value.host.dispose();
  assert.equal(value.writes.at(-1).locked,true);
});

test('cleanup reentrancy shares the disposal promise and releases listeners once',async()=>{
  let calls=0,reentrant;
  const value=await scenario(true,host=>{if(++calls===1)reentrant=host.dispose();});
  const pending=value.host.dispose();await pending;
  assert.equal(calls,1);assert.equal(reentrant,pending);
  assert.equal(value.host.dispose(),pending);
});
