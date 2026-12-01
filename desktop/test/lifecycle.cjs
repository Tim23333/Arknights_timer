// Run after the desktop TypeScript build. All servers, profiles and dialogs are test-owned.
// BREEZE_LIFECYCLE_ELECTRON can point to an alternate unpacked Electron development binary.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const {once} = require('node:events');
const execFile = require('node:util').promisify(require('node:child_process').execFile);
const test = require('node:test');
const { _electron } = require('playwright-core');

const desktop = path.resolve(__dirname, '..');
const hostEntry = path.join(desktop, 'dist', 'main', 'main.js');
const health = {status: 'ok', subsystems: {}, logFormat: 'jsonl', sessionId: 'lifecycle-test'};

async function serve(port = 0, fixtureExit) {
  const events = [];
  const server = http.createServer(async (request, response) => {
    if (fixtureExit && request.url === '/fixture-finish') {
      response.end('finished', fixtureExit);
    } else if (request.url === '/api/health') {
      response.writeHead(200, {'Content-Type': 'application/json'});
      response.end(JSON.stringify(health));
    } else if (request.url === '/api/diagnostics/event' && request.method === 'POST') {
      let payload = '';
      for await (const part of request) payload += part;
      events.push(JSON.parse(payload));
      response.writeHead(200, {'Content-Type':'application/json'});
      response.end('{"ok":true}');
    } else {
      response.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
      response.end('<!doctype html><title>Lifecycle fixture</title><a href="/logs.html" target="_blank">Logs</a>');
    }
  });
  server.listen(port, '127.0.0.1');
  await once(server, 'listening');
  return {origin: 'http://127.0.0.1:' + server.address().port, events, close: async () => {
    const done = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await done;
  }};
}

// The host drives this stand-in through the same private readiness file and stdin as the Python sidecar.
async function fixtureBackend() {
  const port = Number(process.argv[process.argv.indexOf('--webui-port') + 1]);
  const httpService = await serve(port, () => process.exit(0));
  const ready = process.env.BREEZE_DESKTOP_READY_FILE;
  const record = JSON.stringify({url: httpService.origin, pid: process.pid});
  await fs.writeFile(process.env.BREEZE_TEST_CHILD, record);
  await fs.writeFile(ready + '.tmp', record);
  await fs.rename(ready + '.tmp', ready);
  let commands = '';
  process.stdin.setEncoding('utf8');
  for await (const chunk of process.stdin) commands += chunk;
  await fs.writeFile(process.env.BREEZE_TEST_QUIT, commands);
  await httpService.close();
}
exports.fixtureBackend = fixtureBackend;

async function setup(context) {
  await fs.access(hostEntry);
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-lifecycle-'));
  context.after(() => fs.rm(dir, {recursive: true, force: true, maxRetries: 5, retryDelay: 200}));
  const fakeDesktop = path.join(dir, 'desktop');
  await fs.mkdir(fakeDesktop);
  await fs.mkdir(path.join(dir, 'backend'));
  await fs.writeFile(path.join(dir, 'backend', 'run.py'),
    'require(' + JSON.stringify(__filename) + ').fixtureBackend().catch(error => {console.error(error); process.exitCode = 1});');

  // Expose only the picker invocation in every test window to exercise the main sender check.
  // Production only installs its preload in the workbench.
  const probe = path.join(dir, 'picker-probe.cjs');
  await fs.writeFile(probe, "const {contextBridge,ipcRenderer}=require('electron');contextBridge.exposeInMainWorld('pickerProbe',()=>ipcRenderer.invoke('breeze:pick-adb'));");
  const errors = path.join(dir, 'errors.txt');
  const entry = path.join(dir, 'entry.cjs');
  await fs.writeFile(entry, [
    "const {app,dialog,session}=require('electron');",
    'app.setAppPath(' + JSON.stringify(fakeDesktop) + ');',
    'dialog.showErrorBox=(title,msg)=>require("node:fs").appendFileSync(' + JSON.stringify(errors) + ',title+" "+msg+"\\n");',
    'app.whenReady().then(()=>session.defaultSession.registerPreloadScript({type:"frame",filePath:' + JSON.stringify(probe) + '}));',
    'require(' + JSON.stringify(hostEntry) + ');',
  ].join('\n'));
  const childFile = path.join(dir, 'child.json');
  const quitFile = path.join(dir, 'quit.txt');
  async function launch(origin, attach) {
    const env = {...process.env, BREEZE_PYTHON: process.execPath,
      TIMELINE_LOG_DIR:path.join(dir, 'logs'), BREEZE_DATA_ROOT:path.join(dir, 'data'),
      BREEZE_PORT: new URL(origin).port, BREEZE_TEST_CHILD: childFile, BREEZE_TEST_QUIT: quitFile};
    if (attach) env.BREEZE_BACKEND_URL = origin;
    else delete env.BREEZE_BACKEND_URL;
    const app = await _electron.launch({executablePath: process.env.BREEZE_LIFECYCLE_ELECTRON || require('electron'),
      args: ['--user-data-dir=' + path.join(dir, 'profile'), entry], env, timeout: 20000});
    try {
      const page = await app.firstWindow({timeout: 15000});
      await page.waitForURL(origin + '/');
      return {app, page};
    } catch (error) {
      const reason = await fs.readFile(errors, 'utf8').catch(() => '');
      await app.close();
      if (reason) throw new Error('测试宿主启动失败：' + reason.trim(), {cause:error});
      throw error;
    }
  }
  async function launchFailure(origin) {
    await execFile(process.env.BREEZE_LIFECYCLE_ELECTRON || require('electron'),
      ['--user-data-dir=' + path.join(dir, 'profile'), entry], {
        windowsHide:true, timeout:15000, env:{...process.env, BREEZE_BACKEND_URL:'',
          BREEZE_PORT:new URL(origin).port, BREEZE_DATA_ROOT:path.join(dir, 'data'), TIMELINE_LOG_DIR:path.join(dir, 'logs')},
      });
  }
  const secondInstance = origin => execFile(process.env.BREEZE_LIFECYCLE_ELECTRON || require('electron'),
    ['--user-data-dir=' + path.join(dir, 'profile'), entry],
    {windowsHide:true, timeout:10000, env:{...process.env, BREEZE_BACKEND_URL:origin}});
  return {launch, launchFailure, secondInstance, errors, childFile, quitFile, logDir:path.join(dir, 'logs')};
}

async function freeOrigin() {
  const service = await serve();
  await service.close();
  return service.origin;
}

if (require.main === module) {
  test('occupied startup port writes a host session before a sidecar exists', async context => {
    const {launchFailure, errors, logDir} = await setup(context);
    const service = await serve();
    try {
      await launchFailure(service.origin);
      const [file] = await fs.readdir(logDir);
      const record = JSON.parse(await fs.readFile(path.join(logDir, file), 'utf8'));
      assert.equal(record.evt, 'desktop.start');
      assert.equal(record.code, 'UI.DESKTOP_BACKEND_FAILED');
      assert.equal(record.ctx.systemCode, 'EADDRINUSE');
      assert.ok((await fs.readFile(errors, 'utf8')).includes(path.join(logDir, file)));
      assert.equal(service.events.length, 0);
    } finally { await service.close(); }
  });

  test('attached service survives exit, log role cannot invoke the native picker', async context => {
    const {launch} = await setup(context);
    const service = await serve();
    try {
      const {app, page} = await launch(service.origin, true);
      try {
        await app.evaluate(({dialog}) => {
          const replies = [{canceled:false,filePaths:['C:/integration/adb.exe']},{canceled:true,filePaths:[]}];
          dialog.showOpenDialog = async () => replies.shift();
        });
        assert.equal(await page.evaluate(() => window.breezeDesktop.pickAdbExecutable()), 'C:/integration/adb.exe');
        assert.equal(await page.evaluate(() => window.breezeDesktop.pickAdbExecutable()), null);
        assert.equal(service.events.length, 0);
        await app.evaluate(({dialog}) => {
          dialog.showOpenDialog = async () => { throw new Error('picker unavailable'); };
        });
        await assert.rejects(page.evaluate(() => window.breezeDesktop.pickAdbExecutable()), /picker unavailable/);
        assert.equal(service.events.length, 1);
        assert.equal(service.events[0].action, 'pick-adb');
        assert.equal(service.events[0].code, 'UI.DESKTOP_WINDOW_FAILED');
        assert.match(service.events[0].stack, /windows\.js:\d+:\d+/);
        const logOpened = app.waitForEvent('window', {timeout:5000});
        await page.getByText('Logs').click();
        const logs = await logOpened;
        await logs.waitForURL(service.origin + '/logs.html');
        assert.equal(await logs.evaluate(() => typeof window.breezeDesktop), 'undefined');
        await assert.rejects(logs.evaluate(() => window.pickerProbe()), /此窗口不能选择 ADB/);
        await page.evaluate(() => window.open('/?view=logs', '_blank', 'noopener'));
        await page.waitForFunction(() => document.readyState === 'complete');
        assert.equal(app.windows().length, 2);
      } finally { await app.close(); }
      assert.deepEqual(await (await fetch(service.origin + '/api/health')).json(), health);
    } finally { await service.close(); }
  });

  test('a second launch restores the running main window without starting another sidecar', async context => {
    const {launch, secondInstance} = await setup(context);
    const origin = await freeOrigin();
    const {app} = await launch(origin, false);
    try {
      // Count host-side events rather than relying on foreground-focus timing in Windows CI.
      await app.evaluate(({app,BrowserWindow}) => {
        globalThis.secondLaunches = 0;
        app.on('second-instance', () => globalThis.secondLaunches++);
        BrowserWindow.getAllWindows()[0].hide();
      });
      await secondInstance(origin);
      const observed = await app.evaluate(({BrowserWindow}) => ({
        launches:globalThis.secondLaunches, visible:BrowserWindow.getAllWindows()[0].isVisible(),
        count:BrowserWindow.getAllWindows().length,
      }));
      assert.deepEqual(observed, {launches:1, visible:true, count:1});
    } finally { await app.close(); }
  });

  test('owned service exits on session end, same-origin layout survives a relaunch', async context => {
    const {launch, quitFile} = await setup(context);
    const origin = await freeOrigin();
    const first = await launch(origin, false);
    try {
      await first.page.evaluate(() => localStorage.setItem('lifecycle-layout', 'expanded'));
      const closed = first.app.waitForEvent('close', {timeout:15000});
      await first.app.evaluate(({BrowserWindow}) => {
        BrowserWindow.getAllWindows()[0].emit('session-end', {reasons:['shutdown']});
      });
      await closed;
    } finally { await first.app.close(); }
    assert.equal(await fs.readFile(quitFile, 'utf8'), 'quit\n');
    await assert.rejects(fetch(origin + '/api/health', {signal:AbortSignal.timeout(1500)}));
    const second = await launch(origin, false);
    try {
      assert.equal(await second.page.evaluate(() => localStorage.getItem('lifecycle-layout')), 'expanded');
    } finally { await second.app.close(); }
  });

  for (const mode of ['killed', 'exit-zero']) test('host reports unrequested sidecar exit: ' + mode, async context => {
    const {launch, errors, childFile, logDir} = await setup(context);
    const origin = await freeOrigin();
    const {app} = await launch(origin, false);
    try {
      const record = JSON.parse(await fs.readFile(childFile, 'utf8'));
      assert.equal(record.url, origin);
      const closed = app.waitForEvent('close', {timeout:15000});
      if (mode === 'killed') process.kill(record.pid);
      else await fetch(origin + '/fixture-finish');
      await closed;
      const message = await fs.readFile(errors, 'utf8');
      assert.match(message, /本地服务意外退出/);
      const [file] = await fs.readdir(logDir);
      assert.ok(message.includes(path.join(logDir, file)));
      const diagnostic = JSON.parse(await fs.readFile(path.join(logDir, file), 'utf8'));
      assert.equal(diagnostic.code, 'UI.DESKTOP_BACKEND_FAILED');
      assert.equal(diagnostic.ctx.action, 'exit');
    } finally { await app.close(); }
  });
}

