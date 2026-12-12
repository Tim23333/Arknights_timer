const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs/promises');
const syncFs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {HostDiagnostics} = require('../dist/main/diagnostics');

test('host errors reach the active session, with bounded source locations only', async t => {
  const server = http.createServer();
  t.after(() => server.close());
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  let body, headers;
  server.on('request', async (req, res) => {
    assert.equal(req.url, '/api/diagnostics/event');
    headers = req.headers;
    let payload = '';
    for await (const part of req) payload += part;
    body = JSON.parse(payload);
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end('{"ok":true}');
  });
  const reporter = new HostDiagnostics(() => assert.fail('should use backend'));
  reporter.origin = origin;
  const cause = Object.assign(new Error('private folder'), {code:'ENOENT'});
  const error = new Error('secret message', {cause});
  error.stack = 'Error: secret message\n    at verifyRelease (C:\\private\\release.js:9:5)\n    at /secret/dataTools.js:10:20';
  await reporter.report('verify', error);
  assert.deepEqual(body, {event:'desktop.failure', action:'verify', code:'UI.DESKTOP_DATA_FAILED', systemCode:'ENOENT', stack:'release.js:9:5\ndataTools.js:10:20'});
  cause.code = 'EPRIVATE_ACCOUNT';
  await reporter.report('verify', error);
  assert.equal(Object.hasOwn(body, 'systemCode'), false);
  assert.equal(headers.origin, origin);
});

test('offline host errors use the readable session schema and preserve order', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-diagnostic-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const reporter = new HostDiagnostics(() => root);
  const failure = new Error('private detail');
  failure.name = 'private account / local folder';
  await reporter.report('start', failure);
  await reporter.report('exit', Object.assign(new Error('sensitive data'), {code:'EPRIVATE_ACCOUNT'}));
  const [file] = await fs.readdir(root);
  assert.match(file, /^session_.*_desktop\.jsonl$/);
  const records = (await fs.readFile(path.join(root, file), 'utf8')).trimEnd().split('\n').map(JSON.parse);
  assert.deepEqual(records.map(row => row.seq), [1,2]);
  assert.deepEqual(records.map(row => row.ctx.action), ['start','exit']);
  const record = records[0];
  assert.deepEqual(Object.keys(record), ['ts','lvl','sev','seq','evt','code','dom','scope','sid','th','msg','ctx','exc']);
  assert.equal(record.scope, 'global');
  assert.equal(file, 'session_' + record.sid + '.jsonl');
  assert.equal(record.code, 'UI.DESKTOP_BACKEND_FAILED');
  assert.equal(Object.hasOwn(records[1].ctx, 'systemCode'), false);
  assert.equal(record.evt, 'desktop.start');
  assert.equal(record.sev, 17);
  assert.ok(record.exc.stack);
  assert.doesNotMatch(JSON.stringify(records), /private detail|sensitive data|private account|local folder/);
});

test('concurrent reports coalesce by host action and allow the next attempt', async t => {
  const server = http.createServer((_req, res) => {
    deliveries++;
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end('{"ok":true}');
  });
  t.after(() => server.close());
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let deliveries = 0;
  const reporter = new HostDiagnostics(() => assert.fail('should use backend'));
  reporter.origin = 'http://127.0.0.1:' + server.address().port;
  for (let index = 0; index < 100; index++) {
    void reporter.report('renderer-reload', new Error('failed'));
  }
  void reporter.report('verify', new Error('failed'));
  await reporter.flush();
  assert.equal(deliveries, 2);
  await reporter.report('renderer-reload', new Error('failed again'));
  assert.equal(deliveries, 3);
});

test('a rejected backend event falls back locally, repeated automatic recovery is deduplicated', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-diagnostic-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const server = http.createServer((_req, res) => { res.writeHead(503); res.end(); });
  t.after(() => server.close());
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const reporter = new HostDiagnostics(() => root);
  reporter.origin = 'http://127.0.0.1:' + server.address().port;
  await reporter.report('renderer-reload', new Error('crashed'));
  await reporter.report('renderer-reload', new Error('crashed'));
  const [file] = await fs.readdir(root);
  const record = JSON.parse(await fs.readFile(path.join(root, file), 'utf8'));
  assert.equal(record.evt, 'desktop.renderer-reload');
  assert.equal(record.lvl, 'warn');
  assert.equal(record.exc, null);
});

test('offline host prunes expired files then evicts the oldest managed file for new bytes', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-retention-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  async function fixture(name, size, days) {
    const file = path.join(root, name);
    const stamp = new Date(midnight - days * 86400000);
    await fs.writeFile(file, Buffer.alloc(size));
    await fs.utimes(file, stamp, stamp);
  }
  const midnight = new Date().setHours(0, 0, 0, 0);
  await fixture('fault_expired.log', 500, 9);
  await fixture('session_a.jsonl.1', 1800, 3);
  await fixture('session_b.1.jsonl', 2000, 3);
  await fixture('微风的工具包_v3_diagnostics_recent.zip', 2600, 1);
  await fixture('user-backup.zip', 10000, 9);
  const reporter = new HostDiagnostics(() => root, 6000);
  const file = await reporter.report('exit', new Error('offline'));
  const remaining = (await fs.readdir(root)).sort();
  assert.deepEqual(remaining, [
    path.basename(file), 'session_b.1.jsonl', 'user-backup.zip', '微风的工具包_v3_diagnostics_recent.zip',
  ].sort());
  const managedBytes = await Promise.all(remaining.filter(name => name !== 'user-backup.zip')
    .map(async name => (await fs.stat(path.join(root, name))).size));
  assert.ok(managedBytes.reduce((sum, size) => sum + size, 0) <= 6000);
});

test('offline host leaves live backend files and uses stderr when no bytes can be freed', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-live-retention-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const active = 'session_20260101_120000_' + process.pid + '_283981.jsonl';
  const fault = 'fault_20260101_120000_' + process.pid + '_283981.log';
  const stamp = new Date(Date.now() - 14 * 86400000);
  for (const file of [active, fault]) {
    await fs.writeFile(path.join(root, file), Buffer.alloc(2048));
    await fs.utimes(path.join(root, file), stamp, stamp);
  }
  let detail = '';
  t.mock.method(process.stderr, 'write', chunk => { detail += chunk; return true; });
  const reporter = new HostDiagnostics(() => root, 4096);
  assert.equal(await reporter.report('exit', new Error('offline')), undefined);
  assert.deepEqual((await fs.readdir(root)).sort(), [active, fault].sort());
  assert.equal(JSON.parse(detail).evt, 'desktop.exit');
});

test('locked old artifacts are counted and eviction continues with the next eligible file', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-locked-retention-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const locked = path.join(root, 'diagnostics_oldest.zip');
  const next = path.join(root, 'session_export_next.log');
  const recent = path.join(root, 'session_recent.jsonl');
  for (const [file, age] of [[locked, 5], [next, 4], [recent, 1]]) {
    await fs.writeFile(file, Buffer.alloc(1024));
    const stamp = new Date(Date.now() - age * 86400000);
    await fs.utimes(file, stamp, stamp);
  }
  // A matching directory junction points outside the managed logs.
  const elsewhere = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-retain-user-'));
  t.after(() => fs.rm(elsewhere, {recursive:true, force:true}));
  await fs.writeFile(path.join(elsewhere, 'session_file.jsonl'), 'user');
  await fs.symlink(elsewhere, path.join(root, 'diagnostics_junction.zip'), 'junction');
  const unlink = syncFs.unlinkSync;
  t.mock.method(syncFs, 'unlinkSync', file => {
    if (file === locked) throw Object.assign(new Error('locked'), {code:'EBUSY'});
    return unlink(file);
  });
  const reporter = new HostDiagnostics(() => root, 3000);
  assert.ok(await reporter.report('exit', new Error('offline')));
  await assert.rejects(fs.stat(next), {code:'ENOENT'});
  assert.equal((await fs.stat(locked)).size, 1024);
  assert.equal((await fs.stat(recent)).size, 1024);
  assert.ok((await fs.lstat(path.join(root, 'diagnostics_junction.zip'))).isSymbolicLink());
  assert.equal(await fs.readFile(path.join(elsewhere, 'session_file.jsonl'), 'utf8'), 'user');
});

test('offline host reconciles concurrent sidecar growth and rolls back an unfundable record', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-racing-retention-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const active = path.join(root, 'session_20260101_120000_' + process.pid + '_4381.jsonl');
  await fs.writeFile(active, Buffer.alloc(20));
  const append = syncFs.appendFileSync;
  t.mock.method(syncFs, 'appendFileSync', (...args) => {
    append(active, Buffer.alloc(1950));
    return append(...args);
  });
  let output = '';
  t.mock.method(process.stderr, 'write', chunk => { output += chunk; return true; });
  const reporter = new HostDiagnostics(() => root, 2000);
  assert.equal(await reporter.report('exit', new Error('offline')), undefined);
  assert.equal(JSON.parse(output).evt, 'desktop.exit');
  const names = await fs.readdir(root);
  const sizes = await Promise.all(names.map(async name => (await fs.stat(path.join(root, name))).size));
  assert.equal(sizes.reduce((sum, size) => sum + size, 0), 1970);
});

test('offline pruning preserves live Python ZIP and text export staging files', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-pending-retention-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const pending = ['diagnostics_pending_' + process.pid + '_abc123.zip',
    'session_export_pending_' + process.pid + '_xyz789.log'];
  const expired = new Date(Date.now() - 9 * 86400000);
  for (const name of pending) {
    const file = path.join(root, name);
    await fs.writeFile(file, Buffer.alloc(900));
    await fs.utimes(file, expired, expired);
  }
  const reporter = new HostDiagnostics(() => root, 1800);
  let output = '';
  t.mock.method(process.stderr, 'write', chunk => { output += chunk; return true; });
  assert.equal(await reporter.report('exit', new Error('offline')), undefined);
  assert.deepEqual((await fs.readdir(root)).sort(), pending.sort());
  assert.equal(JSON.parse(output).evt, 'desktop.exit');
});

test('an interleaved append to the same path is never truncated by quota rollback', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'breeze-new-tail-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const append = syncFs.appendFileSync;
  const other = Buffer.alloc(2000, 'X');
  t.mock.method(syncFs, 'appendFileSync', (file, ...args) => {
    append(file, ...args);
    append(file, other);
  });
  t.mock.method(process.stderr, 'write', () => true);
  const reporter = new HostDiagnostics(() => root, 1800);
  await reporter.report('exit', new Error('offline'));
  const [name] = await fs.readdir(root);
  const result = await fs.readFile(path.join(root, name));
  assert.deepEqual(result.subarray(-other.length), other);
});
