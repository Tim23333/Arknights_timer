import {reportDiagnostic,requestJson,RequestFailure} from '../../shared/api/diagnostics.mjs';
import {reportBlob} from './analytics/archiveFile.mjs';

const exportLimit = 128 * 1024 * 1024;
const validSession = value => /^[0-9a-f]{32}$/.test(value ?? '');

function route(kind, report, parameters = {}) {
  if (!validSession(report?.captureSessionId)) throw new Error('卫戍归档标识无效');
  const query = new URLSearchParams(parameters);
  if (report.shopHistoryRef?.token) query.set('version',report.shopHistoryRef.token);
  return '/api/garrison/'+kind+'/'+report.captureSessionId+(query.size ? '?'+query : '');
}

export async function downloadArchive(doc, report) {
  const target = route('export', report);
  if (doc.defaultView?.breezeDesktop?.exportGarrisonArchive) {
    const result = await doc.defaultView.breezeDesktop.exportGarrisonArchive(target);
    if (result?.code === 'UI.EXPORT_FAILED') void reportDiagnostic('ui.export_failed',new Error(result.error),'garrison');
    if (result?.ok !== true) throw new RequestFailure(result?.error,0,result?.code,'garrison');
    return !result.cancelled;
  }
  const anchor = doc.createElement('a');
  anchor.href = target;
  anchor.download = '微风的工具包-卫戍战报.json';
  anchor.hidden = true;
  doc.body.append(anchor);
  anchor.click();
  anchor.remove();
}

export function createArchiveOperationSource(report, request = requestJson) {
  let token = report.shopHistoryRef?.token;
  return {
    key:report.captureSessionId+'/'+(token ?? 'live'),
    rounds:Object.keys(report.rounds ?? {}).map(Number).filter(n => Number.isInteger(n) && n > 0 && n <= 99),
    async loadPage(round,offset,limit,{signal} = {}) {
      const value = await request(route('operations',{...report,shopHistoryRef:{token}},
        {round,offset,limit}),{signal},'操作记录读取失败');
      if (!Number.isSafeInteger(value?.total) || value.total < 0 || !Array.isArray(value.rows)) {
        throw new Error('操作记录分页格式无效');
      }
      if (token && value.token && value.token !== token) throw new Error('归档版本已变化，请重新打开战报');
      token ??= value.token;
      return value;
    },
  };
}

export async function readShopIdentities(report,round,request = requestJson) {
  const value = await request(route('shop-identities',report,{round}),{},'Boss 身份记录读取失败');
  if (value?.schema !== 1 || !Array.isArray(value.rows)) throw new Error('Boss 身份汇总格式无效');
  return value.rows;
}

export async function exportArchiveBlob(report,local,fetcher = globalThis.fetch) {
  if (!local || !validSession(report?.captureSessionId) || report.shopHistory) return reportBlob(report);
  const response = await fetcher(route('export',report), {redirect:'error',credentials:'same-origin',
    signal:AbortSignal.timeout(300000)});
  if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json')) {
    await response.body?.cancel();
    throw new Error('战报导出失败，请重新读取当前记录');
  }
  const reader = response.body.getReader();
  let size = 0;
  // Blob construction stays binary. Do not create a full array of decoded row objects.
  const stream = new ReadableStream({
    async pull(controller) {
      try {
        const {done,value} = await reader.read();
        if (done) {reader.releaseLock();controller.close();return;}
        size += value.byteLength;
        if (size > exportLimit) {
          await reader.cancel();
          throw new Error('战报导出超过单局容量限制');
        }
        controller.enqueue(value);
      } catch (error) {controller.error(error);}
    },
    cancel(reason) {return reader.cancel(reason);},
  });
  return new Response(stream,{headers:{'Content-Type':'application/json'}}).blob();
}
