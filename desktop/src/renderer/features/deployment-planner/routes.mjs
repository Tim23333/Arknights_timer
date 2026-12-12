import {cellKey} from './model.mjs';

const timed = n => Number.isFinite(n) && n >= 0 ? n : 0;

export function spawnGroups(level) {
  let order = 0;
  let start = 0;
  const list = [];
  function append(fragments, wave, branch) {
    for (const [index,fragment] of fragments.entries()) {
      start += timed(fragment.preDelay);
      let blocking = 0;
      const rows = [...fragment.actions].sort((a,b) => timed(a.preDelay) - timed(b.preDelay));
      for (const item of rows) {
        if (!Number.isInteger(item.routeIndex) || item.routeIndex < 0 || !(item.count > 0)) continue;
        const route = `${branch ? 'extra' : 'normal'}:${item.routeIndex}`;
        const candidate = Boolean(branch || item.hiddenGroup || item.randomSpawnGroupKey || item.randomSpawnGroupPackKey);
        list.push({route,wave,fragment:index+1,branch,candidate, first:order + 1,
          last:order + item.count, time:start + timed(item.preDelay), ...item});
        order += item.count;
        if (item.blockFragment && !candidate) {
          blocking = Math.max(blocking,timed(item.preDelay)+timed(item.interval)*(item.count-1));
        }
      }
      start += blocking;
    }
  }
  for (const [index,wave] of level.waves.entries()) {
    start += timed(wave.preDelay);
    append(wave.fragments,index + 1,'');
    start += timed(wave.postDelay);
  }
  for (const [branch,fragments] of Object.entries(level.branches)) {
    start = 0;
    append(fragments,null,branch);
  }
  return list;
}

export function routeWindow(groups, {index, mode, from, to}) {
  if (!groups.length || mode === 'off') return [];
  if (mode === 'single') return groups.slice(index,index+1);
  const start = Number(from), end = Number(to);
  if (mode === 'time') return groups.filter(row => !row.branch && row.time <= end &&
    row.time + timed(row.interval) * (row.count - 1) >= start);
  return groups.filter(row => row.last >= start && row.first <= end);
}

export function visibleRoutes(paths, groups, selection, {animated,speed}) {
  const wanted = new Map();
  for (const group of groups) if (!wanted.has(group.route) || !group.candidate) wanted.set(group.route,group);
  return paths.flatMap(route => {
    const group = wanted.get(route.id);
    if (!group) return [];
    return [{...route, selected:route.id === selection, animated, speed,
      candidate:group.candidate, label:route.label + (route.unresolved ? '（部分路径未解析）' : '')}];
  });
}

export function heatmap(routes, groups) {
  const counts = new Map(), weights = new Map();
  for (const group of groups) weights.set(group.route,(weights.get(group.route) ?? 0) + group.count);
  for (const route of routes) {
    const weight = weights.get(route.id) ?? 0;
    if (!weight) continue;
    const cells = new Set();
    for (const segment of route.segments) {
      for (const [index, end] of segment.entries()) {
        const start = segment[index - 1] ?? end;
        const rows = end.row - start.row, cols = end.col - start.col;
        const steps = Math.max(1,Math.ceil(Math.max(Math.abs(rows),Math.abs(cols))));
        for (let step = 0; step <= steps; step++) {
          cells.add(cellKey({row:Math.round(start.row + rows * step / steps),
            col:Math.round(start.col + cols * step / steps)}));
        }
      }
    }
    for (const key of cells) counts.set(key,(counts.get(key) ?? 0) + weight);
  }
  const peak = Math.max(1,...counts.values());
  return new Map([...counts].map(([key,count]) => [key,{kind:'heat',heat:0.18 + 0.76 * count / peak,text:String(count)}]));
}
