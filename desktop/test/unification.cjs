const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');

const repository = path.resolve(__dirname, '../..');

test('one desktop renderer owns every production window and the timeline editor', async () => {
  const renderer = path.join(repository, 'desktop/src/renderer');
  for (const entry of ['index.html', 'logs.html', 'timeline-tool/index.html', 'features/garrison/mini.html']) {
    assert.ok((await fs.readFile(path.join(renderer, entry), 'utf8')).includes('<html'));
    assert.ok((await fs.readFile(path.join(repository, 'desktop/dist/renderer', entry), 'utf8')).includes('<html'));
  }
  for (const obsolete of ['webui', 'frontend', 'timeline-frontend-preview', 'backend/app/static']) {
    await assert.rejects(fs.access(path.join(repository, obsolete)), {code:'ENOENT'});
  }
});

test('the Breeze plugin is independent and shares the desktop workspace lock', async () => {
  const workspace = JSON.parse(await fs.readFile(path.join(repository, 'package.json'), 'utf8'));
  assert.deepEqual(workspace.workspaces, ['desktop', 'plugins/breeze']);
  const plugin = JSON.parse(await fs.readFile(path.join(repository, 'plugins/breeze/plugin.json'), 'utf8'));
  assert.ok(plugin.id);
  const entry = await fs.readFile(path.join(repository, 'plugins/breeze/src/index.mjs'), 'utf8');
  assert.doesNotMatch(entry, /from\s+['"][^'"]*desktop\//);
  await fs.access(path.join(repository, 'plugins/breeze/resources'));
});
