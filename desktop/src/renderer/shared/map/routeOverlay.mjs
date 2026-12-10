import {buildRouteGeometry, routeRevealDelay, routeTravelSeconds} from './routeGeometry.mjs';

const ns = 'http://www.w3.org/2000/svg';
const trailingHighlights = [[0,1.2],[1.84,3.04]];
const interpolate = (from,to,t) => ({
  col:from.col+(to.col-from.col)*t, row:from.row+(to.row-from.row)*t,
});

export function createRouteOverlay(grid, cols, rows) {
  const doc = grid.ownerDocument;
  let view = doc.defaultView;
  function svg(tag,parent,attributes = {}) {
    const element = doc.createElementNS(ns,tag);
    for (const [key,value] of Object.entries(attributes)) element.setAttribute(key,String(value));
    parent.append(element);
    return element;
  }
  const layer = svg('svg',grid,{class:'preview-route-layer',viewBox:`0 0 ${cols} ${rows}`,preserveAspectRatio:'none'});
  const reducedMotion = view.matchMedia('(prefers-reduced-motion: reduce)');
  const project = ({col,row}) => [col + 0.5,rows - row - 0.5];
  const coords = point => project(point).map(value => +value.toFixed(4)).join(' ');
  const records = new Map();
  let previousRoutes, selectRoute, frame = 0, pausedAt = null, animationEnabled = true;

  function pathData(legs, start, end, fallback = false) {
    const commands = [];
    let cursor;
    for (const leg of legs) {
      if (leg.fallback !== fallback || leg.at > end || (!fallback && leg.at+leg.distance <= start)) continue;
      const from = fallback || start <= leg.at ? leg.from : interpolate(leg.from,leg.to,(start-leg.at)/leg.distance);
      const to = fallback || end >= leg.at+leg.distance ? leg.to : interpolate(leg.from,leg.to,(end-leg.at)/leg.distance);
      const a = coords(from), b = coords(to);
      if (a === b) continue;
      if (cursor !== a) commands.push('M',a);
      commands.push('L',b);
      cursor = b;
    }
    return commands.join(' ');
  }

  function createMarker(group,marker,labels) {
    const [x,y] = project(marker);
    const detail = !['start','end'].includes(marker.kind);
    const element = svg('g',group,{class:`route-marker route-marker-${marker.kind}`,transform:`translate(${x},${y})`});
    const radius = marker.kind === 'checkpoint' ? 0.10 : marker.kind === 'wait' ? 0.22 : 0.16;
    svg('circle',element,{r:radius,class:'route-marker-outline'});
    if (marker.kind === 'start' || marker.kind === 'end') {
      svg('circle',element,{r:0.062,class:'route-marker-center'});
    }
    if (marker.label) {
      const key = `${x}:${y}`, index = labels.get(key) ?? 0;
      labels.set(key,index + 1);
      svg('text',element,{class:'route-marker-label',y:-(radius + 0.1 + index * 0.31)}).textContent = marker.label;
    }
    return {element,at:marker.at,detail};
  }

  function createRecord(route) {
    const geometry = route.geometry ?? buildRouteGeometry(route.points);
    if (!geometry.legs.length && !geometry.markers.length) return null;
    const group = svg('g',layer,{class:'preview-route',tabindex:0,role:'button','data-route':route.id});
    const title = svg('title',group);
    const shadow = svg('path',group,{class:'route-shadow'});
    const body = svg('path',group,{class:'route-line'});
    const fallback = svg('path',group,{class:'route-fallback'});
    const lead = svg('path',group,{class:'route-leading'});
    const full = pathData(geometry.legs,0,geometry.length);
    const fullFallback = pathData(geometry.legs,0,geometry.length,true);
    svg('path',group,{class:'route-hit-target',d:`${full} ${fullFallback}`});
    const labels = new Map();
    const markers = geometry.markers.map(marker => createMarker(group,marker,labels));
    const activate = () => selectRoute?.(route.id);
    group.addEventListener('click',activate);
    group.addEventListener('keydown',event => {
      if (event.key === 'Enter' || event.key === ' ') {event.preventDefault();activate();}
    });
    return {group,title,shadow,body,fallback,lead,full,fullFallback,markers,geometry,
      source:route.geometry ?? route.points, start:null};
  }

  function draw(record, distance) {
    const {geometry,full,fullFallback} = record;
    const complete = distance >= geometry.length;
    const current = complete ? full : pathData(geometry.legs,0,distance);
    record.shadow.setAttribute('d',current);
    record.body.setAttribute('d',current);
    record.fallback.setAttribute('d',complete ? fullFallback : pathData(geometry.legs,0,distance,true));
    const highlight = complete || distance <= 0 ? '' : trailingHighlights.map(([front,back]) =>
      pathData(geometry.legs,Math.max(0,distance-back),distance-front)).join(' ');
    record.lead.setAttribute('d',highlight);
    for (const marker of record.markers) {
      marker.element.style.display = marker.at <= distance && (!marker.detail || record.selected) ? '' : 'none';
    }
  }

  function finish(record) {
    record.start = null;
    record.group.removeAttribute('data-route-playing');
    draw(record,record.geometry.length);
  }

  function start(record) {
    if (!animationEnabled) {finish(record);return;}
    if (pausedAt !== null) return;
    if (reducedMotion.matches || !record.duration) {finish(record);return;}
    record.start = view.performance.now();
    record.group.setAttribute('data-route-playing','');
    draw(record,-1);
    if (!frame) frame = view.requestAnimationFrame(tick);
  }

  function tick(now) {
    frame = 0;
    if (pausedAt !== null) return;
    for (const record of records.values()) {
      if (record.start === null) continue;
      const elapsed = (now-record.start)/1000 - routeRevealDelay;
      if (elapsed >= record.duration || reducedMotion.matches) finish(record);
      else {
        draw(record,elapsed/record.duration * record.geometry.length);
        if (!frame) frame = view.requestAnimationFrame(tick);
      }
    }
  }

  function update(routes, onSelect) {
    selectRoute = onSelect;
    if (previousRoutes === routes) return;
    previousRoutes = routes;
    const ids = new Set(routes.map(route => route.id));
    for (const [id,record] of records) {
      if (!ids.has(id)) {record.group.remove();records.delete(id);}
    }
    const ordered = [...routes.filter(route => !route.selected),...routes.filter(route => route.selected)];
    for (const route of ordered) {
      let record = records.get(route.id);
      const source = route.geometry ?? route.points;
      const signature = record && record.source === source ? record.signature : JSON.stringify(source);
      const changedGeometry = !record || record.signature !== signature;
      if (changedGeometry) {
        record?.group.remove();
        records.delete(route.id);
        record = createRecord(route);
        if (!record) continue;
        records.set(route.id,record);
      }
      record.source = source;
      record.signature = signature;
      const selected = Boolean(route.selected);
      const animate = selected && Boolean(route.animated);
      const changed = changedGeometry || record.selected !== selected || record.animate !== animate || record.speed !== route.speed;
      record.selected = selected;
      record.animate = animate;
      record.speed = route.speed;
      record.duration = routeTravelSeconds(record.geometry.length,route.speed);
      record.title.textContent = route.label;
      record.group.setAttribute('aria-label',route.label);
      record.group.setAttribute('aria-pressed',String(selected));
      record.group.dataset.motion = route.motion ?? 'unknown';
      record.group.classList.toggle('route-focused',selected);
      record.group.classList.toggle('candidate',Boolean(route.candidate));
      if (changed) {
        if (animate) start(record);
        else finish(record);
      }
    }
    // Keep focused routes above context routes without moving the groups that already match.
    let child = layer.firstElementChild;
    for (const route of ordered) {
      const group = records.get(route.id)?.group;
      if (!group) continue;
      if (group !== child) layer.insertBefore(group,child);
      child = group.nextElementSibling;
    }
  }

  return {update,replay() {
    if (animationEnabled) for (const record of records.values()) if (record.animate) start(record);
  },setAnimationEnabled(enabled) {
    if (animationEnabled === enabled) return;
    animationEnabled = enabled;
    if (!enabled) {
      view.cancelAnimationFrame(frame);
      frame = 0;
      for (const record of records.values()) if (record.start !== null) finish(record);
    }
  },setActive(active) {
    if (active) {
      if (pausedAt === null) return;
      const gap = view.performance.now() - pausedAt;
      pausedAt = null;
      for (const record of records.values()) if (record.start !== null) record.start += gap;
      if (!frame && Array.from(records.values()).some(record => record.start !== null)) {
        frame = view.requestAnimationFrame(tick);
      }
    } else if (pausedAt === null) {
      pausedAt = view.performance.now();
      view.cancelAnimationFrame(frame);
      frame = 0;
    }
  },moveViewport() {
    const next = grid.ownerDocument.defaultView;
    if (!next || next === view) return;
    const shift = next.performance.now() - view.performance.now();
    const running = Boolean(frame);
    view.cancelAnimationFrame(frame);
    view = next;
    for (const record of records.values()) if (record.start !== null) record.start += shift;
    if (pausedAt !== null) pausedAt += shift;
    frame = running ? view.requestAnimationFrame(tick) : 0;
  },destroy() {
    view.cancelAnimationFrame(frame);
    records.clear();
    layer.remove();
  }};
}
