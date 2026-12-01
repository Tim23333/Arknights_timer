import { app, BrowserWindow, dialog } from 'electron';
import { execFile } from 'node:child_process';
import { stat } from 'node:fs/promises';
import path = require('node:path');

function runHelper(action: 'Detect' | 'Install', installer?: string): Promise<number> {
  const helper = app.isPackaged ? path.join(process.resourcesPath, 'dependencies', 'npcap-dependency.ps1')
    : path.join(app.getAppPath(), 'packaging', 'npcap-dependency.ps1');
  const shell = path.join(process.env.SystemRoot!, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const args = ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', helper, '-Action', action];
  if (installer) args.push('-InstallerPath', installer);
  return new Promise((resolve, reject) => {
    execFile(shell, args, {windowsHide:true, timeout:action === 'Detect' ? 15000 : 0}, error => {
      if (!error) resolve(0);
      else if (!error.killed && typeof error.code === 'number') resolve(error.code);
      else reject(new Error('无法运行 Npcap 依赖检查工具。', {cause:error}));
    });
  });
}

async function detect() {
  const result = await runHelper('Detect');
  if (result === 0) return 'installed';
  if (result === 10) return 'missing';
  if (result === 11) return 'disabled';
  throw new Error('Npcap 检测失败（' + result + '）。');
}

export async function manageNpcap(win: BrowserWindow, action: 'npcap-detect' | 'npcap-install') {
  if (process.platform !== 'win32') return 'unsupported';
  if (action === 'npcap-detect') return detect();

  let installer = app.isPackaged ? path.join(process.resourcesPath, 'dependencies', 'vendor-npcap.exe')
    : process.env.BREEZE_NPCAP_LOCAL_INSTALLER || path.join(app.getAppPath(), '..', '.cache', 'npcap-installer', 'vendor-npcap.exe');
  const candidate = await stat(installer).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') throw error;
    return null;
  });
  if (!candidate?.isFile()) {
    const selected = await dialog.showOpenDialog(win, {title:'选择 Npcap 官方安装程序', properties:['openFile'],
      filters:[{name:'Npcap 安装文件', extensions:['exe']}]});
    if (selected.canceled || !selected.filePaths[0]) return 'cancelled';
    installer = selected.filePaths[0];
  }
  const result = await runHelper('Install', installer);
  if (result === 1 || result === 1223) return 'cancelled';
  if (result === 3010) return 'restart';
  if (result === 20) throw new Error('Npcap 安装文件未通过原厂签名校验。');
  if (result !== 0) throw new Error('Npcap 安装失败（' + result + '）。');
  return detect();
}
