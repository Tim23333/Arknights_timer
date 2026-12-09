import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createSearchIndex} from '../../src/renderer/shared/search/index.mjs';

const fields = {
  identifiers:{values:row => row.ids, weight:0.32, priority:true},
  name:{values:row => row.name, weight:0.58, pinyin:true},
  aliases:{values:row => row.aliases, weight:0.10},
};

test('search finds Chinese names, full pinyin, initials and a spelling error', () => {
  const stage = {name:'灌水贤者', ids:['ro4_n_1_1'], aliases:['Example Stage']};
  const search = createSearchIndex([stage], fields);
  for (const query of ['灌水', 'guanshuixianzhe', 'guan shui xian zhe', 'gsxz', 'guanshuixianzhx', 'ＥＸＡＭＰＬＥ']) {
    assert.deepEqual(search.search(query), [stage], query);
    assert.deepEqual(search.exact(query), [], query);
  }
  assert.deepEqual(search.exact('灌水贤者'), [stage]);
});

test('an exact ID wins beyond the display limit and ambiguous IDs stay ambiguous', () => {
  const variants = Array.from({length:15}, (_, i) => ({name:'其他关卡', ids:[`ISW-1-${i}`]}));
  const byName = {name:'ISW-1', ids:['other']};
  const exact = {name:'定乾坤', ids:['ISW-1', 'ro5_b_10']};
  const search = createSearchIndex([...variants, byName, exact], fields);
  assert.deepEqual(search.search('isw-1', {limit:1}), [exact]);
  assert.deepEqual(search.exact('isw-1'), [exact]);
  const second = {name:'变体', ids:['RO5_B_10']};
  const shared = createSearchIndex([exact, second], fields);
  assert.deepEqual(shared.search('ro5_b_10', {limit:1}), [exact]);
  assert.deepEqual(shared.exact('ro5_b_10'), [exact, second]);
});

test('a table can use the same matching rules while keeping its original order', () => {
  const older = {name:'准备关卡', ids:['older'], aliases:['a stage was loaded']};
  const newer = {name:'关卡', ids:['newer']};
  const search = createSearchIndex([older, newer], fields);
  assert.deepEqual(search.search('关卡'), [newer, older]);
  assert.deepEqual(search.search('关卡', {preserveOrder:true}), [older, newer]);
  assert.deepEqual(search.search('  '), [older, newer]);
  assert.deepEqual(search.search('newer '), [newer]);
});
