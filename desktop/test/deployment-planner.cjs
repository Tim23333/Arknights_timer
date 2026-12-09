const assert = require('node:assert/strict');
const {readFile} = require('node:fs/promises');
const {createServer} = require('node:net');
const path = require('node:path');
const {test} = require('node:test');
const {_electron:electron} = require('playwright-core');
const {createScratch} = require('./scratch.cjs');

async function getPort() {
  const listener = createServer();
  await new Promise((resolve,reject) => listener.once('error',reject).listen(0,'127.0.0.1',resolve));
  const port = listener.address().port;
  await new Promise((resolve,reject) => listener.close(error => error ? reject(error) : resolve()));
  return port;
}

test('offline deployment opens real boards, places and restores operators, and renders route tools',
  {timeout:110000}, async t => {
    const {directory:dir,remove} = await createScratch('deployment-');
    t.after(remove);
    const port = await getPort();
    const origin = `http://127.0.0.1:${port}`;
    const desktop = path.resolve(__dirname,'..');
    const app = await electron.launch({cwd:desktop,args:[desktop,`--user-data-dir=${path.join(dir,'profile')}`],
      env:{...process.env,BREEZE_BACKEND_URL:'',BREEZE_PORT:String(port),BREEZE_PORTABLE_ROOT:dir,
        BREEZE_DATA_ROOT:path.join(dir,'data'),BREEZE_SETTINGS_FILE:path.join(dir,'settings.ini')}});
    try {
      const page = await app.firstWindow();
      const errors = [], external = [];
      page.on('pageerror',error => errors.push(error.message));
      await page.route('**/*',route => {
        const url = new URL(route.request().url());
        if (/^https?:$/.test(url.protocol) && url.origin !== origin) {external.push(url.href);return route.abort();}
        return route.continue();
      });
      await page.setViewportSize({width:1440,height:1000});
      async function openPlanner() {
        await page.goto(`${origin}/?view=roguelike`,{waitUntil:'domcontentloaded'});
        await page.locator('#overview-global').evaluate(node => {node.open = true;});
        await page.locator('#global-map-panel').evaluate(node => {node.open = true;});
        const planner = page.locator('#deployment-planner');
        await planner.waitFor();
        return planner;
      }

      let planner = await openPlanner();
      let field = selector => planner.locator(`[data-deploy-${selector}]`);
      async function selectLevel(value) {
        await field('stage').fill(value);
        await field('stage').press('Enter');
        await page.waitForFunction(() => document.querySelector('[data-deploy-status]').textContent.includes('离线部署预设'));
      }
      const start = Date.now();
      let stageRequests = 0;
      page.on('request', request => {
        if (new URL(request.url()).pathname === '/api/deployment/stage') stageRequests++;
      });
      await field('stage').fill('dingqiankun');
      const suggested = planner.getByRole('listbox',{name:'匹配的部署关卡'});
      const dropdown = planner.getByRole('button',{name:'部署关卡列表'});
      await suggested.getByRole('option',{name:/定乾坤/}).first().waitFor();
      assert.ok(await dropdown.evaluate(button => {
        const buttonBox = button.getBoundingClientRect();
        const frame = button.parentElement.getBoundingClientRect();
        const input = button.previousElementSibling.getBoundingClientRect();
        return Math.abs(buttonBox.width - buttonBox.height) < 1 && buttonBox.left >= input.right &&
          buttonBox.right < frame.right && buttonBox.top > frame.top && buttonBox.bottom < frame.bottom;
      }));
      await dropdown.click();
      await suggested.waitFor({state:'hidden'});
      await dropdown.click();
      assert.ok(await suggested.getByRole('option').count() <= 12);
      assert.equal(await field('stage').inputValue(),'dingqiankun');
      await field('stage').press('ArrowDown');
      await field('stage').press('Enter');
      assert.equal(await field('stage').inputValue(),'dingqiankun');
      assert.equal(stageRequests,0,'highlighting a pinyin suggestion must not confirm it with Enter');
      await selectLevel('ro5_b_10');
      const stageLoadMs = Date.now() - start;
      assert.match(await field('stage').inputValue(),/定乾坤/);
      const map = field('board');
      assert.equal(await map.locator('[data-cell]').count(),117);
      const diagnostics = page.waitForRequest(req => req.url().endsWith('/api/diagnostics/event') &&
        req.method() === 'POST' && req.postDataJSON().event === 'ui.action_failed');
      await field('file').setInputFiles({name:'bad.json',mimeType:'application/json',buffer:Buffer.from('{}')});
      await diagnostics;
      await page.getByText('布置导入失败',{exact:true}).waitFor();
      assert.equal(await map.locator('[data-cell]').count(),117);
      assert.equal(await map.locator('[data-cell="2:2"]').getAttribute('data-key'),'tile_wall');
      await field('search').fill('nts');
      await planner.getByRole('button',{name:'加入编队 · 能天使'}).waitFor();
      await field('search').fill('Exusiai');
      await planner.getByRole('button',{name:'加入编队 · 能天使'}).click();
      await planner.getByRole('button',{name:'能天使 · 过载模式'}).click();
      const squadAngel = field('squad').getByRole('button',{name:'能天使',exact:true});
      await squadAngel.click();
      assert.equal(await squadAngel.getAttribute('aria-pressed'),'true');
      const selectedFill = await squadAngel.evaluate(node => getComputedStyle(node).backgroundColor);
      assert.equal(selectedFill,'rgb(129, 62, 75)');
      const skill = planner.getByRole('button',{name:'能天使 · 过载模式'});
      assert.equal(await skill.evaluate(node => getComputedStyle(node).backgroundColor),selectedFill);
      await squadAngel.press('Escape');
      assert.equal(await squadAngel.getAttribute('aria-pressed'),'false');
      await squadAngel.hover();
      assert.notEqual(await squadAngel.evaluate(node => getComputedStyle(node).backgroundColor),selectedFill);
      await squadAngel.click();
      await map.locator('[data-cell="2:4"]').press('Enter');
      assert.match(await field('status').textContent(),/不可部署/);
      assert.equal(await map.locator('[data-cell="2:4"] .live-unit').count(),0);
      await map.locator('[data-cell="2:2"]').click();
      await planner.getByRole('button',{name:'朝右',exact:true}).click();
      const angel = map.locator('[data-cell="2:2"] .live-unit');
      assert.match(await angel.getAttribute('title'),/能天使 · 右/);
      assert.equal(await field('status').textContent(),'');
      const shownRange = () => map.locator('[data-kind="skill"]').evaluateAll(nodes =>
        nodes.map(node => node.closest('[data-cell]').dataset.cell).sort());
      const rightRange = await shownRange();
      assert.ok(rightRange.length >= 4,'部署后应直接显示技能范围');
      await angel.click();
      assert.equal(await squadAngel.getAttribute('aria-pressed'),'true');
      await squadAngel.click();
      assert.equal(await squadAngel.getAttribute('aria-pressed'),'false');
      await squadAngel.click();
      const rangeMode = planner.getByRole('button',{name:'切换技能范围'});
      assert.equal(await rangeMode.getAttribute('aria-pressed'),'true');
      await rangeMode.click();
      assert.ok(await map.locator('[data-kind="normal"]').count() > 0);
      await rangeMode.click();
      assert.deepEqual(await shownRange(),rightRange);
      await planner.getByRole('button',{name:'调整朝向'}).click();
      await page.keyboard.press('ArrowUp');
      assert.match(await angel.getAttribute('title'),/能天使 · 上/);
      const upRange = await shownRange();
      assert.notDeepEqual(upRange,rightRange);
      await field('undo').click();
      assert.match(await angel.getAttribute('title'),/能天使 · 右/);
      assert.deepEqual(await shownRange(),rightRange);
      await field('redo').click();
      assert.match(await angel.getAttribute('title'),/能天使 · 上/);

      await field('search').fill('麦哲伦');
      await planner.getByRole('button',{name:'加入编队 · 麦哲伦'}).click();
      const magallan = field('squad').getByRole('button',{name:'麦哲伦',exact:true});
      const highland = map.locator('[data-cell="2:3"]');
      await magallan.dragTo(highland);
      await planner.getByRole('button',{name:'朝右',exact:true}).click();
      await field('squad').getByRole('button',{name:/龙腾\.F/}).click();
      await map.locator('[data-cell="2:5"]').press('Enter');
      await planner.getByRole('button',{name:'朝下',exact:true}).click();
      assert.match(await map.locator('[data-cell="2:5"] .live-unit').getAttribute('title'),/龙腾\.F · 下/);

      assert.equal(await field('routes').getAttribute('open'),null);
      assert.equal(await field('route-mode').inputValue(),'off');
      await map.locator('.viewport').hover();
      await page.mouse.wheel(0,120);
      await page.waitForFunction(() => document.querySelector('[data-deploy-route-index]').value.startsWith('2/'),
        null,{timeout:3000});
      await map.locator('.preview-route[data-route-playing]').waitFor();
      assert.equal(await field('routes').getAttribute('open'),null);
      await page.mouse.wheel(0,-120);
      await page.waitForFunction(() => document.querySelector('[data-deploy-route-index]').value.startsWith('1/'),
        null,{timeout:3000});
      await field('routes').locator('summary').click();
      await field('route-mode').selectOption('single');
      const focused = map.locator('.preview-route.route-focused');
      assert.equal(await focused.getAttribute('data-motion'),'ground');
      await field('replay').click();
      await map.locator('.preview-route[data-route-playing]').waitFor();
      await map.locator('.preview-route[data-route-playing]').waitFor({state:'detached'});
      const completeLine = await focused.locator('.route-line').getAttribute('d');
      assert.match(completeLine,/^M .* L /);
      assert.equal(await focused.locator('.route-leading').getAttribute('d'),'');
      await page.emulateMedia({reducedMotion:'reduce'});
      await field('replay').click();
      assert.equal(await focused.getAttribute('data-route-playing'),null);
      assert.equal(await focused.locator('.route-line').getAttribute('d'),completeLine);
      await page.emulateMedia({reducedMotion:'no-preference'});
      await field('next').click();
      assert.match(await field('route-index').textContent(),/^2\//);
      await field('heat').check();
      assert.ok(await map.locator('[data-kind="heat"]').count() > 0);
      await field('log').locator('summary').click();
      assert.match(await field('events').textContent(),/部署 · 能天使 · C3/);
      await field('heat').uncheck();
      await field('search').clear();
      await field('routes').locator('summary').click();
      const viewportShot = path.join(dir,'定乾坤-部署预设.png');
      await planner.evaluate(node => node.scrollIntoView({block:'center'}));
      await page.screenshot({path:viewportShot,animations:'disabled'});
      const level = 'obt/roguelike/ro5/level_rogue5_b-10';
      const deadline = Date.now() + 15000;
      let durable;
      do {
        durable = await page.evaluate(async () => {
          const response = await fetch('/api/workspaces/deployment',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({op:'read'})});
          return response.json();
        });
        if (durable.data?.plans[level + ':normal']?.placements.length === 3) break;
        await new Promise(resolve => setTimeout(resolve,120));
      } while (Date.now() < deadline);
      const plan = durable.data;
      assert.equal(plan?.plans[level + ':normal']?.placements.length,3,
        durable.error || (await field('status').textContent()) || '部署草稿未写入');
      const exported = path.join(dir,'定乾坤.json');
      await app.evaluate(({BrowserWindow}, filename) => {
        const session = BrowserWindow.getAllWindows()[0].webContents.session;
        session.once('will-download', (_, item) => item.setSavePath(filename));
      },exported);
      await field('export').click();
      await page.waitForFunction(() => document.querySelector('[data-deploy-status]').textContent === '已导出布置',
        null,{timeout:45000});
      let downloaded;
      // The first export preserves its pinned resources before writing the plan.
      for (let attempt = 0; attempt < 60; attempt++) {
        try {downloaded = JSON.parse(await readFile(exported,'utf8'));break;}
        catch (error) {
          if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error;
          await new Promise(resolve => setTimeout(resolve,50));
        }
      }
      assert.ok(downloaded?.snapshotId, 'the exported plan carries its resource snapshot');
      assert.deepEqual(downloaded.plan,plan.plans[level + ':normal']);
      await field('clear').click();
      assert.equal(await map.locator('[data-cell="2:2"] .live-unit').count(),0);
      await field('file').setInputFiles(exported);
      await angel.waitFor();
      await selectLevel('main_00-01');
      assert.match(await field('stage').inputValue(),/坍塌/);
      assert.equal(await map.locator('.live-unit[aria-label^="能天使"]').count(),0);
      await selectLevel('ro5_b_10');
      await angel.waitFor();
      planner = await openPlanner();
      await selectLevel('ro5_b_10');
      await field('board').locator('[data-cell="2:2"] .live-unit').waitFor();
      const archiveStatus = await page.evaluate(async () => (await fetch('/resources/simulator/deployment.zip')).status);
      assert.equal(archiveStatus,404);
      await page.setViewportSize({width:880,height:900});
      assert.ok(await planner.evaluate(node => node.scrollWidth - node.clientWidth <= 2));
      assert.deepEqual(errors,[]);
      assert.deepEqual(external,[]);
      console.log(JSON.stringify({stageLoadMs,viewportShot}));
    } finally {
      await app.close();
    }
  });
