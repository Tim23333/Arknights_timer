const assert = require('node:assert/strict');
const path = require('node:path');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

test('data tools retain public errors across IPC and preserve existing results', async t => {
  const {directory,remove} = await createScratch('data-tools-ipc-');
  t.after(remove);
  const root = process.env.BREEZE_SETTINGS_TEST_HOST_ROOT || path.resolve(__dirname,'../dist');
  const electron = require.resolve('electron');
  const previous = require.cache[electron];
  t.after(()=>{if (previous) require.cache[electron]=previous; else delete require.cache[electron];});

  const origin = 'http://127.0.0.1:51300';
  const senderFrame = {url:origin + '/'};
  const sender = {mainFrame:senderFrame};
  let invoke, bridge, cancelled = false, invalid = true;
  require.cache[electron] = {exports:{
    ipcMain:{handle:(_channel,handler)=>{invoke=handler;}},
    ipcRenderer:{invoke:(_channel,...args)=>invoke({sender,senderFrame},...args)},
    contextBridge:{exposeInMainWorld:(_name,value)=>{bridge=value;}},
    dialog:{showOpenDialog:async()=>({canceled:cancelled,filePaths:[directory]})},
    shell:{openPath:async()=> 'Permission denied at C:/private/secret-user-path'},
  }};
  const {DataDirectorySelectionError} = require(path.join(root,'main/dataDirectory.js'));
  const {registerDataTools} = require(path.join(root,'main/dataTools.js'));
  const reports = [];
  registerDataTools(origin,()=>({webContents:sender,isDestroyed:()=>false}),{
    owned:true,current:directory,async schedule() {
      if (invalid) throw new DataDirectorySelectionError('目标目录已存在');
      return directory;
    },
  },{report:async action=>reports.push(action)});
  require(path.join(root,'preload/index.js'));
  assert.deepEqual(await bridge.dataTools('migrate',true),{ok:false,code:'STORAGE.MIGRATION_FAILED',error:'目标目录已存在'});
  assert.deepEqual(await bridge.dataTools('open',true),{ok:false,code:'UI.DESKTOP_DATA_FAILED',
    error:'无法打开数据目录，请检查目录和权限。'});
  await assert.rejects(bridge.dataTools('migrate'),{message:'目标目录已存在'});
  invalid = false;
  assert.equal(await bridge.dataTools('migrate',true),directory);
  cancelled = true;
  assert.equal(await bridge.dataTools('migrate',true),undefined);
  assert.deepEqual(reports,['migrate','open','migrate']);
});

test('storage settings displays protection and requires an explicit confirmation to remove a version',
  {timeout:30000},async t => {
    const service = await fixture({rendererRoot:process.env.BREEZE_TEST_RENDERER_ROOT});
    let browser;
    t.after(async () => {try {await browser?.close();} finally {await service.close();}});
    browser = await chromium.launch({channel:'chrome',headless:true});
    const page = await browser.newPage();
    await page.addInitScript(() => {
      let migration = 0;
      window.breezeDesktop = {dataTools:async (action,structuredErrors) => {
        if (action === 'status') return {version:'4.0.0'};
        if (action === 'storage-details') return {current:'test-data',profile:{cacheBytes:1024,profileBytes:0}};
        if (action === 'open') throw new Error('raw C:/private/test-user-path');
        if (action === 'migrate') {
          if (migration++ === 0 && structuredErrors) {
            return {ok:false,error:'目标目录已存在',code:'STORAGE.MIGRATION_FAILED'};
          }
          return 'test-destination';
        }
      }};
    });
    const protectedId = 'a'.repeat(64), unusedId = 'b'.repeat(64);
    let unused = true, reclaimed = false;
    await page.route('**/api/storage/status',route => route.fulfill({json:{
      schema:1,freeBytes:2 ** 30,reservedBytes:0,pendingFailures:0,archive:{healthy:true},
      categories:[{id:'cache',bytes:1048576,reclaimableBytes:reclaimed ? 0 : 1024,protectedBytes:0},
        {id:'storage',bytes:2 ** 29,reclaimableBytes:0,protectedBytes:2 ** 29}],
      versions:[{id:protectedId,removable:false,reason:'当前使用中'},...(unused ? [{id:unusedId,removable:true}] : [])],
    }}));
    await page.route('**/api/resources/remove',route => {
      assert.deepEqual(route.request().postDataJSON(),{id:unusedId});
      unused = false;
      return route.fulfill({json:{removed:true}});
    });
    await page.route('**/api/storage/maintain',route => {
      assert.deepEqual(route.request().postDataJSON(),{});
      reclaimed = true;
      return route.fulfill({json:{reclaimedBytes:1024}});
    });
    await page.goto(service.url);
    await page.locator('button.top-settings').press('Enter');
    await page.getByRole('button',{name:'存储与资源',exact:true}).click();
    const panel = page.locator('#settings-storage');
    await panel.getByRole('rowheader',{name:'可重建缓存'}).waitFor();
    await panel.getByText('工作区已达 512 MiB，可导出并整理预设').waitFor();
    await panel.getByText('test-data').waitFor();
    await panel.getByRole('button',{name:'打开数据目录'}).click();
    await panel.locator('[data-storage-status]').getByText('无法打开数据目录',{exact:true}).waitFor();
    assert.equal(await panel.getByText('raw C:/private/test-user-path').count(),0);
    await panel.getByRole('button',{name:'迁移数据目录'}).click();
    await panel.getByText('目标目录已存在 · STORAGE.MIGRATION_FAILED',{exact:true}).waitFor();
    assert.equal(await panel.getByRole('button',{name:`移除资源版本 ${unusedId.slice(0,12)}`}).isEnabled(),true);
    await panel.getByRole('button',{name:'迁移数据目录'}).click();
    await panel.getByText('test-destination').waitFor();
    assert.equal(await panel.getByRole('button',{name:`移除资源版本 ${protectedId.slice(0,12)}`}).isEnabled(),false);
    await panel.getByRole('button',{name:`移除资源版本 ${unusedId.slice(0,12)}`}).click();
    const confirmation = page.getByRole('alertdialog',{name:'移除资源版本',exact:true});
    await confirmation.waitFor();
    assert.equal(unused,true);
    await confirmation.getByRole('button',{name:'移除',exact:true}).click();
    await panel.getByText('资源版本已移除').waitFor();
    assert.equal(unused,false);
    await panel.getByRole('button',{name:'安全回收',exact:true}).click();
    await panel.getByText('已回收 1 KiB').waitFor();
    assert.equal(reclaimed,true);
  });
