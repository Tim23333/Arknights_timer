import { app, BrowserWindow, dialog, ipcMain, session, shell, globalShortcut, Menu, Tray, screen, type WebContents } from 'electron';
import path = require('node:path');
import {mkdir, readFile, rename, writeFile} from 'node:fs/promises';
import { registerDataTools } from './dataTools';
import {bindGarrisonDownloads,isGarrisonDownload} from './garrisonDownload';
import type {HostDiagnostics} from './diagnostics';
import type {Connection} from './backend';
import {installWorkspaceClosing} from './workspaceClosing';
import {createFloatingNotes} from './floatingNotes';

type Page = 'workbench' | 'logs' | 'tool' | 'mini' | 'enemyMini' | 'addressing' | 'timerClock';
const routes: Record<Page, string> = {workbench: '/', logs: '/logs.html', tool: '/timeline-tool/',
  mini: '/features/garrison/mini.html', enemyMini:'/enemy-mini/', addressing:'/addressing/', timerClock:'/addressing/clock.html'};

function pageAt(url: URL | null, origin: string): Page | undefined {
  if (!url || url.origin !== origin || url.username || url.password) return;
  if (url.pathname === '/' || url.pathname === '/index.html') {
    return url.searchParams.get('view') === 'logs' ? 'logs' : 'workbench';
  }
  if (url.pathname === '/standby.html') return 'workbench';
  if (url.pathname === '/logs.html') return 'logs';
  if (url.pathname === routes.mini) return 'mini';
  if (url.pathname === routes.timerClock) return 'timerClock';
  if (url.pathname === '/enemy-mini/' || url.pathname === '/enemy-mini/index.html') return 'enemyMini';
  if (url.pathname === '/addressing/' || url.pathname === '/addressing/index.html') return 'addressing';
  if (url.pathname === '/timeline-tool/' || url.pathname === '/timeline-tool/index.html') return 'tool';
}

export function createWindows(origin: string, onMainClosed: () => void, data: import('./dataDirectory').DataDirectory, diagnostics: HostDiagnostics, connection?:Connection) {
  const windows = new Map<Page, BrowserWindow>();
  const floatingNotes = createFloatingNotes(origin, () => windows.get('workbench'), diagnostics,
    path.join(data.current,'config'));
  let prepareWorkspaceClose:(() => Promise<boolean>)|undefined;
  const trusted = (contents: WebContents | null) =>
    !!contents && (floatingNotes.owns(contents) || [...windows.values()].some(w => !w.isDestroyed() && w.webContents === contents));
  registerDataTools(origin, () => windows.get('workbench'), data, diagnostics);
  const ses = session.defaultSession;
  // Keep the display name localized while HTTP product tokens remain ASCII.
  ses.setUserAgent(ses.getUserAgent().replaceAll('微风的工具包', 'BreezeToolkit'));

  const icon = app.isPackaged ? path.join(process.resourcesPath, 'art/images/app/timeline.ico')
    : path.resolve(app.getAppPath(), '../resources/images/app/timeline.ico');
  let enemyLocked = false, enemyOpacity = .78;
  let enemyGeneration = 0, enemyHwnd = '';
  let enemyArea = {x:0,y:0,width:0,height:0};
  let enemyTray: Tray | undefined;
  let shortcutAvailable = false, timerLocked = false, timerOpacity = .85;
  const settingsFile = path.join(data.current, 'config/enemy-mini-window.json');
  const zoomFile = path.join(data.current, 'config/workbench-zoom.json');
  const validZoom = (value:unknown): value is number => typeof value === 'number' &&
    Number.isInteger(value) && value >= 75 && value <= 150 && value % 5 === 0;
  let workbenchPercent = 100;
  let zoomWrite = Promise.resolve();
  const zoomReady = readFile(zoomFile,'utf8').then(raw => {
    const {percent} = JSON.parse(raw);
    if (!validZoom(percent)) throw new Error('前端元素缩放配置无效');
    workbenchPercent = percent;
  }).catch((error:NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') void diagnostics.report('workbench-zoom',error);
  });
  let settingsWrite = Promise.resolve();
  let disposed = false, disposePromise:Promise<void>|undefined;
  ipcMain.handle('breeze:workbench-zoom', async (event, percent:unknown) => {
    const win = windows.get('workbench');
    const url = URL.parse(event.senderFrame?.url ?? '');
    if (disposed || !win || win.isDestroyed() || event.sender !== win.webContents ||
        event.senderFrame !== win.webContents.mainFrame || url?.origin !== origin ||
        !['/', '/index.html'].includes(url.pathname) || pageAt(url,origin) !== 'workbench') {
      throw new Error('请从主窗口调整前端元素缩放比');
    }
    if (percent !== undefined && !validZoom(percent)) throw new Error('前端元素缩放比超出范围');
    await zoomReady;
    if (disposed || win.isDestroyed()) throw new Error('主窗口正在关闭');
    if (!validZoom(percent)) {
      win.webContents.setZoomFactor(workbenchPercent / 100);
      return workbenchPercent;
    }
    const write = zoomWrite.then(async () => {
      if (percent === workbenchPercent) return;
      await mkdir(path.dirname(zoomFile),{recursive:true});
      await writeFile(zoomFile + '.tmp',JSON.stringify({percent}));
      await rename(zoomFile + '.tmp',zoomFile);
      workbenchPercent = percent;
      if (!win.isDestroyed()) win.webContents.setZoomFactor(percent / 100);
    });
    zoomWrite = write.catch(error => { void diagnostics.report('workbench-zoom',error); });
    await write;
    return percent;
  });
  const settingsReady = readFile(settingsFile, 'utf8').then(raw => {
    const saved = JSON.parse(raw) as {locked?:boolean; opacity?:number};
    enemyLocked = saved.locked === true;
    if (typeof saved.opacity === 'number' && saved.opacity >= .25 && saved.opacity <= 1) enemyOpacity = saved.opacity;
  }).catch((error:NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') void diagnostics.report('profile', error);
  });
  const enemyState = () => ({locked:enemyLocked, opacity:enemyOpacity, alwaysOnTop:true,
    shortcutAvailable});
  const timerState = () => ({locked:timerLocked, opacity:timerOpacity, shortcutAvailable});
  function applyTimerSettings() {
    const win = windows.get('timerClock');
    if (disposed || !win || win.isDestroyed()) return;
    win.setFocusable(!timerLocked);
    win.setIgnoreMouseEvents(timerLocked);
    win.setAlwaysOnTop(true);
    win.setOpacity(timerOpacity);
    win.webContents.send('breeze:timer-state', timerState());
  }
  function registerLockShortcut() {
    if (shortcutAvailable) return;
    try {
      shortcutAvailable = globalShortcut.register('Alt+K', () => {
        if (disposed) return;
        // If only one of the two overlays is locked, always unlock first.
        const lock = !(timerLocked || (windows.has('enemyMini') && enemyLocked));
        if (windows.has('timerClock')) {
          timerLocked = lock;
          applyTimerSettings();
        }
        if (windows.has('enemyMini')) {
          enemyLocked = lock;
          applyEnemySettings();
          void saveEnemySettings();
        }
      });
      if (!shortcutAvailable) void diagnostics.report('mini', new Error('Alt+K 已被占用'));
    } catch (error) { void diagnostics.report('mini', error); }
    applyTimerSettings();
  }
  ipcMain.handle('breeze:timer-window', (event, action:unknown, value:unknown) => {
    const win = windows.get('timerClock');
    if (disposed || !win || win.isDestroyed() || event.sender !== win.webContents ||
        event.senderFrame !== win.webContents.mainFrame ||
        pageAt(URL.parse(event.senderFrame.url),origin) !== 'timerClock') throw new Error('请从计时浮窗操作');
    if (action === 'status') return timerState();
    if (action === 'close') { win.close(); return timerState(); }
    if (action === 'lock' && typeof value === 'boolean') {
      if (value && !shortcutAvailable) throw new Error('Alt+K 不可用，无法锁定计时浮窗');
      timerLocked = value;
    } else if (action === 'opacity' && typeof value === 'number' && value >= .25 && value <= 1) {
      timerOpacity = value;
    } else throw new Error('无效的计时浮窗操作');
    applyTimerSettings();
    return timerState();
  });
  const saveEnemySettings = () => {
    if (disposed) return settingsWrite;
    const encoded = JSON.stringify({locked:enemyLocked, opacity:enemyOpacity});
    settingsWrite = settingsWrite.then(async () => {
      await mkdir(path.dirname(settingsFile), {recursive:true});
      await writeFile(settingsFile + '.tmp', encoded);
      await rename(settingsFile + '.tmp', settingsFile);
    }).catch(error => { void diagnostics.report('profile', error); });
    return settingsWrite;
  };
  function configureEnemyInput(locked = enemyLocked) {
    const win = windows.get('enemyMini');
    if (!win || win.isDestroyed() || process.platform !== 'win32') return;
    const handle = win.getNativeWindowHandle();
    enemyHwnd = '0x' + (handle.length === 8 ? handle.readBigUInt64LE() : BigInt(handle.readUInt32LE())).toString(16);
    connection?.configureMini?.({hwnd:enemyHwnd, parentPid:process.pid, locked, tableRect:enemyArea,
      scaleFactor:screen.getDisplayMatching(win.getBounds()).scaleFactor * win.webContents.getZoomFactor(), generation:++enemyGeneration});
  }
  const stopMiniInput = connection?.onMiniInput?.(input => {
    const win = windows.get('enemyMini');
    if (!win || win.isDestroyed() || !enemyLocked || input.hwnd !== enemyHwnd || input.generation !== enemyGeneration) return;
    win.webContents.send('breeze:enemy-mini-input', {type:input.kind === 'wheel' ? 'wheel' : 'contextmenu',
      x:input.x, y:input.y, ...(input.kind === 'wheel' ? {deltaY:-input.delta} : {})});
  });
  function applyEnemySettings() {
    const win = windows.get('enemyMini');
    if (disposed || !win || win.isDestroyed()) return;
    win.setOpacity(1);
    win.setFocusable(!enemyLocked);
    win.setIgnoreMouseEvents(enemyLocked);
    // Updating Windows focusability/mouse styles may retire WS_EX_TOPMOST.
    // Apply the topmost state after those style changes, including on unlock.
    win.setAlwaysOnTop(true);
    configureEnemyInput();
    enemyTray?.setContextMenu(Menu.buildFromTemplate([
      {label:enemyLocked ? '解锁敌人迷你窗口' : '锁定敌人迷你窗口', click:() => {
        if (disposed || win.isDestroyed()) return;
        enemyLocked = !enemyLocked; applyEnemySettings(); void saveEnemySettings();
      }},
      {label:'退出迷你模式', click:() => win.close()},
    ]));
    win.webContents.send('breeze:enemy-mini-state', enemyState());
  }
  ipcMain.handle('breeze:enemy-mini', async (event, action:unknown, value:unknown) => {
    const win = windows.get('enemyMini');
    if (!win || event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame
        || pageAt(URL.parse(event.senderFrame.url), origin) !== 'enemyMini') throw new Error('请从敌人迷你窗口操作');
    await settingsReady;
    if (disposed || win.isDestroyed()) throw new Error('迷你窗口正在关闭');
    if (action === 'status') return enemyState();
    if (action === 'hit-area') {
      const area = value as typeof enemyArea;
      if (!area || !['x','y','width','height'].every(key => typeof area[key as keyof typeof area] === 'number'
          && Number.isFinite(area[key as keyof typeof area]) && area[key as keyof typeof area] >= 0 && area[key as keyof typeof area] <= 100000)) {
        throw new Error('迷你窗口表格边界无效');
      }
      enemyArea = {x:area.x,y:area.y,width:area.width,height:area.height}; configureEnemyInput(); return enemyState();
    }
    if (action === 'detail' && typeof value === 'string' && value.length > 0 && value.length <= 256) {
      const main = windows.get('workbench');
      if (main && !main.isDestroyed()) { main.show(); main.focus(); }
      return enemyState();
    }
    if (action === 'close') { win.close(); return enemyState(); }
    if (action === 'lock' && typeof value === 'boolean') {
      if (value && !shortcutAvailable && !enemyTray) throw new Error('解锁快捷键和托盘均不可用，无法锁定迷你窗口');
      enemyLocked = value;
      applyEnemySettings();
    }
    else if (action === 'opacity' && typeof value === 'number' && Number.isFinite(value) && value >= .25 && value <= 1) enemyOpacity = value;
    else throw new Error('未知的迷你窗口操作');
    await saveEnemySettings();
    return enemyState();
  });

  let miniPassthrough = false;
  const miniState = () => ({open:windows.has('mini'), passthrough:miniPassthrough});
  function notifyMini() {
    const main = windows.get('workbench');
    if (main && !main.isDestroyed() && !main.webContents.isDestroyed()) main.webContents.send('breeze:mini-state', miniState());
  }
  ipcMain.handle('breeze:mini', async (event, action: unknown) => {
    const main = windows.get('workbench');
    if (!main || main.isDestroyed() || event.sender !== main.webContents ||
        event.senderFrame !== main.webContents.mainFrame || pageAt(URL.parse(event.senderFrame.url), origin) !== 'workbench') {
      throw new Error('请从工作台管理独立简报。');
    }
    if (action !== 'open' && action !== 'status' && action !== 'ignore' && action !== 'interact') {
      throw new Error('未知的独立简报操作。');
    }
    try {
      if (action === 'open') open('mini');
      if (action === 'ignore' || action === 'interact') {
        const mini = windows.get('mini');
        if (mini && !mini.isDestroyed()) {
          mini.setIgnoreMouseEvents(action === 'ignore');
          miniPassthrough = action === 'ignore';
        }
      }
      return miniState();
    } catch (error) {
      await diagnostics.report('mini', error);
      throw error;
    }
  });

  let pickerOpen = false;
  ipcMain.handle('breeze:pick-adb', async event => {
    const win = windows.get('workbench');
    if (!win || win.isDestroyed() || event.sender !== win.webContents ||
        event.senderFrame !== win.webContents.mainFrame ||
        pageAt(URL.parse(event.senderFrame.url), origin) !== 'workbench') {
      throw new Error('此窗口不能选择 ADB。');
    }
    if (pickerOpen) return null;
    pickerOpen = true;
    try {
      const result = await dialog.showOpenDialog(win, {
        title: '选择 adb.exe', properties: ['openFile'],
        filters: [{name: 'ADB 可执行文件', extensions: ['exe']}],
      });
      return result.canceled ? null : result.filePaths[0] ?? null;
    } catch (error) {
      await diagnostics.report('pick-adb', error);
      throw error;
    } finally { pickerOpen = false; }
  });

  // The pet's copy action and the documented local WS self-check are browser features.
  const allowed = new Set(['clipboard-sanitized-write', 'local-network-access', 'local-network', 'loopback-network']);
  ses.setPermissionCheckHandler((contents, permission, requestingOrigin) =>
    trusted(contents) && requestingOrigin === origin && allowed.has(permission));
  ses.setPermissionRequestHandler((contents, permission, answer, details) => {
    answer(trusted(contents) && details.isMainFrame &&
      URL.parse(details.requestingUrl)?.origin === origin && allowed.has(permission));
  });
  const garrisonDownloads = bindGarrisonDownloads(ses,origin);
  ipcMain.handle('breeze:garrison-export', (event, route:unknown) => {
    const win = windows.get('workbench');
    if (disposed || !win || win.isDestroyed() || event.sender !== win.webContents ||
        event.senderFrame !== win.webContents.mainFrame || pageAt(URL.parse(event.senderFrame.url), origin) !== 'workbench') {
      throw new Error('请从工作台导出卫戍战报。');
    }
    return garrisonDownloads.start(event.sender,route);
  });
  ses.on('will-download', (event, item, contents) => {
    const target = URL.parse(item.getURL());
    const garrisonExport = target && isGarrisonDownload(target);
    if (!trusted(contents) || !target || target.origin !== origin ||
        !(target.protocol === 'blob:' || target.pathname === '/api/logs/download' || garrisonExport) ||
        (garrisonExport && !garrisonDownloads.observe(item,contents))) {
      event.preventDefault();
      return;
    }
    item.setSaveDialogOptions({defaultPath: path.join(app.getPath('downloads'), path.basename(item.getFilename()))});
  });

  function open(page: Page, url = origin + routes[page]): BrowserWindow {
    const existing = windows.get(page);
    if (existing && !existing.isDestroyed()) {
      if (existing.isMinimized()) existing.restore();
      if (page === 'mini' || page === 'timerClock' || (page === 'enemyMini' && enemyLocked)) existing.showInactive();
      else { existing.show(); existing.focus(); }
      return existing;
    }

    const win = new BrowserWindow({
      width: page === 'mini' ? 440 : page === 'workbench' ? 1360 : 1080,
      height: page === 'enemyMini' ? 420 : page === 'mini' ? 340 : page === 'workbench' ? 900 : 720,
      minWidth: page === 'enemyMini' ? 620 : 320, minHeight: page === 'enemyMini' ? 220 : 300, show: false,
      backgroundColor: page === 'enemyMini' ? '#00000000' : '#f5ecde',
      ...(page === 'enemyMini' ? {transparent:true, frame:false} : {}),
      ...(page === 'timerClock' ? {width:350,height:142,minHeight:142,transparent:true,frame:false,
        backgroundColor:'#00000000',resizable:false,alwaysOnTop:true} : {}),
      icon: app.isPackaged ? path.join(process.resourcesPath, 'art/images/app/timeline.ico')
        : path.resolve(app.getAppPath(), '../resources/images/app/timeline.ico'),
      title: '微风的工具包', autoHideMenuBar: true,
      ...(page === 'workbench' && process.platform === 'win32' ? {
        titleBarStyle: 'hidden',
        titleBarOverlay: {color: '#a26a3a', symbolColor: '#ffffff', height: 30},
      } as const : {}),
      webPreferences: {
        sandbox: true, nodeIntegration: false, contextIsolation: true, webSecurity: true,
      ...(page === 'workbench' ? {zoomMode:'isolated'} : {}),
      ...(['workbench', 'enemyMini'].includes(page) ? {preload: path.join(__dirname, '../preload/index.js')} : {}),
      ...(page === 'timerClock' ? {preload:path.join(__dirname,'../preload/clock.js')} : {}),
      },
    });
    windows.set(page, win);
    if (page === 'workbench') prepareWorkspaceClose = installWorkspaceClosing(win,origin,
      error => {void diagnostics.report('shutdown',error);});
    if (page === 'timerClock') registerLockShortcut();
    if (page === 'enemyMini') {
      win.on('move', () => configureEnemyInput());
      win.on('resize', () => configureEnemyInput());
      win.once('close', () => configureEnemyInput(false));
      void settingsReady.then(() => {
        if (disposed || win.isDestroyed()) return;
        registerLockShortcut();
        try {
          enemyTray = new Tray(icon);
          enemyTray.setToolTip('微风的工具包 · 敌人迷你窗口');
        } catch (error) {
          const failedTray = enemyTray; enemyTray = undefined;
          try { failedTray?.destroy(); } catch (cleanupError) { void diagnostics.report('mini', cleanupError); }
          void diagnostics.report('mini', error);
        }
        if (!shortcutAvailable && !enemyTray) {
          enemyLocked = false;
          void saveEnemySettings();
          void diagnostics.report('mini', new Error('解锁快捷键和托盘均不可用，迷你窗口已保持未锁定'));
        }
        applyEnemySettings();
      }).catch(error => diagnostics.report('mini', error));
    }
    win.removeMenu();
    const wc = win.webContents;
    if (page === 'workbench') win.once('session-end', onMainClosed);
    wc.on('will-attach-webview', event => event.preventDefault());
    wc.on('will-frame-navigate', event => {
      const target = URL.parse(event.url);
      const next = pageAt(target, origin);
      if (!event.isMainFrame || next !== page) {
        event.preventDefault();
        if (event.isMainFrame && next && target) openFromLink(next, target.href);
      }
    });
    wc.on('will-redirect', event => {
      if (!event.isMainFrame || pageAt(URL.parse(event.url), origin) !== page) event.preventDefault();
    });
    wc.setWindowOpenHandler(details => {
      if (disposed) return {action:'deny'};
      if (page === 'workbench' && floatingNotes.matches(details.url)) return floatingNotes.allow(details.url);
      const target = URL.parse(details.url);
      if (!target) return {action: 'deny'};
      const local = pageAt(target, origin);
      if (local) openFromLink(local, target.href);
      else if (target.origin !== origin && !target.username && !target.password &&
          (target.protocol === 'https:' || target.protocol === 'http:')) {
        void shell.openExternal(target.href).catch(error => diagnostics.report('external', error));
      }
      return {action: 'deny'};
    });
    if (page === 'workbench') {
      wc.on('did-create-window', (child, details) => floatingNotes.attach(child, details.url));
      wc.on('did-start-navigation', details => {
        if (details.isMainFrame && !details.isSameDocument) floatingNotes.closeAll();
      });
    }
    wc.on('before-input-event', (event, input) => {
      if (input.type !== 'keyDown' || input.alt || input.isComposing) return;
      const command = input.control || input.meta;
      if (input.key === 'F5' || (command && input.key.toLowerCase() === 'r')) {
        event.preventDefault();
        wc.reload();
      } else if (command && ['=', '+', '-', '0'].includes(input.key)) {
        event.preventDefault();
        const delta = input.key === '-' ? -1 : 1;
        wc.setZoomLevel(input.key === '0' ? 0 : Math.max(-3, Math.min(5, wc.getZoomLevel() + delta)));
      }
    });
    let recoveredAt = 0;
    wc.on('render-process-gone', (_event, details) => {
      if (win.isDestroyed() || details.reason === 'clean-exit') return;
      const failure = new Error('窗口渲染进程退出：' + details.reason);
      if (Date.now() - recoveredAt >= 30000) {
        recoveredAt = Date.now();
        void diagnostics.report('renderer-reload', failure);
        wc.reload();
      } else {
        void diagnostics.report('renderer', failure);
        void dialog.showMessageBox(win, {
          type: 'error', message: '窗口连续两次意外退出。', buttons: ['重新加载', '关闭窗口'],
          defaultId: 0, cancelId: 1,
        }).then(({response}) => {
          if (win.isDestroyed()) return;
          if (response === 0) wc.reload(); else win.close();
        }).catch(error => diagnostics.report('renderer', error));
      }
    });
    win.once('ready-to-show', () => {
      if (page === 'enemyMini') {
        void settingsReady.then(() => {
          if (disposed || win.isDestroyed()) return;
          if (enemyLocked) win.showInactive(); else win.show();
          applyEnemySettings();
        }).catch(error => diagnostics.report('mini', error));
      } else if (!win.isDestroyed()) {
        if (page === 'timerClock') { applyTimerSettings(); win.showInactive(); }
        else if (page === 'mini') win.showInactive(); else win.show();
      }
    });
    win.once('closed', () => {
      windows.delete(page);
      if (page === 'timerClock') timerLocked = false;
      if (shortcutAvailable && !windows.has('enemyMini') && !windows.has('timerClock')) {
        globalShortcut.unregister('Alt+K');
        shortcutAvailable = false;
      }
      if (page === 'enemyMini') {
        enemyTray?.destroy(); enemyTray = undefined;
        const main = windows.get('workbench');
        if (main && !main.isDestroyed()) { main.show(); main.focus(); }
      }
      if (page === 'mini') { miniPassthrough = false; notifyMini(); }
      if (page === 'workbench') onMainClosed();
    });
    const entry = page === 'logs' ? origin + routes.logs : url;
    void win.loadURL(entry).catch(async reason => {
      // Electron cancels an earlier navigation when a new one supersedes it.
      if (win.isDestroyed() || reason?.code === 'ERR_ABORTED') return;
      const file = await diagnostics.report('load', reason);
      if (win.isDestroyed()) return;
      dialog.showErrorBox('桌面窗口加载失败', '请确认本地服务仍在运行，然后重新打开窗口。' + (file ? '\n运行记录：' + file : ''));
      win.close();
    });
    return win;
  }
  function openFromLink(page: Page, url: string) {
    if (disposed) return;
    try { open(page, url); }
    catch (error) {
      void diagnostics.report('load', error);
      dialog.showErrorBox('桌面窗口打开失败', '请关闭后重新打开工具包。');
    }
  }
  return {openMain: () => open('workbench'), prepareWorkspaceClose:() => prepareWorkspaceClose?.() ?? Promise.resolve(true), dispose:() => {
    if (disposePromise) return disposePromise;
    disposed = true;
    disposePromise = Promise.resolve().then(async () => {
      for (const release of [() => configureEnemyInput(false), () => stopMiniInput?.(), () => garrisonDownloads.dispose(),
        () => globalShortcut.unregister('Alt+K'), () => {enemyTray?.destroy();enemyTray=undefined;}]) {
        try {release();} catch (error) {void diagnostics.report('mini',error);}
      }
      // Alt+K and tray callbacks do not await their writes. Quitting must drain
      // the existing queue before the attached/owned backend is stopped.
      ipcMain.removeHandler('breeze:workbench-zoom');
      ipcMain.removeHandler('breeze:timer-window');
      await Promise.all([settingsWrite, zoomWrite, floatingNotes.dispose()]);
    });
    return disposePromise;
  }};
}
