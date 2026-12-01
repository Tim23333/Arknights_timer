import {formatValue} from '../data/model.mjs';
import {createEmptyState} from './emptyState.mjs';

export function renderPie(pie, chart, {title, empty = '暂无可用数据'}) {
  pie.style.background = chart?.total > 0 ? `conic-gradient(${chart.rows.filter(row => row.value > 0)
    .map(row => `${row.color} ${row.start}% ${row.end}%`).join(',')})` : '#e4ebed';
  const available = Boolean(chart?.rows.length);
  pie.setAttribute('aria-label', available ? `${title}，合计 ${formatValue(chart.total)}` : `${title}，${empty}`);
  if (available) pie.textContent = `合计\n${formatValue(chart.total)}`;
  else pie.replaceChildren(createEmptyState(pie.ownerDocument, empty));
}
