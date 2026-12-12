// Standalone Electron fixture. The window always stays hidden, including on failure.
if (!process.versions.electron) return;
const {app,BrowserWindow} = require('electron');
const assert = require('node:assert/strict');
const path = require('node:path');
const {bindGarrisonDownloads,isGarrisonDownload} = require(path.join(process.env.BREEZE_TEST_MAIN_ROOT,'garrisonDownload.js'));

const {BREEZE_TEST_DOWNLOAD_URL:url,BREEZE_TEST_DOWNLOAD_PATH:output,BREEZE_TEST_DOWNLOAD_PROFILE:profile} = process.env;
const scenarios = process.env.BREEZE_TEST_DOWNLOAD_SCENARIOS ? JSON.parse(process.env.BREEZE_TEST_DOWNLOAD_SCENARIOS)
  : [{url,output,result:{ok:true},items:1}];
app.setPath('userData',profile);
app.setPath('sessionData',profile);
app.disableHardwareAcceleration();
app.commandLine.appendSwitch('disable-background-networking');
app.whenReady().then(async()=>{
  const expected = new URL(scenarios[0].url);
  const window = new BrowserWindow({show:false,skipTaskbar:true,webPreferences:{sandbox:true}});
  const session = window.webContents.session;
  const native = bindGarrisonDownloads(session,expected.origin);
  let current, pendingItems = 0;
  session.on('will-download',(event,item,contents)=>{
    const target = new URL(item.getURL());
    if (contents !== window.webContents || target.origin !== expected.origin || !isGarrisonDownload(target) ||
        !native.observe(item,contents)) {
      event.preventDefault();
      return;
    }
    pendingItems++;
    item.setSavePath(current.output);
    if (current.cancel) setImmediate(()=>item.cancel());
  });
  try {
    await window.loadURL(expected.origin + '/');
    for (current of scenarios) {
      pendingItems = 0;
      const target = new URL(current.url);
      console.log('native export',target.pathname);
      const result = await native.start(window.webContents,target.pathname + target.search);
      console.log('native result',JSON.stringify(result));
      assert.deepEqual(result,current.result,target.pathname);
      assert.equal(pendingItems,current.items,target.pathname);
    }
  } finally {
    native.dispose();
    await new Promise(resolve=>setImmediate(resolve));
    if (!window.isDestroyed()) window.destroy();
  }
  setImmediate(()=>app.exit(0));
}).catch(error=>{console.error(error);app.exit(1);});
