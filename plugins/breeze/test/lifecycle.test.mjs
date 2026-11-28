import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createLifetime} from '../src/lifetime.mjs';
import {createPluginLifecycle} from '../src/pluginLifecycle.mjs';
import {createHost, RequestFailure} from '../src/host.mjs';
import {bindPetLayoutTransfer} from '../src/petLayoutTransfer.mjs';

test('layout import names the rejected input and reports file read failures separately', async t => {
  const file = {};
  const notices = [], diagnostics = [];
  const previous = globalThis.document;
  t.after(() => { if (previous) globalThis.document = previous; else delete globalThis.document; });
  globalThis.document = {querySelector:id => id === '#pet-layout-file' ? file : {}};
  bindPetLayoutTransfer({toast:(...args) => notices.push(args),
    confirmAction:() => assert.fail('invalid layouts must not reach confirmation'),
    reportDiagnostic:(...args) => diagnostics.push(args)});
  const unreadable = new Error('private filesystem detail');
  for (const selected of [
    {size:16385, text:() => assert.fail('oversized file must not be read')},
    {size:1, text:async () => '{'},
    {size:2, text:async () => '{}'},
    {size:2, text:async () => {throw unreadable;}},
  ]) {
    file.files = [selected];
    await file.onchange();
  }
  assert.deepEqual(notices, [
    ['布局文件超过 16 KB', 'warn'], ['布局文件不是有效的 JSON', 'warn'],
    ['请选择工具包导出的桌宠布局', 'warn'], ['读不到布局文件，请重新选择', 'error'],
  ]);
  assert.deepEqual(diagnostics, [['ui.action_failed', unreadable]]);
});

test('entry loads without a browser and retains the original pet facade', async () => {
  const entry = await import('../src/index.mjs');
  assert.equal(typeof entry.createBreezePlugin, 'function');
  assert.equal(typeof entry.mountBreezePlugin, 'function');
  for (const method of ['clockVisible', 'updateClock', 'close']) assert.equal(typeof entry.pet[method], 'function');
  assert.equal(entry.pet.clockVisible(), false);
});

test('lifetime cancels document listeners, timers, animation frames and owned nodes', () => {
  let next = 0;
  const pending = new Map();
  const scheduler = {
    setTimeout(fn) { pending.set(++next, fn); return next; },
    clearTimeout(id) { pending.delete(id); },
    setInterval(fn) { pending.set(++next, fn); return next; },
    clearInterval(id) { pending.delete(id); },
    requestAnimationFrame(fn) { pending.set(++next, fn); return next; },
    cancelAnimationFrame(id) { pending.delete(id); },
  };
  const lifetime = createLifetime(scheduler);
  const target = new EventTarget();
  let calls = 0, removed = 0;
  lifetime.listen(target, 'sample', () => calls++);
  lifetime.setTimeout(() => calls++, 5);
  lifetime.setInterval(() => calls++, 5);
  lifetime.requestAnimationFrame(() => calls++);
  lifetime.own({remove() { removed++; }});
  target.dispatchEvent(new Event('sample'));
  assert.equal(calls, 1);
  lifetime.dispose();
  lifetime.dispose();
  target.dispatchEvent(new Event('sample'));
  assert.equal(calls, 1);
  assert.equal(removed, 1);
  assert.equal(pending.size, 0);
  assert.equal(lifetime.signal.aborted, true);
  lifetime.setTimeout(() => calls++, 5);
  assert.equal(pending.size, 0);
});

test('mount is idempotent, forwards the shared clock, and releases host resources on unload', async () => {
  const samples = [], events = [];
  const host = createHost({
    registerResources(catalog) { events.push(catalog.namespace); return () => events.push('unregister'); },
    onClockOpen() { events.push('clock-open'); },
    closeWorkbench(restore) { events.push(['close-workbench', restore]); },
    subscribe() { throw Error('plugin must not subscribe to the host clock'); },
  });
  let mounts = 0, destroys = 0;
  const plugin = createPluginLifecycle({host, resourceCatalog:{namespace:'breeze',entries:[]},
    migrate:async () => {}, loadStyles:() => () => events.push('styles-removed'),
    mountRuntime(options) {
      mounts++;
      assert.equal(options.host, host);
      return {clockVisible:() => true, updateClock:value => samples.push(value), close() {}, destroy() { destroys++; }};
    }});
  await Promise.all([plugin.mount(), plugin.mount()]);
  const sample = Object.freeze({time:'01:23.456',frame:'2345',source:'共享时钟'});
  plugin.pet.updateClock(sample);
  assert.equal(samples[0], sample);
  plugin.pet.close(true);
  plugin.unmount();
  plugin.unmount();
  assert.equal(plugin.pet.clockVisible(), false);
  assert.equal(mounts, 1);
  assert.equal(destroys, 1);
  assert.deepEqual(events, ['breeze','clock-open',['close-workbench',true],['close-workbench',false],'unregister','styles-removed']);
  await plugin.mount();
  assert.equal(mounts, 2);
  assert.equal(samples[1], sample);
  plugin.unmount();
});

test('unload during migration cannot create a late runtime', async () => {
  let finish, mounts = 0;
  const plugin = createPluginLifecycle({host:createHost(), resourceCatalog:{namespace:'breeze',entries:[]},
    migrate:() => new Promise(resolve => { finish = resolve; }), loadStyles:() => () => {},
    mountRuntime() { mounts++; return {}; }});
  const mounting = plugin.mount();
  plugin.unmount();
  finish();
  await mounting;
  assert.equal(mounts, 0);
});

test('cleanup failures are reported once, release every resource and allow remount', async () => {
  const released = [], errors = [];
  const host = createHost({
    closeWorkbench() { throw Error('workbench closed'); },
    registerResources:() => () => { released.push('catalog'); throw Error('catalog disposed'); },
    reportDiagnostic:(event, error) => errors.push([event, error]),
  });
  const plugin = createPluginLifecycle({host, resourceCatalog:{namespace:'breeze', entries:[]},
    migrate:async () => {}, loadStyles:() => () => released.push('styles'),
    mountRuntime:({lifetime}) => {
      lifetime.own({remove() {released.push('node');}});
      return {clockVisible:() => true, destroy() {released.push('runtime'); throw Error('teardown failed');}};
    }});
  for (let i = 0; i < 2; i++) {
    await plugin.mount();
    assert.equal(plugin.clockVisible(), true);
    plugin.unmount();
    plugin.unmount();
    assert.equal(plugin.clockVisible(), false);
  }
  assert.deepEqual(released, ['runtime','catalog','styles','node','runtime','catalog','styles','node']);
  assert.deepEqual(errors.map(([event]) => event), ['ui.action_failed','ui.action_failed']);
  assert.ok(errors.every(([, error]) => error instanceof AggregateError));
});

test('host uses injected requests and diagnostics without application imports', async () => {
  const calls = [];
  const host = createHost({requestJson:async (...args) => { calls.push(args); return {ok:true}; },
    reportDiagnostic:(event, error) => calls.push([event,error]), desktop:true});
  const lifetime = createLifetime();
  const scoped = host.forLifetime(lifetime);
  assert.deepEqual(await scoped.requestJson('/api/pet/roles.json'), {ok:true});
  assert.equal(calls[0][1].signal.aborted, false);
  scoped.reportDiagnostic('ui.action_failed', new Error('example'));
  assert.equal(calls[1][0], 'ui.action_failed');
  lifetime.dispose();
  assert.equal(calls[0][1].signal.aborted, true);
  await assert.rejects(scoped.requestJson('/api/pet/roles.json'), {name:'AbortError'});
  assert.equal(calls.length, 2);
  assert.equal(host.desktop, true);
  assert.equal(new RequestFailure('missing', 404).status, 404);
});

test('failed startup releases resources and reports a host-visible status', async () => {
  const statuses = [];
  const plugin = createPluginLifecycle({host:createHost({onStatus:value => statuses.push(value)}),
    resourceCatalog:{namespace:'breeze',entries:[]}, migrate:async () => {}, loadStyles:() => () => {},
    mountRuntime() { throw Error('startup failed'); }});
  await assert.rejects(plugin.mount(), /startup failed/);
  assert.equal(plugin.pet.clockVisible(), false);
  assert.equal(statuses.at(-1).kind, 'error');
});

test('runtime waits for its own styles before measuring the companion layout', async () => {
  let finishStyles, mounts = 0, removed = 0;
  const ready = new Promise(resolve => { finishStyles = resolve; });
  const plugin = createPluginLifecycle({host:createHost(), resourceCatalog:{namespace:'breeze',entries:[]},
    migrate:async () => {}, loadStyles:() => ({ready, dispose() { removed++; }}),
    mountRuntime() { mounts++; return {clockVisible:() => false}; }});
  const mounting = plugin.mount();
  await Promise.resolve();
  assert.equal(mounts, 0);
  finishStyles();
  await mounting;
  assert.equal(mounts, 1);
  plugin.unmount();
  assert.equal(removed, 1);
});

test('resource registration failure removes plugin styles before surfacing startup failure', async () => {
  let removed = 0;
  const plugin = createPluginLifecycle({host:createHost({registerResources() { throw Error('registry unavailable'); }}),
    resourceCatalog:{namespace:'breeze',entries:[]}, migrate:async () => {}, loadStyles:() => () => removed++,
    mountRuntime() { throw Error('should not mount'); }});
  await assert.rejects(plugin.mount(), /registry unavailable/);
  assert.equal(removed, 1);
});

test('lifetime cancellation preserves the existing 15-second JSON request deadline', async () => {
  const durations = [];
  const original = AbortSignal.timeout;
  AbortSignal.timeout = duration => { durations.push(duration); return new AbortController().signal; };
  try {
    const host = createHost({requestJson:async () => ({ok:true})});
    const scoped = host.forLifetime(createLifetime());
    await scoped.requestJson('/api/pet/size.json');
    assert.deepEqual(durations,[15000]);
    await scoped.requestJson('/api/pet/size.json',{signal:new AbortController().signal});
    assert.deepEqual(durations,[15000]);
  } finally { AbortSignal.timeout = original; }
});
