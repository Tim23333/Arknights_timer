import {ENEMY_PORTRAIT_SIZE} from '../resources/enemyPortraits.mjs';

const boundWidth = width => Math.max(36, Math.min(480, width));
const clampWidth = width => Math.ceil(boundWidth(width));

function widthDragViewport(header) {
  const view = header.ownerDocument.defaultView;
  const style = view.getComputedStyle(header);
  if (style.position === 'sticky' && (style.left !== 'auto' || style.right !== 'auto')) return null;
  for (let ancestor = header.parentElement; ancestor; ancestor = ancestor.parentElement) {
    if (['auto', 'scroll'].includes(view.getComputedStyle(ancestor).overflowX)) return ancestor;
  }
  return null;
}

/**
 * Resolves widths from column definitions, never from changing sample values.
 * Explicitly fitted widths are keyed by field so hiding/reordering columns does
 * not transfer a width to the wrong field. Returned widths are CSS pixels.
 */
export function columnWidths(columns, fitted = new Map()) {
  return columns.map(column => {
    const width = fitted.get(column.key) ?? column.width;
    if (typeof width === 'number' && Number.isFinite(width) && width > 0) {
      return clampWidth(width);
    }
    if (column.key === 'detail') return 64;
    if (column.key === 'row') return 40;
    return Math.max(120, Math.min(240, String(column.label || column.key).length * 12 + 24));
  });
}

/**
 * Owns stable geometry for a live data table. Call apply only when its column
 * definitions change. Dragging updates only the selected column; fit measures the displayed page on an
 * explicit user request (all columns or one field key). Normal sample updates
 * do not measure or resize cells.
 * Long values stay in the DOM/title; the presentation clips, not the data.
 */
export function createTableLayout(table) {
  let columns = [];
  let widths = [];
  const adjusted = new Map();
  const group = table.ownerDocument.createElement('colgroup');
  table.prepend(group);
  table.classList.add('stable-table');

  function updateTableWidth() {
    table.style.width = `${widths.reduce((total, width) => total + width, 0)}px`;
  }

  function resize(key, target) {
    const index = columns.findIndex(column => column.key === key);
    const width = clampWidth(target);
    if (index < 0 || widths[index] === width) return;
    adjusted.set(key, width);
    widths[index] = width;
    group.children[index].style.width = `${width}px`;
    updateTableWidth();
  }

  function apply(nextColumns) {
    columns = nextColumns;
    widths = columnWidths(columns, adjusted);
    group.replaceChildren(...widths.map(width => {
      const col = table.ownerDocument.createElement('col');
      col.style.width = `${width}px`;
      return col;
    }));
    updateTableWidth();
    for (const [index, column] of columns.entries()) {
      const header = table.tHead.rows[0]?.cells[index];
      if (!header || header.querySelector('.column-fit-handle')) continue;
      const handle = table.ownerDocument.createElement('button');
      handle.type = 'button';
      handle.className = 'column-fit-handle';
      handle.title = `拖动调整「${column.label || column.key}」列宽，双击自适应`;
      handle.setAttribute('aria-label', `${handle.title}，也可按左右方向键调整`);
      let drag = null;
      const currentWidth = () => widths[columns.findIndex(item => item.key === column.key)];
      handle.onpointerdown = event => {
        if (!event.isPrimary || event.button !== 0) return;
        event.preventDefault();
        handle.focus({preventScroll:true});
        const viewport = widthDragViewport(header);
        drag = {id:event.pointerId, x:event.clientX, viewport, scroll:viewport?.scrollLeft ?? 0, width:currentWidth()};
        handle.setPointerCapture(event.pointerId);
      };
      handle.onpointermove = event => {
        if (drag?.id !== event.pointerId) return;
        const {viewport} = drag;
        const left = viewport?.scrollLeft ?? 0;
        let scroll = drag.scroll, delta = 0;
        // A narrower table can move its scroll limit. Only count scrolling
        // relative to the previous position inside the new limit.
        if (left !== scroll) {
          const maxScroll = viewport.scrollWidth - viewport.clientWidth;
          scroll = Math.min(left,maxScroll);
          delta = scroll - Math.min(drag.scroll,maxScroll);
        }
        const width = boundWidth(drag.width + event.clientX - drag.x + delta);
        resize(column.key, width);
        drag = {...drag, x:event.clientX, scroll, width};
      };
      handle.onlostpointercapture = event => {
        if (drag?.id === event.pointerId) drag = null;
      };
      handle.ondblclick = event => { event.preventDefault(); event.stopPropagation(); fit(column.key); };
      handle.onkeydown = event => {
        if (!['Enter', ' ', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault(); event.stopPropagation();
        if (event.key === 'Enter' || event.key === ' ') fit(column.key);
        else resize(column.key, currentWidth() + (event.key === 'ArrowLeft' ? -8 : 8));
      };
      header.append(handle);
    }
  }

  function fit(key) {
    if (!columns.length || (key !== undefined && !columns.some(column => column.key === key))) return false;
    const context = table.ownerDocument.createElement('canvas').getContext('2d');
    if (!context) return false;
    const view = table.ownerDocument.defaultView;
    const rows = [...table.tBodies[0].rows].filter(row => !row.hasAttribute('data-table-detail'));
    const defaults = columnWidths(columns);
    columns.forEach((column, index) => {
      if (key !== undefined && column.key !== key) return;
      if (key === undefined && column.key === 'detail') return;
      const header = table.tHead.rows[0].cells[index];
      const headerStyle = view.getComputedStyle(header);
      const bodyStyle = rows.length ? view.getComputedStyle(rows[0].cells[index]) : headerStyle;
      const controlSpace = parseFloat(bodyStyle.getPropertyValue('--table-fit-extra')) || 0;
      const font = style => `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
      const padding = style => parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 2;
      context.font = font(headerStyle);
      let width = context.measureText(header.textContent).width + padding(headerStyle);
      context.font = font(bodyStyle);
      for (const row of rows) {
        // Match nowrap's whitespace collapsing, without changing the source text.
        const cell = row.cells[index];
        const text = cell.textContent.replace(/\s+/g, ' ');
        // Lamp lanes are part of cell padding, including in mixed tables.
        const cellPadding = padding(view.getComputedStyle(cell));
        const portrait = cell.firstElementChild;
        let portraitWidth = 0;
        if (column.key === 'name' && table.classList.contains('enemy-data-table') && !table.classList.contains('enemy-portraits-ready')) {
          portraitWidth = ENEMY_PORTRAIT_SIZE
            + (parseFloat(bodyStyle.getPropertyValue('--enemy-portrait-inline-gap')) || 0);
        }
        if (portrait?.classList.contains('table-enemy-portrait')) {
          portraitWidth = portrait.getBoundingClientRect().width
            + (parseFloat(view.getComputedStyle(portrait).marginInlineEnd) || 0);
        }
        width = Math.max(width, context.measureText(text).width + cellPadding + portraitWidth + controlSpace);
      }
      // Bound very long predictions/JSON so one cell cannot consume the screen.
      // With no data, retain the meaningful default rather than fitting to '--'.
      adjusted.set(column.key, rows.length ? clampWidth(width + 8) : defaults[index]);
    });
    apply(columns);
    return true;
  }

  return {apply, fit};
}
