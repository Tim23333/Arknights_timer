import test from 'node:test';
import assert from 'node:assert/strict';

test('only acknowledged legacy keys are retired and concurrent edits survive', async t => {
  const old = new Map([
    ['breeze.roguelike.follow.deployment','off'],
    ['breeze.roguelike.follow.simulator','off'],
    ['garrison.preparationReminder','true'],
  ]);
  const descriptor = Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:{
    getItem:key => old.get(key) ?? null, removeItem:key => old.delete(key),
  }});
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis,'localStorage',descriptor);
    else delete globalThis.localStorage;
  });
  t.mock.method(globalThis,'fetch',async (_path, options) => {
    const request = JSON.parse(options.body);
    assert.equal(request.onlyMissing,true);
    assert.deepEqual(request.values,{deploymentFollow:false, simulatorFollow:false, preparationReminder:true});
    old.set('breeze.roguelike.follow.deployment','on');
    return Response.json({deploymentFollow:false,simulatorFollow:true});
  });
  const {loadWorkbenchToggles,bindWorkbenchToggle} = await import('../../src/renderer/shared/components/workbenchToggles.mjs');
  await loadWorkbenchToggles();
  const control = {};
  bindWorkbenchToggle(control,'simulatorFollow');
  assert.equal(control.checked,true);
  bindWorkbenchToggle(control,'preparationReminder');
  assert.equal(control.checked,false);
  assert.deepEqual([...old],[['breeze.roguelike.follow.deployment','on'],['garrison.preparationReminder','true']]);
});
