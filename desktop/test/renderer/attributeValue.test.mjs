import test from 'node:test';
import assert from 'node:assert/strict';
import {attributeState, attributePresentation, observedAttribute} from '../../src/renderer/shared/components/attributeValue.mjs';

test('the same sample age follows each field budget and can be overridden', () => {
  const sample = {freshness:'current', sourceFrame:10, latestKnownFrame:30, text:'0'};
  assert.equal(attributeState({...sample, fieldId:'enemy.hp'}), 'held');
  assert.equal(attributeState({...sample, fieldId:'enemy.attr_2'}), 'live');
  assert.equal(attributeState({...sample, fieldId:'stage_global.nextWave'}), 'live');
  assert.equal(attributeState(sample, {maxLagFrames:20}), 'live');
  assert.equal(attributeState(sample, {maxLagFrames:19}), 'held');
  assert.equal(attributeState({...sample, fieldId:'enemy.hp'}, {maxLagFrames:null}), 'live');
  assert.equal(attributeState({...sample, sourceFrame:null}, {maxLagFrames:0}), 'live');
});

test('only confirmed read failures light red; held values, legitimate zero and missing samples stay distinct', () => {
  for (const [text, state, reason, retained, expected] of [
    [0,'current','',false,'live'], [false,'current','',false,'live'],
    ['—','current','',false,'off'], ['—','unavailable','source_unverified',false,'off'],
    ['—','unavailable','read_failed',false,'error'], [0,'last_known','read_failed',true,'held'],
    [4,'current','',true,'held'], [4,'static','',true,'off'], [4,'historical','',false,'held'],
  ]) {
    assert.equal(attributeState(observedAttribute(text,{collectionState:state, reason}, retained)), expected);
  }
});

test('changing source frames with the same display verdict leaves the presentation identical', () => {
  const value = {fieldId:'enemy.hp', freshness:'current', text:'40 / 50'};
  const present = frame => attributePresentation({...value, sourceFrame:frame, latestKnownFrame:frame+1});
  assert.deepEqual(present(300), present(301));
  assert.doesNotMatch(present(300).title, /帧|300/);
});

test('confirmed forecasts stay green across rounds while unread fields retain their own state', () => {
  const policy = {confirmedWhenPresent: true};
  for (const collectionState of ['current', 'last_known', 'historical', 'unavailable']) {
    const record = {collectionState, code:'CAPTURE.READ_FAILED'};
    const cell = observedAttribute(0, record);
    assert.deepEqual(attributePresentation(cell, policy), {state:'live', title:'0 · 已读取的预告值'});
    assert.equal(attributeState(observedAttribute('', record), policy), collectionState === 'unavailable' ? 'error' : 'off');
  }
  assert.equal(attributeState(observedAttribute(0, {collectionState:'last_known'})), 'held');
});
