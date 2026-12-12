// Usage: node test/portable.cjs path/to/release.zip
// Stage both launches outside the real installation and never reuse a user profile.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs/promises');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');
const { _electron: electron } = require('playwright-core');

async function unusedPort() {
  const socket = net.createServer();
  await new Promise((resolve, reject) => {
    socket.once('error', reject);
    socket.listen(0, '127.0.0.1', resolve);
  });
  const {port} = socket.address();
  await new Promise(resolve => socket.close(resolve));
  return String(port);
}

async function waitForStop(origin) {
  for (let i = 0; i < 100; i++) {
    try { await fetch(origin + '/api/health', {signal: AbortSignal.timeout(500)}); }
    catch { return; }
    await delay(100);
  }
  assert.fail('Owned packaged backend still running after closing the desktop window');
}

async function checkContentBounds(app, page) {
  const records = [];
  for (const state of ['initial', 'smaller', 'larger', 'maximized', 'restored']) {
    await app.evaluate(({BrowserWindow}, state) => {
      const window = BrowserWindow.getAllWindows()[0];
      if (state === 'smaller') window.setContentSize(893, 557);
      if (state === 'larger') window.setContentSize(1247, 753);
      if (state === 'maximized') window.maximize();
      if (state === 'restored') window.unmaximize();
    }, state);
    let measurement;
    for (let attempt = 0; attempt < 40; attempt++) {
      const native = await app.evaluate(({BrowserWindow}) => {
        const win = BrowserWindow.getAllWindows()[0];
        return {bounds:win.getContentSize(), maximized:win.isMaximized()};
      });
      const dom = await page.evaluate(() => {
        const layer = getComputedStyle(document.body, '::before');
        return {viewport:[innerWidth, innerHeight],
          wallpaper:[parseFloat(layer.width), parseFloat(layer.height)],
          right:!!document.elementFromPoint(innerWidth - 1, innerHeight / 2),
          bottom:!!document.elementFromPoint(innerWidth / 2, innerHeight - 1)};
      });
      measurement = {state, ...native, ...dom};
      const reached = (state !== 'maximized' || native.maximized) && (state !== 'restored' || !native.maximized);
      const fits = arr => arr.every((n,i) => Math.abs(n-native.bounds[i]) <= 1);
      if (reached && fits(dom.viewport) && fits(dom.wallpaper) && dom.right && dom.bottom) break;
      if (attempt === 39) assert.fail('Window not filled: ' + JSON.stringify(measurement));
      await delay(50);
    }
    records.push(measurement);
  }
  return records;
}

async function verify(zip) {
  const root = await fs.realpath(os.tmpdir());
  const staged = await fs.mkdtemp(path.join(root, '微风 离线验收-'));
  const port = await unusedPort();
  const origin = 'http://127.0.0.1:' + port;
  const result = {startupMs: [], windows: [], editorResources: [], sidecarStopped: false};
  let app;
  try {
    execFileSync('tar.exe', ['-xf', path.resolve(zip), '-C', staged], {windowsHide: true});
    const executable = path.join(staged, '微风的工具包.exe');
    await fs.access(executable);
    const temporary = path.join(staged, 'temp');
    await fs.mkdir(temporary);
    const adbStub = path.join(staged, 'offline-adb-fixture');
    await fs.writeFile(adbStub, '');
    await fs.writeFile(path.join(staged, 'enemy_adb_config.json'), JSON.stringify({adb_path:adbStub, adb_serial:''}));
    await fs.writeFile(path.join(staged, 'custom_options.json'), JSON.stringify({
      capture_engines:{general_default:false,garrison_default:false,protocol_default:false},
      auto_addressing:{enabled:false}, auto_detect_stage_change:{enabled:false}, websocket_api:{enabled:false},
    }));
    const environment = {...process.env, BREEZE_PORT:port, BREEZE_BACKEND_URL:'',
      BREEZE_PYTHON:path.join(staged, 'no-system-python.exe'),
      BREEZE_SETTINGS_FILE:path.join(staged, 'preferences.ini'), BREEZE_DATA_ROOT:path.join(staged, 'data'),
      TEMP:temporary, TMP:temporary, TMPDIR:temporary};
    for (const key of ['AK_PROCESS_NAME','AK_TIME_ADDRESS','BREEZE_RESOURCE_ROOT','AK_TEST_BUILD','TIMELINE_PROFILE_READS']) delete environment[key];
    for (const first of [true, false]) {
      const started = performance.now();
      app = await electron.launch({executablePath: executable, args: [], timeout: 45000,
        env:environment});
      const page = await app.firstWindow({timeout: 60000});
      await page.waitForURL(origin + '/');
      await page.locator('.dshwv-img').first().waitFor({state: 'visible'});
      result.startupMs.push(Math.round(performance.now() - started));
      assert.equal(await page.title(), '微风的工具包');
      const version = await app.evaluate(({app}) => app.getVersion());
      assert.equal(await page.locator('.top-brand').innerText(), '');
      const announcement = page.getByRole('dialog',{name:'公告',exact:true});
      if (first) {
        await announcement.getByText('本次更新',{exact:true}).first().waitFor();
        await announcement.getByRole('checkbox',{name:'下次更新前不再提示本次公告'}).check();
        await announcement.getByRole('button',{name:'确定',exact:true}).click();
      }
      await announcement.waitFor({state:'hidden'});
      await page.getByRole('button',{name:'设置',exact:true}).click();
      await page.getByRole('region',{name:'版本信息'})
        .getByText('v' + version.replace(/^v/i,''),{exact:true}).waitFor();
      await page.getByRole('button',{name:'关闭运行设置'}).click();
      await page.getByRole('dialog',{name:'运行设置'}).waitFor({state:'hidden'});
      const chrome = await page.evaluate(() => {
        const caption = document.querySelector('.workbench-caption');
        const controls = navigator.windowControlsOverlay.getTitlebarAreaRect();
        const bounds = caption.getBoundingClientRect();
        return {title:caption.textContent, top:bounds.top, height:bounds.height, overlayHeight:controls.height};
      });
      assert.equal(chrome.title, '微风的工具包');
      assert.equal(chrome.top, 0);
      assert.ok(chrome.height > 0 && chrome.height === chrome.overlayHeight);
      const profile = await app.evaluate(({app}) => [app.isPackaged, app.getPath('userData')]);
      assert.deepEqual(profile, [true, path.join(staged, 'data', 'desktop-profile')]);
      assert.equal(await page.evaluate(() => typeof window.require), 'undefined');
      assert.match(await page.evaluate(() => navigator.userAgent), /^[\x20-\x7e]+$/);
      const health = await page.evaluate(async () => (await fetch('/api/health')).json());
      assert.ok(health.sessionId);
      const options = await page.evaluate(async () => (await fetch('/api/state')).json());
      for (const engine of ['general','garrison','protocol']) {
        assert.equal(options.captureEngines[engine + '_default'], false);
        assert.equal(options.captureEngines[engine + '_enabled'], false);
      }
      if (first) {
        result.viewportChecks = await checkContentBounds(app, page);
        await page.evaluate(() => localStorage.setItem('timeline.pet.floatingClock',
          JSON.stringify({enabled:true, width:240, x:25, y:50})));
        const opened = app.waitForEvent('window', {timeout:10000});
        await page.locator('[data-action="timeline"]').click();
        const editor = await opened;
        await editor.waitForURL(origin + '/timeline-tool/');
        await editor.locator('#app > *').first().waitFor({state:'visible'});
        result.editorResources = await editor.evaluate(() => [...document.styleSheets].map(sheet => sheet.href).filter(Boolean));
        assert.ok(result.editorResources.some(url => url.startsWith(origin + '/assets/')));
        result.windows = await Promise.all(app.windows().map(win => win.title()));
        await editor.close();
      } else {
        const clock = page.locator('#pet-floating-clock');
        await clock.waitFor({state:'visible'});
        const bounds = await clock.boundingBox();
        assert.ok(Math.abs(bounds.width-240) <= 1);
        assert.ok(Math.abs(bounds.x-25) <= 1 && Math.abs(bounds.y-50) <= 1);
      }
      await app.close();
      app = undefined;
      await waitForStop(origin);
    }
    result.sidecarStopped = true;
    const directory = path.join(__dirname, '..', 'out', 'qa');
    await fs.mkdir(directory, {recursive:true});
    await fs.writeFile(path.join(directory, 'portable.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result));
  } finally {
    if (app) await app.close();
    const actual = await fs.realpath(staged);
    if (path.dirname(actual) === root && path.basename(actual).startsWith('微风 离线验收-')) {
      await fs.rm(actual, {recursive:true, force:true, maxRetries:6, retryDelay:500});
    }
  }
}
if (!process.argv[2]) throw Error('Supply the path to the freshly built Windows ZIP.');
verify(process.argv[2]).catch(error => {console.error(error); process.exitCode = 1;});
