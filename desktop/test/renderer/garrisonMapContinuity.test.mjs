import assert from 'node:assert/strict';
import test from 'node:test';
import {garrisonBoardForDisplay, retainPreparation} from '../../src/renderer/features/garrison/preparation.mjs';

function board(scope, rows, cols, originX, originY) {
  const tiles = Array.from({length: rows * cols}, (_, index) => ({
    row: Math.floor(index / cols), col: index % cols, tileKey: 'tile_road',
  }));
  return {scope, rows, cols, originX, originY, tiles};
}

const local = board('current', 7, 11, 4, 6);
const whole = board('whole', 30, 34, 0, 0);
const next = board('current', 5, 8, 19, 9);

function snapshot(map, {collectionState = 'current', sourceFrame = 300, ...changes} = {}) {
  return {status: 'active', captureSessionId: 'match-a', stageId: 'stage-a', stageSeed: 42, round: 4,
    selfSeat: 1, observedSeatCode: 1, modeId: 'mode_multi_normal', phase: 3, _clockEpoch: 1,
    meta: {captureMode: 'enhanced', transport: 'pc_memory'}, map,
    fieldStates: {map: {collectionState, sourceFrame}}, ...changes};
}

function advance(retained, sample) {
  const updated = retainPreparation(retained, sample);
  return {retained: updated, display: garrisonBoardForDisplay(updated, sample)};
}

test('multiplayer phase change keeps the verified tile array through whole-map fallbacks', () => {
  let state = advance(undefined, snapshot(local));
  assert.equal(state.display.map, local);
  assert.equal(state.display.old, false);

  for (const changes of [
    {phase: 4, sourceFrame: 307},
    {phase: 4, status: 'old', collectionState: 'last_known', sourceFrame: 307},
    {phase: 9, sourceFrame: 313},
    {phase: 3, sourceFrame: 315},
  ]) {
    state = advance(state.retained, snapshot(whole, changes));
    assert.equal(state.display.map, local);
    assert.equal(state.display.map.tiles, local.tiles);
    assert.equal(state.display.old, true);
  }

  state = advance(state.retained, snapshot(next, {phase: 4, sourceFrame: 320}));
  assert.equal(state.display.map, next);
  assert.equal(state.display.old, false);
});

test('a multiplayer whole map by itself cannot establish the displayed or retained board', () => {
  for (const changes of [{}, {status: 'old', collectionState: 'last_known'}]) {
    const state = advance(undefined, snapshot(whole, changes));
    assert.ok(!state.display.map);
    const missing = advance(state.retained, snapshot(undefined, {collectionState: 'unavailable'}));
    assert.ok(!missing.display.map);
  }
});

test('match, stage, round, seating, or battle family changes cannot borrow a local board', () => {
  const {retained} = advance(undefined, snapshot(local, {phase: 4}));
  for (const changes of [{captureSessionId: 'match-b'}, {stageId: 'stage-b'}, {round: 5}, {selfSeat: 2},
    {observedSeatCode: 2}, {phase: 5}, {phase: 6}]) {
    const state = advance(retained, snapshot(whole, {phase: 4, ...changes}));
    assert.ok(!state.display.map, JSON.stringify(changes));
    assert.equal(advance(state.retained, snapshot(next, {phase: 4, ...changes})).display.map, next);
  }
});

test('a verified cooperative or Boss board can be held within its own battle family', () => {
  for (const [phase, fallbackPhase] of [[5, 5], [6, 104]]) {
    const {retained} = advance(undefined, snapshot(next, {phase}));
    const {display} = advance(retained, snapshot(whole, {phase: fallbackPhase}));
    assert.equal(display.map, next);
    assert.equal(display.old, true);
  }
});

test('solo and other capture paths still display valid whole maps', () => {
  for (const changes of [{modeId: 'mode_single_normal'}, {modeId: 'mode_training_normal'},
    {meta: {captureMode: 'safe', transport: 'host_protocol'}}, {meta: {transport: 'emulator'}}]) {
    const {display} = advance(undefined, snapshot(whole, changes));
    assert.equal(display.map, whole);
    assert.equal(display.old, false);
  }
});
