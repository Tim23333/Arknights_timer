import {createDomMapRenderer,defaultEmptyGrid,markerAnchor} from './domRenderer.mjs';
import {createBoardProjection} from './projection.mjs';
import {describeTile,drawAnnotations,drawTerrain,drawUnits} from './canvasLayers.mjs';
import {createMapTargets} from './mapTargets.mjs';
import {operatorVisual,operatorRange} from './operators.mjs';
import {createRouteOverlay} from './routeOverlay.mjs';
import {acquireMapVisuals,deviceId} from './visuals.mjs';
import {reportDiagnostic} from '../api/diagnostics.mjs';
import {createCanvasBudget} from './canvasBudget.mjs';

export {defaultEmptyGrid,markerAnchor};
const TERRAIN = 1, ANNOTATIONS = 2, UNITS = 4, ALL = 7;
const cellKey = (row,col) => `${row}:${col}`;
const SLEEP_DELAY_MS = 2000;
const MAX_PIXELS_PER_LAYER = 3000000;
const MAX_BACKING_EDGE = 16384;

export function createMapRenderer(host, options = {}) {
  const doc = host.ownerDocument;
  const layers = ['terrain','annotations','units'].map(name => {
    const canvas = doc.createElement('canvas');
    canvas.className = 'map-canvas';
    canvas.width = canvas.height = 0;
    canvas.dataset.mapLayer = name;
    canvas.setAttribute('aria-hidden','true');
    return {canvas,context:canvas.getContext('2d')};
  });
  if (layers.some(layer => !layer.context)) return createDomMapRenderer(host,options);
  return createCanvasMap(host,layers,options);
}

function createCanvasMap(host,layers,{portrait = (_, visual) => visual?.icon, emptyGrid, interaction,
  preferPortrait = false, adaptiveDepth = false, onRealTimeChange} = {}) {
  const doc = host.ownerDocument, note = host.closest('details.index-note');
  let win = doc.defaultView;
  const root = host.attachShadow({mode:'open'});
  function add(parent,tag,className = '') {
    const element = doc.createElement(tag);
    element.className = className;
    parent.append(element);
    return element;
  }
  for (const file of ['./map.css','../components/switch.css']) {
    const link = add(root,'link');
    link.rel = 'stylesheet';
    link.href = new URL(file,import.meta.url).href;
  }
  const controls = add(root,'div','controls');
  function mapSwitch(label, checked = true) {
    const wrap = add(controls,'label','map-switch');
    const input = add(wrap,'input');
    input.type = 'checkbox';
    input.setAttribute('role','switch');
    input.checked = checked;
    wrap.append(label);
    return input;
  }
  const depth = mapSwitch('立体视图'), coords = mapSwitch('显示坐标');
  const realTime = onRealTimeChange && mapSwitch('实时渲染',false);
  const realTimeEnabled = () => realTime?.checked ?? true;
  const viewport = add(root,'div','viewport canvas-map-viewport');
  const sizer = add(viewport,'div','sizer');
  const scene = add(sizer,'div','scene canvas-map-scene map_render_hover');
  scene.dataset.renderer = 'canvas';
  scene.append(...layers.map(layer => layer.canvas));
  const tileHost = add(scene,'div','map-cell-targets');
  const routeHost = add(scene,'div','map-route-plane');
  const unitHost = add(scene,'div','map-unit-targets');
  const detail = add(root,'pre','detail tile-inspection');
  detail.hidden = true;

  const cells = new Map();
  let units = [], annotations = new Map(), range = new Map(), selectedUnit = null;
  let latest = null, displayed = null, projection = null, fit = null, fitDirty = true, depthOverride;
  let renderedTiles = null, renderedInput = null;
  let unitsEnabled = realTimeEnabled();
  let art = null, artLease, artKey, artToken = 0, retryArtAfter = 0;
  let routes = null, routeInput = null, routeDirty = false, replay = false;
  let active = true, offscreen = false, disposed = false, frame = 0, dirty = 0;
  let sleepTimer = 0, dormant = false;
  const budget = createCanvasBudget(() => {if (!active || offscreen) sleep();},() => {
    fitDirty = true;
    schedule();
  });
  const images = createImages(host,invalidate);
  const targets = createMapTargets(scene,tileHost,unitHost,routeHost,detail,cells,{
    interaction,onRange(key) { selectedUnit = key; updateRange(); },
  });

  function schedule() {
    if (!frame && active && !offscreen && !disposed) frame = win.requestAnimationFrame(flush);
  }
  function invalidate(mask) {
    dirty |= mask;
    schedule();
  }
  function resetScene(clearSelection = true) {
    targets.clear();
    cells.clear();
    routes?.destroy();
    routes = null;
    units = [];
    range = new Map();
    if (clearSelection) selectedUnit = null;
    delete scene.dataset.previewRangeCount;
    renderedTiles = renderedInput = null;
  }
  function setProjection(grid,depthEnabled) {
    projection = createBoardProjection(grid.rows,grid.cols,depthEnabled);
    fit = null;
    depth.checked = depthEnabled;
    scene.classList.toggle('map_render_hover',depthEnabled);
    scene.classList.toggle('flat-live-terrain',adaptiveDepth && !depthEnabled);
    scene.style.width = projection.width + 'px';
    scene.style.height = projection.height + 'px';
    Object.assign(routeHost.style,{
      left:projection.planeLeft+'px', top:projection.planeTop+'px',
      width:projection.planeWidth+'px', height:projection.planeHeight+'px',
      transform:depthEnabled ? `perspective(${projection.distance}px) rotateX(30deg)` : '',
    });
  }
  function fitLayers() {
    if (!fitDirty && fit) return true;
    const available = viewport.clientWidth - 4;
    if (available <= 0) return false;
    fitDirty = false;
    const {left,top,width,height} = projection.extent;
    const scale = Math.min(1,available/width);
    const ratio = Math.min(win.devicePixelRatio || 1,2,Math.sqrt(MAX_PIXELS_PER_LAYER/(width*height*scale*scale)),
      MAX_BACKING_EDGE / (Math.max(width,height) * scale));
    const idealWidth = Math.max(1,Math.floor(width*scale*ratio));
    const idealHeight = Math.max(1,Math.floor(height*scale*ratio));
    const availablePixels = Math.floor(budget.available(idealWidth*idealHeight*layers.length) / layers.length);
    if (!availablePixels) return false;
    const resolution = Math.min(1,Math.sqrt(availablePixels/(idealWidth*idealHeight)));
    const backingWidth = Math.min(availablePixels,Math.max(1,Math.floor(idealWidth*resolution)));
    const backingHeight = Math.min(Math.floor(availablePixels/backingWidth),Math.max(1,Math.floor(idealHeight*resolution)));
    if (fit?.scale === scale && fit.width === backingWidth && fit.height === backingHeight) return true;
    fit = {scale,width:backingWidth,height:backingHeight};
    targets.fit(scale);
    sizer.style.width = width*scale+'px';
    sizer.style.height = height*scale+'px';
    scene.style.transform = `translate(${-left*scale}px,${-top*scale}px) scale(${scale})`;
    for (const {canvas} of layers) {
      Object.assign(canvas.style,{left:left+'px',top:top+'px',width:width+'px',height:height+'px'});
      // Clear the old buffer before growing either edge, avoiding a transient
      // intermediate image that uses one large edge from each allocation.
      canvas.width = 0;
      canvas.height = backingHeight;
      canvas.width = backingWidth;
    }
    budget.commit(backingWidth*backingHeight*layers.length);
    dirty |= ALL;
    return true;
  }
  function paint(layer, draw) {
    const {canvas,context} = layers[Math.log2(layer)];
    const {left,top,width,height} = projection.extent;
    const sx = canvas.width/width, sy = canvas.height/height;
    context.resetTransform();
    context.clearRect(0,0,canvas.width,canvas.height);
    context.setTransform(sx,0,0,sy,-left*sx,-top*sy);
    draw(context);
  }
  function flush() {
    frame = 0;
    if (disposed || !active || offscreen || !latest) return;
    dormant = false;
    const {view,grid,placeholder} = latest;
    const depthEnabled = depthOverride ?? (!adaptiveDepth ||
      (grid.rows*grid.cols < 192 && Math.max(grid.rows,grid.cols) <= 24));
    const newScene = !sameScene(displayed,latest);
    const newProjection = newScene || !projection || displayed.depth !== depthEnabled;
    if (newScene) resetScene();
    if (newProjection) setProjection(grid,depthEnabled);
    if (!fitLayers()) return;
    displayed = {...latest,depth:depthEnabled};
    if (!placeholder) loadArt(view.snapshotId);
    const tileInput = placeholder ? null : view.tiles;
    const terrainChanged = newProjection || !sameTiles(renderedTiles,tileInput);
    if (terrainChanged) {
      projectTiles(tileInput,grid,placeholder,depthEnabled);
      dirty |= ALL;
    }
    renderedTiles = tileInput;
    const renderUnits = realTimeEnabled();
    if (unitsEnabled !== renderUnits || renderUnits && (terrainChanged || renderedInput !== view)) {
      projectUnits(view,placeholder || !renderUnits,depthEnabled);
      renderedInput = view;
      unitsEnabled = renderUnits;
    }
    if (dirty & TERRAIN) paint(TERRAIN,ctx => drawTerrain(ctx,cells.values(),art,images,coords.checked));
    if (dirty & ANNOTATIONS) {
      const overlay = range.size ? new Map([...annotations,...range]) : annotations;
      targets.annotate(overlay);
      paint(ANNOTATIONS,ctx => drawAnnotations(ctx,cells,overlay));
    }
    if (dirty & UNITS) paint(UNITS,ctx => drawUnits(ctx,units,images,art));
    dirty = 0;
    if (!routes) {
      routes = createRouteOverlay(routeHost,grid.cols,grid.rows);
      routes.setAnimationEnabled(renderUnits);
      routeDirty = true;
    }
    routes.setActive(true);
    if (routeDirty) {
      routes.update(routeInput?.routes ?? [],routeInput?.select);
      routeDirty = false;
    }
    if (replay) { replay = false; routes.replay(); }
  }

  function projectTiles(tiles,grid,placeholder,depthEnabled) {
    // Populate once in depth order, then iterate the same cells on subsequent terrain updates.
    if (!cells.size) for (let row=grid.rows-1;row>=0;row--) for (let col=0;col<grid.cols;col++) {
      const key = cellKey(row,col);
      cells.set(key,{key,row,col,coordinate:String.fromCharCode(65+row)+(col+1)});
    }
    for (const cell of cells.values()) cell.tile = null;
    for (const tile of tiles ?? []) {
      const cell = cells.get(cellKey(tile.row,tile.col));
      if (cell) cell.tile = tile;
    }
    for (const cell of cells.values()) {
      const {col,row,tile} = cell;
      cell.info = tile && describeTile(tile,art,depthEnabled);
      const lift = cell.info?.lift || 0;
      cell.ground = projection.quad(col,row);
      cell.top = lift ? projection.quad(col,row,lift) : cell.ground;
      cell.center = projection.point(col,row,lift);
    }
    targets.terrain(placeholder,grid);
  }
  function projectUnits(view,placeholder,depthEnabled) {
    const next = [];
    for (const item of placeholder ? [] : view.markers ?? []) {
      const anchor = markerAnchor(item.x,item.y,view.rows,view.cols);
      const cell = anchor && cells.get(cellKey(anchor.row,anchor.col));
      if (!cell) continue;
      const source = view.sources?.[item.kind === 'enemy' ? 'enemyLayout' : 'allyLayout'] ?? {};
      const device = deviceId(item), visual = operatorVisual(item), icon = portrait(item,visual) || '';
      const sprite = device && !(preferPortrait && icon) ? art?.visuals?.devices[device] : null;
      const center = projection.point(item.x,item.y,depthEnabled ? (cell.info?.lift || 0)+5 : 0);
      next.push({key:`${item.kind}:${item.id}`,kind:item.kind,item,source,center,cell,icon,sprite,visual,
        size:(sprite || icon ? 32 : 18)*center.scale,
        interactive:Boolean(visual || interaction?.onMarker && item.kind === 'ally'),
        old:source.state === 'last_known' || item.displayOld === true,
        label:(item.kind === 'enemy' ? '敌' : device ? '装' : '友')+(item.directionName || '')});
    }
    if (next.length !== units.length || next.some((unit,index) => !sameUnitDrawing(unit,units[index]))) dirty |= UNITS;
    units = next;
    targets.units(units);
    if (selectedUnit) updateRange();
  }
  function updateRange() {
    const item = units.find(unit => unit.key === selectedUnit)?.item;
    if (!item) selectedUnit = null;
    const next = new Map((item ? operatorRange(item).cells : []).map(point => [cellKey(point.row,point.col),{kind:'preview'}]));
    if (next.size !== range.size || [...next.keys()].some(key => !range.has(key))) {
      range = next;
      scene.dataset.previewRangeCount = String(range.size);
      dirty |= ANNOTATIONS;
      schedule();
    }
  }
  function loadArt(id) {
    const key = id || '';
    if (artKey === key && (!retryArtAfter || win.performance.now() < retryArtAfter)) return;
    const token = ++artToken;
    artLease?.release();
    artLease = null;
    if (art) { art = null; renderedTiles = renderedInput = null; }
    artKey = key;
    retryArtAfter = 0;
    void acquireMapVisuals(key).then(lease => {
      if (disposed || token !== artToken) {lease.release();return;}
      artLease = lease;
      art = lease.value;
      delete scene.dataset.visuals;
      renderedTiles = renderedInput = null;
      invalidate(TERRAIN | UNITS);
    }).catch(error => {
      if (disposed || token !== artToken) return;
      scene.dataset.visuals = 'unavailable';
      retryArtAfter = win.performance.now() + 30000;
      void reportDiagnostic('ui.asset_unavailable',error);
    });
  }

  function pause() {
    win.cancelAnimationFrame(frame);
    frame = 0;
    routes?.setActive(false);
  }
  function cancelSleep() {win.clearTimeout(sleepTimer);sleepTimer = 0;}

  function sleep() {
    cancelSleep();
    if (dormant) return;
    dormant = true;
    pause();
    for (const {canvas} of layers) canvas.width = canvas.height = 0;
    budget.release();
    images.clear();
    artToken++;
    artLease?.release();
    artLease = art = artKey = null;
    retryArtAfter = 0;
    projection = fit = null;
    fitDirty = true;
    resetScene(false);
    if (displayed) displayed = {session:displayed.session,grid:{rows:displayed.grid.rows,cols:displayed.grid.cols},
      placeholder:displayed.placeholder,depth:displayed.depth};
  }
  let resize, visibility;
  function observeVisibility([entry]) {
    offscreen = !entry.isIntersecting;
    if (offscreen) {
      viewport.style.containIntrinsicBlockSize = sizer.style.height || '300px';
      viewport.style.contentVisibility = 'hidden';
      pause();
      cancelSleep();
      sleepTimer = win.setTimeout(sleep,SLEEP_DELAY_MS);
    } else {
      cancelSleep();
      viewport.style.removeProperty('content-visibility');
      schedule();
    }
  }
  function bindViewport() {
    resize = new win.ResizeObserver(() => { fitDirty = true; schedule(); });
    resize.observe(viewport);
    visibility = typeof win.IntersectionObserver === 'function'
      ? new win.IntersectionObserver(observeVisibility, {rootMargin:'64px'}) : null;
    visibility?.observe(viewport);
  }
  function moveViewport() {
    const next = host.ownerDocument.defaultView;
    if (!next || next === win) return;
    pause();
    cancelSleep();
    resize.disconnect();
    visibility?.disconnect();
    win = next;
    offscreen = false;
    fitDirty = true;
    viewport.style.removeProperty('content-visibility');
    routes?.moveViewport();
    bindViewport();
    schedule();
  }
  bindViewport();
  note?.addEventListener('breeze-note-document-changed', moveViewport);
  depth.onchange = () => { depthOverride = depth.checked; schedule(); };
  coords.onchange = () => {
    scene.classList.toggle('hide-coords',!coords.checked);
    invalidate(TERRAIN);
  };
  if (realTime) realTime.onchange = () => {
    routes?.setAnimationEnabled(realTime.checked);
    onRealTimeChange();
    schedule();
  };
  for (const {canvas} of layers) canvas.addEventListener('contextrestored',() => invalidate(ALL));

  return {
    get realTimeEnabled() {return realTimeEnabled();},
    update(view,session,placeholderGrid = emptyGrid) {
      const placeholder = !view.available && Boolean(placeholderGrid);
      const grid = placeholder ? placeholderGrid : view;
      const available = (view.available || placeholder) && Number.isSafeInteger(grid.rows) &&
        Number.isSafeInteger(grid.cols) && grid.rows > 0 && grid.cols > 0 && grid.rows*grid.cols <= 65536;
      if (host.hidden !== !available) host.hidden = !available;
      const next = available ? {view,session,placeholder,grid} : null;
      const same = sameScene(latest,next);
      if (!same) {
        annotations = new Map();
        routeInput = null;
        replay = false;
        routes?.setActive(false);
      }
      if (next && same && !realTimeEnabled() && sameTiles(latest.view.tiles,view.tiles) &&
          latest.view.snapshotId === view.snapshotId) return;
      latest = next;
      if (next) schedule();
      else if (displayed) {
        sleep();
        resetScene();
        displayed = null;
      }
    },
    annotate(next) {
      if (next === annotations) return;
      annotations = next;
      invalidate(ANNOTATIONS);
    },
    showRoutes(routes = [],select) {
      if (routes === routeInput?.routes && select === routeInput.select) return;
      routeInput = {routes,select};
      routeDirty = true;
      schedule();
    },
    replayRoutes() { if (realTimeEnabled()) {replay = true; schedule();} },
    setActive(next) {
      if (active === next || disposed) return;
      active = next;
      if (next) {cancelSleep();schedule();}
      else sleep();
    },
    destroy() {
      disposed = true;
      sleep();
      resize.disconnect();
      visibility?.disconnect();
      note?.removeEventListener('breeze-note-document-changed', moveViewport);
      images.clear();
      resetScene();
      root.replaceChildren();
    },
  };
}

function sameScene(a,b) {
  return a === b || Boolean(a && b && a.session === b.session && a.placeholder === b.placeholder &&
    a.grid.rows === b.grid.rows && a.grid.cols === b.grid.cols);
}

function sameTiles(a,b) {
  return a === b || Boolean(a && b && a.length === b.length &&
    a.every((tile,index) => tile === b[index] || JSON.stringify(tile) === JSON.stringify(b[index])));
}

function sameUnitDrawing(a,b) {
  return a.center.x === b.center.x && a.center.y === b.center.y && a.size === b.size &&
    a.icon === b.icon && a.sprite === b.sprite && a.label === b.label && a.old === b.old && a.kind === b.kind;
}

function createImages(host, invalidate) {
  const entries = new Map();
  return {
    get(url,layers) {
      let entry = entries.get(url);
      if (!entry) {
        if (entries.size >= 256) {
          const key = entries.keys().next().value;
          entries.get(key).image.onload = null;
          entries.delete(key);
        }
        const image = host.ownerDocument.createElement('img');
        entry = {image,layers};
        entries.set(url,entry);
        image.referrerPolicy = 'no-referrer';
        image.onload = () => invalidate(entry.layers);
        image.src = url;
      }
      entry.layers |= layers;
      return entry.image.complete && entry.image.naturalWidth ? entry.image : null;
    },
    clear() {
      for (const entry of entries.values()) entry.image.onload = null;
      entries.clear();
    },
  };
}
