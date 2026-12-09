const assert = require('node:assert/strict');
const {createServer} = require('node:net');
const path = require('node:path');
const {test} = require('node:test');
const {_electron:electron} = require('playwright-core');
const {createScratch} = require('./scratch.cjs');

async function openToolkit(directory) {
  const listener = createServer();
  await new Promise((resolve,reject) => listener.once('error',reject).listen(0,'127.0.0.1',resolve));
  const port = listener.address().port;
  await new Promise((resolve,reject) => listener.close(error => error ? reject(error) : resolve()));
  const desktop = path.resolve(__dirname,'..');
  const app = await electron.launch({cwd:desktop,args:[desktop,`--user-data-dir=${path.join(directory,'profile')}`],
    env:{...process.env,BREEZE_BACKEND_URL:'',BREEZE_PORT:String(port),BREEZE_PORTABLE_ROOT:directory,
      BREEZE_DATA_ROOT:path.join(directory,'data'),BREEZE_SETTINGS_FILE:path.join(directory,'settings.ini')}});
  return {app,origin:`http://127.0.0.1:${port}`,page:await app.firstWindow()};
}

async function persistedTitle(page, name) {
  const deadline = Date.now() + 12000;
  let stored;
  do {
    stored = await page.evaluate(async () => {
      const result = await fetch('/api/workspaces/timeline',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({op:'read'})});
      return result.json();
    });
    if (stored.data?.stage?.name === name) return;
    await new Promise(resolve => setTimeout(resolve,150));
  } while (Date.now() < deadline);
  assert.equal(stored.data?.stage?.name,name,stored.error || '排轴草稿未写入');
}

test('timeline imports its old browser draft and restores saved edits after restarting on another port',
  {timeout:90000},async t => {
    const {directory,remove} = await createScratch('timeline-store-');
    t.after(remove);
    const first = await openToolkit(directory);
    try {
      await first.page.goto(first.origin);
      await first.page.evaluate(() => {
        localStorage.setItem('ak_strategy_workspace_v1',JSON.stringify({schema:'arknights-stage-strategy',
          schemaVersion:1,positionsTopBased:true,stage:{code:'1-7',name:'旧排轴草稿',levelId:'level_main_01-07'},
          map:{rows:0,cols:0,tiles:[]},enemySpawns:[],timeline:{pxPerSecond:19}}));
      });
      await first.page.goto(first.origin + '/timeline-tool/');
      await persistedTitle(first.page,'旧排轴草稿');
      await first.page.waitForFunction(() => document.querySelector('[placeholder="关卡名称"]').value === '旧排轴草稿');
      await first.page.waitForFunction(() => localStorage.getItem('ak_strategy_workspace_v1') === null);
      await first.page.getByPlaceholder('关卡名称').fill('重启前保存的排轴');
      await persistedTitle(first.page,'重启前保存的排轴');
    } finally {await first.app.close();}

    const second = await openToolkit(directory);
    try {
      assert.notEqual(second.origin,first.origin);
      await second.page.goto(second.origin + '/timeline-tool/');
      await second.page.waitForFunction(() => document.querySelector('[placeholder="关卡名称"]').value === '重启前保存的排轴');
      assert.equal(await second.page.locator('.zoom-control input').inputValue(),'19');
    } finally {await second.app.close();}
  });
