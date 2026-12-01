import test from 'node:test';
import assert from 'node:assert/strict';
import {createPcReconnect, targetStatus} from '../../src/renderer/shared/data/targetStatus.mjs';

test('ADB follows the current service observation even in emulator safe mode', () => {
  const engines = {garrison_enabled:true, garrison_pc_only:false, protocol_tool:'safe', protocol_status:'capturing'};
  const status = (presence, fresh) => targetStatus(engines, {adb:{presence}}, {adbCurrent:fresh});
  assert.equal(status('device', true).label, '选择 ADB');
  assert.equal(status('device', true).tone, 'online');
  assert.equal(status('offline', true).caption, 'ADB 未连接');
  assert.equal(status('device', false).caption, 'ADB 连接尚未确认');
});

test('reconnect waits for fresh evidence covering the accepted revision, including evidence preceding the reply', async () => {
  let finish, calls = 0, freshRevision = 2;
  const hookup = createPcReconnect(() => {
    calls++;
    return new Promise(resolve => { finish = resolve; });
  }, () => hookup.observe(freshRevision));
  const first = hookup.run();
  await hookup.run();
  assert.equal(calls,1);
  finish({accepted:true, revision:3});
  await first;
  assert.equal(hookup.busy,true);
  hookup.observe(4); // Another window's newer check may replace revision 3 in the stream.
  assert.equal(hookup.busy,false);
  const second = hookup.run();
  freshRevision = 5;
  hookup.observe(freshRevision);
  assert.equal(hookup.busy,true);
  finish({accepted:true, revision:5});
  await second;
  assert.equal(hookup.busy,false);
});

test('abandoned replies and failed or stalled checks allow a new attempt', async t => {
  t.mock.timers.enable({apis:['setTimeout']});
  let finish;
  const hookup = createPcReconnect(() => new Promise(resolve => { finish = resolve; }), () => {});
  const first = hookup.run();
  hookup.reset();
  const abandoned = finish;
  const next = hookup.run();
  abandoned({accepted:true, revision:50});
  await first;
  assert.equal(hookup.busy,true);
  finish({accepted:false});
  await next;
  assert.equal(hookup.busy,false);
  assert.match(hookup.error,/重试/);
  const stalled = hookup.run();
  t.mock.timers.tick(16000);
  assert.equal(hookup.busy,false);
  assert.match(hookup.error,/超时/);
  finish({accepted:true, revision:1});
  await stalled;
  assert.equal(hookup.busy,false);
  hookup.reset();
  assert.equal(hookup.error,'');
});

test('PC mode ignores ADB and protocol capture status when PC evidence is missing', () => {
  const engines = {garrison_enabled:true, garrison_pc_only:true, protocol_tool:'safe', protocol_status:'capturing'};
  const result = targetStatus(engines, {adb:{presence:'device'}}, {adbCurrent:true, pcCurrent:true});
  assert.equal(result.label, '选择PC端');
  assert.notEqual(result.tone, 'online');
});

test('only a fresh PC observation on the current stream confirms the client connection', () => {
  const pc = {garrison_pc_only:true, protocol_status:'npcap_missing'};
  const now = 100_000;
  const view = (state, age = 0, current = true) => targetStatus({
    ...pc,pc_check:{state, checked_at_ms:now - age},
  }, {}, {pcCurrent:current, now});
  assert.equal(view('connected', 7999).tone, 'online');
  assert.equal(view('connected', 7999).expiresAt, now + 1);
  for (const age of [8000, 60_000, -10_000, NaN, now]) assert.notEqual(view('connected',age).tone, 'online');
  assert.notEqual(view('connected', 0, false).tone, 'online');
  for (const [state, tone] of Object.entries({checking:'pending', disabled:'idle',
    waiting_game:'offline', waiting_connection:'pending', ambiguous_target:'pending',
    discovery_unavailable:'offline', future_state:'pending'})) {
    assert.equal(view(state).tone,tone,state);
  }
});
