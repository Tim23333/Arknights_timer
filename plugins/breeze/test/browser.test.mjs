import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createServer} from 'node:http';
import {readFile, mkdir} from 'node:fs/promises';
import {createRequire} from 'node:module';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = fileURLToPath(new URL('../',import.meta.url));
const repo = path.resolve(root,'../..');
const requireDesktop = createRequire(path.join(repo,'desktop/package.json'));
const {chromium} = requireDesktop('playwright-core');
const mime = {'.mjs':'text/javascript','.css':'text/css','.json':'application/json','.png':'image/png','.webp':'image/webp','.woff2':'font/woff2','.mp3':'audio/mpeg','.wav':'audio/wav'};

test('browser mounts the mature companion independently, forwards clock samples, and unloads without effects', {timeout:30000}, async () => {
  const server = createServer(async (request,response) => {
    const url = new URL(request.url,'http://localhost');
    if (url.pathname === '/') {
      response.setHeader('Content-Type','text/html');
      return response.end('<!doctype html><html><head></head><body><main id="host"><details id="pet-layout-transfer" hidden><summary>布局</summary></details><span id="sentinel">host remains</span></main></body></html>');
    }
    const relative = url.pathname === '/api/pet/image.png' ? 'resources/breeze.png'
      : url.pathname.startsWith('/api/pet/sound/') ? 'resources/pet/D1.wav'
      : url.pathname.startsWith('/plugins/breeze/') ? decodeURIComponent(url.pathname.slice('/plugins/breeze/'.length)) : '';
    const file = path.resolve(root, relative);
    if (!relative || !file.startsWith(root)) { response.writeHead(404); return response.end(); }
    try {
      const data = await readFile(file);
      response.setHeader('Content-Type',mime[path.extname(file)] ?? 'application/octet-stream');
      response.end(data);
    } catch { response.writeHead(404); response.end(); }
  });
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  const temporary = path.join(repo,'.cache','breeze-plugin-browser');
  await mkdir(temporary,{recursive:true});
  process.env.TEMP = process.env.TMP = process.env.TMPDIR = temporary;
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',headless:true, downloadsPath:temporary,
      env:{...process.env,TEMP:temporary,TMP:temporary}});
    const page = await browser.newPage({viewport:{width:1100,height:760}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror',error => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    await page.evaluate(async () => {
      const originalAdd = EventTarget.prototype.addEventListener;
      const originalRemove = EventTarget.prototype.removeEventListener;
      const effects = window.testEffects = {listeners:[], intervals:new Set(), timeouts:new Set(), frames:new Set()};
      EventTarget.prototype.addEventListener = function(type, handler, options) {
        if (this === window || this === document) {
          const capture = typeof options === 'boolean' ? options : options?.capture ?? false;
          if (!effects.listeners.some(item => item.target === this && item.type === type && item.handler === handler && item.capture === capture))
            effects.listeners.push({target:this,type,handler,capture});
        }
        return originalAdd.call(this,type,handler,options);
      };
      EventTarget.prototype.removeEventListener = function(type, handler, options) {
        const capture = typeof options === 'boolean' ? options : options?.capture ?? false;
        effects.listeners = effects.listeners.filter(item => !(item.target === this && item.type === type && item.handler === handler && item.capture === capture));
        return originalRemove.call(this,type,handler,options);
      };
      for (const [setName, createName, cancelName, once] of [
        ['timeouts','setTimeout','clearTimeout',true],['intervals','setInterval','clearInterval',false],['frames','requestAnimationFrame','cancelAnimationFrame',true],
      ]) {
        const create = window[createName].bind(window), cancel = window[cancelName].bind(window);
        window[createName] = (callback,...args) => {
          const id = create((...values) => { if (once) effects[setName].delete(id); callback(...values); },...args);
          effects[setName].add(id);
          return id;
        };
        window[cancelName] = id => { effects[setName].delete(id); cancel(id); };
      }
      localStorage.setItem('timeline.whale.imported','1');
      window.pluginEvents = [];
      const module = await import('/plugins/breeze/src/index.mjs');
      window.plugin = module.createBreezePlugin({host:{desktop:true,
        layoutTransfer:document.getElementById('pet-layout-transfer'),
        registerResources:catalog => { pluginEvents.push(['resources',catalog.namespace]); return () => pluginEvents.push(['release']); },
        onClockOpen:() => pluginEvents.push(['clock-open']),
        openWorkbench:anchor => pluginEvents.push(['workbench',anchor.className]),
        openBackground:() => pluginEvents.push(['background']),
        versionLabel:() => '微风的工具包 / 3.6.4',
        reportDiagnostic:(event,error) => pluginEvents.push(['diagnostic',event,error?.message]),
        requestJson:async url => {
          pluginEvents.push(['request',url]);
          if (url.endsWith('/roles.json')) return {ok:true,roles:[{id:'default',name:'小微风',builtin:true}]};
          if (url.endsWith('/audio.json')) return {ok:true,groups:[{id:'duck',name:'小黄鸭',press:'',release:''}],fragments:[]};
          if (url.endsWith('/bubble.json')) return {ok:true,config:null};
          if (url.endsWith('/about.json')) return {ok:true,widgetVersion:'0.4.2',timelineVersion:'3.6.4',
            runtime:'fixture',platform:'Windows',storage:'data/art/library.sqlite3'};
          if (url.endsWith('/size.json')) return {scale:1,sound:false,version:'0.4.2',versionLabel:'Timeline'};
          return {ok:true};
        },
      }});
      await plugin.mount();
      plugin.pet.updateClock({source:'',time:'01:23.456',frame:'2345'});
    });
    await page.locator('.dshwv-root').waitFor({state:'visible'});
    await page.locator('.pet-floating-clock strong').filter({hasText:'01:23.456'}).waitFor();
    assert.equal(await page.locator('.pet-floating-clock b').textContent(),'2345');
    assert.equal(await page.locator('.dshwv-root.dshwv-electron').count(),1);
    await page.evaluate(() => document.querySelector('.dshwv-timeline-settings').click());
    assert.equal(await page.evaluate(() => pluginEvents.filter(item => item[0] === 'workbench').length),1);
    await page.evaluate(() => document.querySelector('[aria-label="桌宠设置"]').click());
    const clockToggle = page.getByRole('switch',{name:'显示独立时钟'});
    assert.equal(await clockToggle.isChecked(),true);
    await clockToggle.uncheck();
    await page.locator('.pet-floating-clock').waitFor({state:'hidden'});
    await page.getByRole('button',{name:'关于与自检'}).click();
    const about = page.getByRole('region',{name:'关于与自检'});
    await about.getByRole('button',{name:/自检.*通过/}).waitFor();
    assert.equal(await about.getByRole('link').count(),0);
    assert.equal(await about.getByRole('button',{name:'复制以上全部信息'}).count(),0);
    await page.getByRole('button',{name:'返回桌宠设置'}).click();
    await page.getByRole('button',{name:'自定义',exact:true}).click();
    await page.locator('.dshwv-snapmask[data-state="open"]').waitFor({state:'visible'});
    // This also exercises timers and global listeners created by the full editor runtime.
    await page.evaluate(() => plugin.unmount());
    const released = await page.evaluate(() => ({
      roots:document.querySelectorAll('.dshwv-root,.dshwv-menu,.pet-floating-clock,[data-breeze-plugin="style"]').length,
      owned:[...document.body.children].filter(node => node.id !== 'host').map(node => node.className),
      listeners:testEffects.listeners.map(item => item.type),
      timers:[testEffects.timeouts.size,testEffects.intervals.size,testEffects.frames.size],
      layoutParent:document.querySelector('#pet-layout-transfer').parentNode.id,
      layoutHidden:document.querySelector('#pet-layout-transfer').hidden,
      clockSaved:JSON.parse(localStorage.getItem('timeline.pet.floatingClock')).enabled,
    }));
    assert.deepEqual(released,{roots:0,owned:[],listeners:[],timers:[0,0,0],layoutParent:'host',layoutHidden:true,clockSaved:false});
    await page.evaluate(() => plugin.mount());
    await page.locator('.pet-floating-clock').waitFor({state:'hidden'});
    await page.evaluate(() => document.querySelector('[aria-label="桌宠设置"]').click());
    assert.equal(await clockToggle.isChecked(),false);
    await clockToggle.check();
    await page.evaluate(() => plugin.pet.updateClock({source:'',time:'02:00.000',frame:'3600'}));
    await page.locator('.pet-floating-clock strong').filter({hasText:'02:00.000'}).waitFor();
    await page.evaluate(() => plugin.unmount());
    assert.deepEqual(errors,[]);
    assert.deepEqual(await page.evaluate(() => pluginEvents.filter(item => item[0] === 'diagnostic')),[]);
    assert.equal(await page.evaluate(() => pluginEvents.filter(item => item[0] === 'release').length),2);
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
});

