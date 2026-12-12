import assert from 'node:assert/strict';
import test from 'node:test';
import {createLiveTablePaint} from '../../src/renderer/shared/components/liveTablePaint.mjs';

function harness() {
  let time = 0, sequence = 0;
  const pending = new Map();
  const table = createLiveTablePaint({now:() => time,
    schedule(draw,delay) {pending.set(++sequence,{at:time+delay,draw});return sequence;},
    cancel(id) {pending.delete(id);},
  });
  return {table, advance(end) {
    for (;;) {
      const next = [...pending].filter(([,job]) => job.at <= end).sort((a,b) => a[1].at-b[1].at)[0];
      if (!next) break;
      const [id,job] = next;
      pending.delete(id);
      time = job.at;
      job.draw();
    }
    time = end;
  }};
}

test('busy tables coalesce high-rate paints and keep the last frame for each table', () => {
  const {table,advance} = harness();
  const enemy = [], character = [];
  table.pointerDown({isPrimary:true,button:0,pointerId:1});
  for (let frame = 0; frame < 120; frame++) {
    advance(frame*16);
    table.submit('enemy',() => enemy.push(frame));
    table.submit('character',() => character.push(frame));
  }
  assert.ok(enemy.length > 10 && enemy.length <= 16);
  assert.deepEqual(enemy,character);
  table.pointerUp({pointerId:1});
  advance(1950);
  assert.equal(enemy.at(-1),119);
  assert.equal(character.at(-1),119);
});

test('scroll and native column dragging follow the input budget, then release the newest pending sample', () => {
  const {table,advance} = harness();
  const painted = [];
  table.submit('enemy',() => painted.push(0),true);
  table.scroll();
  table.submit('enemy',() => painted.push(1));
  advance(119);
  assert.deepEqual(painted,[0]);
  advance(120);
  assert.deepEqual(painted,[0,1]);
  table.dragStart();
  table.submit('enemy',() => painted.push(2));
  advance(180);
  assert.deepEqual(painted,[0,1]);
  table.dragEnd();
  advance(181);
  assert.deepEqual(painted,[0,1,2]);
});

test('source invalidations paint immediately and discard pending draws from the old scope', () => {
  const {table,advance} = harness();
  const painted = [];
  table.submit('enemy',() => painted.push('current'),true);
  table.pointerDown({isPrimary:true,button:0,pointerId:1});
  table.submit('enemy',() => painted.push('pending'));
  table.submit('enemy',() => painted.push('stopped'),true);
  advance(1000);
  assert.deepEqual(painted,['current','stopped']);
});
