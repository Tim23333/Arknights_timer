import {MessageChannelMain, type BrowserWindow} from 'electron';

/** A private per-request port ties acknowledgement to this specific renderer. */
export function installWorkspaceClosing(window: BrowserWindow, origin:string, report:(error:Error) => void) {
  let approved = false;
  let preparing:Promise<boolean>|undefined;
  function prepare() {
    if (approved || window.isDestroyed()) return Promise.resolve(true);
    if (preparing) return preparing;
    const contents = window.webContents;
    const page = URL.parse(contents.getURL());
    if (page?.origin !== origin || !['/','/index.html'].includes(page.pathname)) return Promise.resolve(true);
    const {port1,port2} = new MessageChannelMain();
    preparing = new Promise<boolean>(resolve => {
      let finished = false;
      const closed = () => finish(true);
      const timeout = setTimeout(() => {
        // The renderer can be unresponsive. Keep its recovery journal and
        // allow normal host shutdown instead of trapping the user indefinitely.
        report(new Error('工作区关闭保存确认超时'));
        finish(true);
      },8000);
      function finish(ok:boolean) {
        if (finished) return;
        finished = true;
        clearTimeout(timeout);
        window.removeListener('closed',closed);
        port1.close();
        approved = ok;
        resolve(ok);
      }
      window.once('closed',closed);
      port1.once('message',({data}) => {
        const result = data as {saved?:boolean;recoverable?:boolean}|null;
        const saved = result?.saved === true;
        if (!saved) report(new Error(result?.recoverable === true ? '工作区未提交，已保留本地恢复记录' : '工作区未提交且无法保留恢复记录'));
        finish(saved || result?.recoverable === true);
      });
      port1.start();
      try {contents.postMessage('breeze:workspace-close',null,[port2]);}
      catch (error) {
        port2.close();
        report(error instanceof Error ? error : new Error(String(error)));
        finish(true);
      }
    }).finally(() => {preparing = undefined;});
    return preparing;
  }

  window.on('close',event => {
    if (approved) return;
    event.preventDefault();
    void prepare().then(ok => {
      if (ok && !window.isDestroyed()) {approved = true;window.close();}
    });
  });
  return prepare;
}
