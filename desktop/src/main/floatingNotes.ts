import {BrowserWindow, ipcMain, Menu, screen, type Point, type Rectangle, type WebContents} from 'electron';
import {mkdir, open, rename, writeFile} from 'node:fs/promises';
import path = require('node:path');
import type {HostDiagnostics} from './diagnostics';

const page = '/floating-note/';
const widePanels = new Set(['overview-global', 'garrison-analytics']);
function profile(id: string) {
  if (!/^(overview|roguelike|garrison)-[a-z][a-z0-9-]{1,47}$/.test(id)) return;
  const group = id.split('-', 1)[0];
  return {
    modes: group === 'overview' ? ['overview', 'roguelike'] : [group],
    width: widePanels.has(id) ? 1100 : id === 'garrison-preview-panel' ? 740 : 830,
  };
}
const headerHeight = 51;
const compactWidth = 270;
const resizeEdges = new Map<string, Point>([
  ['n',{x:0,y:-1}], ['ne',{x:1,y:-1}], ['e',{x:1,y:0}], ['se',{x:1,y:1}],
  ['s',{x:0,y:1}], ['sw',{x:-1,y:1}], ['w',{x:-1,y:0}], ['nw',{x:-1,y:-1}],
]);
const clampScale = (scale:number) => Math.max(.75, Math.min(1.5, scale));
const sessionPattern = /^[0-9a-f-]{36}$/i;
const modes = new Set(['overview', 'roguelike', 'garrison']);
const positionLimit = 32;
const positionFileLimit = 8192;

interface Note {
  id: string;
  token: string;
  mode: string;
  window: BrowserWindow;
  ready: boolean;
  committed: boolean;
  approved: boolean;
  scale: number;
  anchor?: Point;
  layout?: {expanded: boolean; height: number};
  shape?: string;
  requestedBounds?: Rectangle;
  deadline: ReturnType<typeof setTimeout>;
}

interface ResizeGesture {
  note: Note;
  edge: Point;
  cursor: Point;
  lastCursor: Point;
  bounds: Rectangle;
  anchor?: Point;
  scale: number;
  zoom: number;
  ticker: ReturnType<typeof setInterval>;
}

interface Gesture {
  id: string;
  note: Note;
  source: 'workbench' | 'floating';
  origin: Rectangle;
  offset: Point;
  target?: unknown;
  phase: 'hidden' | 'visible' | 'armed';
  pulseReady: boolean;
  ticker?: ReturnType<typeof setInterval>;
}

type DockTarget = Rectangle & {cut: number};

export function noteContains(point: Point, bounds: Rectangle, padding = 0) {
  return point.x >= bounds.x - padding && point.x < bounds.x + bounds.width + padding &&
    point.y >= bounds.y - padding && point.y < bounds.y + bounds.height + padding;
}

function containsDockTarget(point: Point, target: DockTarget) {
  if (!noteContains(point, target)) return false;
  const {x, y, width, height, cut} = target;
  const dx = Math.min(point.x - x, x + width - point.x);
  const dy = Math.min(point.y - y, y + height - point.y);
  return dx + dy >= cut;
}

export function fitNote(anchor: Point, width: number, height: number, work: Rectangle): Rectangle {
  const w = Math.min(Math.ceil(width), work.width);
  const h = Math.min(Math.ceil(height), work.height);
  return {
    x: Math.round(Math.max(work.x, Math.min(anchor.x, work.x + work.width - w))),
    y: Math.round(Math.max(work.y, Math.min(anchor.y, work.y + work.height - h))),
    width: w, height: h,
  };
}

export function createFloatingNotes(origin: string, main: () => BrowserWindow | undefined, diagnostics: HostDiagnostics,
  configDirectory: string) {
  const notes = new Map<string, Note>();
  const channel = 'breeze:floating-note';
  const notice = channel + ':state';
  let mode = 'overview';
  let gesture: Gesture | undefined;
  let resize: ResizeGesture | undefined;
  let disposed = false;
  let positionsWrite:Promise<void>|undefined;
  let positionsDirty = false;
  const positions = new Map<string, Point & {scale?: number}>();
  const positionsFile = path.join(configDirectory, 'floating-notes.json');
  const positionsReady = open(positionsFile, 'r').then(async file => {
    try {
      const stat = await file.stat();
      if (!stat.isFile() || stat.size > positionFileLimit) throw new Error('独立便签位置配置文件无效');
      const bytes = Buffer.alloc(positionFileLimit + 1);
      const {bytesRead} = await file.read(bytes, 0, bytes.length, 0);
      if (bytesRead > positionFileLimit) throw new Error('独立便签位置配置文件过大');
      return JSON.parse(bytes.toString('utf8', 0, bytesRead)) as
        {version?:number; positions?:Record<string,Point & {scale?:number}>}|null;
    } finally {
      await file.close();
    }
  }).then(saved => {
    if (saved?.version !== 1 || !saved.positions || typeof saved.positions !== 'object' || Array.isArray(saved.positions)) {
      throw new Error('独立便签位置配置格式无效');
    }
    for (const [id, point] of Object.entries(saved.positions ?? {})) {
      if (profile(id) && positions.size < positionLimit && Number.isSafeInteger(point?.x) && Number.isSafeInteger(point?.y)) {
        const scale = typeof point.scale === 'number' && Number.isFinite(point.scale) ? clampScale(point.scale) : 1;
        positions.set(id, {x:point.x,y:point.y,scale});
      }
    }
  }).catch((error:NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') void diagnostics.report('floating-note-position', error);
  });

  function flushPositions() {
    if (positionsWrite || !positionsDirty) return positionsWrite;
    positionsWrite = (async () => {
      await positionsReady;
      await mkdir(configDirectory, {recursive:true});
      while (positionsDirty) {
        positionsDirty = false;
        await writeFile(positionsFile + '.tmp', JSON.stringify({version:1, positions:Object.fromEntries(positions)}));
        await rename(positionsFile + '.tmp', positionsFile);
      }
    })().catch(error => {
      positionsDirty = true;
      void diagnostics.report('floating-note-position', error);
    }).finally(() => { positionsWrite = undefined; });
    return positionsWrite;
  }

  function remember(note: Note) {
    if (!note.anchor) return;
    const point = positions.get(note.id);
    const {x, y} = note.anchor;
    if (point?.x !== x || point.y !== y || (point.scale ?? 1) !== note.scale) {
      positions.delete(note.id);
      positions.set(note.id, {x,y,scale:note.scale});
      if (positions.size > positionLimit) positions.delete(positions.keys().next().value!);
      positionsDirty = true;
    }
    void flushPositions();
  }

  function send(note: Note, state: string, extra = {}) {
    const workbench = main();
    if (workbench && !workbench.isDestroyed() && !workbench.webContents.isDestroyed()) {
      workbench.webContents.send(notice, {id:note.id, token:note.token, state, ...extra});
    }
  }

  function parse(url: string) {
    const target = URL.parse(url);
    if (!target || target.origin !== origin || target.pathname !== page || target.username || target.password || target.hash) return;
    const id = target.searchParams.get('panel'), token = target.searchParams.get('key');
    if (!id || !token || !profile(id) || !sessionPattern.test(token) || target.searchParams.size !== 2) return;
    return {id, token};
  }

  function displayRect(anchor: Point) {
    return screen.getDisplayNearestPoint(anchor).workArea;
  }

  function noteSize(note: Note) {
    const expanded = note.layout?.expanded === true;
    return {width:expanded ? profile(note.id)!.width : compactWidth,
      height:expanded ? Math.max(headerHeight, Math.min(710,note.layout!.height)) : headerHeight};
  }

  function arrange(note: Note, position?: Point, workArea?: Rectangle) {
    const bounds = note.window.getBounds();
    const anchor = position ?? note.anchor ?? bounds;
    const work = workArea ?? displayRect(anchor);
    const {width,height} = noteSize(note);
    const zoom = Math.min(note.scale,work.width / width,work.height / height);
    if (Math.abs(note.window.webContents.getZoomFactor() - zoom) > .0001) note.window.webContents.setZoomFactor(zoom);
    // Keep the collapsed anchor separately so opening at a screen edge is reversible.
    const next = fitNote(anchor,width * zoom,height * zoom,work);
    const applied = note.requestedBounds;
    if (!applied || applied.x !== next.x || applied.y !== next.y ||
        applied.width !== next.width || applied.height !== next.height) {
      note.window.setBounds(next);
      note.requestedBounds = next;
    }
    const shape = `${next.width}/${next.height}/${zoom}`;
    if (process.platform === 'win32' && note.shape !== shape) {
      note.shape = shape;
      // The sprig overhangs the paper. Leave the invisible corners of that
      // strip outside the input area, without making the note click-through.
      const strip = Math.max(1, Math.round(13 * zoom));
      const top = Math.max(0, Math.round(9 * zoom));
      const span = Math.min(next.height - top, Math.ceil(33 * zoom));
      try {
        note.window.setShape([{x:strip,y:0,width:next.width - strip,height:next.height},
          {x:0,y:top,width:strip,height:span}]);
      } catch (error) {
        void diagnostics.report('floating-note', error);
      }
    }
  }

  function updateResize() {
    const active = resize;
    if (!active || active.note.window.isDestroyed()) return;
    const {note,edge,cursor,bounds,zoom} = active;
    const point = screen.getCursorScreenPoint();
    if (point.x === active.lastCursor.x && point.y === active.lastCursor.y) return;
    active.lastCursor = point;
    const dx = (point.x - cursor.x) * edge.x;
    const dy = (point.y - cursor.y) * edge.y;
    const w = edge.x ? bounds.width : 0;
    const h = edge.y ? bounds.height : 0;
    const work = screen.getDisplayMatching(bounds).workArea;
    const size = noteSize(note);
    const limit = Math.min(work.width / size.width,work.height / size.height,1.5);
    const scale = Math.min(limit,clampScale(zoom * (1 + (dx * w + dy * h) / (w * w + h * h))));
    const pointAtEdge = {
      x:bounds.x + (bounds.width - size.width * scale) * (1 - edge.x) / 2,
      y:bounds.y + (bounds.height - size.height * scale) * (1 - edge.y) / 2,
    };
    note.scale = clampScale(scale);
    arrange(note,pointAtEdge,work);
    note.anchor = note.window.getBounds();
  }

  function endResize(cancelled: boolean) {
    const active = resize;
    if (!active) return;
    clearInterval(active.ticker);
    if (!cancelled) updateResize();
    resize = undefined;
    const {note} = active;
    if (note.window.isDestroyed()) return;
    if (!cancelled) { remember(note); return; }
    note.scale = active.scale;
    note.anchor = active.anchor;
    arrange(note);
  }

  function stopGesture() {
    const stopped = gesture;
    if (!stopped) return;
    if (stopped.ticker) clearInterval(stopped.ticker);
    gesture = undefined;
    if (stopped.phase !== 'hidden') send(stopped.note, 'dock-target', {gestureId:stopped.id, phase:'hidden'});
    return stopped;
  }

  function close(note: Note) {
    if (gesture?.note === note) stopGesture();
    if (resize?.note === note) endResize(true);
    if (!note.window.isDestroyed()) note.window.destroy();
  }

  function restoreWorkArea() {
    for (const note of notes.values()) {
      if (note.committed && !note.window.isDestroyed() && gesture?.note !== note && resize?.note !== note) {
        arrange(note);
        note.anchor = note.window.getBounds();
      }
    }
  }
  screen.on('display-removed', restoreWorkArea);
  screen.on('display-metrics-changed', restoreWorkArea);

  function updateGesture() {
    const active = gesture;
    if (!active || active.note.window.isDestroyed()) return;
    const {note, source} = active;
    const cursor = screen.getCursorScreenPoint();
    const position = {x:cursor.x - active.offset.x, y:cursor.y - active.offset.y};
    if (source === 'workbench') {
      if (!note.ready) return;
      const workbench = main();
      const outside = workbench && !noteContains(cursor, workbench.getBounds(), 6);
      if (outside) {
        arrange(note, position);
        if (!note.window.isVisible()) note.window.showInactive();
      } else if (note.window.isVisible()) note.window.hide();
      return;
    }
    const workbench = main();
    const target = workbench && targetRect(active.target, workbench);
    const phase = target && containsDockTarget(cursor, target) ? 'armed' :
      target && workbench && noteContains(cursor, workbench.getContentBounds(), 24) ? 'visible' : 'hidden';
    // Leave a small buffer before allowing the halo to play again.
    if (!target || !noteContains(cursor, target, 10)) active.pulseReady = true;
    if (phase !== active.phase) {
      active.phase = phase;
      const pulse = phase === 'armed' && active.pulseReady;
      if (pulse) active.pulseReady = false;
      send(note, 'dock-target', {gestureId:active.id, phase, pulse});
    }
    arrange(note, position);
  }

  function pixels(value: unknown, fallback = 0) {
    return typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : fallback;
  }

  function targetRect(value: unknown, workbench: BrowserWindow): DockTarget | undefined {
    if (!value || typeof value !== 'object' || workbench.isDestroyed() ||
        workbench.isMinimized() || !workbench.isVisible()) return;
    const input = value as Rectangle & {cut?: number};
    if (![input.x, input.y, input.width, input.height].every(Number.isFinite)) return;
    const bounds = workbench.getContentBounds();
    const zoom = workbench.webContents.getZoomFactor();
    const x = pixels(input.x * zoom, -1), y = pixels(input.y * zoom, -1);
    const width = Math.min(bounds.width - x, pixels(input.width * zoom));
    const height = Math.min(bounds.height - y, pixels(input.height * zoom));
    if (x < 0 || y < 0 || width < 1 || height < 1) return;
    const scaledCut = typeof input.cut === 'number' ? pixels(input.cut * zoom) : 0;
    const cut = Math.max(0, Math.min(scaledCut, width / 2, height / 2));
    return {x:bounds.x + x, y:bounds.y + y, width, height, cut};
  }

  ipcMain.handle(channel, async (event, action:unknown, input:unknown) => {
    const workbench = main();
    const route = URL.parse(event.senderFrame?.url ?? '');
    if (disposed || !workbench || workbench.isDestroyed() || event.sender !== workbench.webContents ||
        event.senderFrame !== workbench.webContents.mainFrame || route?.origin !== origin ||
        !['/', '/index.html'].includes(route.pathname)) throw new Error('悬浮便签只能由工作台管理');
    const value = (input && typeof input === 'object' ? input : {}) as Record<string, unknown>;
    if (action === 'focus-workbench') {
      if (workbench.isMinimized()) workbench.restore();
      workbench.show();
      return true;
    }
    if (action === 'mode') {
      if (typeof value.mode !== 'string' || !modes.has(value.mode)) return false;
      if (value.mode !== mode && gesture) {
        const ended = stopGesture()!;
        if (!ended.note.committed) close(ended.note);
      }
      if (value.mode !== mode && resize) endResize(true);
      mode = value.mode;
      for (const note of notes.values()) {
        if (note.committed && profile(note.id)?.modes.includes(mode)) note.mode = mode;
        if (note.mode !== mode) note.window.hide();
        else if (note.committed) { arrange(note); note.window.showInactive(); }
      }
      return true;
    }
    const note = typeof value.id === 'string' ? notes.get(value.id) : undefined;
    if (!note || note.token !== value.token || note.window.isDestroyed()) return false;
    if (action === 'prepare') {
      note.ready = true;
      updateGesture();
      return true;
    }
    if (action === 'start') {
      if (!note.committed) await positionsReady;
      if (gesture || resize || note.mode !== mode || typeof value.gestureId !== 'string' || !sessionPattern.test(value.gestureId)) {
        return false;
      }
      if (disposed || note.window.isDestroyed() || workbench.isDestroyed()) return false;
      if (!note.committed) note.scale = positions.get(note.id)?.scale ?? 1;
      const bounds = note.window.getBounds(), cursor = screen.getCursorScreenPoint();
      const source = note.committed ? 'floating' : 'workbench';
      const workbenchZoom = workbench.webContents.getZoomFactor();
      gesture = {id:value.gestureId, note, source, origin:bounds, phase:'hidden', pulseReady:true,
        offset:source === 'floating' ? {x:cursor.x - bounds.x, y:cursor.y - bounds.y}
          : {x:Math.max(0, Math.min(96, pixels(value.x, 28))) * workbenchZoom,
            y:Math.max(0, Math.min(48, pixels(value.y, 24))) * workbenchZoom},
        target:value.target};
      gesture.ticker = setInterval(updateGesture, 16);
      updateGesture();
      return true;
    }
    if (action === 'dock-target') {
      if (gesture?.note !== note || gesture.id !== value.gestureId || gesture.source !== 'floating') return false;
      gesture.target = value.target;
      updateGesture();
      return true;
    }
    if (action === 'drop' || action === 'cancel') {
      if (gesture?.note !== note || gesture.id !== value.gestureId) return false;
      if (action === 'drop') {
        if (gesture.source === 'floating') gesture.target = value.target;
        updateGesture();
      }
      const ended = stopGesture()!;
      if (ended.source === 'workbench') {
        const cursor = screen.getCursorScreenPoint();
        if (action === 'drop' && !noteContains(cursor, workbench.getBounds(), 6)) {
          note.anchor = {x:cursor.x - ended.offset.x, y:cursor.y - ended.offset.y};
          note.approved = true;
          return 'float';
        }
        close(note);
      } else if (action === 'drop' && ended.phase === 'armed') {
        note.window.hide();
        return 'dock';
      } else if (action === 'cancel') {
        note.requestedBounds = undefined;
        note.window.setBounds(ended.origin);
      } else {
        note.anchor = note.window.getBounds();
        remember(note);
      }
      return false;
    }
    if (action === 'keyboard-float' && !note.committed && note.mode === mode) {
      await positionsReady;
      if (disposed || note.window.isDestroyed() || note.mode !== mode) return false;
      const target = targetRect(value.target, workbench) ?? workbench.getContentBounds();
      const saved = positions.get(note.id);
      note.anchor = saved ?? {x:target.x + 18, y:target.y + 18};
      note.scale = saved?.scale ?? 1;
      note.approved = true;
      return true;
    }
    if (action === 'commit' && note.approved && note.ready && !note.committed && note.mode === mode) {
      try {
        arrange(note);
        note.window.setIgnoreMouseEvents(false);
        if (value.focus === true) note.window.show();
        else note.window.showInactive();
        note.anchor = note.window.getBounds();
        note.committed = true;
        clearTimeout(note.deadline);
        remember(note);
      } catch (error) {
        close(note);
        void diagnostics.report('floating-note', error);
        return false;
      }
      return true;
    }
    if (action === 'dispose') { close(note); return true; }
    if (!note.committed || note.mode !== mode) return false;
    if (action === 'layout') {
      note.layout = {expanded:value.open === true, height:pixels(value.height, headerHeight)};
      if (!gesture && resize?.note !== note) arrange(note);
      return true;
    }
    if (action === 'resize-start') {
      const edge = typeof value.edge === 'string' && resizeEdges.get(value.edge);
      if (!edge || gesture || resize) return false;
      const cursor = screen.getCursorScreenPoint();
      resize = {note,edge,cursor,lastCursor:cursor,bounds:note.window.getBounds(),
        anchor:note.anchor,scale:note.scale,zoom:note.window.webContents.getZoomFactor(),
        ticker:setInterval(updateResize,16)};
      return true;
    }
    if (action === 'resize-end' || action === 'resize-cancel') {
      if (resize?.note !== note) return false;
      endResize(action === 'resize-cancel');
      return true;
    }
    if (action === 'locate') { note.window.show(); return true; }
    if (action === 'menu') {
      const pin = note.window.isAlwaysOnTop();
      Menu.buildFromTemplate([
        {label:'放回工作台', click:() => send(note, 'return', {focus:true})},
        {label:'置顶', type:'checkbox', checked:pin, click: item => note.window.setAlwaysOnTop(item.checked)},
        {label:'显示大小', submenu:[['缩小',-.1],['放大',.1],['恢复大小',0]].map(([label,step]) => ({
          label:String(label), click:() => {
            if (note.window.isDestroyed() || gesture || resize) return;
            note.scale = step ? clampScale(Math.round((note.scale + Number(step)) * 100) / 100) : 1;
            arrange(note);
            remember(note);
          },
        }))},
      ]).popup({window:note.window});
      return true;
    }
    return false;
  });

  return {
    matches(url: string) { return Boolean(parse(url)); },
    allow(url: string): Electron.WindowOpenHandlerResponse {
      const request = parse(url);
      if (disposed || !request || notes.has(request.id) || notes.size >= 16 || !profile(request.id)?.modes.includes(mode)) {
        return {action:'deny'};
      }
      return {action:'allow', overrideBrowserWindowOptions: {
        width:compactWidth, height:headerHeight, show:false, frame:false, transparent:true,
        backgroundColor:'#00000000', hasShadow:false, resizable:false, skipTaskbar:true,
        alwaysOnTop:false, fullscreenable:false, maximizable:false, minimizable:false, autoHideMenuBar:true,
        webPreferences:{sandbox:true, contextIsolation:true, nodeIntegration:false, webSecurity:true, zoomMode:'isolated'},
      }};
    },
    attach(window: BrowserWindow, url: string) {
      const request = parse(url);
      if (!request || notes.has(request.id) || notes.size >= 16 || !profile(request.id)?.modes.includes(mode) || disposed) {
        window.destroy();
        return;
      }
      const note: Note = {...request, mode, window, ready:false, committed:false, approved:false, scale:positions.get(request.id)?.scale ?? 1,
        deadline:setTimeout(() => close(note), 6000)};
      notes.set(note.id, note);
      window.removeMenu();
      window.setIgnoreMouseEvents(true);
      const child = window.webContents;
      child.setWindowOpenHandler(() => ({action:'deny'}));
      child.on('will-frame-navigate', e => {
        if (!e.isMainFrame || e.url !== url) e.preventDefault();
      });
      child.on('will-redirect', e => {
        if (!e.isMainFrame || e.url !== url) e.preventDefault();
      });
      child.on('will-attach-webview', e => e.preventDefault());
      child.on('did-fail-load', (_event, code, _description, _url, isMainFrame) => {
        // ERR_ABORTED is expected when the user cancels an incomplete drag.
        if (!isMainFrame || code === -3 || window.isDestroyed()) return;
        void diagnostics.report('floating-note', new Error('独立便签页面加载失败'));
        close(note);
      });
      child.on('render-process-gone', (_event, details) => {
        if (details.reason !== 'clean-exit') void diagnostics.report('floating-note', new Error('悬浮便签：' + details.reason));
        close(note);
      });
      window.on('closed', () => {
        clearTimeout(note.deadline);
        if (gesture?.note === note) stopGesture();
        if (resize?.note === note) endResize(true);
        if (notes.get(note.id) !== note) return;
        notes.delete(note.id);
        send(note, 'closed');
      });
    },
    owns(contents: WebContents | null) {
      return !!contents && [...notes.values()].some(note => !note.window.isDestroyed() && note.window.webContents === contents);
    },
    closeAll() { for (const note of notes.values()) close(note); },
    async dispose() {
      disposed = true;
      ipcMain.removeHandler(channel);
      screen.removeListener('display-removed', restoreWorkArea);
      screen.removeListener('display-metrics-changed', restoreWorkArea);
      for (const note of notes.values()) close(note);
      await flushPositions();
    },
  };
}
