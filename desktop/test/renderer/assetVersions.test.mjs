import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

import {resourceUrl, registerPluginResources} from '../../src/renderer/shared/resources/catalog.mjs';
const repository = fileURLToPath(new URL('../../../', import.meta.url));

test('the central resource catalog matches the exact shipped media bytes', async () => {
  const root = path.join(repository, 'resources');
  const catalog = JSON.parse(await readFile(path.join(root, 'catalog.json'), 'utf8'));
  const ids = new Set();
  assert.ok(catalog.entries.length > 3000);
  for (const entry of catalog.entries) {
    assert.ok(!ids.has(entry.id), entry.id);
    ids.add(entry.id);
    assert.ok(resourceUrl(entry).startsWith('/resources/'));
    const bytes = await readFile(path.join(root, entry.path));
    assert.equal(bytes.length, entry.bytes, entry.id);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), entry.sha256, entry.id);
  }
});

test('resource URLs reject escaping paths, and plugin registration is reversible', () => {
  for (const file of ['/private.png', '../private.png', 'images/../../private.png', 'images\\private.png']) {
    assert.throws(() => resourceUrl({path:file}));
  }
  const catalog = {namespace:'isolated-breeze', entries:[]};
  const release = registerPluginResources(catalog);
  assert.throws(() => registerPluginResources(catalog));
  release();
  registerPluginResources(catalog)();
});
