import {sourceStopped} from '../components/attributeValue.mjs';

const controlColumns = new Set(['row', 'detail', 'history']);
const retainedStates = new Set(['current', 'static', 'historical', 'last_known']);

function unavailableValue(value) {
  return value == null || (typeof value === 'number' && !Number.isFinite(value))
    || value === '—' || (typeof value === 'string' && value.startsWith('不可用'));
}

function samplingState(row, fieldId) {
  return row.fieldStates?.[fieldId] ?? {};
}

function recordFrame(record, meta) {
  // Explicit null means this field has no verified frame, even in a current batch.
  return 'sourceFrame' in record ? record.sourceFrame : meta.sourceFrame ?? null;
}

function observeRow(row, index, fields, previous, batch, read) {
  let held;
  for (const field of fields.values()) {
    const {column, id, disabled} = field;
    const record = samplingState(row, id);
    const state = record.collectionState || record.state;
    if (disabled || state === 'not_collected') {
      previous?.delete(column.key);
      continue;
    }
    const failed = batch.failed || state === 'unavailable';
    const value = failed ? undefined : read(row, column, index);
    if (failed || unavailableValue(value)) {
      const known = previous?.get(column.key);
      if (known) {
        held ??= new Map();
        // The view may be drawn after a newer observation updates the live cache.
        held.set(column.key, {...known});
      }
    } else if (previous && (retainedStates.has(state) || (!state && batch.meta.collectionState === 'current'))) {
      const frame = recordFrame(record, batch.meta);
      const known = previous.get(column.key);
      if (known) {
        known.value = value;
        known.frame = frame;
      } else previous.set(column.key, {value, frame});
    }
  }
  return held;
}

function presentCell(row, index, field, known, batch, read, format) {
  const {column, id, disabled} = field;
  const {meta, failed, retained, eligible} = batch;
  const record = samplingState(row, id);
  const state = record.collectionState || record.state;
  const frame = recordFrame(record, meta);
  const value = failed || state === 'unavailable' || known || disabled || state === 'not_collected'
    ? undefined : read(row, column, index);
  let cell;
  if (disabled || state === 'not_collected') {
    cell = {text:field.hidden ? '未展示' : '未采集', title:'字段已关闭，不保留旧值', freshness:'not_collected'};
  } else if (known) {
    const text = String(format(known.value, column));
    cell = {text, freshness:'last_known', sourceFrame:known.frame,
      title:`${text} · 最后有效值（非当前值） · 来源帧 ${known.frame ?? '—'} · 当前读取失败：${record.reason || meta.reason || '本次采样不可用'}`};
  } else if (unavailableValue(value)) {
    cell = {text:'不可用', title:'本次读取不可用，且当前范围内没有有效历史读数', freshness:'unavailable'};
  } else {
    const text = String(format(value, column));
    const label = state === 'last_known' ? '最后有效值（非当前值）'
      : state === 'historical' ? '历史读数' : state === 'static' ? '已验证静态数据' : '当前有效读数';
    cell = {text, title:`${text} · ${label} · 来源帧 ${frame ?? '—'}`,
      freshness:state || (eligible && meta.collectionState === 'current' ? 'current' : 'unverified')};
  }
  if (retained && cell.freshness === 'current') cell.freshness = 'last_known';
  return {...cell, fieldId:id, code:record.code || (!record.reason ? meta.code : undefined),
    reason:record.reason || (failed && meta.frameConsistent === false ? 'frame_inconsistent' : meta.reason),
    sourceFrame:known ? known.frame : frame, latestKnownFrame:meta.latestKnownFrame ?? record.latestKnownFrame};
}

/**
 * Owns last-known presentation of entity fields. Observing updates the raw values
 * and their evidence, including off-page rows. Formatting happens on cell access
 * and cannot change the recorded value or its frame.
 */
export function createFieldDisplay() {
  const cache = new Map();
  let scope = null, lastRows = [];
  let policyFields, policies;

  function observe(payload, context, columns, read, format, fallback = (row, column, index) => format(read(row, column, index), column)) {
    const meta = payload?.meta || {};
    const generation = meta.policyGeneration ?? context.policy.generation;
    const nextScope = JSON.stringify([context.source, meta.sessionId, generation, context.precision]);
    const stopped = sourceStopped(meta) || meta.collectionState === 'not_collected';
    const eligible = typeof meta.sessionId === 'string' && !stopped && generation === context.policy.generation;
    if (nextScope !== scope || !eligible) {
      cache.clear(); lastRows = []; scope = nextScope;
    }
    const failed = meta.collectionState === 'unavailable' || meta.frameConsistent === false;
    const rows = failed && eligible ? lastRows : payload?.items || [];
    if (!failed) {
      const ids = new Set(rows.map(row => String(row.id)));
      for (const id of cache.keys()) if (!ids.has(id)) cache.delete(id);
      if (eligible) lastRows = rows;
    }
    if (policyFields !== context.policy.fields) {
      policyFields = context.policy.fields;
      policies = new Map(policyFields.map(field => [field.id, field]));
    }
    const fields = new Map();
    for (const column of columns) {
      if (controlColumns.has(column.key)) continue;
      const id = column.fieldId ?? `${context.kind}.${column.key}`;
      const field = policies.get(id);
      fields.set(column.key, {column, id, disabled:field?.collect === false || field?.display === false, hidden:field?.display === false});
    }
    const batch = {meta, eligible, failed, retained:context.retained};
    const heldRows = new Map();
    let heldCount = 0;
    if (eligible) for (const [index, row] of rows.entries()) {
      const id = String(row.id);
      let previous = cache.get(id);
      if (!previous) cache.set(id, previous = new Map());
      const held = observeRow(row, index, fields, previous, batch, read);
      if (held) {
        heldRows.set(id, held);
        heldCount += held.size;
      }
    }
    return {rows, heldCount, expiresAt:null, cell(row, column, index) {
      const field = fields.get(column.key);
      if (!field) return fallback(row, column, index);
      const known = heldRows.get(String(row.id))?.get(column.key);
      return presentCell(row, index, field, known, batch, read, format);
    }};
  }

  return {observe, project(payload, context, columns, valueOf) {
    return observe(payload, context, columns, (row, column, index) => String(valueOf(row, column, index)), String, valueOf);
  }};
}
