import { app, dialog } from 'electron';
import { mkdirSync, mkdtempSync, rmdirSync } from 'node:fs';
import path = require('node:path');
import { connectBackend, ensureFreePort, type Connection } from './backend';
import { createWindows } from './windows';
import { DataDirectory } from './dataDirectory';
import { HostDiagnostics } from './diagnostics';
import {createMigrationBackend} from './storage/storageProcess';
import {STORAGE_STORES} from './storage/registry.generated';

app.commandLine.appendSwitch('lang', 'zh-CN');

const startup = new AbortController();
let connection: Connection | undefined;
let startTask: Promise<void> | undefined;
let windows: ReturnType<typeof createWindows> | undefined;
let quitting = false;
let cleaned = false;
const base = app.isPackaged
  ? path.resolve(process.env.BREEZE_PORTABLE_ROOT || path.dirname(process.execPath))
  : path.dirname(app.getAppPath());
const defaultData = path.resolve(process.env.BREEZE_DATA_ROOT || path.join(base, 'data'));
let dataPath = defaultData;
const diagnostics = new HostDiagnostics(() => process.env.TIMELINE_LOG_DIR || path.join(dataPath, 'logs'));

async function start() {
  await app.whenReady();
  const location = {appPath:app.getAppPath(),packaged:app.isPackaged,
    resources:process.resourcesPath,executable:process.execPath};
  const data = new DataDirectory(defaultData, path.join(app.getPath('userData'), 'data-location.json'),
    app.isPackaged || !process.env.BREEZE_BACKEND_URL,createMigrationBackend(location));
  let warning: Error | undefined;
  try {
    warning = await data.init(ensureFreePort,startup.signal);
  } catch (error) {
    await startupFailed('数据目录配置读取失败', 'migrate', error);
    return;
  }
  dataPath = data.current;
  try {
    connection = await connectBackend({...location,dataPath},startup.signal,
      (action,error) => diagnostics.report(action,error));
  } catch (error) {
    if (warning) await diagnostics.report('migrate', warning);
    await startupFailed('微风的工具包启动失败', 'start', error);
    return;
  }
  if (quitting) return;
  diagnostics.origin = connection.origin;
  void connection.closed?.then(async ({code, signal}) => {
    if (quitting) return;
    diagnostics.origin = undefined;
    // An owned sidecar must stay up until this host requests shutdown.
    const reason = '本地服务意外退出（' + (signal ?? String(code)) + '）。请重新打开工具包。';
    const file = await diagnostics.report('exit', new Error(reason));
    if (!quitting) dialog.showErrorBox('微风的工具包', reason + (file ? '\n运行记录：' + file : ''));
    app.quit();
  });
  if (warning) {
    await diagnostics.report('migrate', warning);
    if (!quitting) await dialog.showMessageBox({type:'warning', message:'数据迁移未完成，继续使用原目录。', detail:warning.message});
  }
  if (quitting) return;
  windows = createWindows(connection.origin, () => app.quit(), data, diagnostics, connection);
  windows.openMain();
}

async function startupFailed(title: string, action: 'migrate' | 'start' | 'load', error: unknown) {
  if (quitting) return;
  const file = await diagnostics.report(action, error);
  const reason = error instanceof Error ? error.message : title;
  dialog.showErrorBox(title, reason + (file ? '\n运行记录：' + file : ''));
  app.quit();
}

function prepareProfile(): boolean {
  if (!app.isPackaged) return true;
  const portableProfile = STORAGE_STORES.find(store => store.storeId === 'desktop_profile')!;
  const profile = path.join(base,'data',portableProfile.relativePath);
  try {
    mkdirSync(profile, {recursive: true});
    // Creating an entry verifies the directory ACL even for an existing profile.
    rmdirSync(mkdtempSync(path.join(profile, '.write-')));
    app.setPath('userData', profile);
    app.setPath('sessionData', profile);
    return true;
  } catch (error) {
    // Before an origin is bound, report() writes the offline session synchronously.
    void diagnostics.report('profile', error);
    dialog.showErrorBox('微风的工具包无法打开本地配置', '请将完整工具包移到可写目录后重新打开。配置目录：\n' + profile);
    return false;
  }
}

if (!prepareProfile()) {
  app.exit(1);
} else if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.setAppUserModelId('ArknightsTimeline');
  app.on('second-instance', () => { if (!quitting) windows?.openMain(); });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', event => {
    if (cleaned) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    startup.abort();
    void (async () => {
      try {
        await startTask;
        if (await windows?.prepareWorkspaceClose() === false) {quitting = false;return;}
        await windows?.dispose(); await diagnostics.flush(); await connection?.stop();
      }
      catch (error) { await diagnostics.report('shutdown', error); }
      finally { if (quitting) {await diagnostics.flush();cleaned = true;app.quit();} }
    })();
  });
  startTask = start().catch(error => startupFailed('微风的工具包窗口启动失败', 'load', error));
}
