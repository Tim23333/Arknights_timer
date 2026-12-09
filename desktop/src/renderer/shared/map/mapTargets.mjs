import {polygonBounds,polygonContains} from './projection.mjs';
import {tileBlackboard} from './blackboard.mjs';

const position = (element,x,y,w,h) => Object.assign(element.style,
  {left:x+'px',top:y+'px',width:w+'px',height:h+'px'});

export function createMapTargets(scene,tileHost,unitHost,routeHost,detail,cells,options) {
  const interaction = options.interaction;
  const units = new Map();
  const annotated = new Map();
  let selected = null, cursor = null, hovered = null, hoverTile = null, scale = 1, drawnUnits = [];
  const append = (parent,className) => {
    const target = scene.ownerDocument.createElement('span');
    target.className = className;
    parent.append(target);
    return target;
  };

  // A proxy is needed for focus and planner popovers; there are no decorative
  // faces, portraits or labels in the hit-test DOM.
  function tileTarget(cell,placeholder = false) {
    const target = cell.target ??= append(tileHost,'map-cell-target');
    const {x,y,width,height} = cell.bounds = polygonBounds(cell.top);
    position(target,x,y,width,height);
    target.style.clipPath = `polygon(${cell.top.map(p => `${p.x-x}px ${p.y-y}px`).join(',')})`;
    target.dataset.cell = cell.key;
    if (placeholder || !cell.tile) { target.setAttribute('aria-hidden','true'); return target; }
    target.removeAttribute('aria-hidden');
    target.dataset.key = cell.tile.tileKey;
    target.tabIndex = 0;
    target.setAttribute('role','button');
    target.setAttribute('aria-label',`${cell.tile.col},${cell.tile.row} ${cell.tile.tileKey}`);
    target.title = cell.info.caption;
    return target;
  }

  function title(unit) {
    const {item,old,source} = unit;
    return interaction ? `${item.name} · ${item.directionName || ''}` :
      `${item.name||item.enemyId||item.characterId||item.id} · (${item.x}, ${item.y})\n${old?'旧 · ':''}来源 F${item.displayFrame??source.sourceFrame??'未知'}`;
  }

  function showDetails(cell) {
    const tile = cell.tile;
    if (!tile) return;
    const bb = tileBlackboard(tile,'timeline');
    const text = `(${tile.col}, ${tile.row}) · ${tile.tileKey}\n高度 ${tile.heightType??'未知'} · 建造类型 ${tile.buildableType??'未知'} · 通行掩码 ${tile.passableMask??'未知'}\n${bb.provenance}\nblackboard: ${JSON.stringify(bb.board.entries)}${bb.board.issues.length?'\n'+bb.board.issues.join('；'):''}\n地块许可不等于此刻可部署；参数不等于当前地块模式。`;
    if (detail.textContent !== text) detail.textContent = text;
    detail.hidden = false;
  }
  function setTitle(element,text) { if (element.title !== text) element.title = text; }

  function eventCell(event) {
    const target = event.target.closest('[data-cell]');
    if (target) return cells.get(target.dataset.cell);
    if (scene.tabIndex !== 0) return null;
    const bounds = scene.getBoundingClientRect();
    const x = (event.clientX-bounds.left)/scale, y = (event.clientY-bounds.top)/scale;
    let found;
    for (const cell of cells.values()) if (polygonContains(cell.top,x,y)) found = cell;
    return found;
  }
  function hoverAt(event) {
    const target = event.target.closest('[data-unit-key]');
    hovered = target?.dataset.unitKey ?? null;
    const proxy = units.get(hovered)?.unit;
    const cell = eventCell(event);
    if (proxy) {
      if (hoverTile) setTitle(hoverTile.target,hoverTile.info?.caption || '');
      hoverTile = null;
      setTitle(scene,'');
      setTitle(target,title(proxy));
      return;
    }
    // Non-interactive units are picked from the canvas coordinates; no target
    // is created or moved for each enemy while the map is playing.
    const bounds = scene.getBoundingClientRect();
    const x = (event.clientX-bounds.left)/scale, y = (event.clientY-bounds.top)/scale;
    const hit = drawnUnits.findLast(({center,size,interactive}) => !interactive &&
      Math.abs(x-center.x) <= size/2 && Math.abs(y-center.y) <= size/2);
    if (hoverTile && hoverTile !== cell) setTitle(hoverTile.target,hoverTile.info?.caption || '');
    hoverTile = cell?.target ? cell : null;
    if (hoverTile) setTitle(hoverTile.target,hit ? title(hit) : hoverTile.info?.caption || '');
    else setTitle(scene,hit ? title(hit) : cell?.info?.caption || '');
  }
  function activate(event) {
    const marker = event.target.closest('[data-unit-key]');
    const unit = marker && units.get(marker.dataset.unitKey)?.unit;
    if (unit?.interactive) {
      if (interaction?.onMarker && unit.item.kind === 'ally') interaction.onMarker(unit.item,marker);
      else options.onRange(unit.key);
      return;
    }
    const cell = event.type === 'keydown' && event.target === scene ? cursor : unit?.cell ?? eventCell(event);
    if (!cell?.tile) return;
    if (interaction) { interaction.onTile?.(cell.tile,cell.target || tileTarget(cell)); return; }
    cells.get(selected)?.target?.classList.remove('selected');
    selected = cell.key;
    cell.target?.classList.add('selected');
    showDetails(cell);
  }
  scene.addEventListener('click',event => { if (!routeHost.contains(event.target)) activate(event); });
  scene.addEventListener('keydown',event => {
    if (event.defaultPrevented || routeHost.contains(event.target)) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault(); activate(event); return;
    }
    if (event.target !== scene) return;
    const direction = {ArrowUp:[1,0],ArrowDown:[-1,0],ArrowLeft:[0,-1],ArrowRight:[0,1]}[event.key];
    if (!direction) return;
    event.preventDefault();
    const {row,col} = cursor?.tile || {row:0,col:0};
    cursor = cells.get(`${row+direction[0]}:${col+direction[1]}`) || cursor || cells.get('0:0');
    if (cursor?.tile) {
      scene.setAttribute('aria-label',cursor.info.caption);
      showDetails(cursor);
    }
  });
  scene.addEventListener('pointermove',hoverAt,{passive:true});
  scene.addEventListener('pointerleave',() => {
    if (hoverTile) setTitle(hoverTile.target,hoverTile.info?.caption || '');
    setTitle(scene,'');
    hovered = hoverTile = null;
  });
  if (interaction?.onDrop) for (const type of ['dragover','drop']) {
    scene.addEventListener(type,event => {
      const cell = eventCell(event);
      if (!cell?.tile || !interaction.canDrop?.(cell.tile)) return;
      event.preventDefault();
      if (type === 'dragover') event.dataTransfer.dropEffect = 'move';
      else interaction.onDrop(cell.tile,cell.target || tileTarget(cell));
    });
  }

  return {
    fit(nextScale) { scale = nextScale; },
    terrain(placeholder,grid) {
      const sparse = cells.size > 1024;
      if (sparse && !placeholder) scene.tabIndex = 0;
      else scene.removeAttribute('tabindex');
      scene.setAttribute('role',placeholder ? 'img' : 'group');
      scene.setAttribute('aria-label',placeholder ? '空棋盘，暂无地图数据' : `关卡地图，${grid.rows} 行 ${grid.cols} 列`);
      if (!sparse) for (const cell of cells.values()) tileTarget(cell,placeholder);
      if (selected && !interaction && cells.has(selected)) showDetails(cells.get(selected));
    },
    annotate(overlay) {
      for (const [key,target] of annotated) if (!overlay.has(key)) {
        delete target.dataset.kind;
        annotated.delete(key);
      }
      for (const [key,value] of overlay) {
        const target = cells.get(key)?.target;
        if (!target) continue;
        if (target.dataset.kind !== value.kind) target.dataset.kind = value.kind;
        annotated.set(key,target);
      }
    },
    units(next) {
      drawnUnits = next;
      const wanted = new Set();
      for (const unit of next) {
        const {key,item,center,size,cell,interactive} = unit;
        if (!interactive) continue;
        wanted.add(key);
        const record = units.get(key) ?? {target:append(unitHost,'live-unit map-unit-target ' + item.kind)};
        const {target,unit:previous} = record;
        const geometryChanged = !previous || previous.center.x !== center.x || previous.center.y !== center.y ||
          previous.size !== size || previous.cell !== cell;
        const parent = interaction && cell.target ? cell.target : unitHost;
        if (geometryChanged || target.parentNode !== parent) {
          if (target.parentNode !== parent) parent.append(target);
          const origin = parent === unitHost ? {x:0,y:0} : cell.bounds;
          position(target,center.x-origin.x-size/2,center.y-origin.y-size/2,size,size);
          if (target.dataset.unitCell !== cell.key) target.dataset.unitCell = cell.key;
        }
        const name = interactive ? `${item.name||unit.visual?.definition.name||item.id}：${interaction ? '部署选项' : '查看配置范围'}` : '';
        if (!previous) target.dataset.unitKey = key;
        if (name !== record.name) {
          target.tabIndex = 0;
          target.setAttribute('role','button');
          target.setAttribute('aria-label',name);
        }
        if (geometryChanged || key === hovered || !previous || previous.old !== unit.old ||
            previous.item.name !== item.name || previous.item.directionName !== item.directionName) setTitle(target,title(unit));
        record.unit = unit;
        record.name = name;
        units.set(key,record);
      }
      for (const [key,record] of units) if (!wanted.has(key)) { record.target.remove(); units.delete(key); }
    },
    clear() {
      selected = cursor = hovered = hoverTile = null;
      drawnUnits = [];
      units.clear();
      annotated.clear();
      tileHost.replaceChildren();
      unitHost.replaceChildren();
      detail.hidden = true;
      detail.textContent = '';
    },
  };
}
