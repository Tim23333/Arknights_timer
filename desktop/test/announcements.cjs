const assert = require('node:assert/strict');
const {readFile} = require('node:fs/promises');
const path = require('node:path');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');

test('announcements preserve Markdown and adapt the chapter controls to the window', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome', headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:1100,height:800}});
  await page.emulateMedia({reducedMotion:'no-preference'});
  page.setDefaultTimeout(3500);
  const packagedNotes = await readFile(path.resolve(__dirname, '../../docs/RELEASE_NOTES_v4.0.0.md'), 'utf8');
  let markdown = packagedNotes;
  await page.route('**/api/docs/announcements', route => route.fulfill({json:{markdown}}));
  await page.goto(service.url);

  const open = page.getByRole('button', {name:'公告', exact:true});
  const dialog = page.getByRole('dialog', {name:'公告', exact:true});
  const reader = dialog.getByRole('region', {name:'公告正文'});
  const nav = dialog.getByRole('navigation', {name:'公告目录'});
  const actions = dialog.locator('.announcement-actions');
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
  await checkActionLayout();
  const skip = actions.getByRole('checkbox',{name:'不再提示本次公告'});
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
  await nav.getByRole('button', {name:'历史更新', exact:true}).click();
  assert.equal(await reader.textContent(), '历史更新');
  await nav.getByRole('button', {name:'现行更新方式', exact:true}).click();
  assert.equal(await reader.getByRole('link', {name:'GitHub 开源库'}).getAttribute('href'),
    'https://github.com/Tim23333/Arknights_timer/releases');
  assert.match(await reader.textContent(), /QQ 群提供打包好的安装包/);
  await nav.getByRole('button', {name:'长期公告', exact:true}).click();
  assert.deepEqual(await reader.locator('p').allTextContents(), [
    '请勿在 森空岛 及 明日方舟/鹰角网络在 B 站、微博等平台的官方动态 下讨论 微风的工具包 相关内容。',
    '禁止将内鬼消息发送至任何 微风的工具包 群。',
  ]);
  const emphasis = reader.locator('strong');
  assert.deepEqual(await emphasis.allTextContents(), ['官方动态', '禁止']);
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

  markdown = ['# 公告总标题', '这段是导语', '## 第一节', '### 小标题', '```md',
    '## 代码示例', '```', ...Array(80).fill('用于检查滚动的正文'), '## 第二节', '第二节正文'].join('\n');
  await open.click();
  await nav.getByRole('button', {name:'第一节', exact:true}).waitFor();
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

test('startup distinguishes dismissing one announcement from disabling all announcements', async t => {
  const service = await fixture();
  t.after(() => service.close());
  const browser = await chromium.launch({channel:'chrome',headless:true});
  t.after(() => browser.close());
  const page = await browser.newPage();
  const url = service.url;
  let source = '## 本次更新\n第一版';
  await page.exposeFunction('readFixtureAnnouncement', () => source);
  await page.addInitScript(() => {
    sessionStorage.removeItem('breeze.announcement.startup-handled');
    window.breezeDesktop = {dataTools: type => type === 'notes' ? window.readFixtureAnnouncement() : Promise.resolve({})};
  });
  const dialog = page.getByRole('dialog',{name:'公告',exact:true});
  const open = page.getByRole('button',{name:'公告',exact:true});
  const close = dialog.getByRole('button',{name:'确定',exact:true});
  const skip = dialog.getByRole('checkbox',{name:'不再提示本次公告'});
  await page.goto(url);
  await dialog.getByText('第一版').waitFor();
  await skip.check();
  await close.click();
  await page.reload();
  await open.click();
  assert.equal(await skip.isChecked(),true);
  await close.click();
  source = '## 本次更新\n第二版';
  await page.reload();
  await dialog.getByText('第二版').waitFor();
  assert.equal(await skip.isChecked(),false);
  await close.click();
  await page.getByRole('button',{name:'设置',exact:true}).click();
  const startup = page.getByRole('switch',{name:'启动时显示公告'});
  const saved = page.waitForResponse(response => response.url().endsWith('/api/ui/workbench-toggles') &&
    response.request().method() === 'POST' && response.ok());
  await startup.uncheck();
  await saved;
  await page.reload();
  await open.click();
  await dialog.getByText('第二版').waitFor();
});
