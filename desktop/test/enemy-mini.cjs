// Offline production-entry regression: no backend, SSE, capture or game process.
const test=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require('playwright-core');

test('enemy mini renders shared evidence, pages/controls correctly, and disposes its relay',{timeout:30000},async()=>{
  const root=path.resolve(__dirname,'../..'),renderer=path.join(root,'desktop/src/renderer');
  const artifacts=path.join(root,'.cache/frontend-unification/enemy-mini');
  await fs.mkdir(artifacts,{recursive:true});
  process.env.TEMP=process.env.TMP=process.env.TMPDIR=artifacts;
  const mime={'.html':'text/html','.mjs':'text/javascript','.css':'text/css','.webp':'image/webp','.png':'image/png','.json':'application/json'};
  const server=http.createServer(async(req,res)=>{
    const url=new URL(req.url,'http://127.0.0.1');
    if(url.pathname==='/sender'){res.writeHead(200,{'Content-Type':'text/html'});res.end('<!doctype html><title>Offline sender</title>');return;}
    if(url.pathname==='/api/ui/column-order'){res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify({version:1,columnOrders:{}}));return;}
    if(url.pathname==='/api/diagnostics/event'){res.writeHead(204);res.end();return;}
    const base=url.pathname.startsWith('/resources/')?path.join(root,'resources'):renderer;
    const relative=url.pathname.startsWith('/resources/')?url.pathname.slice(11):url.pathname.slice(1);
    const file=path.resolve(base,decodeURIComponent(relative));
    if(!file.startsWith(base+path.sep)){res.writeHead(403);res.end();return;}
    try{const raw=await fs.readFile(file);res.writeHead(200,{'Content-Type':mime[path.extname(file)]||'application/octet-stream'});res.end(raw);}
    catch{res.writeHead(404);res.end();}
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin=`http://127.0.0.1:${server.address().port}`;
  let browser;
  try{
    browser=await chromium.launch({channel:'chrome',headless:true,downloadsPath:artifacts,env:{...process.env}});
    const context=await browser.newContext({viewport:{width:860,height:660}});
    await context.addInitScript(()=>{
      window.nativeState={locked:false,opacity:1,alwaysOnTop:true,shortcutAvailable:true};window.actions=[];
      window.breezeDesktop={async enemyMini(action,value){window.actions.push([action,value]);
        if(action==='lock')window.nativeState.locked=value;if(action==='opacity')window.nativeState.opacity=value;return {...window.nativeState};}};
      window.inputListeners=new Set();window.stateListeners=new Set();
      window.breezeDesktop.onEnemyMiniInput=listener=>{window.inputListeners.add(listener);return()=>window.inputListeners.delete(listener);};
      window.breezeDesktop.onEnemyMiniState=listener=>{window.stateListeners.add(listener);return()=>window.stateListeners.delete(listener);};
      if(new URLSearchParams(location.search).has('browser'))delete window.breezeDesktop;
      window.miniChannels=new Set();const Channel=window.BroadcastChannel;
      window.BroadcastChannel=class extends Channel{constructor(name){super(name);window.miniChannels.add(this);}close(){window.miniChannels.delete(this);super.close();}};
      window.miniIntervals=new Set();const interval=window.setInterval,clear=window.clearInterval;
      window.setInterval=(...args)=>{const id=interval(...args);window.miniIntervals.add(id);return id;};
      window.clearInterval=id=>{window.miniIntervals.delete(id);clear(id);};
    });
    const sender=await context.newPage();await sender.goto(origin+'/sender');
    await sender.evaluate(async()=>{
      const {createEnemyMiniPublisher}=await import('/shared/api/enemyMiniRelay.mjs');
      window.value={payload:{meta:{sessionId:'test',policyGeneration:0,sourceFrame:100,latestKnownFrame:100,collectionState:'current'},
        items:Array.from({length:13},(_,index)=>({id:String(index),lifecycle:index===12?'departed':'active',columns:{name:`合成敌人 ${index+1}`,hp:'10/20'},fieldStates:{'enemy.hp':{collectionState:'current',sourceFrame:100},'enemy.name':{collectionState:'static',sourceFrame:null}}}))},
        columns:[{key:'row',label:'序号',width:40},{key:'name',label:'名称',width:160},{key:'hp',label:'血量',width:150},{key:'detail',label:'详情'}],
        policy:{generation:0,fields:[{id:'enemy.name',collect:true,display:true},{id:'enemy.hp',collect:true,display:true}]},precision:2,connected:true};
      window.details=[];window.publisher=createEnemyMiniPublisher({readSnapshot:()=>window.value,onDetail:id=>window.details.push(id)});
    });
    const page=await context.newPage(),errors=[],requests=[],failed=[];
    page.on('pageerror',error=>errors.push(error.message));page.on('request',request=>requests.push(new URL(request.url()).pathname));
    page.on('response',response=>{if(response.status()>=400&&!response.url().endsWith('/favicon.ico'))failed.push([response.status(),response.url()]);});
    await page.goto(origin+'/enemy-mini/index.html');
    await page.locator('#enemy-mini-count').filter({hasText:'12 个敌人'}).waitFor();
    assert.equal(await page.locator('#enemy-mini-table tbody tr').count(),10);
    assert.equal(await page.locator('#enemy-mini-table th').count(),3);
    await page.getByRole('button',{name:'锁定（Alt+K）',exact:true}).waitFor();
    for(const opacity of [50,25]){
      await page.locator('#enemy-mini-opacity').fill(String(opacity));
      await page.waitForFunction(percent=>{
        const alpha=percent/100;
        const table=document.getElementById('enemy-mini-table');
        const read=node=>getComputedStyle(node).backgroundColor;
        const rows=[...table.tBodies[0].rows].slice(0,2).map(row=>read(row.cells[0]));
        return read(table.closest('.table-shell'))==='rgba(0, 0, 0, 0)'&&rows.length===2
          &&rows[0]!==rows[1]&&rows.every(value=>value.endsWith(', '+alpha+')'));
      },opacity);
    }
    assert.equal(await page.locator('#enemy-mini-table td[data-column-key=hp]').first().getAttribute('data-attribute-state'),'live');
    await page.getByRole('button',{name:'下一页',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('#enemy-mini-table tbody tr').length===2);
    assert.equal(await page.locator('#enemy-mini-table tbody tr').count(),2);
    await page.locator('#enemy-mini-hide-departed').uncheck();
    await page.locator('#enemy-mini-count').filter({hasText:'13 个敌人'}).waitFor();
    await page.locator('#enemy-mini-hide-departed').check();
    await page.locator('#enemy-mini-count').filter({hasText:'12 个敌人'}).waitFor();
    await page.screenshot({path:path.join(artifacts,'enemy-mini-paper.png')});
    await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
    assert.equal(await page.evaluate(()=>window.miniChannels.size),0);
    const reloaded=page.waitForEvent('load');
    await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));await reloaded;
    await page.locator('#enemy-mini-count').filter({hasText:'12 个敌人'}).waitFor();
    await page.waitForFunction(()=>window.actions.some(([action,value])=>action==='hit-area'&&value.width>0&&value.height>0));
    await page.locator('#enemy-mini-lock').click();await page.waitForFunction(()=>window.nativeState.locked===true);
    await page.waitForFunction(()=>document.querySelectorAll('#enemy-mini-table tbody tr').length===12);
    assert.equal(await page.locator('.enemy-mini-header').isVisible(),false);
    await page.getByText('已锁定 · Alt+K 解锁',{exact:true}).waitFor();
    await page.evaluate(()=>{const scroll=document.querySelector('.table-scroll'),bounds=scroll.getBoundingClientRect();
      for(const listener of window.inputListeners)listener({type:'wheel',x:bounds.left+100,y:bounds.top+100,deltaY:120});});
    await page.waitForFunction(()=>document.querySelector('.table-scroll').scrollTop>0);
    await page.evaluate(()=>{const bounds=document.querySelector('.table-scroll').getBoundingClientRect();
      for(const listener of window.inputListeners)listener({type:'contextmenu',x:bounds.left+100,y:bounds.top+100});});
    await sender.waitForFunction(()=>window.details.length===1);
    await page.waitForFunction(()=>window.actions.some(([action])=>action==='detail'));
    await page.screenshot({path:path.join(artifacts,'enemy-mini-locked.png')});
    await page.evaluate(()=>{window.nativeState.locked=false;for(const listener of window.stateListeners)listener({...window.nativeState});});
    await page.waitForFunction(()=>!document.body.classList.contains('mini-locked'));
    const fallback=await context.newPage();await fallback.goto(origin+'/enemy-mini/index.html?browser=1');
    await fallback.locator('#enemy-mini-count').filter({hasText:'12 个敌人'}).waitFor();
    assert.equal(await fallback.locator('#enemy-mini-lock').isDisabled(),true);
    await fallback.locator('#enemy-mini-table tbody tr').first().click({button:'right'});
    await sender.waitForFunction(()=>window.details.length===2);
    assert.equal(await fallback.locator('#enemy-mini-action-status').textContent(),'');
    await fallback.close();
    await sender.evaluate(()=>{window.value={...window.value,payload:{...window.value.payload,meta:{...window.value.payload.meta,sourceFrame:101},items:window.value.payload.items.map(row=>({...row,columns:{...row.columns,hp:'不可用'},fieldStates:{...row.fieldStates,'enemy.hp':{collectionState:'unavailable',sourceFrame:null,reason:'read_failed'}}}))}};window.publisher.publish();});
    await page.waitForFunction(()=>document.querySelector('#enemy-mini-table td[data-column-key=hp]')?.dataset.attributeState==='held');
    assert.equal(await page.locator('#enemy-mini-table td[data-column-key=hp]').first().textContent(),'10/20');
    await sender.evaluate(()=>{window.value={...window.value,connected:false};window.publisher.publish();});
    await page.locator('#enemy-mini-source').filter({hasText:'后端连接中断'}).waitFor();
    await sender.evaluate(()=>window.publisher.close());
    await page.locator('#enemy-mini-source').filter({hasText:'共享已中断'}).waitFor();
    await page.locator('#enemy-mini-opacity').fill('50');await page.locator('#enemy-mini-opacity').dispatchEvent('change');
    await page.waitForFunction(()=>window.actions.some(([action,value])=>action==='opacity'&&value===.5));
    assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgba(0, 0, 0, 0)');
    assert.equal(await page.locator('#enemy-mini-table').evaluate(table=>getComputedStyle(table).opacity),'1');
    await page.locator('#enemy-mini-lock').click();await page.waitForFunction(()=>window.nativeState.locked===true);
    await page.evaluate(()=>{window.nativeState.locked=false;for(const listener of window.stateListeners)listener({...window.nativeState});});
    await page.waitForFunction(()=>!document.body.classList.contains('mini-locked'));
    await page.locator('#enemy-mini-close').click();await page.waitForFunction(()=>window.actions.some(([action])=>action==='close'));
    await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
    assert.equal(await page.evaluate(()=>window.miniChannels.size),0);
    assert.equal(await page.evaluate(()=>window.miniIntervals.size),0);
    assert.equal(await page.evaluate(()=>window.inputListeners.size+window.stateListeners.size),0);
    assert.ok(!requests.some(url=>/\/api\/(stream|state|command)/.test(url)),requests.join('\n'));
    assert.deepEqual(errors,[]);
    assert.deepEqual(failed,[]);
    console.log(JSON.stringify({screenshot:path.join(artifacts,'enemy-mini-paper.png'),requests,checks:'shared evidence, paging, departed filter, held lamps, disconnect, IPC controls, close cleanup'}));
  }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
});
