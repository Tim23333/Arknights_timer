const assert = require('node:assert/strict');
const {readFile} = require('node:fs/promises');
const path = require('node:path');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

const riskNotice = '微风的工具包的众多功能的实现方式为纯读内存,不涉及注入修改,用户使用时需要自行承担风险,因不当使用导致的任何问题,微风的工具包官方概不负责.';

test('announcements preserve Markdown and adapt the chapter controls to the window', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome', headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:1100,height:800}});
  await page.emulateMedia({reducedMotion:'no-preference'});
  page.setDefaultTimeout(3500);
  const packagedNotes = await readFile(path.resolve(__dirname, `../../docs/RELEASE_NOTES_v${require('../package.json').version}.md`), 'utf8');
  let markdown = packagedNotes;
  await page.route('**/api/docs/announcements', route => route.fulfill({json:{markdown}}));
  await page.goto(service.url);

  const open = page.getByRole('button', {name:'公告', exact:true});
  const dialog = page.getByRole('dialog', {name:'公告', exact:true});
  const reader = dialog.getByRole('region', {name:'公告正文'});
  const nav = dialog.getByRole('navigation', {name:'公告目录'});
  const actions = dialog.locator('.announcement-actions');
  const ticker = dialog.getByRole('complementary',{name:'使用风险提示'});
  const track = ticker.locator('.announcement-ticker-track');
  assert.equal(await page.locator('.content .announcement-ticker').count(),0);
  assert.equal(await page.locator('#announcement-ticker').isVisible(),false);
  async function holdButton(button) {
    await button.hover();
    await page.mouse.down();
    assert.equal(await button.evaluate(element => element.matches(':active')),true);
  }
  async function checkActionLayout() {
    assert.ok(await actions.evaluate(group => {
      const reading = group.previousElementSibling.getBoundingClientRect();
      const label = group.querySelector('label').getBoundingClientRect();
      const close = group.querySelector('button').getBoundingClientRect();
      return Math.round(close.height) >= 44 && Math.round(label.height) >= 44
        && label.top >= reading.bottom - .5 && close.top >= reading.bottom - .5
        && label.left >= reading.left - .5 && close.right <= reading.right + .5
        && Math.abs((label.left + close.right) - (reading.left + reading.right)) <= 2;
    }));
  }
  await holdButton(open);
  await page.waitForFunction(() => {
    const style = getComputedStyle(document.querySelector('[data-action="announcements"]'));
    return new DOMMatrix(style.transform).a < .98;
  });
  await page.mouse.up();
  await reader.waitFor();
  await ticker.waitFor();
  assert.equal(await track.locator('span').first().textContent(),riskNotice);
  assert.equal(await track.locator('span').last().getAttribute('aria-hidden'),'true');
  assert.equal(await ticker.getByRole('button').count(),0);
  await page.waitForFunction(() => document.querySelector('.announcement-ticker-track').getAnimations()[0]?.playState === 'running');
  assert.equal(await track.evaluate(element => {
    const effect = element.getAnimations()[0].effect;
    const [first,repeat] = element.children;
    const period = repeat.getBoundingClientRect().left - first.getBoundingClientRect().left;
    return Math.abs(period / effect.getTiming().duration * 1000 - 52) < .1 &&
      effect.getTiming().iterations === Infinity;
  }),true);
  const ink = track.locator('span').first();
  assert.equal(await ink.evaluate(element => {
    const style = getComputedStyle(element);
    return style.backgroundClip.split(',').every(layer => layer.trim() === 'text') && style.backgroundImage.match(/linear-gradient/g)?.length === 2 &&
      element.getAnimations().some(animation => animation.animationName === 'announcement-ticker-ink');
  }),true);
  await ticker.locator('.announcement-ticker-viewport').hover();
  assert.equal(await track.evaluate(element => element.getAnimations()[0].playState),'paused');
  assert.equal(await ink.evaluate(element => getComputedStyle(element).animationPlayState),'paused');
  await page.mouse.move(1,1);
  await page.waitForFunction(() => document.querySelector('.announcement-ticker-track').getAnimations()[0]?.playState === 'running');
  await page.emulateMedia({reducedMotion:'reduce'});
  await dialog.locator('#announcement-ticker[data-static]').waitFor();
  assert.equal(await track.evaluate(element => getComputedStyle(element).transform),'none');
  assert.equal(await track.evaluate(element => getComputedStyle(element).whiteSpace),'normal');
  assert.equal(await track.locator('span').last().isVisible(),false);
  assert.equal(await ink.evaluate(element => element.getAnimations().length),0);
  await page.emulateMedia({reducedMotion:'no-preference'});
  await dialog.locator('#announcement-ticker:not([data-static])').waitFor();
  assert.ok(await ticker.evaluate(banner => {
    const header = banner.parentElement;
    const title = header.querySelector('h2').getBoundingClientRect();
    const close = header.querySelector('.close-button').getBoundingClientRect();
    const edge = header.nextElementSibling.querySelector('.announcement-main').getBoundingClientRect();
    const box = banner.getBoundingClientRect();
    return Math.abs(box.x - edge.x) <= 2 && box.left > title.right && box.right < close.left &&
      box.top >= header.getBoundingClientRect().top && box.bottom <= header.getBoundingClientRect().bottom;
  }));
  await page.setViewportSize({width:375,height:560});
  assert.ok(await ticker.evaluate(banner => {
    const box = banner.getBoundingClientRect();
    const close = banner.parentElement.querySelector('.close-button').getBoundingClientRect();
    return box.width > 0 && box.right < close.left && close.right <= innerWidth;
  }));
  await page.emulateMedia({reducedMotion:'reduce'});
  await dialog.locator('#announcement-ticker[data-static]').waitFor();
  assert.equal(await track.evaluate(element => getComputedStyle(element).whiteSpace),'normal');
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.setViewportSize({width:1100,height:800});
  await checkActionLayout();
  const skip = actions.getByRole('checkbox',{name:'下次更新前不再提示本次公告'});
  await skip.press('Space');
  assert.equal(await skip.isChecked(),true);
  assert.ok(await skip.evaluate(element => {
    const mark = getComputedStyle(element,'::before');
    const transform = new DOMMatrix(mark.transform);
    return mark.visibility === 'visible' && transform.b > .7 && Math.abs(transform.e) < 1;
  }));
  await skip.press('Space');
  assert.equal(await skip.isChecked(),false);
  assert.deepEqual(await nav.getByRole('button').allTextContents(), [
    '本次更新', '历史更新', '现行更新方式', '长期公告', '友情链接',
  ]);
  assert.match(await reader.textContent(),/卫戍「安全模式」需要安装 Npcap/);
  assert.equal(await reader.getByRole('link',{name:'Npcap 官方下载页'}).getAttribute('href'),'https://npcap.com/#download');
  await nav.getByRole('button', {name:'历史更新', exact:true}).click();
  assert.match(await reader.textContent(), /v4\.0\.0.*PC 客户端/);
  await nav.getByRole('button', {name:'现行更新方式', exact:true}).click();
  assert.equal(await reader.getByRole('link', {name:'GitHub 开源库'}).getAttribute('href'),
    'https://github.com/Tim23333/Arknights_timer/releases');
  assert.match(await reader.textContent(), /QQ 群提供打包好的安装包/);
  await nav.getByRole('button', {name:'长期公告', exact:true}).click();
  assert.deepEqual(await reader.locator('p').allTextContents(), [
    '请勿在 森空岛 及 明日方舟/鹰角网络在 B 站、微博等平台的官方动态 下讨论 微风的工具包 相关内容。',
    '禁止将内鬼消息发送至任何 微风的工具包 群。',
    riskNotice,
  ]);
  const emphasis = reader.locator('strong');
  assert.deepEqual(await emphasis.allTextContents(), ['官方动态', '禁止','自行承担风险','概不负责']);
  assert.equal(await emphasis.evaluateAll(words =>
    words.every(word => getComputedStyle(word).backgroundImage.startsWith('linear-gradient')
      && getComputedStyle(word).fontWeight === '900'
      && parseFloat(getComputedStyle(word).fontSize) > parseFloat(getComputedStyle(word.parentElement).fontSize))), true);
  await nav.getByRole('button', {name:'友情链接', exact:true}).click();
  assert.deepEqual(await reader.getByRole('link').evaluateAll(links => links.map(link => ({
    name:link.textContent, href:link.getAttribute('href'), target:link.target, rel:link.rel,
  }))), [
    {name:'ArkLoop_T', href:'https://github.com/Tim23333/ArkLoop_T', target:'_blank', rel:'noopener noreferrer'},
    {name:'阿洁的旅行工具箱', href:'https://github.com/ganhong1/JaeTravelToolbox', target:'_blank', rel:'noopener noreferrer'},
  ]);
  assert.deepEqual(await reader.locator('p').allTextContents(), [
    '支持作战操作录制、时间轴编辑与精确帧回放的《明日方舟》攻略工具。',
    '集中管理《明日方舟》常用网站与本地工具，提供分类搜索和快捷启动的桌面工具箱。',
  ]);
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  assert.equal(await open.evaluate(element => element === document.activeElement), true);
  await page.waitForFunction(() => {
    const ticker = document.querySelector('#announcement-ticker');
    return ticker.hidden && ticker.getAnimations({subtree:true}).length === 0;
  });

  markdown = ['# 公告总标题', '这段是导语', '## 第一节', '### 小标题', '```md',
    '## 代码示例', '```', ...Array(80).fill('用于检查滚动的正文'), '## 第二节', '第二节正文'].join('\n');
  await open.click();
  await nav.getByRole('button', {name:'第一节', exact:true}).waitFor();
  await ticker.waitFor({state:'hidden'});
  assert.deepEqual(await nav.getByRole('button').allTextContents(), ['第一节', '第二节']);
  const qrCode = dialog.getByRole('img', {name:/Ark_Tools 交流群/});
  await qrCode.waitFor();
  await page.waitForFunction(() => {
    const image = document.querySelector('.announcement-art-slot img');
    return image.naturalWidth === 310 && image.naturalHeight === 392;
  });
  assert.equal(await qrCode.evaluate(image => getComputedStyle(image.parentElement).borderTopWidth), '0px');
  assert.ok((await qrCode.boundingBox()).y > (await nav.boundingBox()).y);
  assert.equal(await nav.getByRole('button', {name:'第一节'}).getAttribute('aria-current'), 'true');
  assert.match(await reader.textContent(), /这段是导语/);
  await reader.locator('.announcement-reader-end').waitFor({state:'attached'});
  await page.waitForFunction(() => document.querySelector('#announcement-reader').hasAttribute('data-more'));
  await reader.evaluate(element => { element.scrollTop = element.scrollHeight; });
  assert.ok(await reader.evaluate(element => element.scrollTop > 0));
  await page.waitForFunction(() => !document.querySelector('#announcement-reader').hasAttribute('data-more'));
  await nav.getByRole('button', {name:'第二节'}).click();
  assert.equal(await reader.evaluate(element => element.scrollTop), 0);
  assert.match(await reader.textContent(), /第二节正文/);
  assert.doesNotMatch(await reader.textContent(), /这段是导语/);

  await page.setViewportSize({width:375,height:560});
  const picker = dialog.getByRole('combobox', {name:'公告目录'});
  await picker.waitFor();
  await checkActionLayout();
  assert.equal(await nav.isVisible(), false);
  assert.equal(await picker.inputValue(), '1');
  await picker.selectOption('0');
  assert.match(await reader.textContent(), /小标题/);
  await dialog.getByRole('button', {name:'关闭公告'}).click();
  await dialog.waitFor({state:'hidden'});

  markdown = '# 单篇公告\n只有正文。';
  await open.click();
  await reader.getByRole('heading', {name:'单篇公告', exact:true}).waitFor();
  assert.match(await reader.textContent(), /只有正文/);
  assert.equal(await picker.isVisible(), false);
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});

  markdown = ' ';
  await open.click();
  await reader.getByText('暂无公告。', {exact:true}).waitFor();
  assert.equal(await reader.textContent(), '暂无公告。');
  assert.equal(await picker.isVisible(), false);
  await page.emulateMedia({reducedMotion:'reduce'});
  const confirm = actions.getByRole('button',{name:'确定',exact:true});
  await holdButton(confirm);
  assert.equal(await confirm.evaluate(element => getComputedStyle(element).transform),'none');
  await page.mouse.up();
  await dialog.waitFor({state:'hidden'});
});

test('startup dismissal survives edits in the same release and expires on the next version', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  const url = service.url;
  let source = '## 本次更新\n第一版', version = '4.0.0', zoom = 100;
  let rejectZoom = false;
  await page.exposeFunction('readFixtureAnnouncement', () => source);
  await page.exposeFunction('readFixtureVersion', () => ({version}));
  await page.exposeFunction('changeFixtureZoom', percent => {
    if (percent !== undefined && rejectZoom) throw new Error('fixture rejected zoom');
    if (percent !== undefined) zoom = percent;
    return zoom;
  });
  await page.addInitScript(() => {
    sessionStorage.removeItem('breeze.announcement.startup-handled');
    window.breezeDesktop = {
      dataTools: type => type === 'notes' ? window.readFixtureAnnouncement() : window.readFixtureVersion(),
      workbenchZoom: percent => window.changeFixtureZoom(percent),
    };
  });
  const dialog = page.getByRole('dialog',{name:'公告',exact:true});
  const open = page.getByRole('button',{name:'公告',exact:true});
  const close = dialog.getByRole('button',{name:'确定',exact:true});
  const skip = dialog.getByRole('checkbox',{name:'下次更新前不再提示本次公告'});
  await page.goto(url);
  await dialog.getByText('第一版').waitFor();
  await skip.check();
  await close.click();
  source = '## 本次更新\n同版本修订';
  await page.reload();
  await open.click();
  assert.equal(await skip.isChecked(),true);
  await dialog.getByText('同版本修订').waitFor();
  await close.click();
  source = '## 本次更新\n第二版';
  version = '4.0.1';
  await page.reload();
  await dialog.getByText('第二版').waitFor();
  assert.equal(await skip.isChecked(),false);
  await close.click();
  await page.getByRole('button',{name:'设置',exact:true}).click();
  const runtime = page.locator('#settings-other');
  assert.equal(await runtime.getByText('启动时显示公告',{exact:true}).count(),0);
  const slider = runtime.getByRole('slider',{name:'前端元素缩放比'});
  assert.equal(await slider.inputValue(),'100');
  await slider.press('ArrowRight');
  assert.equal(await slider.getAttribute('aria-valuetext'),'105%');
  await page.waitForFunction(() => window.changeFixtureZoom().then(value => value === 105));
  rejectZoom = true;
  await slider.press('ArrowRight');
  await page.getByText('前端元素缩放比未能保存，请重试。',{exact:true}).waitFor();
  assert.equal(await slider.inputValue(),'105');
  rejectZoom = false;
  assert.equal(await runtime.locator('#workbench-zoom-setting').evaluate(row =>
    row.previousElementSibling.textContent.includes('自动寻址')),true);
  await page.reload();
  await dialog.getByText('第二版').waitFor();
  await close.click();
  await page.getByRole('button',{name:'设置',exact:true}).click();
  assert.equal(await slider.inputValue(),'105');

  let startup = false;
  await page.route('**/api/ui/workbench-toggles', async route => {
    if (route.request().method() === 'POST') startup = route.request().postDataJSON().values.showStartupAnnouncement;
    await route.fulfill({json:{showStartupAnnouncement:startup}});
  });
  version = '4.1.0';
  const migration = page.waitForResponse(response => response.url().endsWith('/api/ui/workbench-toggles') &&
    response.request().method() === 'POST' && response.ok());
  await page.reload();
  await migration;
  await page.waitForFunction(() => localStorage.getItem('breeze.announcement.dismissed-release') === 'version:4.1.0');
  await open.click();
  assert.equal(await skip.isChecked(),true);
  assert.equal(startup,true);
  await close.click();
  version = '4.2.0';
  await page.reload();
  await dialog.getByText('第二版').waitFor();
  assert.equal(await skip.isChecked(),false);

  // A stale server preference after a failed/unsaved migration must not hide a new release.
  startup = false;
  version = '4.3.0';
  await page.reload();
  await dialog.getByText('第二版').waitFor();
  assert.equal(await skip.isChecked(),false);
});
