const types = [
  'MOVE','WAIT_FOR_SECONDS','WAIT_FOR_PLAY_TIME','WAIT_CURRENT_FRAGMENT_TIME','WAIT_CURRENT_WAVE_TIME',
  'DISAPPEAR','APPEAR_AT_POS','ALERT','PATROL_MOVE','WAIT_BOSSRUSH_WAVE','MAP_OFFSET_MOVE',
];
const waits = {
  WAIT_FOR_SECONDS:'', WAIT_FOR_PLAY_TIME:'战斗 ', WAIT_CURRENT_FRAGMENT_TIME:'片段 ', WAIT_CURRENT_WAVE_TIME:'波次 ',
};
const moving = new Set(['MOVE','PATROL_MOVE','MAP_OFFSET_MOVE']);
const checkpointType = type => Object.hasOwn(types,type) ? types[type] : type;
const valid = point => Number.isFinite(point?.row) && Number.isFinite(point?.col);
const displayPoint = point => ({
  row:point.row + (Number.isFinite(point.offset?.y) ? point.offset.y : 0),
  col:point.col + (Number.isFinite(point.offset?.x) ? point.offset.x : 0),
});

export function routePoints(route) {
  const start = {kind:'start',...route.startPosition,offset:route.spawnOffset};
  const checkpoints = (route.checkpoints ?? []).map(point => {
    const type = checkpointType(point?.type);
    const position = moving.has(type) || type === 'APPEAR_AT_POS' ? point?.position : null;
    return {kind:'checkpoint',type,seconds:point?.time,...position,offset:point?.reachOffset};
  });
  return [start,...checkpoints,{kind:'end',...route.endPosition}];
}

export function routeMotion(mode) {
  if (mode === 'FLY' || mode === 1 || mode === '1') return 'air';
  if (mode === 'WALK' || mode === 0 || mode === '0') return 'ground';
  return 'unknown';
}

/** When no solver is supplied, connect only the configured positions within each visible stretch. */
export function buildRouteGeometry(points, solve) {
  const legs = [], markers = [];
  let length = 0, previous = null, disappeared = false;

  function mark(kind, point, label = '') {
    if (valid(point)) markers.push({kind,...displayPoint(point),label,at:length});
  }

  function travel(point) {
    if (previous && valid(point)) {
      const resolved = solve?.(previous,point);
      const fallback = resolved === null;
      const steps = [displayPoint(previous),...(resolved ?? []),displayPoint(point)];
      for (let i = 1; i < steps.length; i++) {
        const from = steps[i-1], to = steps[i];
        const distance = Math.hypot(to.col-from.col,to.row-from.row);
        if (!distance) continue;
        legs.push({from,to,at:length,distance,fallback});
        if (!fallback) length += distance;
      }
    }
    previous = valid(point) ? point : null;
  }

  for (const point of points ?? []) {
    const type = checkpointType(point?.type);
    if (point?.kind === 'start') {
      previous = valid(point) ? point : null;
      mark('start',previous);
    } else if (point?.kind === 'end') {
      if (!disappeared && valid(point)) {
        travel(point);
        mark('end',point);
      }
    } else if (moving.has(type)) {
      if (disappeared) continue;
      travel(point);
      mark('checkpoint',previous);
    } else if (type === 'DISAPPEAR') {
      mark('disappear',previous,'消失');
      disappeared = true;
      previous = null;
    } else if (type === 'APPEAR_AT_POS') {
      disappeared = false;
      previous = valid(point) ? point : null;
      mark('appear',previous,'出现');
    } else if (type === 'ALERT') {
      mark('alert',previous,'!');
    } else if (type === 'WAIT_BOSSRUSH_WAVE') {
      mark('wait',previous,'等待波次');
    } else if (Object.hasOwn(waits,type) && Number.isFinite(point.seconds)) {
      mark('wait',previous,`${waits[type]}${Number(point.seconds.toFixed(2))}s`);
    } else if (valid(point) && type == null && !disappeared) {
      travel(point);
      mark('checkpoint',point);
    }
  }
  return {legs,markers,length};
}

export const routeRevealDelay = 0.2;
const routePlaybackRate = 1.5;

export function routeTravelSeconds(length, speed) {
  const power = {slow:0.63,'very-slow':0.75,constant:1}[speed] ?? 0.5;
  return 0.04 * (length * 50) ** power * (speed === 'constant' ? 0.1 : 1) / routePlaybackRate;
}
