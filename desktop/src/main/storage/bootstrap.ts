import {lstat, mkdir, rename} from 'node:fs/promises';
import {lstatSync,readFileSync} from 'node:fs';
import path = require('node:path');

export class InstallationMaintenanceError extends Error {}

export function installedBootstrap(localAppData?:string):string {
  if (!localAppData || !path.isAbsolute(localAppData)) {
    throw new InstallationMaintenanceError('无法确定当前用户的安装版配置目录');
  }
  const directory = path.join(localAppData,'BreezeToolkit','bootstrap');
  if (lstatSync(path.join(directory,'install-reset.json'),{throwIfNoEntry:false})) {
    throw new InstallationMaintenanceError('安装维护尚未完成。请重新运行安装程序，以恢复或完成用户数据维护。');
  }
  return directory;
}

export function installedProgramRoot(executable:string,launcherRoot?:string):string|undefined {
  const program = path.dirname(executable);
  if (path.basename(program).toLowerCase() !== 'app') return;
  const root = path.dirname(program);
  if (launcherRoot && path.isAbsolute(launcherRoot) && path.relative(root,launcherRoot) === '') return root;
  // Opening the internal Electron executable directly must use the same root
  // as the installed launcher. An unrelated portable directory named app is valid.
  const marker = path.join(program,'breeze-installed.ini');
  const entry = lstatSync(marker,{throwIfNoEntry:false});
  if (!entry?.isFile() || entry.size > 4096) return;
  const bytes = readFileSync(marker);
  const text = bytes.toString(bytes[0] === 0xff && bytes[1] === 0xfe ? 'utf16le' : 'utf8');
  if (/^ProductId=72071201-7851-4EE4-964B-CB19BAEA997F\s*$/im.test(text) && /^Layout=1\s*$/im.test(text)) return root;
}

/** The profile and data root may differ after the user relocates their data. */
export async function bootstrapLocation({base,profile,packaged,installed,localAppData}: {
  base:string; profile:string; packaged:boolean; installed:boolean; localAppData?:string;
}) {
  const previous = path.join(profile,'data-location.json');
  if (!packaged) return previous;
  const directory = installed
    ? installedBootstrap(localAppData)
    : path.join(base,'bootstrap');
  const pointer = path.join(directory,'data-location.json');
  // Installed upgrades transfer their pointer in Setup, under the maintenance
  // lock. A clean install cannot resurrect the previous profile's pointer.
  if (installed) return pointer;
  try {
    await lstat(pointer);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
    const old = await lstat(previous).catch(error => {
      if (error.code !== 'ENOENT') throw error;
      return null;
    });
    if (old) {
      if (!old.isFile() || old.size > 64 * 1024) throw new Error('旧版数据目录指针无效');
      await mkdir(directory,{recursive:true});
      await rename(previous,pointer);
    }
  }
  return pointer;
}
