// Real production workbench and mini pages share one offline backend and prefs.
const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const readline=require('node:readline');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright-core');
const {createScratch}=require('./scratch.cjs');

async function lampFrame(cell, reference, phase) {
  await cell.evaluate((node, {reference, phase}) => {
    const table = node.closest('table');
    table.toggleAttribute('data-grouped-lamps', !reference);
    table.parentElement.querySelector(':scope > .table-lamp-overlay').style.visibility = reference ? 'hidden' : '';
    for (const motion of document.getAnimations()) {
      if (motion.animationName !== 'attribute-lamp-pulse') continue;
      motion.pause();
      motion.currentTime = phase * motion.effect.getTiming().duration;
    }
  }, {reference, phase});
  return cell.screenshot({animations:'allow'});
}

function pixelDifference(page, reference, grouped) {
  return page.evaluate(async ([reference, grouped]) => {
    const pixels = async bytes => {
      const bitmap = await createImageBitmap(new Blob([new Uint8Array(bytes)], {type:'image/png'}));
      const context = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d');
      context.drawImage(bitmap, 0, 0);
      return {data:context.getImageData(0, 0, bitmap.width, bitmap.height).data,width:bitmap.width};
    };
    const [first,second] = await Promise.all([pixels(reference),pixels(grouped)]);
    const {data:a,width} = first;
    const {data:b} = second;
    if (a.length !== b.length) return {changed:-1, peak:-1};
    let changed = 0, peak = 0;
    for (let index = 0; index < a.length; index += 4) {
      const difference = Math.max(Math.abs(a[index] - b[index]), Math.abs(a[index+1] - b[index+1]), Math.abs(a[index+2] - b[index+2]));
      if (difference > 2) changed++;
      peak = Math.max(peak, difference);
    }
    function lamp(data) {
      let x = 0, y = 0, intensity = 0, strongest = 0, color;
      for (let index = 0; index < data.length; index += 4) {
        const green = data[index+1] - Math.max(data[index], data[index+2]);
        if (green < 25) continue;
        const pixel = index / 4;
        x += green * (pixel % width);
        y += green * Math.floor(pixel / width);
        intensity += green;
        if (green > strongest) {
          strongest = green;
          color = Array.from(data.slice(index, index + 3));
        }
      }
      return {x:x / intensity, y:y / intensity, intensity, color};
    }
    return {changed, peak, original:lamp(a), grouped:lamp(b)};
  }, [Array.from(reference), Array.from(grouped)]);
}

test('positions follow decimal settings and fitted or dragged widths survive column moves',{timeout:40000},async t=>{
  const {directory,remove}=await createScratch('column-sync-');
  t.after(remove);
  process.env.TEMP=process.env.TMP=process.env.TMPDIR=directory;
  const child=spawn(process.env.BREEZE_PYTHON||'python',[path.join(__dirname,'column-sync-replay.py')],{stdio:['pipe','pipe','inherit'],env:{...process.env,PYTHONIOENCODING:'utf-8'}});
  const stopped=new Promise((resolve,reject)=>{child.once('close',resolve);child.once('error',reject);});
  const lines=readline.createInterface({input:child.stdout})[Symbol.asyncIterator]();
  const read=async()=>{const value=await lines.next();assert.ok(!value.done);return JSON.parse(value.value);};
  let browser;
  try{
    const {url}=await Promise.race([read(),stopped.then(code=>{throw Error('Offline backend exited: '+code);})]);
    browser=await chromium.launch({channel:'chrome',headless:true,downloadsPath:directory,env:{...process.env}});
    // Keep decorative animation callbacks out of the data-mutation assertion.
    const context=await browser.newContext({viewport:{width:1280,height:860},reducedMotion:'reduce'}),errors=[];
    const main=await context.newPage();main.setDefaultTimeout(7000);main.on('pageerror',error=>errors.push(error.message));
    await main.goto(url);
    const globalSummary=main.locator('#overview-global > summary');
    const realPlayTime=main.locator('#overview-global #global-real-time');
    await globalSummary.click();
    await realPlayTime.filter({hasText:'00:25.00'}).waitFor();
    await globalSummary.click();
    await main.locator('#overview-enemies > summary').click();
    await main.waitForFunction(()=>document.querySelector('#enemy-table tbody tr td')?.textContent==='1').catch(async error=>{
      console.log(JSON.stringify({errors,table:await main.locator('#enemy-table').innerHTML(),text:(await main.locator('body').innerText()).slice(-1800)}));throw error;
    });
    const enemyTable=main.locator('#enemy-table');
    const pendingName=/待出场样例/;
    assert.doesNotMatch(await enemyTable.textContent(),pendingName);
    async function checkPrecision(kind, initial, places, expected){
      const cell=main.locator(`#${kind}-table td[data-column-key=pos]`).first();
      assert.equal(await cell.textContent(),initial);
      assert.ok(await cell.evaluate(node=>node.scrollWidth<=node.clientWidth));
      await main.locator(`[data-action=${kind}-precision]`).click();
      const input=main.locator('#drawer-body input[type=number]');
      await input.fill(String(places));await input.press('Tab');
      await main.waitForFunction(({kind,expected})=>document.querySelector(`#${kind}-table td[data-column-key=pos]`)?.textContent===expected,{kind,expected});
      assert.ok((await cell.getAttribute('title')).startsWith(expected));
      await main.locator('#overlay .close-button').click();
    }
    await checkPrecision('enemy','(0.13, 0.00)',3,'(0.125, 0.000)');
    await main.locator('#overview-characters > summary').click();
    await checkPrecision('character','(1.00, 2.00)',0,'(1, 2)');
    await main.emulateMedia({reducedMotion:'no-preference'});
    for (const kind of ['enemy', 'character']) {
      const position = main.locator(`#${kind}-table td[data-column-key=pos]`).first();
      await position.scrollIntoViewIfNeeded();
      await main.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await position.evaluate(node => {
        const lamp = getComputedStyle(node, '::before');
        const groups = node.closest('table').parentElement.querySelectorAll('.table-lamp-group');
        return {state:node.dataset.attributeState, original:lamp.visibility, groups:Array.from(groups, group => {
          const style = getComputedStyle(group);
          return [group.dataset.attributeState, style.getPropertyValue('--lamp-color').trim(),
            style.animationName, style.animationDuration, style.animationTimingFunction];
        })};
      }), {state:'live', original:'hidden', groups:[
        ['live','#16ee71','attribute-lamp-pulse','2.6s','ease-in-out'],
        ['held','#ffcf00','attribute-lamp-pulse','2.1s','ease-in-out'],
        ['error','#ff314a','attribute-lamp-pulse','1.6s','ease-in-out'],
      ]});
      const frames = [];
      for (const phase of [0, .5]) {
        const reference = await lampFrame(position, true, phase);
        const grouped = await lampFrame(position, false, phase);
        const differences = await pixelDifference(main, reference, grouped);
        const {original, grouped:current} = differences;
        assert.ok(differences.changed >= 0 && differences.changed < 80, `${kind} phase ${phase}: ${JSON.stringify(differences)}`);
        assert.ok(Math.hypot(original.x - current.x, original.y - current.y) < .25, `${kind} lamp position`);
        assert.ok(original.color.every((channel, index) => Math.abs(channel - current.color[index]) <= 3), `${kind} lamp color`);
        assert.ok(Math.abs(original.intensity - current.intensity) / original.intensity < .15, `${kind} lamp glow`);
        frames.push(grouped);
      }
      assert.ok((await pixelDifference(main, ...frames)).changed > 0, `${kind} lamp still pulses`);
    }
    await main.emulateMedia({reducedMotion:'reduce'});
    const widths=()=>main.locator('#enemy-table colgroup col').evaluateAll(cols=>cols.map(col=>parseFloat(col.style.width)));
    const beforeFit=await widths();
    await main.locator('#enemy-table th[data-column-key=hp] .column-fit-handle').dblclick();
    const beforeDrag=await widths();
    assert.notEqual(beforeDrag[2],beforeFit[2]);
    const handle=main.locator('#enemy-table th[data-column-key=pos] .column-fit-handle');
    await handle.scrollIntoViewIfNeeded();
    const {x,y,width,height}=await handle.boundingBox();
    await main.mouse.move(x+width/2,y+height/2);await main.mouse.down();
    await main.mouse.move(x+width/2+57,y+height/2,{steps:5});await main.mouse.up();
    const afterDrag=await widths();
    assert.deepEqual(afterDrag,beforeDrag.map((width,index)=>index===3?width+57:width));
    const horizontalViewport = enemyTable.locator('xpath=..');
    await horizontalViewport.evaluate(scroll => {
      scroll.style.width = '340px';
      scroll.scrollLeft = 0;
    });
    const scrollingHandle = enemyTable.locator('th[data-column-key=name] .column-fit-handle');
    const scrollingBox = await scrollingHandle.boundingBox();
    const scrollingX = scrollingBox.x + scrollingBox.width / 2;
    const scrollingY = scrollingBox.y + scrollingBox.height / 2;
    await main.mouse.move(scrollingX, scrollingY);
    await main.mouse.down();
    child.stdin.write('frame 100 current\n');
    assert.equal((await read()).frame, 100);
    await main.waitForFunction(() => document.querySelector('#enemy-table td[data-column-key=hp]').textContent === '100/200');
    const horizontalChange = await horizontalViewport.evaluate(scroll => {
      scroll.scrollLeft = 60;
      return scroll.scrollLeft;
    });
    assert.equal(horizontalChange, 60);
    await main.mouse.move(scrollingX + 15, scrollingY);
    await main.mouse.up();
    const afterHorizontalDrag = await widths();
    assert.deepEqual(afterHorizontalDrag, afterDrag.map((width,index) => index === 1 ? width + 75 : width));

    await horizontalViewport.evaluate(scroll => { scroll.scrollLeft = scroll.scrollWidth; });
    const finalHandle = enemyTable.locator('th[data-column-key=detail] .column-fit-handle');
    const finalBox = await finalHandle.boundingBox();
    const finalX = finalBox.x + finalBox.width / 2;
    const finalY = finalBox.y + finalBox.height / 2;
    assert.ok(await finalHandle.evaluate((node, {x, y}) => document.elementFromPoint(x, y) === node,
      {x:finalX, y:finalY}));
    await main.mouse.move(finalX, finalY);
    await main.mouse.down();
    await main.mouse.move(finalX - 16, finalY, {steps:4});
    await main.mouse.up();
    const afterFinalDrag = await widths();
    assert.deepEqual(afterFinalDrag, afterHorizontalDrag.map((width,index) => index === 4 ? width - 16 : width));
    const minimumBox = await finalHandle.boundingBox();
    const minimumX = minimumBox.x + minimumBox.width / 2;
    const minimumY = minimumBox.y + minimumBox.height / 2;
    await main.mouse.move(minimumX, minimumY);
    await main.mouse.down();
    await main.mouse.move(minimumX - 35, minimumY);
    assert.equal((await widths())[4], 36);
    await main.mouse.move(minimumX - 28, minimumY);
    await main.mouse.up();
    const afterMinimumDrag = await widths();
    assert.deepEqual(afterMinimumDrag, afterFinalDrag.map((width,index) => index === 4 ? 43 : width));

    const pinnedHeader = enemyTable.locator('th[data-column-key=row]');
    await pinnedHeader.evaluate(node => { node.style.insetInlineStart = '0px'; node.style.zIndex = '4'; });
    await horizontalViewport.evaluate(scroll => { scroll.scrollLeft = 45; });
    const pinnedHandle = pinnedHeader.locator('.column-fit-handle');
    const pinnedBox = await pinnedHandle.boundingBox();
    const pinnedX = pinnedBox.x + pinnedBox.width / 2;
    const pinnedY = pinnedBox.y + pinnedBox.height / 2;
    await main.mouse.move(pinnedX, pinnedY);
    await main.mouse.down();
    await horizontalViewport.evaluate(scroll => { scroll.scrollLeft = 85; });
    await main.mouse.move(pinnedX + 18, pinnedY);
    await main.mouse.up();
    assert.deepEqual(await widths(), afterMinimumDrag.map((width,index) => index === 0 ? width + 18 : width));
    assert.ok(await pinnedHandle.evaluate(node => node === document.activeElement));
    await main.keyboard.press('ArrowLeft');
    assert.deepEqual(await widths(), afterMinimumDrag.map((width,index) => index === 0 ? width + 10 : width));
    await pinnedHeader.evaluate(node => { node.style.insetInlineStart = ''; node.style.zIndex = ''; });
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
    child.stdin.write('counts\n');const counts=await read();assert.equal(counts.clock,1);assert.equal(counts.modules,1);assert.equal(counts['enemy-fast'],1);
    await main.bringToFront();
    await main.locator('.top-settings').click();
    const draft=main.locator('#toast-info-time');
    await draft.fill('4321');
    await main.evaluate(()=>{
      window.staticMutations=[];
      const observer=new MutationObserver(records=>window.staticMutations.push(...records.map(record=>{
        const target=record.target.nodeType===Node.ELEMENT_NODE?record.target:record.target.parentElement;
        return [record.type,target?.id||target?.className||target?.nodeName,record.attributeName];
      })));
      for(const selector of ['.topbar','.overview-heading','#overview-global > summary','#module-characters','#settings-general']){
        observer.observe(document.querySelector(selector),{attributes:true,childList:true,characterData:true,subtree:true});
      }
    });
    const publish=async(frame,state='current')=>{
      child.stdin.write(`frame ${frame} ${state}\n`);
      assert.equal((await read()).frame,frame);
      await main.waitForFunction(value=>document.getElementById('global-frame').textContent===`逻辑帧 ${value}`,frame);
      assert.equal(await realPlayTime.textContent(),`00:${(frame / 4).toFixed(2)}`);
    };
    for (const frame of [101,102,103]) {
      await publish(frame, frame % 2 ? 'with-plan' : 'current');
      await main.waitForFunction(value=>document.querySelector('#enemy-table td[data-column-key=hp]').textContent===`${value}/200`,frame);
      assert.doesNotMatch(await enemyTable.textContent(),pendingName);
    }
    await main.waitForFunction(()=>parseFloat(document.getElementById('enemy-refresh-rate').textContent)>0);
    assert.equal(await main.locator('#enemy-read-failure').isVisible(),false);
    assert.doesNotMatch(await main.locator('#enemy-meta').textContent(),/本次读取成功/);
    await publish(104,'failed');
    await main.locator('#enemy-read-failure').waitFor({state:'visible'});
    await publish(105);
    await main.locator('#enemy-read-failure').waitFor({state:'hidden'});
    await main.waitForFunction(()=>document.querySelector('#enemy-table td[data-column-key=hp]').textContent==='105/200');
    result=await preserved();
    assert.ok(result.row&&result.cell);assert.deepEqual(result.scroll,result.expected);assert.deepEqual(result.widths,result.expectedWidths);
    assert.deepEqual(await main.evaluate(()=>({mutations:window.staticMutations,
      navigations:performance.getEntriesByType('navigation').length,focus:document.activeElement.id})),
    {mutations:[],navigations:1,focus:'toast-info-time'});
    assert.equal(await draft.inputValue(),'4321');
    await main.locator('#settings-dialog .close-button').click();
    await mini.bringToFront();
    await mini.waitForFunction(()=>document.querySelector('#enemy-mini-table td[data-column-key=hp]').textContent==='105/200');
    assert.doesNotMatch(await mini.locator('#enemy-mini-table').textContent(),pendingName);
    await main.bringToFront();
    await publish(106,'spawned');
    await enemyTable.getByText(pendingName).waitFor({state:'visible'});
    await mini.bringToFront();
    await mini.locator('#enemy-mini-table tr[data-enemy-id=pc-enemy-31]').getByText(pendingName).waitFor({state:'visible'});
    await main.bringToFront();
    child.stdin.write('fast\n');assert.equal((await read()).fast,108);
    await main.waitForFunction(()=>document.querySelector('#enemy-table td[data-column-key=hp]').textContent==='108');
    assert.equal(await main.locator('#enemy-meta [aria-label="来源帧"]').textContent(),'108');
    assert.equal(await enemyTable.getByText(pendingName).count(),0);
    child.stdin.write('clock-unavailable\n');
    await main.waitForFunction(()=>document.getElementById('global-real-time').textContent==='—');
    await main.screenshot({path:path.join(directory,'main-after-mini-reset.png')});
    await mini.close();await main.close();assert.deepEqual(errors,[]);
    console.log(JSON.stringify({counts,checks:'coordinate precision, width and order; live PC updates retain rows and scroll; scheduler rows stay out of main/mini until a real entity spawns'}));
  }finally{
    await browser?.close();if(child.exitCode===null&&!child.stdin.destroyed)child.stdin.end('close\n');await stopped;
  }
});
