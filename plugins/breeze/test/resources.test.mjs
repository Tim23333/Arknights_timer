import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile, readdir} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
async function files(directory) {
  const entries = await readdir(directory, {withFileTypes:true});
  return (await Promise.all(entries.map(entry => entry.isDirectory() ? files(path.join(directory, entry.name)) : path.join(directory, entry.name)))).flat();
}

test('catalog contains every original media file unchanged, including audio and font licenses', async () => {
  const catalog = JSON.parse(await readFile(path.join(root,'resources/catalog.json'),'utf8'));
  const resources = (await files(path.join(root,'resources'))).filter(file => !file.endsWith('catalog.json'));
  assert.equal(catalog.namespace, 'breeze');
  assert.equal(catalog.entries.length, resources.length);
  assert.ok(catalog.entries.some(entry => entry.path.endsWith('Barlow-OFL.txt')));
  assert.ok(catalog.entries.some(entry => entry.path.endsWith('IBMPlex-OFL.txt')));
  for (const entry of catalog.entries) {
    const data = await readFile(path.join(root, 'resources', entry.path));
    assert.equal(data.length, entry.bytes, entry.path);
    assert.equal(createHash('sha256').update(data).digest('hex'), entry.sha256, entry.path);
    // Compare the legacy tree while it exists during migration. The recorded
    // original SHA-256 remains the integrity contract after that tree is retired.
    const original = await readFile(path.resolve(root,'../..',entry.source)).catch(error => {
      if (error.code !== 'ENOENT') throw error;
      return null;
    });
    if (original) assert.deepEqual(data, original, entry.path);
    assert.ok(entry.id.startsWith('breeze:'), entry.id);
    assert.ok(entry.url.startsWith('/plugins/breeze/resources/'), entry.url);
  }
});

test('plugin source has no desktop or old webui dependencies and no realtime subscription', async () => {
  for (const file of await files(path.join(root,'src'))) {
    const source = await readFile(file,'utf8');
    assert.doesNotMatch(source, /(?:from\s+|import\s*\()['"][^'"]*(?:desktop\/|webui\/|\.\.\/diagnostics)/, file);
    assert.doesNotMatch(source, /new\s+(?:WebSocket|EventSource)\b|\.subscribe\s*\(/, file);
    if (file.endsWith('.css')) assert.doesNotMatch(source, /url\(['"]?\.\.\/assets\//, file);
  }
});
