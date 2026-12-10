import {reportDiagnostic} from '../api/diagnostics.mjs';
import {attributePresentation, paintAttribute} from './attributeValue.mjs';
import {createTableLayout} from './tableLayout.mjs';
import {createTableLamps} from './tableLamps.mjs';
import {setTableEmptyState} from './emptyState.mjs';
import {createTableColumnOrder} from './tableColumnOrder.mjs';
import {ENEMY_PORTRAIT_SIZE, enemyPortraitKey, enemyPortraitSource, loadEnemyPortraits} from '../resources/enemyPortraits.mjs';

const enemyColumnWidths = new Map([['name', 190], ['eid', 200], ['enemyId', 200]]);

function sameCell(previous, next) {
  return previous && previous.text === next.text && previous.title === next.title
    && previous.freshness === next.freshness && previous.lamp === next.lamp
    && previous.portrait === next.portrait;
}

/**
 * Owns keyed rows and stable geometry for a refreshing data table.
 * Use when: rendering live or historical pages without replacing unchanged DOM.
 * Expects: ordered rows with unique IDs and a pure cell-value projection.
 * Returns: update(columns, rows, values, offset), the manual column layout,
 * current column definitions and rowFor(id) for additional row presentation.
 * An optional renderContent handles structured cell content while text still
 * provides the plain-text value and default tooltip.
 * Only visible values, row order or schema changes cause table DOM updates;
 * sampling metadata outside the displayed cells does not invalidate the table.
 */
export function createTableRenderer(table, {orderKey=table.id,orderStore,onDetail,showFit=false,enemyPortraits=false,renderContent,renderHeader,renderRow,incrementalCells=false,emptyMessage='当前没有可展示数据；请扫描或检查字段策略。'}={}) {
  if (enemyPortraits) table.classList.add('enemy-data-table');
  const showAttributeLamps = Boolean(table.closest('[data-attribute-lamps]'));
  const layout = createTableLayout(table);
  const rows = new Map();
  const paintedCells = incrementalCells && !renderContent && !renderRow ? new WeakMap() : null;
  const body = table.tBodies[0];
  const lamps = showAttributeLamps && table.hasAttribute('data-grouped-lamps') ? createTableLamps(table) : null;
  // Keep every sampled value current. Only allocate pulse animations for rows
  // visible through both the table's scrollport and the document viewport.
  const note = table.hasAttribute('data-viewport-lamps') ? table.closest('details.index-note') : null;
  let lampVisibility;
  function observeLamps() {
    lampVisibility?.disconnect();
    const Observer = table.ownerDocument.defaultView?.IntersectionObserver;
    lampVisibility = Observer && table.hasAttribute('data-viewport-lamps') ? new Observer(entries => {
      for (const entry of entries) entry.target.toggleAttribute('data-lamps-offscreen', !entry.isIntersecting);
    }) : null;
    for (const row of rows.values()) lampVisibility?.observe(row);
  }
  observeLamps();
  note?.addEventListener('breeze-note-document-changed', observeLamps);
  const element = (tag, className, text) => {
    const node = table.ownerDocument.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  let schema = null, visible = null, appliedColumns = [];
  let latest=null,destroyed=false;
  let requestedPortraits = false, retryPortraitsAt = 0, portraitLease;
  const order=createTableColumnOrder(table,{
    key:orderKey,store:orderStore,
    fit:showFit ? () => layout.fit() : undefined,
    changed:()=>{if(latest)update(...latest);},
  });

  function update(columns, items, values, offset = 0) {
    if(destroyed)return false;
    latest=[columns,items,values,offset];
    columns=order.arrange(columns);
    const showPortraits = enemyPortraits && columns.some(column => column.key === 'name');
    if (showPortraits && !requestedPortraits && Date.now() >= retryPortraitsAt
        && items.some(item => item.enemyId || item.item?.enemyId)) {
      requestedPortraits = true;
      loadEnemyPortraits().then(lease => {
        if(destroyed){lease.release();return;}
        portraitLease = lease;
        table.classList.add('enemy-portraits-ready');
        update(...latest);
      })
        .catch(error => {
          if(destroyed)return;
          requestedPortraits = false;
          retryPortraitsAt = Date.now() + 15000;
          void reportDiagnostic('ui.asset_unavailable', error);
        });
    }
    const signature = JSON.stringify(columns.map(column => [column.key, column.label, column.width]));
    const projectRow = (item, index) => ({
      key: String(item.id ?? item.uniqueId ?? item.seq ?? (index + offset)),
      cells: columns.map(column => {
        if (['history', 'detail'].includes(column.key)) return null;
        const value = values(item, column, index + offset);
        const cell = value && typeof value === 'object' && 'text' in value
          ? {text:String(value.text), title:String(value.title ?? value.text), freshness:value.freshness || ''}
          : {text:String(value), title:String(value), freshness:''};
        const isPortraitCell = showPortraits && column.key === 'name';
        if (showAttributeLamps && cell.freshness && !isPortraitCell) {
          const fieldId = value.fieldId ?? column.fieldId ?? table.id + '.' + column.key;
          const lamp = attributePresentation({...value, fieldId}, column.freshnessPolicy);
          cell.lamp = lamp.state;
          cell.title = lamp.title;
        }
        if (renderContent && value?.content !== undefined) cell.content = value.content;
        if (isPortraitCell) {
          cell.portrait = enemyPortraitKey(item.enemyId ?? item.item?.enemyId) ?? enemyPortraitKey(item.portraitEnemyId);
        }
        return cell;
      }),
    });
    const projection = paintedCells ? null : items.map(projectRow);
    const nextVisible = projection && JSON.stringify(projection);
    const schemaChanged = signature !== schema;
    let geometryChanged = schemaChanged;
    if (schemaChanged) {
      // A preference edit moves existing keyed cells. It must not recreate data
      // rows, clear an open detail, lose scroll, or discard field-fitted widths.
      const head=table.tHead.rows[0]||element('tr');
      const headers=new Map([...head.cells].map((cell,index)=>[cell.dataset.columnKey??appliedColumns[index]?.key,cell]));
      head.replaceChildren(...columns.map(column=>{
        const cell=headers.get(column.key)||element('th','',column.label);cell.dataset.columnKey=column.key;return cell;
      }));
      if(table.tHead.rows.length!==1||table.tHead.firstElementChild!==head)table.tHead.replaceChildren(head);
      if(schema===null)body.replaceChildren();
      const columnKeys = lamps && new Set(columns.map(column => column.key));
      for(const row of rows.values()){
        const cells=new Map([...row.cells].map(cell=>[cell.dataset.columnKey,cell]));
        if (lamps) for (const [key, cell] of cells) if (!columnKeys.has(key)) lamps.remove(cell);
        row.replaceChildren(...columns.map(column=>{
          const cell=cells.get(column.key)||element('td');cell.dataset.columnKey=column.key;return cell;
        }));
      }
      const layoutColumns = enemyPortraits ? columns.map(column => {
        const minimum = enemyColumnWidths.get(column.key);
        return minimum ? {...column, width: Math.max(column.width ?? 0, minimum)} : column;
      }) : columns;
      layout.apply(layoutColumns); schema = signature; appliedColumns = columns;
      order.decorate(columns);
    }
    if (renderHeader) columns.forEach((column, index) => renderHeader(table.tHead.rows[0].cells[index], column));
    if (projection && !schemaChanged && nextVisible === visible) return false;
    let changed = schemaChanged;
    const wanted = new Set();
    let previousRow = null;
    items.forEach((item, index) => {
      const {key, cells} = projection?.[index] ?? projectRow(item,index);
      wanted.add(key);
      let row = rows.get(key);
      if (!row) {
        row = element('tr');
        columns.forEach(column => {const cell=element('td');cell.dataset.columnKey=column.key;row.append(cell);});
        if (lampVisibility) row.setAttribute('data-lamps-offscreen', '');
        rows.set(key, row);
        body.append(row);
        changed = true;
        lampVisibility?.observe(row);
      }
      columns.forEach((column, cellIndex) => {
        const cell = row.children[cellIndex];
        if (column.key === 'history' || column.key === 'detail') {
          if (!cell.firstChild) {
            const button = element('button', 'detail-button', column.key === 'history' ? '历史快照' : '详情');
            if (column.key === 'history') button.dataset.historyEntity = key;
            else if (onDetail) button.onclick = () => onDetail(key);
            else { button.dataset.detailKind = table.id.startsWith('enemy') ? 'enemy' : 'character'; button.dataset.entity = key; }
            cell.append(button);
            changed = true;
          }
        } else {
          const value = cells[cellIndex];
          if (paintedCells) {
            if (sameCell(paintedCells.get(cell), value)) return;
            paintedCells.set(cell, value);
          }
          changed = true;
          const structured = 'content' in value;
          if (renderContent && cell.hasAttribute('data-structured') !== structured) {
            cell.replaceChildren();
            cell.toggleAttribute('data-structured', structured);
          }
          // Keep the Text node itself. Replacing it on each update can disrupt
          // selections and create unnecessary child-list churn during sampling.
          if (structured) renderContent(cell, value.content);
          else if (!cell.lastChild) cell.append(table.ownerDocument.createTextNode(value.text));
          else if (cell.lastChild.data !== value.text) cell.lastChild.data = value.text;
          if ('portrait' in value) {
            let image = cell.firstElementChild;
            if (!value.portrait) image?.remove();
            else if (image?.dataset.key !== value.portrait) {
              if (!image) {
                image = element('img', 'table-enemy-portrait');
                image.alt = '';
                image.width = image.height = ENEMY_PORTRAIT_SIZE;
                cell.prepend(image);
              }
              image.dataset.key = value.portrait;
              image.src = enemyPortraitSource(value.portrait);
            }
          }
          paintAttribute(cell, value.lamp, value.title);
          lamps?.update(cell, value.lamp);
          if (value.freshness && cell.dataset.freshness !== value.freshness) cell.dataset.freshness = value.freshness;
          else if (!value.freshness && cell.dataset.freshness) delete cell.dataset.freshness;
        }
      });
      // An expanded detail row stays attached to the data row that precedes it.
      renderRow?.(row, items[index], columns);
      let current = previousRow ? previousRow.nextElementSibling : body.firstElementChild;
      while (current?.hasAttribute('data-table-detail')) current = current.nextElementSibling;
      if (current !== row) {
        body.insertBefore(row, current || null);
        changed = true;
        geometryChanged = true;
      }
      previousRow = row;
    });
    for (const [key, row] of rows) if (!wanted.has(key)) {
      lampVisibility?.unobserve(row);
      if (lamps) for (const cell of row.cells) lamps.remove(cell);
      row.remove();
      rows.delete(key);
      changed = true;
      geometryChanged = true;
    }
    lamps?.place(!geometryChanged);
    setTableEmptyState(table, items.length ? '' : emptyMessage);
    visible = nextVisible;
    return changed || Boolean(projection);
  }
  return {update, layout, get columns() { return appliedColumns; }, get defaultColumns() { return latest?.[0] || []; }, rowFor: id => rows.get(String(id)),
    destroy(){if(destroyed)return;destroyed=true;portraitLease?.release();portraitLease=null;lampVisibility?.disconnect();
      note?.removeEventListener('breeze-note-document-changed', observeLamps);
      lamps?.destroy();order.destroy();setTableEmptyState(table,'');latest=null;rows.clear();},
  };
}
