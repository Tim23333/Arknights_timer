export const historySeconds = 300;
export const rateText = value => Number.isFinite(value) ? Number(value.toFixed(2)).toString() : '—';

export function rateOf(point, source) {
  if (!point || !['running','combat','listening'].includes(point.mode)) return null;
  const value = source === 'protocol' ? point.messageHz : point.effectiveHz;
  return Number.isFinite(value) && value >= 0 ? value : null;
}

const startAt = point => point.measuredAt - Math.max(0, Number.isFinite(point.seconds) ? point.seconds : 0);
export function chartSegments(points, source, now) {
  const segments = [];
  let segment, previous;
  for (const point of points) {
    const time = point.measuredAt, rate = rateOf(point, source);
    if (!Number.isFinite(time) || time < now - historySeconds || time > now) continue;
    if (rate === null) { segment = null; previous = null; continue; }
    const start = Math.max(now - historySeconds, startAt(point));
    if (!segment || previous.segmentId !== point.segmentId || start > previous.measuredAt + 0.05) {
      segment = [[start, rate]];
      segments.push(segment);
    }
    segment.push([time, rate]);
    previous = point;
  }
  return segments;
}

// A chart cursor refers to the observed window containing its time. Never
// borrow a nearby reading across a reset, pause, or uncovered interval.
export function cursorPoint(points, time) {
  for (let i = 0; i < points.length; i++) {
    const p = points[i];
    if (p.measuredAt === time && points[i + 1]?.measuredAt === time) continue;
    if (p.measuredAt === time || (p.measuredAt > time && startAt(p) <= time)) return p;
    if (p.measuredAt > time) break;
  }
  return null;
}

export const gapLabel = reason => ({
  paused:'暂停', preparation:'战备', disconnected:'断联', reconnect:'重连',
  source_reset:'中断', sleeping:'休眠', stopped:'停止', disabled:'关闭',
  idle:'等待', waiting:'等待', settlement:'结算', unknown:'待确认', finished:'结束',
  source_unavailable:'观测中断', observation_gap:'观测空档',
}[reason] || '中断');

const phaseMarks = new Set(['gap', 'paused', 'unknown', 'preparation', 'finished', 'waiting', 'settlement']);

function eventMarks(points, now) {
  const marks = [];
  let previous, interrupted = false;
  for (const point of points) {
    if (point.measuredAt < now - historySeconds || point.measuredAt > now) continue;
    if (phaseMarks.has(point.mode)) {
      if (!interrupted || (previous && previous.mode !== point.mode)) marks.push([startAt(point), gapLabel(point.reason || point.mode)]);
      interrupted = true;
    } else if (interrupted || (previous && point.segmentId !== previous.segmentId)) {
      marks.push([startAt(point), interrupted ? '恢复' : '切段']);
      interrupted = false;
    }
    previous = point;
  }
  return marks;
}

const left = 36, right = 16, laneHeight = 108;
const ageLabel = seconds => seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒前`
  : seconds ? `${seconds} 秒前` : '现在';

export function createOperationsTrend(plot, canvas, output) {
  const window = plot.ownerDocument.defaultView;
  const context = canvas.getContext('2d');
  let now = 0, lanes = [], cursor = null, open = false;
  function draw() {
    if (!open || !context || !plot.clientWidth) return;
    const width = plot.clientWidth, height = laneHeight * lanes.length + 26;
    const scale = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.style.height = height + 'px';
      canvas.width = Math.round(width * scale); canvas.height = Math.round(height * scale);
    }
    context.setTransform(scale, 0, 0, scale, 0, 0);
    context.clearRect(0, 0, width, height);
    context.font = '12px system-ui, sans-serif';
    const x = time => left + (time - now + historySeconds) / historySeconds * (width - right - left);
    lanes.forEach((lane, index) => {
      const segments = chartSegments(lane.points, lane.key, now);
      const top = index * laneHeight + 34, bottom = (index + 1) * laneHeight - 8;
      let peak = 1;
      for (const segment of segments) for (const [, value] of segment) peak = Math.max(peak, Math.ceil(value));
      const y = value => bottom - value / peak * (bottom - top);
      context.fillStyle = lane.color; context.textAlign = 'left';
      context.fillText((lane.key === 'protocol' ? '卫戍协议' : lane.name) + ' · ' + lane.axis, left, top - 15);
      context.textAlign = 'right'; context.fillStyle = '#61554a';
      context.fillText(String(peak), left - 7, top + 4); context.fillText('0', left - 7, bottom + 4);
      context.strokeStyle = '#d6cab8'; context.lineWidth = 1;
      for (const yGrid of [top, bottom]) {
        context.beginPath(); context.moveTo(left, yGrid); context.lineTo(width - right, yGrid); context.stroke();
      }
      context.strokeStyle = lane.color; context.lineWidth = 2;
      for (const segment of segments) {
        context.beginPath();
        segment.forEach(([time, value], i) => i ? context.lineTo(x(time), y(value)) : context.moveTo(x(time), y(value)));
        context.stroke();
      }
      // Label collisions on narrow windows must not hide the underlying gap.
      const lastEnds = [left - 60, left - 60];
      for (const [time, text] of eventMarks(lane.points, now)) {
        const mark = Math.max(left, Math.min(width - right, x(time)));
        context.strokeStyle = '#958373'; context.lineWidth = 1;
        context.setLineDash([2, 3]); context.beginPath(); context.moveTo(mark, top); context.lineTo(mark, bottom); context.stroke(); context.setLineDash([]);
        const size = context.measureText(text).width, label = Math.min(mark + 2, width - right - size);
        const row = text === '恢复' ? 1 : 0;
        if (label <= lastEnds[row] + 3) continue;
        context.fillStyle = '#665342'; context.textAlign = 'left';
        context.fillText(text, label, row ? bottom - 5 : top + 13);
        lastEnds[row] = label + size;
      }
    });
    context.fillStyle = '#63584b';
    for (const [seconds, label, align] of [[300,'5 分钟前','left'],[150,'2 分 30 秒前','center'],[0,'现在','right']]) {
      context.textAlign = align; context.fillText(label, x(now - seconds), height - 5);
    }
    if (cursor !== null) {
      cursor = Math.max(now - historySeconds, Math.min(cursor, now));
      context.strokeStyle = '#544638'; context.lineWidth = 1;
      context.beginPath(); context.moveTo(x(cursor), 26); context.lineTo(x(cursor), height - 24); context.stroke();
      const parts = lanes.map(lane => {
        const p = cursorPoint(lane.points, cursor), value = rateOf(p, lane.key);
        const detail = value !== null ? rateText(value) + ' ' + lane.unit
          : p && phaseMarks.has(p.mode) ? gapLabel(p.reason || p.mode) : '无观测';
        return lane.name + ' ' + detail;
      });
      output.textContent = [ageLabel(Math.max(0, Math.round(now - cursor))), ...parts].join(' · ');
    } else {
      output.textContent = '移动指针或按 ← → 查看窗口读数';
    }
  }
  plot.addEventListener('pointermove', event => {
    const ratio = (event.clientX - plot.getBoundingClientRect().left - left) / (plot.clientWidth - right - left);
    cursor = now - historySeconds * (1 - Math.max(0, Math.min(1, ratio))); draw();
  });
  const clearCursor = () => { cursor = null; draw(); };
  plot.addEventListener('pointerleave', clearCursor);
  plot.addEventListener('blur', clearCursor);
  plot.addEventListener('keydown', event => {
    if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
    const times = [...new Set(lanes.flatMap(lane => lane.points.map(p => p.measuredAt))
      .filter(t => t >= now - historySeconds && t <= now))].sort((a,b) => a-b);
    if (!times.length) return;
    event.preventDefault();
    const seek = cursor ?? Infinity;
    if (event.key === 'Home') cursor = times[0];
    else if (event.key === 'End') cursor = times.at(-1);
    else if (event.key === 'ArrowLeft') cursor = times.findLast(t => t < seek) ?? times[0];
    else cursor = times.find(t => t > seek) ?? times.at(-1);
    draw();
    plot.setAttribute('aria-label', '采集趋势，' + output.textContent);
  });
  const resize = new window.ResizeObserver(draw);
  resize.observe(plot);
  return {
    show(time, sources) { open = true; now = time; lanes = sources; draw(); },
    hide() { open = false; cursor = null; },
    destroy() { open = false; resize.disconnect(); },
  };
}
