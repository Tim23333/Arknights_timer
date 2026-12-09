import {openReport, validShopRow} from './report.mjs';
import {projectArchivedAssists} from './archiveAssistProjection.mjs';

const baseLimit = 8 * 1024 * 1024;
const prefix = '{"shopArchiveVersion":1,"report":';
const suffix = ',"rows":[';

export function reportBlob(value) {
  const {shopHistory, shopHistoryRef, ...base} = value;
  if (!shopHistory) return new Blob([JSON.stringify(base)],{type:'application/json'});
  const rows = shopHistory.rows;
  const header = prefix + JSON.stringify(base) + suffix;
  // Each line is independently readable. The complete file remains valid JSON.
  const parts = [header, '\n'];
  for (let i = 0; i < rows.length; i++) {
    parts.push(JSON.stringify(rows[i]), i + 1 < rows.length ? ',\n' : '\n');
  }
  parts.push(']}');
  const segmented = new Blob(parts,{type:'application/json'});
  if (segmented.size < baseLimit - 128) {
    return new Blob([JSON.stringify({...base,shopHistory})],{type:'application/json'});
  }
  return segmented;
}

async function* lines(file) {
  const reader = file.stream().pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    while (true) {
      const {done,value} = await reader.read();
      if (done) break;
      const parts = (pending + value).split('\n');
      pending = parts.pop();
      for (const line of parts) yield line.replace(/\r$/, '');
      if (pending.length > baseLimit + 1024) throw new Error('战报单条记录过大');
    }
    if (pending) yield pending.replace(/\r$/, '');
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}

export async function importReportFile(file) {
  if (file.size <= baseLimit) {
    const source = (await file.text()).replace(/^\uFEFF/, '');
    try {
      return projectArchivedAssists(openReport(source));
    } catch (error) {
      // Recover the report body if an individual record in a segmented file is damaged.
      if (!(error instanceof SyntaxError) || !source.startsWith(prefix)) throw error;
    }
  } else if (!(await file.slice(0, prefix.length + 3).text()).startsWith(prefix)) {
    throw new Error('文件过大');
  }
  let base, ended = false, needsRow = false, seen = false, malformed = false;
  const rows = [];
  for await (const line of lines(file)) {
    if (!base) {
      if (!line.endsWith(suffix)) throw new Error('战报头部无效');
      const json = line.slice(prefix.length,-suffix.length);
      if (new Blob([json]).size > baseLimit + 1024) throw new Error('战报主体过大');
      base = projectArchivedAssists(openReport(json));
    } else if (line === ']}' && !ended) {
      if (needsRow) malformed = true;
      ended = true;
    } else if (!ended && (!seen || needsRow)) {
      seen = true;
      needsRow = line.endsWith(',');
      try {
        const row = JSON.parse(needsRow ? line.slice(0,-1) : line);
        if (!validShopRow(row)) malformed = true;
        if (!malformed) rows.push(row);
      } catch { malformed = true; }
    } else {
      throw new Error('商店记录边界无效');
    }
  }
  if (!ended) throw new Error('战报未完整写入');
  return malformed ? {...base,shopHistoryStatus:'unavailable'} : {...base,shopHistory:{schema:1,rows}};
}

