import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import path from 'node:path';

export function devPythonEnv(root, env = process.env) {
  if (process.platform !== 'win32' || env.BREEZE_BACKEND_URL) return env;
  const local = path.join(env.VIRTUAL_ENV || path.join(root,'.venv'), 'Scripts', 'python.exe');
  const python = env.BREEZE_PYTHON || (existsSync(local) ? local : 'python');
  const probe = 'import json,sys;print(json.dumps([sys.executable,sys._base_executable,sys.prefix != sys.base_prefix]))';
  const [launcher, interpreter, virtual] = JSON.parse(execFileSync(python, ['-I','-c',probe],
    {env,encoding:'utf8',windowsHide:true}));
  // The Windows venv redirector starts another process. Launch CPython directly
  // with the same venv so the desktop handshake can require the exact child PID.
  if (virtual && interpreter && interpreter !== launcher) {
    return {...env, BREEZE_PYTHON:interpreter, __PYVENV_LAUNCHER__:launcher};
  }
  return {...env, BREEZE_PYTHON:launcher};
}
