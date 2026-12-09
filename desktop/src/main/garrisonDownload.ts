import type {DownloadItem, Session, WebContents} from 'electron';

export function isGarrisonDownload(url: URL): boolean {
  const match = /^\/api\/garrison\/export\/([0-9a-f]{32})$/.exec(url.pathname);
  if (!match || url.hash) return false;
  return !url.search || new RegExp(`^\\?version=sqlite1-${match[1]}-(?:0|[1-9][0-9]{0,18})$`).test(url.search);
}

const failed = {ok:false,code:'UI.EXPORT_FAILED',error:'卫戍战报下载失败，请重试。'} as const;
const rejected = {ok:false,code:'UI.REQUEST_REJECTED',error:'卫戍战报导出请求无效。'} as const;
const cancelled = {ok:true,cancelled:true} as const;
const completed = {ok:true} as const;
type Result = {ok:false;code:string;error:string} | {ok:true;cancelled?:true};
type Request = {id:number;url:string;webContentsId?:number;resourceType:string};
type Job = {contents:WebContents;url:string;resolve:(result:Result) => void;timer:NodeJS.Timeout;
  onClosed:() => void;requestId?:number;approved?:true;item?:DownloadItem};

function httpFailure(status: number): Result {
  if (status === 409) return {...rejected,error:'卫戍归档已变化，请重新打开战报。'};
  if (status === 404) return {...rejected,error:'找不到要导出的卫戍战报。'};
  if (status === 422) return {ok:false,code:'STORAGE.READ_FAILED',error:'卫戍归档明细无法读取，请查看日志。'};
  return status >= 400 && status < 500 ? rejected : failed;
}

export function bindGarrisonDownloads(session: Session, origin: string) {
  const filter = {urls:[origin + '/api/garrison/export/*']};
  let pending:Job|undefined;
  function finish(job: Job, result: Result, stop = false) {
    if (pending !== job) return;
    pending = undefined;
    clearTimeout(job.timer);
    job.contents.removeListener('destroyed',job.onClosed);
    try {
      if (stop && job.item && !['completed','cancelled'].includes(job.item.getState())) job.item.cancel();
    } finally {job.resolve(result);}
  }
  function matching(request: Request) {
    return pending?.url === request.url && pending.contents.id === request.webContentsId && request.resourceType === 'other'
      ? pending : undefined;
  }
  session.webRequest.onBeforeRequest(filter,(details, respond) => {
    const job = matching(details);
    if (job && job.requestId === undefined) job.requestId = details.id;
    respond({});
  });
  session.webRequest.onHeadersReceived(filter,(details, respond) => {
    const job = matching(details);
    if (!job || job.requestId !== details.id) return respond({});
    const headers = Object.entries(details.responseHeaders ?? {});
    const attachment = headers.some(([name, values]) => name.toLowerCase() === 'content-disposition' &&
      values.some(value => /^attachment(?:\s*;|\s*$)/i.test(value)));
    const json = headers.some(([name, values]) => name.toLowerCase() === 'content-type' &&
      values.some(value => /^application\/json(?:\s*;|\s*$)/i.test(value)));
    if (details.statusCode !== 200 || !attachment || !json) {
      finish(job,httpFailure(details.statusCode));
      return respond({cancel:true});
    }
    job.approved = true;
    respond({});
  });
  session.webRequest.onErrorOccurred(filter,details => {
    const job = matching(details);
    if (job?.requestId !== details.id) return;
    const userCancelled = details.error === 'net::ERR_ABORTED' && job.item?.getState() === 'cancelled';
    finish(job,userCancelled ? cancelled : failed,true);
  });
  return {
    start(contents: WebContents, route: unknown): Promise<Result> {
      const target = typeof route === 'string' && route.length < 160 ? URL.parse(route,origin) : null;
      if (!target || target.origin !== origin || route !== target.pathname + target.search || !isGarrisonDownload(target)) {
        return Promise.resolve(rejected);
      }
      if (pending) return Promise.resolve({...rejected,error:'已有卫戍战报正在导出。'});
      return new Promise(resolve => {
        const job:Job = {contents,url:target.href,resolve,
          onClosed:() => finish(job,cancelled,true),timer:setTimeout(() => finish(job,failed,true),15000)};
        pending = job;
        contents.once('destroyed',job.onClosed);
        try {contents.downloadURL(target.href);}
        catch {finish(job,failed);}
      });
    },
    observe(item: DownloadItem, contents: WebContents) {
      const job = pending;
      if (!job?.approved || job.item || job.contents !== contents || job.url !== item.getURL()) return false;
      job.item = item;
      clearTimeout(job.timer);
      item.once('done',(_event,state) => {
        finish(job,state === 'completed' ? completed : state === 'cancelled' ? cancelled : failed);
      });
      return true;
    },
    dispose() {
      if (pending) finish(pending,cancelled,true);
      session.webRequest.onBeforeRequest(null);
      session.webRequest.onHeadersReceived(null);
      session.webRequest.onErrorOccurred(null);
    },
  };
}
