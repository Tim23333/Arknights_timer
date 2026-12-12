const {test} = require('node:test');
const assert = require('node:assert/strict');
const {execFileSync,spawnSync} = require('node:child_process');
const path = require('node:path');
const {createScratch} = require('./scratch.cjs');

test('Windows development backend keeps the selected venv and reports the spawned PID',
  {skip:process.platform !== 'win32'}, async t => {
    const {devPythonEnv} = await import('../scripts/dev-python.mjs');
    const {directory,remove} = await createScratch('dev-python-');
    t.after(remove);
    const venv = path.join(directory,'.venv');
    execFileSync(process.env.BREEZE_PYTHON || 'python', ['-m','venv','--without-pip',venv], {windowsHide:true});
    const env = {...process.env};
    for (const key of ['BREEZE_PYTHON','BREEZE_BACKEND_URL','VIRTUAL_ENV','PYTHONPATH']) delete env[key];
    for (const selected of [env, {...env,BREEZE_PYTHON:path.join(venv,'Scripts','python.exe')}]) {
      const launch = devPythonEnv(directory,selected);
      const child = spawnSync(launch.BREEZE_PYTHON,['-c','import os,sys,json;print(json.dumps([os.getpid(),sys.prefix]))'],
        {env:launch,encoding:'utf8',windowsHide:true});
      assert.equal(child.status,0,child.stderr);
      assert.deepEqual(JSON.parse(child.stdout),[child.pid,venv]);
    }
  });
