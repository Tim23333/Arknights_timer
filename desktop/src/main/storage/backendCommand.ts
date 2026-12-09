import path = require('node:path');
import {STORAGE_CONTRACT_SHA256} from './registry.generated';

export interface BackendLocation {
  appPath:string;
  packaged:boolean;
  resources:string;
  executable:string;
  installRoot?:string;
}

export function backendCommand(location:BackendLocation) {
  const {appPath,packaged,resources,executable} = location;
  const cwd = packaged ? path.join(resources,'backend') : path.dirname(appPath);
  return {
    cwd,
    command:packaged ? path.join(cwd,'breeze-backend.exe') : process.env.BREEZE_PYTHON || 'python',
    prefix:packaged ? [] : [path.join('backend','run.py')],
    env:{...process.env,
      BREEZE_STORAGE_CONTRACT_SHA256:STORAGE_CONTRACT_SHA256,
      BREEZE_UI_ROOT:packaged ? path.join(resources,'ui') : path.join(cwd,'desktop/dist/renderer'),
      BREEZE_ART_ROOT:packaged ? path.join(resources,'art') : path.join(cwd,'resources'),
      BREEZE_PLUGIN_ROOT:packaged ? path.join(resources,'plugins') : path.join(cwd,'plugins'),
      BREEZE_INSTALL_ROOT:location.installRoot || '',
      ...(packaged && {BREEZE_PORTABLE_ROOT:location.installRoot || process.env.BREEZE_PORTABLE_ROOT || path.dirname(executable)}),
    },
  };
}
