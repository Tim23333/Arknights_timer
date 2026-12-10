const assert = require('node:assert/strict');
const {once} = require('node:events');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {test} = require('node:test');
const {_electron} = require('playwright-core');
const {createScratch} = require('./scratch.cjs');

test('Windows transparent note applies native bounds and rejects closed or unrelated requests without showing the test windows',
  {skip:process.platform !== 'win32', timeout:25000}, async t => {
    const desktop = path.resolve(__dirname, '..');
    const {directory, remove} = await createScratch('floating-note-native-');
    let electron;
    const server = http.createServer((request, response) => {
      const destination = new URL(request.url, 'http://127.0.0.1');
      response.setHeader('Content-Type', 'text/html; charset=utf-8');
      response.end(destination.pathname === '/' ? '<!doctype html><title>便签离线验收</title>'
        : '<!doctype html><main id="note">便签</main>');
    });
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    t.after(async () => {
      try { await electron?.close(); }
      finally {
        await new Promise(resolve => server.close(resolve));
        await remove();
      }
    });
    const origin = `http://127.0.0.1:${server.address().port}`;
    const entry = path.join(directory, 'native.cjs');
    await fs.writeFile(entry, `
      const {app, BrowserWindow, screen} = require('electron');
      const {createFloatingNotes} = require(${JSON.stringify(path.join(desktop, 'dist/main/floatingNotes.js'))});
      app.whenReady().then(async () => {
        const main = new BrowserWindow({show:false, webPreferences:{
          sandbox:true, contextIsolation:true, zoomMode:'isolated',
          preload:${JSON.stringify(path.join(desktop, 'dist/preload/index.js'))}
        }});
        globalThis.fixture = {main, child:null, shown:0};
        // Exercise native geometry with deterministic cursor positions while
        // leaving both fixture windows and the system cursor untouched.
        main.isVisible = () => true;
        screen.getCursorScreenPoint = () => {
          const {x, y} = main.getContentBounds();
          const point = fixture.cursor ?? {x:0,y:0};
          return {x:x + point.x, y:y + point.y};
        };
        const notes = createFloatingNotes(${JSON.stringify(origin)}, () => main,
          {report:(_kind, error) => { throw error; }}, ${JSON.stringify(directory)});
        main.webContents.setWindowOpenHandler(details => notes.allow(details.url));
        main.webContents.on('did-create-window', (child, details) => {
          fixture.child = child;
          // Exercise the real BrowserWindow bounds and shape while keeping this
          // offline fixture out of the user's desktop and focus stack.
          child.show = child.showInactive = () => { fixture.shown++; };
          notes.attach(child, details.url);
        });
        await main.loadURL(${JSON.stringify(origin)});
      });
    `);
    electron = await _electron.launch({
      executablePath:require('electron'),
      args:[`--user-data-dir=${path.join(directory, 'profile')}`, entry],
      timeout:12000,
    });
    const main = await electron.firstWindow();
    main.setDefaultTimeout(5000);
    await main.waitForURL(origin + '/');
    await main.evaluate(() => {
      window.dockEvents = [];
      window.breezeDesktop.onFloatingNoteState(event => {
        if (event.state === 'dock-target') window.dockEvents.push([event.phase, event.pulse === true]);
      });
    });
    const token = '1b3bda61-f4bf-4918-bf09-56ea3d7506c8';
    const id = 'overview-enemies';
    const input = {id, token};
    const created = electron.waitForEvent('window', {timeout:5000});
    assert.equal(await main.evaluate(({id, token}) => {
      window.testChild = window.open(`/floating-note/?panel=${id}&key=${token}`, 'test-note');
      return window.testChild !== null;
    }, input), true);
    const note = await created;
    await note.locator('#note').waitFor({state:'attached'});
    assert.equal(await main.evaluate(() => window.testChild.document.getElementById('note').textContent), '便签');
    const invoke = (action, fields = {}) => main.evaluate(([name, value]) =>
      window.breezeDesktop.floatingNote(name, value), [action, {...input, ...fields}]);
    assert.equal(await note.evaluate(() => window.breezeDesktop?.floatingNote('mode', {mode:'garrison'})
      .then(() => false, () => true) ?? true), true);
    assert.equal(await invoke('prepare'), true);
    assert.equal(await invoke('keyboard-float'), true);
    assert.equal(await invoke('commit'), true);
    const inspect = () => electron.evaluate(() => {
      const {child, shown} = globalThis.fixture;
      return {bounds:child.getBounds(), zoom:child.webContents.getZoomFactor(),
        workbenchZoom:globalThis.fixture.main.webContents.getZoomFactor(),
        shown, visible:child.isVisible(), pinned:child.isAlwaysOnTop()};
    });
    const compact = await inspect();
    const near = (actual, expected) => assert.ok(Math.abs(actual - expected) <= 2, `${actual} ≈ ${expected}`);
    near(compact.bounds.width, 270);
    near(compact.bounds.height, 51);
    assert.deepEqual([compact.shown, compact.visible, compact.pinned], [1, false, false]);
    assert.equal(await invoke('layout', {open:true, height:342}), true);
    const expanded = await inspect();
    near(expanded.bounds.width, 830);
    near(expanded.bounds.height, 342);
    assert.equal(await invoke('layout', {open:false}), true);
    const collapsed = (await inspect()).bounds;
    for (const key of ['x','y','width','height']) near(collapsed[key], compact.bounds[key]);
    const cursor = (x, y) => electron.evaluate((_electron, point) => { globalThis.fixture.cursor = point; }, {x,y});
    await electron.evaluate(() => globalThis.fixture.main.webContents.setZoomFactor(1.1));
    assert.equal((await inspect()).zoom,1);
    await cursor(100,130);
    assert.equal(await invoke('resize-start',{edge:'invalid'}),false);
    assert.equal(await invoke('resize-start',{edge:'e'}),true);
    assert.equal(await invoke('resize-start',{edge:'w'}),false);
    await cursor(154,130);
    assert.equal(await invoke('resize-end'),true);
    const resized = await inspect();
    near(resized.bounds.width,324);
    near(resized.bounds.height,61);
    near(resized.bounds.x,collapsed.x);
    assert.ok(Math.abs(resized.zoom - 1.2) < .01);
    assert.ok(Math.abs(resized.workbenchZoom - 1.1) < .01);
    assert.equal(await invoke('layout',{open:true,height:342}),true);
    const scaledOpen = await inspect();
    near(scaledOpen.bounds.width,996);
    near(scaledOpen.bounds.height,411);
    assert.equal(await invoke('layout',{open:false}),true);
    await cursor(154,130);
    assert.equal(await invoke('resize-start',{edge:'w'}),true);
    await cursor(100,130);
    assert.equal(await invoke('resize-cancel'),true);
    near((await inspect()).bounds.width,324);
    await electron.evaluate(() => globalThis.fixture.main.webContents.setZoomFactor(1));
    const target = {x:170,y:100,width:240,height:80,cut:18};
    const drag = {gestureId:'d83cd0e0-2639-43ff-8f25-56df3c8de2b9',target};
    await cursor(169, 130);
    assert.equal(await invoke('start', drag), true);
    await cursor(170, 130);
    assert.equal(await invoke('dock-target', drag), true);
    await cursor(169, 130);
    assert.equal(await invoke('dock-target', drag), true);
    await cursor(170, 130);
    assert.equal(await invoke('dock-target', drag), true);
    await cursor(145, 130);
    assert.equal(await invoke('dock-target', drag), true);
    await cursor(170, 130);
    assert.equal(await invoke('dock-target', drag), true);
    await cursor(169, 130);
    assert.equal(await invoke('drop', drag), false);
    const events = await main.evaluate(() => window.dockEvents);
    assert.deepEqual(events, [
      ['visible',false], ['armed',true], ['visible',false], ['armed',false],
      ['visible',false], ['armed',true], ['visible',false], ['hidden',false],
    ]);
    const cornerDrag = {...drag, gestureId:'2789cc76-6cea-40ea-a05d-ccd4f55a20c3'};
    await cursor(177, 108);
    assert.equal(await invoke('start', cornerDrag), true);
    assert.equal(await invoke('drop', cornerDrag), false);
    const nextDrag = {...drag, gestureId:'be395a2c-b0bb-426b-af2e-82d6d249485d'};
    await cursor(169, 130);
    assert.equal(await invoke('start', nextDrag), true);
    assert.equal(await invoke('drop', drag), false);
    await cursor(178, 110);
    assert.equal(await invoke('drop', nextDrag), 'dock');
    assert.equal(await invoke('drop', nextDrag), false);
    const closed = note.waitForEvent('close');
    assert.equal(await invoke('dispose'), true);
    await closed;
    assert.equal(await invoke('layout', {open:true, height:800}), false);
  });
