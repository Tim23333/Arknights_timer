// Real production workbench and mini pages share one offline backend and prefs.
const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs/promises');
const readline=require('node:readline');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright-core');

test('mini move/reset immediately updates the existing main table without replacing rows or fitted widths',{timeout:40000},async()=>{
  const directory=path.resolve(__dirname,'../../.cache/frontend-unification/column-sync');
  await fs.mkdir(directory,{recursive:true});process.env.TEMP=process.env.TMP=process.env.TMPDIR=directory;
  const child=spawn(process.env.BREEZE_PYTHON||'python',[path.join(__dirname,'column-sync-replay.py')],{stdio:['pipe','pipe','inherit'],env:{...process.env,PYTHONIOENCODING:'utf-8'}});
  const stopped=new Promise((resolve,reject)=>{child.once('close',resolve);child.once('error',reject);});
  const lines=readline.createInterface({input:child.stdout})[Symbol.asyncIterator]();
  const read=async()=>{const value=await lines.next();assert.ok(!value.done);return JSON.parse(value.value);};
  let browser;
  try{
    const {url}=await Promise.race([read(),stopped.then(code=>{throw Error('Offline backend exited: '+code);})]);
    browser=await chromium.launch({channel:'chrome',headless:true,downloadsPath:directory,env:{...process.env}});
    const context=await browser.newContext({viewport:{width:1280,height:860}}),errors=[];
    const main=await context.newPage();main.setDefaultTimeout(7000);main.on('pageerror',error=>errors.push(error.message));
    await main.goto(url);await main.locator('#overview-enemies > summary').click();
    await main.waitForFunction(()=>document.querySelector('#enemy-table tbody tr td')?.textContent==='1').catch(async error=>{
      console.log(JSON.stringify({errors,table:await main.locator('#enemy-table').innerHTML(),text:(await main.locator('body').innerText()).slice(-1800)}));throw error;
    });
    await main.locator('#enemy-table th[data-column-key=hp] .column-fit-handle').dblclick();
    await main.evaluate(()=>{
      const table=document.getElementById('enemy-table'),scroll=table.parentElement;
      scroll.style.width='340px';scroll.style.maxHeight='160px';scroll.style.overflow='auto';scroll.scrollTop=73;scroll.scrollLeft=45;
      window.originalEnemyRow=table.tBodies[0].rows[0];window.originalEnemyCell=table.querySelector('tbody td[data-column-key=hp]');
      window.enemyGeometry={top:scroll.scrollTop,left:scroll.scrollLeft,widths:Object.fromEntries([...table.tHead.rows[0].cells].map((cell,index)=>[cell.dataset.columnKey,table.querySelectorAll('col')[index].style.width]))};
    });
    const mini=await context.newPage();mini.on('pageerror',error=>errors.push(error.message));
    await mini.goto(new URL('enemy-mini/index.html',url).href);
    await mini.waitForFunction(()=>document.querySelectorAll('#enemy-mini-table tbody tr').length===10);
    await mini.locator('#enemy-mini-table th[data-column-key=name] .column-drag-label').press('Alt+ArrowRight');
    await main.waitForFunction(()=>[...document.querySelectorAll('#enemy-table th')].map(cell=>cell.dataset.columnKey).join(',')==='row,hp,name,pos,detail');
    async function preserved(){return main.evaluate(()=>{
      const table=document.getElementById('enemy-table'),scroll=table.parentElement;
      const widths=Object.fromEntries([...table.tHead.rows[0].cells].map((cell,index)=>[cell.dataset.columnKey,table.querySelectorAll('col')[index].style.width]));
      return {row:table.tBodies[0].rows[0]===window.originalEnemyRow,cell:table.querySelector('tbody td[data-column-key=hp]')===window.originalEnemyCell,
        scroll:[scroll.scrollTop,scroll.scrollLeft],expected:[window.enemyGeometry.top,window.enemyGeometry.left],widths,expectedWidths:window.enemyGeometry.widths};
    });}
    let result=await preserved();assert.ok(result.row&&result.cell);assert.deepEqual(result.scroll,result.expected);assert.deepEqual(result.widths,result.expectedWidths);
    await mini.getByRole('button',{name:'恢复默认列顺序',exact:true}).click();
    await main.waitForFunction(()=>[...document.querySelectorAll('#enemy-table th')].map(cell=>cell.dataset.columnKey).join(',')==='row,name,hp,pos,detail');
    result=await preserved();assert.ok(result.row&&result.cell);assert.deepEqual(result.scroll,result.expected);assert.deepEqual(result.widths,result.expectedWidths);
    child.stdin.write('counts\n');const counts=await read();assert.equal(counts.clock,1);assert.equal(counts.modules,1);
    await main.screenshot({path:path.join(directory,'main-after-mini-reset.png')});
    await mini.close();await main.close();assert.deepEqual(errors,[]);
    console.log(JSON.stringify({counts,checks:'mini→main Alt+Arrow/reset immediate; identical rows/cells; fitted width and scroll retained'}));
  }finally{
    await browser?.close();if(child.exitCode===null&&!child.stdin.destroyed)child.stdin.end('close\n');await stopped;
  }
});
