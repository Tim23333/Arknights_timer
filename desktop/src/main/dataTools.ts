import { app, BrowserWindow, ipcMain, dialog, shell } from 'electron';
import { mkdir, readFile } from 'node:fs/promises';
import path = require('node:path');
import { DataDirectory } from './dataDirectory';
import type {HostDiagnostics} from './diagnostics';

import { verifyRelease } from './release';
import { manageNpcap } from './npcapDependency';

export function registerDataTools(origin: string, main: () => BrowserWindow | undefined, data: DataDirectory, diagnostics: HostDiagnostics) {
  let busy = false;
  ipcMain.handle('breeze:data-tools', async (event, action: string) => {
    const win = main();
    const senderURL = event.senderFrame && URL.parse(event.senderFrame.url);
    if (!win || win.isDestroyed() || event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame
        || !senderURL || senderURL.origin !== origin || !['/', '/index.html'].includes(senderURL.pathname)) {
      throw new Error('请从主窗口操作。');
    }
    if (action === 'status') return { version:app.getVersion(), current:data.owned ? data.current : null,
      pending:data.pending && path.join(data.pending, '微风的工具包数据') };
    if (busy) throw new Error('请先完成当前操作。');
    if (action !== 'open' && action !== 'migrate' && action !== 'notes' && action !== 'verify'
        && action !== 'npcap-detect' && action !== 'npcap-install') {
      throw new Error('当前运行方式不支持此操作。');
    }
    if ((action === 'open' || action === 'migrate') && !data.owned) throw new Error('外部后端管理此目录。');
    busy = true;
    try {
      if (action === 'npcap-detect' || action === 'npcap-install') return await manageNpcap(win, action);
      if (action === 'open') {
        await mkdir(data.current, {recursive:true});
        const error = await shell.openPath(data.current);
        if (error) throw new Error(error);
        return;
      }
      if (action === 'migrate') {
        const result = await dialog.showOpenDialog(win, {title:'选择存放工具包数据的位置', properties:['openDirectory','createDirectory']});
        if (!result.canceled) return await data.schedule(result.filePaths[0]);
        return;
      }
      if (action === 'notes') {
        const name = 'RELEASE_NOTES_v' + app.getVersion() + '.md';
        const dir = app.isPackaged ? process.resourcesPath : path.join(app.getAppPath(), '..', 'docs');
        return await readFile(path.join(dir, name), 'utf8');
      }
      if (action === 'verify') {
        const result = await dialog.showOpenDialog(win, {title:'选择附带发行清单的工具包 ZIP', properties:['openFile'],
          filters:[{name:'便携发行包', extensions:['zip']}]});
        if (result.canceled) return;
        const zip = result.filePaths[0];
        return await verifyRelease(zip);
      }
    } catch (error) {
      await diagnostics.report(action, error);
      throw error;
    } finally { busy = false; }
  });
}
