import test from 'node:test';
import assert from 'node:assert/strict';
import {createNotificationReader} from '../../src/renderer/shared/api/notificationJournal.mjs';

const now = 100000;
const ordinary = seq => ({seq, text:'ordinary ' + seq, duration:2000});
const engine = (seq, expiresAt = now + 1500) =>
  ({seq, key:'garrison-engine', text:'engine ' + seq, duration:2000, expiresAt});
const journal = (sessionId, items) => ({sessionId, lastSeq:items.at(-1)?.seq ?? 0, items});

test('a new page shows only the latest unexpired status for each key, for its remaining time', () => {
  const read = createNotificationReader();
  const items = [ordinary(1), engine(2), engine(3), {...engine(4), key:'other', expiresAt:now}];
  assert.deepEqual(read(journal('a', items), now), [{...engine(3), duration:1500}]);
  assert.deepEqual(read(journal('a', items), now), []);
  assert.deepEqual(createNotificationReader()(journal('a', [engine(2), engine(3, now)]), now), []);
});

test('reload remembers the tab cursor and fresh backend sessions accept reset sequence numbers', () => {
  let saved;
  const load = () => createNotificationReader(saved, cursor => { saved = cursor; });
  let read = load();
  assert.equal(read(journal('a', [engine(1)]), now).length, 1);
  read = load();
  assert.deepEqual(read(journal('a', [engine(1)]), now), []);
  assert.deepEqual(read(journal('b', [ordinary(1), engine(2)]), now), [{...engine(2), duration:1500}]);
  read = load();
  assert.deepEqual(read(journal('b', [engine(2), ordinary(3), engine(4)]), now), [{...engine(4), duration:1500}]);
});

test('backend replacement retires only statuses missing a live replacement', () => {
  const keys = ['garrison-engine', 'other'];
  const dismissed = [];
  const read = createNotificationReader(null, null, matches => dismissed.push(...keys.filter(matches)));
  read(journal('one', [engine(1), {...engine(2), key:'other'}]), now);
  assert.deepEqual(dismissed, []);
  read(journal('two', [engine(1)]), now);
  assert.deepEqual(dismissed, ['other']);
  dismissed.length = 0;
  read(journal('three', []), now);
  assert.deepEqual(dismissed, keys);
  dismissed.length = 0;
  read(journal('three', []), now);
  assert.deepEqual(dismissed, []);
});

test('live and replayed snapshots keep new ordinary events and never resurrect old progress', () => {
  const dismissed = [];
  const read = createNotificationReader(null, null, matches => {
    if (matches('garrison-engine')) dismissed.push('garrison-engine');
  });
  read(journal('a', []), now);
  const live = [ordinary(1), engine(2, now), ordinary(3), engine(4)];
  assert.deepEqual(read(journal('a', live), now), [ordinary(1), ordinary(3), {...engine(4), duration:1500}]);
  assert.deepEqual(read(journal('a', live.slice(0, 2)), now), []);
  assert.deepEqual(read(journal('a', live), now), []);
  assert.deepEqual(dismissed, [], 'a newer live update wins over expired history without closing the card');
  const expired = journal('a', [...live, engine(5, now), ordinary(6)]);
  assert.deepEqual(read(expired, now), [ordinary(6)]);
  assert.deepEqual(read(expired, now), []);
  assert.deepEqual(dismissed, ['garrison-engine'], 'withdraw an obsolete status once');
});

test('reconnect drops expired ordinary events and preserves only the remaining display time', () => {
  const read = createNotificationReader();
  read(journal('a', []), now);
  const items = [
    {...ordinary(1), expiresAt:now},
    {...ordinary(2), expiresAt:now + 300},
    ordinary(3),
  ];
  assert.deepEqual(read(journal('a', items), now), [{...items[1], duration:300}, items[2]]);
  assert.deepEqual(read(journal('a', items), now), []);
});
