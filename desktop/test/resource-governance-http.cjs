const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {test} = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

test('real storage settings, archived page reads and controlled history download', {timeout:300000}, async t => {
  const service = await fixture({rendererRoot:process.env.BREEZE_TEST_RENDERER_ROOT,archive:true,resourcePackage:true});
  let browser;
  t.after(async()=>{try {await browser?.close();} finally {await service.close();}});
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage({acceptDownloads:true});
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror',error => errors.push(error.message));
  const origin = new URL(service.url).origin;
  await page.route('**/*',route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
  await page.goto(service.url);
  await page.locator('button.top-settings').press('Enter');
  const versions = page.locator('#resource-versions');
  await versions.locator('summary').click();
  const catalog = () => page.evaluate(()=>fetch('/api/resources/versions').then(response=>response.json()));
  const before = await catalog();
  const installStarted = performance.now();
  const [installation] = await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname === '/api/resources/install', {timeout:90000}),
    versions.locator('[data-resource-file]').setInputFiles(service.packagePath),
  ]);
  assert.equal(installation.status(),200);
  await versions.getByText('资源包已安装，可以安排下次启动启用').waitFor();
  const installMilliseconds = Math.round(performance.now()-installStarted);
  const installed = await versions.getByLabel('已安装资源版本').inputValue();
  assert.match(installed,/^[a-f0-9]{64}$/);
  assert.ok(!before.installed.includes(installed));
  assert.equal((await catalog()).active,before.active);
  await page.getByRole('button',{name:'存储与资源',exact:true}).click();
  const panel = page.locator('#settings-storage');
  await panel.getByRole('rowheader',{name:'卫戍归档'}).waitFor();
  assert.ok(await panel.getByRole('rowheader',{name:'已安装资源'}).count());
  const remove = panel.getByRole('button',{name:`移除资源版本 ${installed.slice(0,12)}`});
  await remove.click();
  const prompt = page.getByRole('alertdialog',{name:'移除资源版本',exact:true});
  const removalStarted = performance.now();
  const [removal] = await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname === '/api/resources/remove', {timeout:150000}),
    prompt.getByRole('button',{name:'移除',exact:true}).click(),
  ]);
  assert.equal(removal.status(),200,await panel.locator('[data-storage-status]').innerText());
  await panel.getByText('资源版本已移除').waitFor();
  t.diagnostic(`Full release install ${installMilliseconds} ms, confirmed removal ${Math.round(performance.now()-removalStarted)} ms`);
  assert.equal(await remove.count(),0);
  const after = await catalog();
  assert.equal(after.active,before.active);
  assert.ok(!after.installed.includes(installed));
  await panel.getByRole('button',{name:'安全回收',exact:true}).click();
  await panel.getByText(/^已回收 /).waitFor({timeout:60000});
  await page.getByRole('button',{name:'关闭运行设置'}).click();

  const session = 'a'.repeat(32);
  const results = await page.evaluate(async session => {
    const {createArchiveOperationSource,readShopIdentities}=await import('/features/garrison/archiveQueries.mjs');
    const report={captureSessionId:session,rounds:{3:{}}};
    const operations=createArchiveOperationSource(report);
    const first=await operations.loadPage(3,0,10);
    const second=await operations.loadPage(3,10,10);
    const rows=await readShopIdentities({...report,shopHistoryRef:{token:first.token}},3);
    return {first,second,rows};
  },session);
  assert.equal(results.first.rows.length,10);
  assert.equal(results.second.rows.length,10);
  assert.equal(results.first.total,results.second.total);
  assert.ok(results.first.total >= 50);
  assert.equal(results.first.token,results.second.token);
  assert.match(results.first.token,new RegExp(`^sqlite1-${session}-[0-9]+$`));
  assert.notDeepEqual(results.first.rows,results.second.rows);
  assert.equal(results.rows.length,1);

  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.evaluate(async ([session,token]) => {
      const {downloadArchive}=await import('/features/garrison/archiveQueries.mjs');
      downloadArchive(document,{captureSessionId:session,shopHistoryRef:{token}});
    },[session,results.first.token]),
  ]);
  assert.equal(await download.failure(),null);
  assert.match(download.url(),new RegExp(`/api/garrison/export/${session}\\?version=sqlite1-${session}-[0-9]+$`));
  assert.match(download.suggestedFilename(),/卫戍战报.*\.json$/);
  const exported = JSON.parse(await fs.readFile(await download.path(),'utf8'));
  assert.equal(exported.rows.length,60);
  assert.equal(exported.report.captureSessionId,session);
  assert.deepEqual(errors,[]);

  if (process.env.BREEZE_TEST_MAIN_ROOT) {
    const {isGarrisonDownload} = require(path.join(process.env.BREEZE_TEST_MAIN_ROOT,'garrisonDownload.js'));
    assert.ok(isGarrisonDownload(new URL(download.url())));
    assert.ok(!isGarrisonDownload(new URL(download.url() + '&version=wrong')));
    assert.ok(!isGarrisonDownload(new URL(download.url().replace(results.first.token,`sqlite1-${'b'.repeat(32)}-1`))));
    assert.ok(!isGarrisonDownload(new URL(download.url() + '#unexpected')));
    const {directory,remove} = await createScratch('native-garrison-download-');
    try {
      const target = path.join(directory,'report.json'), profile = path.join(directory,'profile');
      await fs.mkdir(profile);
      await new Promise((resolve,reject)=>{
        const child = spawn(require('electron'),['--noerrdialogs',path.join(__dirname,'native-garrison-download.cjs')],{
          stdio:['ignore','pipe','pipe'],windowsHide:true,
          env:{...process.env,BREEZE_TEST_DOWNLOAD_URL:download.url(),BREEZE_TEST_DOWNLOAD_PATH:target,
            BREEZE_TEST_DOWNLOAD_PROFILE:profile},
        });
        let detail = '';
        const record = part=>{if (detail.length < 4096) detail += String(part).slice(0,4096-detail.length);};
        child.stdout.on('data',record);
        child.stderr.on('data',record);
        const timeout = setTimeout(()=>{
          child.kill();
          reject(new Error('Hidden Electron download timed out'));
        },20000);
        child.once('error',error=>{clearTimeout(timeout);reject(error);});
        child.once('close',code=>{
          clearTimeout(timeout);
          if (code === 0) resolve();
          else reject(new Error(`Hidden Electron download exited with ${code}: ${detail}`));
        });
      });
      assert.deepEqual(JSON.parse(await fs.readFile(target,'utf8')),exported);
    } finally {await remove();}
  }
});
