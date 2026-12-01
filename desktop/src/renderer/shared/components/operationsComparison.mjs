import {chartSegments, cursorPoint, rateOf, rateText} from './operationsTrend.mjs';

export function comparisonSeries(lanes, now) {
  return lanes.map(lane => {
    const raw = chartSegments(lane.points, lane.key, now);
    const [origin, baseline] = raw[0]?.[0] ?? [null, null];
    return {...lane, origin, baseline, segments:raw.map(line =>
      line.map(([timestamp, value]) => [timestamp - origin, value - baseline]))};
  });
}

export function createOperationsComparison(figure) {
  const canvas = figure.querySelector('canvas');
  const legend = figure.querySelector('figcaption + div');
  const output = figure.querySelector('output');
  const ctx = canvas.getContext('2d');
  const win = figure.ownerDocument.defaultView;
  let series = [], elapsed = null, span = 1;
  const margin = 44, height = 150, top = 16, bottom = height - 26;
  const signed = n => (n > 0 ? '+' : '') + rateText(n);

  function draw() {
    if (figure.hidden || canvas.hidden || !ctx || !canvas.clientWidth) return;
    const width = canvas.clientWidth;
    const scale = win.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
    }
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.font = '12px system-ui, sans-serif';
    const mixed = series[0].unit !== series[1].unit;
    const peaks = series.map(lane => Math.max(1, ...lane.segments.flat().map(([,v]) => Math.ceil(Math.abs(v)))));
    span = Math.max(...series.map(lane => lane.segments.at(-1).at(-1)[0]));
    const x = t => span > 0 ? margin + (width - 2 * margin) * t / span : margin;
    const mid = (top + bottom) / 2;
    for (const y of [top, mid, bottom]) {
      ctx.strokeStyle = y === mid ? '#a59480' : '#d6cab8';
      ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(margin, y); ctx.lineTo(width-margin, y); ctx.stroke();
    }
    series.forEach((lane, index) => {
      const peak = mixed ? peaks[index] : Math.max(...peaks);
      const y = v => mid - (mid-top) * v / peak;
      if (index === 0 || mixed) {
        ctx.fillStyle = mixed ? lane.color : '#61554a';
        ctx.textAlign = index ? 'left' : 'right';
        for (const value of [-peak, 0, peak])
          ctx.fillText(signed(value), index ? width-margin+4 : margin-4, y(value)+4, margin-5);
      }
      ctx.strokeStyle = lane.color; ctx.lineWidth = 2;
      ctx.setLineDash(index ? [6,3] : []);
      for (const segment of lane.segments) {
        ctx.beginPath();
        segment.forEach(([t,v], i) => i ? ctx.lineTo(x(t), y(v)) : ctx.moveTo(x(t), y(v)));
        ctx.stroke();
      }
      ctx.setLineDash([]);
    });
    ctx.fillStyle = '#61554a';
    ctx.textAlign = 'left'; ctx.fillText('起点', margin, height-6);
    ctx.textAlign = 'right'; ctx.fillText(rateText(span) + ' 秒', width-margin, height-6);
    if (elapsed === null) {
      output.textContent = '横轴为经过秒数，纵轴为相对起点的速率变化。';
      return;
    }
    elapsed = Math.min(span, Math.max(0, elapsed));
    ctx.strokeStyle = '#544638'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x(elapsed),top); ctx.lineTo(x(elapsed),bottom); ctx.stroke();
    const readings = series.map(lane => {
      const value = elapsed === 0 ? lane.baseline : rateOf(cursorPoint(lane.points,lane.origin + elapsed),lane.key);
      return lane.name + ' ' + (value === null ? '无观测' : rateText(value) + ' ' + lane.unit + '（' + signed(value-lane.baseline) + '）');
    });
    output.textContent = rateText(elapsed) + ' 秒 · ' + readings.join(' · ');
  }
  canvas.addEventListener('pointermove', e => {
    elapsed = span * (e.clientX - canvas.getBoundingClientRect().left - margin) / Math.max(1, canvas.clientWidth - 2*margin);
    draw();
  });
  const clear = () => {elapsed = null; draw();};
  canvas.addEventListener('pointerleave', clear);
  canvas.addEventListener('blur', clear);
  canvas.addEventListener('keydown', e => {
    if (!['Home','End','ArrowLeft','ArrowRight'].includes(e.key)) return;
    const times = [...new Set(series.flatMap(l => l.segments.flat().map(([t]) => t)))].sort((a,b) => a-b);
    if (!times.length) return;
    e.preventDefault();
    if (e.key === 'Home') elapsed = 0;
    else if (e.key === 'End') elapsed = span;
    else if (e.key === 'ArrowLeft') elapsed = times.findLast(t => t < (elapsed ?? Infinity)) ?? 0;
    else elapsed = times.find(t => t > (elapsed ?? -1)) ?? span;
    draw();
  });
  const resize = new win.ResizeObserver(draw);
  resize.observe(canvas);
  return {
    show(now, lanes) {
      figure.hidden = lanes.length !== 2;
      if (figure.hidden) { elapsed = null; series = []; return; }
      series = comparisonSeries(lanes, now);
      const mixed = series[0].unit !== series[1].unit;
      const labels = series.map((l,i) => (i ? '虚线 ' : '实线 ') + l.name + (mixed ? (i ? '（右轴）' : '（左轴）') : '')
        + ' · 起点 ' + (l.baseline === null ? '—' : rateText(l.baseline)) + ' ' + l.unit);
      legend.textContent = labels.join('　');
      const missing = series.filter(l => l.origin === null);
      canvas.hidden = missing.length > 0;
      if (canvas.hidden) {
        elapsed = null;
        output.textContent = '等待' + missing.map(l => l.name).join('、') + '的首个有效窗口';
      } else draw();
    },
    hide() { figure.hidden = true; elapsed = null; series = []; },
    destroy() { resize.disconnect(); },
  };
}
