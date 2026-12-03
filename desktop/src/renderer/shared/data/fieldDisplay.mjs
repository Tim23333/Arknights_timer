import {sourceStopped} from '../components/attributeValue.mjs';
/**
 * Owns explicitly last-known presentation of failed entity fields.
 * Only the WebUI table is smoothed: canonical payloads, details and WS stay raw.
 * Successful values update immediately. A failure may reuse its own last valid
 * value until an explicit invalidation, never assigning a newer source frame.
 * Session/policy/format changes, disabled fields and source stops clear the cache.
 */
export function createFieldDisplay() {
  const cache = new Map();
  let scope = null, lastRows = [];

  return {
    project(payload, context, columns, valueOf, now = performance.now()) {
      const meta = payload?.meta || {};
      const generation = meta.policyGeneration ?? context.policy.generation;
      const nextScope = JSON.stringify([meta.sessionId, generation, context.precision]);
      const stopped = sourceStopped(meta)
        || meta.collectionState === 'not_collected';
      const eligible = typeof meta.sessionId === 'string' && !stopped
        && generation === context.policy.generation;
      if (nextScope !== scope || !eligible) {
        cache.clear(); lastRows = []; scope = nextScope;
      }
      const failedBatch = meta.collectionState === 'unavailable' || meta.frameConsistent === false;
      const rows = failedBatch && eligible
        ? lastRows : payload?.items || [];
      if (!failedBatch) {
        const ids = new Set(rows.map(row => String(row.id)));
        for (const id of cache.keys()) if (!ids.has(id)) cache.delete(id);
        if (eligible) lastRows = rows;
      }
      const policies = new Map(context.policy.fields.map(field => [field.id, field]));
      const cells = new Map();
      let heldCount = 0, expiresAt = null;
      for (const [index, row] of rows.entries()) {
        const id = String(row.id);
        const previous = cache.get(id) || new Map();
        const rowCells = new Map();
        if (eligible) cache.set(id, previous);
        for (const column of columns) {
          if (['row', 'detail', 'history'].includes(column.key)) continue;
          const fieldId = column.fieldId ?? `${context.kind}.${column.key}`;
          const field = policies.get(fieldId);
          const record = row.fieldStates?.[fieldId] || {};
          const state = record.collectionState || record.state;
          const text = String(valueOf(row, column, index));
          const disabled = field?.collect === false || field?.display === false || state === 'not_collected';
          const unavailable = failedBatch || state === 'unavailable' || text === '—'
            || text.startsWith('不可用');
          // Explicit null means this field has no observed source frame (e.g.
          // verified static identity). Do not relabel it as the batch frame.
          const sourceFrame = 'sourceFrame' in record ? record.sourceFrame : meta.sourceFrame ?? null;
          let cell = {text, title:text, freshness:state || (eligible && meta.collectionState === 'current' ? 'current' : 'unverified')};
          if (disabled) {
            previous.delete(column.key);
            cell = {text:field?.display === false ? '未展示' : '未采集', title:'字段已关闭，不保留旧值', freshness:'not_collected'};
          } else if (unavailable) {
            const known = previous.get(column.key);
            if (eligible && known) {
              cell = {text:known.text, freshness:'last_known',
                title:`${known.text} · 最后有效值（非当前值） · 来源帧 ${known.frame ?? '—'} · 当前读取失败：${record.reason || meta.reason || '本次采样不可用'}`};
              heldCount++;
            } else {
              previous.delete(column.key);
              cell = {text:'不可用', title:'本次读取不可用，且当前范围内没有有效历史读数', freshness:'unavailable'};
            }
          } else {
            if (eligible && ['current','static','historical','last_known'].includes(cell.freshness)) {
              previous.set(column.key, {text, frame:sourceFrame});
            }
            const label = state === 'last_known' ? '最后有效值（非当前值）' :
              state === 'historical' ? '历史读数' : state === 'static' ? '已验证静态数据' : '当前有效读数';
            cell.title = `${text} · ${label} · 来源帧 ${sourceFrame ?? '—'}`;
          }
          if (context.retained && cell.freshness === 'current') cell.freshness = 'last_known';
          cell.fieldId = fieldId;
          cell.code = record.code || (!record.reason ? meta.code : undefined);
          cell.reason = record.reason || (failedBatch && meta.frameConsistent === false ? 'frame_inconsistent' : meta.reason);
          cell.sourceFrame = unavailable && cell.freshness === 'last_known' ? previous.get(column.key)?.frame : sourceFrame;
          cell.latestKnownFrame = meta.latestKnownFrame ?? record.latestKnownFrame;
          rowCells.set(column.key, cell);
        }
        cells.set(id, rowCells);
      }
      return {rows, heldCount, expiresAt,
        cell:(row, column, index) => cells.get(String(row.id))?.get(column.key) ?? valueOf(row, column, index)};
    },
  };
}
