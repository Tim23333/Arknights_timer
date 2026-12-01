import test from 'node:test';
import assert from 'node:assert/strict';
import {exportLayout, importLayout} from '../../../plugins/breeze/src/petLayoutTransfer.mjs';

function storage() {
  const data = new Map();
  return {getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key)};
}

test('pet layout round trip transfers only preferences supported by the desktop UI', () => {
  const a = storage(), b = storage();
  a.setItem('timeline.whale.role', 'breeze');
  a.setItem('timeline.pet.floatingClock', JSON.stringify({enabled: true, width: 190, x: 120, y: 50}));
  a.setItem('unrelated', 'private');
  const bundle = exportLayout(a);
  assert.deepEqual(Object.keys(bundle.values).sort(), ['timeline.pet.floatingClock', 'timeline.whale.role']);
  importLayout(b, bundle);
  assert.deepEqual(exportLayout(b), bundle);
});

test('malformed imports leave the current layout intact', () => {
  const target = storage();
  target.setItem('timeline.whale.role', 'old');
  const payload = exportLayout(target);
  payload.values['timeline.whale.role'] = 'new';
  payload.values['timeline.pet.floatingClock'] = {enabled: true, width: 'invalid'};
  assert.throws(() => importLayout(target, payload));
  assert.equal(target.getItem('timeline.whale.role'), 'old');
});

test('failure partway through storage rolls back the first write', () => {
  const settings = storage();
  const payload = exportLayout(settings);
  payload.values['timeline.whale.role'] = 'new';
  payload.values['timeline.pet.floatingClock'] = {enabled: false, width: 312};
  const flaky = {...settings, setItem(key, value) {
    if (key === 'timeline.pet.floatingClock') throw Error('quota');
    settings.setItem(key, value);
  }};
  assert.throws(() => importLayout(flaky, payload), /quota/);
  assert.equal(settings.getItem('timeline.whale.role'), null);
});
