const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {createServer} = require('node:http');
const {spawn} = require('node:child_process');
const {readFile,stat} = require('node:fs/promises');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

process.env.PYTHONDONTWRITEBYTECODE = '1';

test('native archive download distinguishes HTTP errors, partial streams and cancellation', {timeout:30000}, async t => {
  const {directory,remove} = await createScratch('archive-native-replies-');
  t.after(remove);
  const body = '{"rows":[]}';
  const server = createServer((req,res)=>{
    const kind = req.url.match(/\/api\/garrison\/export\/([a-f])\1{31}$/)?.[1];
    if (!kind) {res.end('Offline archive download QA');return;}
    if (['b','c','f'].includes(kind)) {
      res.writeHead({b:409,c:422,f:200}[kind],{'Content-Type':'application/json'});
      res.end('{"error":"synthetic failure"}');
      return;
    }
    res.writeHead(200,{'Content-Type':'application/json','Content-Disposition':'attachment; filename="report.json"'});
    if (kind === 'a') {res.end(body);return;}
    res.write('{"rows":[');
    const timer = setTimeout(()=>{if (kind === 'd') res.destroy();else res.end(']}');},300);
    res.once('close',()=>clearTimeout(timer));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  t.after(async()=>{server.closeAllConnections();await new Promise(resolve=>server.close(resolve));});
  const base = `http://127.0.0.1:${server.address().port}/api/garrison/export/`;
  const failed = {ok:false,code:'UI.EXPORT_FAILED',error:'卫戍战报下载失败，请重试。'};
  const scenarios = [
    ['a',1,{ok:true}],
    ['b',0,{ok:false,code:'UI.REQUEST_REJECTED',error:'卫戍归档已变化，请重新打开战报。'}],
    ['c',0,{ok:false,code:'STORAGE.READ_FAILED',error:'卫戍归档明细无法读取，请查看日志。'}],
    ['d',1,failed],
    ['e',1,{ok:true,cancelled:true},true],
    ['f',0,failed],
  ].map(([id,items,result,cancel])=>({url:base+id.repeat(32),output:path.join(directory,id+'.json'),items,result,cancel}));
  await new Promise((resolve,reject)=>{
    const child = spawn(require('electron'),['--noerrdialogs',path.join(__dirname,'native-garrison-download.cjs')],{
      windowsHide:true,stdio:['ignore','pipe','pipe'],env:{...process.env,
        BREEZE_TEST_MAIN_ROOT:process.env.BREEZE_TEST_MAIN_ROOT || path.resolve(__dirname,'../dist/main'),
        BREEZE_TEST_DOWNLOAD_PROFILE:directory,BREEZE_TEST_DOWNLOAD_SCENARIOS:JSON.stringify(scenarios)},
    });
    let output = '';
    const record = part=>{if (output.length < 4096) output += String(part).slice(0,4096-output.length);};
    child.stdout.on('data',record);
    child.stderr.on('data',record);
    const timeout = setTimeout(()=>{child.kill();reject(new Error('Native archive replies timed out: '+output));},23000);
    child.once('error',error=>{clearTimeout(timeout);reject(error);});
    child.once('close',code=>{clearTimeout(timeout);if(code === 0) resolve();else reject(new Error(output));});
  });
  assert.equal(await readFile(scenarios[0].output,'utf8'),body);
  for (const scenario of scenarios.slice(1)) await assert.rejects(stat(scenario.output),{code:'ENOENT'});
});

test('legacy archive operations load only the open round page and cancel on disposal', async () => {
  const service = await fixture({rendererRoot:path.resolve('desktop/src/renderer')});
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',headless:true});
    const page = await browser.newPage();
    await page.goto(service.url);
    await page.evaluate(async () => {
      const {createOperationLog} = await import('/features/garrison/operationLog.mjs');
      const host = document.createElement('div'), select = document.createElement('select');
      select.append(new Option('全部操作',''));
      document.body.append(host,select);
      host.id='archive-operations-fixture';
      window.archiveCalls=[];
      const operationSource={key:'archive/one',rounds:[3,4],async loadPage(round,offset,limit,{signal}) {
        window.archiveCalls.push({round,offset,limit,signal});
        return {schema:1,total:1000,rows:Array.from({length:limit},(_,i)=>({
          id:offset+i,round,seat:1,category:'商店',type:'付费刷新',change:'刷新序号 '+(offset+i)}))};
      }};
      window.archiveView=createOperationLog(host,select,()=>({}));
      window.archiveView.update({session:'archive/one',historical:true,round:3,selfSeat:1,
        records:[],operationSource});
    });
    const host = page.locator('#archive-operations-fixture');
    await host.getByText('刷新序号 0',{exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(()=>archiveCalls.map(({round,offset,limit})=>({round,offset,limit}))),
      [{round:3,offset:0,limit:25}]);
    await host.locator('details[open]').getByRole('button',{name:'下一页'}).click();
    await host.getByText('刷新序号 25',{exact:true}).waitFor();
    assert.equal(await host.locator('tbody tr').count(),25);
    await host.locator('summary').filter({hasText:'第 4 回合'}).click();
    await page.waitForFunction(()=>archiveCalls.some(row=>row.round===4));
    assert.equal(await page.evaluate(()=>archiveCalls.length),3);
    await page.evaluate(()=>archiveView.destroy());
    assert.equal(await host.locator('details').count(),0);
    assert.equal(await page.evaluate(()=>archiveCalls.every(row=>row.signal.aborted)),true);
  } finally {
    await browser?.close();
    await service.close();
  }
});

test('an interrupted export stream rejects instead of publishing a partial JSON blob', async () => {
  const service = await fixture({rendererRoot:path.resolve('desktop/src/renderer')});
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage();
    await page.goto(service.url);
    const result=await page.evaluate(async()=>{
      const {exportArchiveBlob}=await import('/features/garrison/archiveQueries.mjs');
      const report={captureSessionId:'a'.repeat(32),rounds:{3:{}},players:{}};
      const fetcher=async()=>new Response(new ReadableStream({start(controller){
        controller.enqueue(new TextEncoder().encode('{"shopArchiveVersion":1'));
        controller.error(new Error('injected interrupted response'));
      }}),{headers:{'Content-Type':'application/json'}});
      try {await exportArchiveBlob(report,true,fetcher);return 'published';}
      catch {return 'rejected';}
    });
    assert.equal(result,'rejected');
  } finally {
    await browser?.close();
    await service.close();
  }
});

test('shop pages follow the byte-limited next offset and return to the actual previous page',async()=>{
  const service=await fixture({rendererRoot:path.resolve('desktop/src/renderer')});
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',headless:true});
    const page=await browser.newPage(), calls=[];
    await page.route('**/api/garrison/shop-history/**',route=>{
      const offset=Number(new URL(route.request().url()).searchParams.get('offset'));
      calls.push(offset);
      return route.fulfill({json:{schema:1,total:4,nextOffset:offset+2,token:'fixture',
        rows:[0,1].map(i=>({round:3,seat:1,seq:offset+i,kind:'paid',items:[]}))}});
    });
    await page.goto(service.url);
    await page.evaluate(async()=>{
      const {showShopHistory}=await import('/features/garrison/shopHistory.mjs');
      showShopHistory(document,(_title,host)=>{host.id='shop-paging-fixture';document.body.append(host);},
        {captureSessionId:'a'.repeat(32)},true);
    });
    const host=page.locator('#shop-paging-fixture');
    await host.getByRole('button',{name:'下一页'}).click();
    await host.getByText('第 3–4 条 / 共 4 条',{exact:true}).waitFor();
    await host.getByRole('button',{name:'上一页'}).click();
    await host.getByText('第 1–2 条 / 共 4 条',{exact:true}).waitFor();
    assert.deepEqual(calls,[0,2,0]);
  } finally {await browser?.close();await service.close();}
});
