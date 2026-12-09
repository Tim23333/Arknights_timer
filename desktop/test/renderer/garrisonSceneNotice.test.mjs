import assert from 'node:assert/strict';
import test from 'node:test';
import {GARRISON_SCENE_NOTICE_KEY, isDetailReadNotice} from '../../src/renderer/features/garrison/sceneNotice.mjs';

test('legacy detail warnings from any mode are filtered without hiding other errors', () => {
  const detailCode = 'CAPTURE.DETAIL_READ_FAILED';
  assert.equal(isDetailReadNotice({key: 'garrison-pc-scene-detail'}), true);
  assert.equal(isDetailReadNotice({key: GARRISON_SCENE_NOTICE_KEY, code: detailCode}), true);
  assert.equal(isDetailReadNotice({key: GARRISON_SCENE_NOTICE_KEY, code: 'CAPTURE.READ_TIMEOUT'}), false);
  assert.equal(isDetailReadNotice({key: 'pc-capture', code: detailCode}), true);
  assert.equal(isDetailReadNotice({code: detailCode}), true);
  assert.equal(isDetailReadNotice({key: 'pc-capture', code: 'CAPTURE.READ_FAILED'}), false);
});
