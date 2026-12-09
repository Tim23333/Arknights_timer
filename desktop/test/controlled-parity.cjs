const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {approveModeSwitch, fixture,open,desktop,python}=require('./harness.cjs');
const {snap}=require('./parity.cjs');
const {evaluate}=require('./evaluate-parity.cjs');
const repository=path.dirname(desktop);
const outputRoot=path.join(repository,'.cache/frontend-unification/controlled-150');
let directory;
const baseline=path.join(repository,'.cache/frontend-unification/baseline-parity');
const original=path.join(desktop,'out/qa/parity');

async function capture(name,kind,rendererRoot){
  const service=await fixture({rendererRoot});let host;
  const errors=[];
  try{
    host=await open(name,service,{width:840,height:660},1.5);
    const page=host.p;
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>{
      let seed=2407;
      Math.random=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/2**32);
    });
    await page.goto(new URL('?preview=1',service.url).href);
    await page.waitForFunction(()=>document.querySelector('#global-frame')?.textContent.includes('120'));
    await page.locator('img.dshwv-img').hover();
    await page.locator('.dshwv-timeline-settings').click();
    await page.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(page, 'garrison');
    await page.locator('#page-garrison.active').waitFor();
    const map=page.locator('#garrison-map-panel');
    if(!await map.evaluate(panel=>panel.open))await map.locator(':scope > summary').click();
    await page.waitForFunction(()=>{
      const root=document.querySelector('#garrison-map').shadowRoot;
      return root?.querySelector('.scene')?.children.length&&[...root.querySelectorAll('link')].every(link=>link.sheet);
    });
    await page.locator('#garrison-analytics > summary').click();
    const matrix=page.locator('#beta-rounds-table-host table tbody tr');
    await matrix.first().waitFor();assert.equal(await matrix.count(),16);
    const boss=page.locator('.beta-round-disclosure[data-round="14"]');
    await boss.click();await page.getByRole('heading',{name:'官方排行'}).waitFor();
    await page.locator('#beta-expanded-round').scrollIntoViewIfNeeded();
    await snap(page,name,'840-150','boss',{directory:path.join(directory,kind)});
    await boss.click();await page.locator('#beta-tab-rounds').click();
    await matrix.first().evaluate(element=>element.scrollIntoView({block:'center',behavior:'instant'}));
    await snap(page,name,'840-150','report',{directory:path.join(directory,kind)});
    assert.deepEqual(errors,[]);
  }finally{await host?.close();await service.close();}
}

(async()=>{
  await fs.mkdir(outputRoot,{recursive:true});
  directory=await fs.mkdtemp(path.join(outputRoot,'run-'));
  const temporary=path.join(directory,'temporary');await fs.mkdir(temporary,{recursive:true});
  process.env.TEMP=process.env.TMP=process.env.TMPDIR=temporary;
  for(const name of ['Chrome','Electron']){
    await capture(name,'before',path.join(repository,'.cache/frontend-unification/baseline-webui'));
    await capture(name,'after',path.join(desktop,'dist/renderer'));
  }
  // Layer the controlled four pairs over the untouched 38 original comparisons.
  // Same-volume hard links preserve the initial evidence without duplicating bytes.
  const combined=path.join(directory,'evaluation'),mapping=[];
  for(const kind of ['baseline','current']){
    const target=path.join(combined,kind);await fs.mkdir(target,{recursive:true});
    for(const name of (await fs.readdir(original)).filter(name=>name.endsWith('.png'))){
      const controlled=/^840-150-(Chrome|Electron)-(boss|report)\.png$/.test(name);
      const source=controlled?path.join(directory,kind==='baseline'?'before':'after',name):path.join(kind==='baseline'?baseline:original,name);
      const destination=path.join(target,name);
      await fs.link(source,destination);
      mapping.push({kind,name,source,controlled});
    }
  }
  await fs.link(path.join(original,'timings.json'),path.join(combined,'current/timings.json'));
  await fs.writeFile(path.join(directory,'evidence-map.json'),JSON.stringify(mapping,null,2));
  const result=await evaluate(path.join(combined,'current'),path.join(combined,'baseline'),python);
  console.log(JSON.stringify({screens:result.comparisons.length,maxChangedFraction:Math.max(...result.comparisons.map(row=>row.fractionChannelDeltaOver24)),controlled:result.comparisons.filter(row=>/^840-150-(Chrome|Electron)-(boss|report)$/.test(row.screen)),results:path.join(combined,'current/results.json')},null,2));
})().catch(error=>{console.error(error);process.exitCode=1;});
