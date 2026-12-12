// Exercise the deployed renderer and the existing import/return-live paths using an isolated backend.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const {chromium} = require('playwright-core');
const {approveModeSwitch, fixture,open:openHost} = require('./harness.cjs');

async function verifyFilterTheme(page) {
  const toolbar = page.locator('#garrison-record > .module-toolbar');
  const filter = toolbar.getByRole('combobox', {name:'操作类型'});
  const palette = await toolbar.evaluate(node => {
    const swatch = node.appendChild(document.createElement('span'));
    const colors = {};
    for (const name of ['control-paper', 'control-hover', 'control-ink', 'muted']) {
      swatch.style.color = 'var(--' + name + ')';
      colors[name] = getComputedStyle(swatch).color;
    }
    swatch.remove();
    return colors;
  });
  const color = (locator, property) => locator.evaluate((node, key) => getComputedStyle(node)[key], property);
  await filter.scrollIntoViewIfNeeded();
  await page.mouse.move(0, 0);
  assert.equal(await color(filter, 'backgroundColor'), palette['control-paper'], 'closed filter uses paper');
  assert.equal(await color(filter, 'color'), palette['control-ink']);
  await filter.hover();
  assert.equal(await color(filter, 'backgroundColor'), palette['control-hover']);
  await page.mouse.move(0, 0);
  await page.locator('#garrison-record > summary').focus();
  await page.keyboard.press('Tab');
  assert.equal(await filter.evaluate(node => node.matches(':focus-visible')), true);
  assert.equal(await color(filter, 'outlineColor'), palette['control-ink']);
  assert.equal(await color(filter, 'outlineStyle'), 'solid');
  await page.keyboard.press('Alt+ArrowDown');
  await page.waitForFunction(() => document.querySelector('#garrison-operation-filter').matches(':open'));
  const options = await filter.locator('option').evaluateAll(nodes => nodes.map(node =>
    ({selected:node.selected, fill:getComputedStyle(node).backgroundColor, text:getComputedStyle(node).color})));
  assert.ok(options.length > 1, 'checks the dynamically added operation categories');
  for (const option of options) {
    assert.equal(option.fill, palette[option.selected ? 'control-hover' : 'control-paper']);
    assert.equal(option.text, palette['control-ink']);
  }
  const disabledOption = filter.locator('option').nth(1);
  await disabledOption.evaluate(node => { node.disabled = true; });
  assert.equal(await color(disabledOption, 'color'), palette.muted);
  assert.equal(await color(disabledOption, 'backgroundColor'), palette['control-paper']);
  await disabledOption.evaluate(node => { node.disabled = false; });
  await page.keyboard.press('Escape');
  await filter.evaluate(node => { node.disabled = true; });
  await filter.hover({force:true});
  assert.equal(await color(filter, 'backgroundColor'), palette['control-paper']);
  assert.equal(await color(filter, 'color'), palette.muted);
  await filter.evaluate(node => { node.disabled = false; });
}

async function run() {
  const service = await fixture();
  let browser, electron;
  try {
    let page;
    if (process.env.BREEZE_TEST_HOST === 'Electron') {
      electron = await openHost('Electron',service,{width:1280,height:800},1);
      page = electron.p;
    } else {
      browser = await chromium.launch({channel:'chrome', headless:true});
      page = await browser.newPage();
      await page.goto(service.url);
    }
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.locator('img.dshwv-img').hover();
    await page.locator('.dshwv-timeline-settings').click();
    await page.locator('#pet-menu [data-page=garrison]').click();
    await approveModeSwitch(page, 'garrison');
    const open = async id => {
      const section = page.locator(id);
      if (!await section.evaluate(n => n.open)) await section.locator(':scope > summary').click();
    };
    await open('#garrison-analytics');
    await open('#garrison-record');
    await verifyFilterTheme(page);
    const report = {captureSessionId:'example',players:{1:'本席'},rounds:{2:{phase:'prep'},3:{phase:'prep'}},
      capture:{round:3,self:1,stageId:'act3autochess_m01',modeId:'mode_multi_normal'},
      records:[{id:'a',round:2,seat:1,phase:3,category:'商店',type:'商店购买',name:'折光'},
        {id:'b',round:3,seat:1,phase:3,category:'合成',type:'卡牌三连合成',name:'折光',material:'chess_char_2_01_a',count:3}]};
    const input = page.locator('#beta-report-input');
    const host = page.locator('#garrison-operation-rounds');
    const upload = data => input.setInputFiles({name:'test.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(data))});
    await upload(report);
    await host.getByText('卡牌三连合成',{exact:true}).waitFor();
    assert.match(await host.innerText(),/× 3/);
    await page.locator('#garrison-operation-filter').selectOption('商店');
    await host.getByText('商店购买',{exact:true}).waitFor();
    assert.equal(await host.locator('details').count(),1);
    const legacy = {...report,records:undefined,shopHistory:{schema:1,rows:[
      {kind:'paid',round:3,seat:1,seq:7,goodsType:0,phase:3,items:[]},
      {kind:'free',round:3,seat:2,seq:2,goodsType:0,phase:3,items:[]},
      {kind:'baseline',round:3,seat:1,seq:1,goodsType:0,phase:3,items:[]},
    ]}};
    await upload(legacy);
    await host.getByText('付费刷新',{exact:true}).waitFor();
    assert.doesNotMatch(await host.innerText(),/免费刷新|首次观测/);
    if (process.argv[2]) {
      const file = path.resolve(process.argv[2]);
      const {legacyOperations} = await import('../src/renderer/features/garrison/operationLog.mjs');
      const rows = legacyOperations(JSON.parse(await fs.readFile(file,'utf8')));
      const rounds = [...new Set(rows.map(row => row.round))];
      assert.ok(rounds.length,'Expected an archive with verified local refreshes');
      await input.setInputFiles(file);
      await host.getByText(rows.find(row => row.round === Math.max(...rounds)).change,{exact:true}).first().waitFor();
      assert.equal(await host.locator('details').count(),rounds.length);
      console.log('Verified offline archive rows:',rows.length,'in',rounds.length,'rounds');
    }
    await page.locator('#beta-report-live').click();
    await host.getByText('暂无符合条件的本席操作。').waitFor();
    assert.deepEqual(errors,[]);
    console.log('Local operation log import, round groups, filters, legacy history and return-live passed.');
  } finally {
    await electron?.close();
    await browser?.close();
    await service.close();
  }
}
run().catch(error => {console.error(error); process.exitCode = 1;});
