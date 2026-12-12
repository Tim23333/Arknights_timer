import {heatmap, routeWindow, spawnGroups, visibleRoutes} from './routes.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';

const textTime = value => Number(value.toFixed(2)) + ' 秒';

export function createRoutePanel(panel, board) {
  const find = name => panel.querySelector(`[data-deploy-${name}]`);
  const doc = panel.ownerDocument;
  const ui = Object.fromEntries(['mode','from','to','bounds','animate','speed','heat','replay','index','list']
    .map(name => [name,find(['mode','index','list'].includes(name) ? `route-${name}` : name)]));
  const prev = find('prev'), next = find('next'), section = find('routes'), mapHost = find('board');
  let paths = [], groups = [], index = 0, selected = '', config = null, pathBuilder, revision = 0;

  function active() {
    return routeWindow(groups,{index,mode:ui.mode.value,from:ui.from.value,to:ui.to.value});
  }

  function drawMap() {
    const visible = active();
    const options = {animated:ui.animate.checked,speed:ui.speed.value};
    const shown = board.routing ? visibleRoutes(paths,visible,selected,options) : [];
    ui.replay.disabled = !shown.some(route => route.selected && route.animated && route.geometry?.length > 0);
    const coverage = board.routing && ui.heat.checked ? heatmap(paths,visible.length ? visible : groups) : new Map();
    board.routeDisplay(shown,selectPath,coverage);
  }

  function selectPath(id) {
    const first = groups.findIndex(item => item.route === id);
    if (first >= 0) selectRow(first);
  }

  function drawList() {
    const slice = groups.slice(Math.max(0,index - 24),index + 25);
    const start = Math.max(0,index - 24);
    const focused = ui.list.contains(doc.activeElement);
    ui.list.replaceChildren(...slice.map((row,offset) => {
      const button = doc.createElement('button');
      button.type = 'button';
      button.className = 'button';
      button.textContent = `#${row.first}–${row.last} · ${config.enemyNames?.[row.key] || row.key} ×${row.count} · ${row.branch ? row.branch : `第 ${row.wave} 波 ${textTime(row.time)}`}${row.candidate ? ' · 候选' : ''}`;
      button.dataset.index = start + offset;
      button.setAttribute('aria-pressed',String(start+offset === index));
      button.addEventListener('click',() => selectRow(start+offset));
      return button;
    }));
    const control = ui.list.querySelector(`[data-index="${index}"]`);
    if (focused) control?.focus({preventScroll:true});
  }

  function draw() {
    const hasBounds = ['time','order'].includes(ui.mode.value);
    ui.bounds.hidden = !hasBounds;
    ui.index.value = `${groups.length ? index + 1 : 0}/${groups.length}`;
    prev.disabled = index <= 0;
    next.disabled = index + 1 >= groups.length;
    if (section.open) drawList();
    drawMap();
  }

  function selectRow(nextIndex) {
    if (nextIndex < 0 || nextIndex >= groups.length) return;
    const repeatRoute = nextIndex !== index && groups[nextIndex].route === selected;
    index = nextIndex;
    selected = groups[index].route;
    if (ui.mode.value === 'off') {
      ui.mode.value = 'single';
      ui.mode.dispatchEvent(new Event('change'));
    } else draw();
    if (repeatRoute) board.replayRoutes();
  }

  prev.addEventListener('click',() => selectRow(index - 1));
  next.addEventListener('click',() => selectRow(index + 1));
  ui.mode.addEventListener('change',() => {
    ui.from.value = ui.mode.value === 'order' ? '1' : '0';
    ui.to.value = ui.mode.value === 'order' ? String(groups.at(-1)?.last ?? 0) :
      String(Math.ceil(Math.max(0,...groups.map(row => row.time + (row.count - 1) * (row.interval || 0)))));
    draw();
  });
  for (const control of [ui.from,ui.to,ui.animate,ui.speed,ui.heat]) control.addEventListener('change',draw);
  ui.replay.addEventListener('click',() => board.replayRoutes());
  section.addEventListener('toggle',draw);
  mapHost.addEventListener('wheel',event => {
    if (!['off','single'].includes(ui.mode.value) || !board.routing || event.ctrlKey || !event.deltaY) return;
    const target = index + Math.sign(event.deltaY);
    if (target < 0 || target >= groups.length) return;
    event.preventDefault();
    selectRow(target);
  },{passive:false});

  return {
    update(level, grid) {
      const current = ++revision;
      config = level;
      groups = level ? spawnGroups(level) : [];
      index = 0;
      selected = groups[0]?.route ?? '';
      paths = [];
      ui.mode.onchange = ui.heat.onchange = null;
      ui.mode.dispatchEvent(new Event('change'));
      if (!level || !groups.length) return;
      let waiting = false;
      function prepare() {
        if (revision !== current || paths.length || waiting || ui.mode.value === 'off' && !ui.heat.checked) return;
        waiting = true;
        pathBuilder ??= import('../stage-simulator/original/entry.mjs').then(mod => mod.deploymentPaths)
          .catch(error => {pathBuilder = undefined;throw error;});
        pathBuilder.then(build => {
          if (revision !== current) return;
          paths = build(grid,level.routes,level.extraRoutes);
          drawMap();
        }).catch(error => {
          if (revision !== current) return;
          panel.querySelector('[data-deploy-status]').textContent = '路线计算失败';
          void reportDiagnostic('ui.action_failed',error);
        }).finally(() => {waiting = false;});
      }
      ui.mode.onchange = prepare;
      ui.heat.onchange = prepare;
      prepare();
    },
    refresh:drawMap,
    destroy() {revision++;},
  };
}
