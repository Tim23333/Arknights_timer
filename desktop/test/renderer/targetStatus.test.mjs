import test from 'node:test';
import assert from 'node:assert/strict';
import {pcClockStatus, pcGarrisonClock, pcStatusDetails, targetStatus} from '../../src/renderer/shared/data/targetStatus.mjs';

test('ADB follows the current service observation in emulator safe mode', () => {
  const engines = {source:'emulator', garrison_enabled:true, protocol_tool:'safe', protocol_status:'capturing'};
  const status = (presence, fresh) => targetStatus(engines, {adb:{presence}}, {adbCurrent:fresh});
  assert.equal(status('device', true).label, '模拟器');
  assert.equal(status('device', true).tone, 'online');
  assert.equal(status('offline', true).caption, 'ADB 未连接');
  assert.equal(status('device', false).caption, 'ADB 连接尚未确认');
});

test('the PC target follows the global source even when garrison is disabled', () => {
  const engines = {source:'pc', garrison_enabled:false, protocol_status:'disabled',
    pc_capture:{state:'waiting_battle', message:'等待进入战局'}};
  const result = targetStatus(engines, {adb:{presence:'device'}}, {adbCurrent:true, pcCurrent:true});
  assert.deepEqual(result, {label:'PC端', tone:'online', caption:'等待进入战局'});
});

test('PC connection status requires a current observation from the modules stream', () => {
  const pc = {source:'pc', protocol_status:'capturing'};
  const view = (state, pcCurrent) => targetStatus({...pc, pc_capture:{state, message:'PC 状态'}},
    {adb:{presence:'device'}}, {adbCurrent:true, pcCurrent});
  assert.equal(view('current', true).tone, 'online');
  assert.equal(view('current', false).caption, '等待 PC 客户端状态');
  assert.equal(view('current', false).tone, 'pending');
  assert.equal(view('waiting_game', true).tone, 'offline');
  assert.equal(view('authorizing', true).tone, 'pending');
  assert.equal(view('idle', true).caption, '通用采集已关闭');
});

test('the PC lamp in garrison follows its own readiness when general capture is off', () => {
  const pc = {source:'pc', general_enabled:false, garrison_enabled:true, protocol_tool:'enhanced', pc_capture:{state:'idle'}};
  const view = (protocol_status, options = {}, engineOptions = {}) => targetStatus(
    {...pc, protocol_status, ...engineOptions}, null, {pcCurrent:true, page:'garrison', ...options});
  assert.deepEqual(view('waiting_match'), {label:'PC端', tone:'online', caption:'PC 客户端已连接，等待对局'});
  assert.equal(view('capturing').tone, 'online');
  assert.equal(view('waiting_game').tone, 'offline');
  assert.equal(view('waiting_connection').tone, 'pending');
  assert.equal(view('worker_failed').tone, 'offline');
  assert.equal(view('capturing', {pcCurrent:false}).tone, 'pending');
  assert.equal(view('capturing', {}, {garrison_enabled:false}).tone, 'idle');
  assert.equal(view('capturing', {page:'roguelike'}).caption, '通用采集已关闭');
});

test('PC connection details distinguish discovery from confirmed read access', () => {
  const view = connection => pcStatusDetails({source:'pc', general_enabled:true, pc_capture:{connection}});
  assert.equal(view({state:'authorizing'}).access, '等待 Windows 确认');
  assert.equal(view({state:'connected', verified:true}).access, '已取得只读权限');
  assert.equal(view({state:'connected', verified:false}).access, '待确认');
  assert.equal(view({state:'waiting_game', message:'检测到多个 PC 客户端，请保留一个实例'}).detail,
    '检测到多个 PC 客户端，请保留一个实例');
  assert.equal(pcStatusDetails(null).connection, '待确认');
});

test('PC access details reflect the selected garrison capture mode', () => {
  const engines = {source:'pc', general_enabled:false, garrison_enabled:true, protocol_tool:'enhanced', protocol_status:'waiting_match'};
  assert.equal(pcStatusDetails(engines).access, '待确认');
  assert.equal(pcStatusDetails({...engines, protocol_tool:'safe'}).access, '安全模式无需只读授权');
  assert.equal(pcStatusDetails({...engines, garrison_enabled:false}).canDetect, false);
});

test('PC read and authorization failures are visible in details and the independent clock', () => {
  assert.equal(pcStatusDetails({source:'pc', general_enabled:true, pc_capture:{connection:{state:'authorization_timeout'}}}).access, '只读授权已超时');
  assert.equal(pcClockStatus('authorization_timeout'), '等待只读授权');
  assert.equal(pcClockStatus('frame_inconsistent'), 'PC 读取中断');
  assert.equal(pcClockStatus('waiting_battle'), '等待进入战斗');
});

test('the PC garrison clock uses the current garrison sample without general capture', () => {
  const engines = {source:'pc', general_enabled:false, garrison_enabled:true,
    protocol_tool:'enhanced', protocol_status:'capturing'};
  const field = {collectionState:'current', sourceFrame:230};
  const scene = {status:'active', meta:{target:'pc', captureMode:'enhanced', collectionState:'current'},
    battleClock:{seconds:7.65, sourceFrame:230}, fieldStates:{battleClock:field}};
  const view = (options, value = scene, sceneCurrent = true) => pcGarrisonClock(options, value, sceneCurrent);
  assert.deepEqual(view(engines), {time:'00:07.65', frame:'F230', source:''});
  const ready = {time:'—', frame:'—', source:'卫戍引擎已就绪'};
  assert.deepEqual(view(engines, { ...scene, fieldStates:{battleClock:{...field, collectionState:'last_known'}} }), ready);
  assert.deepEqual(view(engines, { ...scene, battleClock:{...scene.battleClock, sourceFrame:231} }), ready);
  assert.deepEqual(view(engines, scene, false), ready);
  assert.deepEqual(view({...engines, protocol_tool:'safe'}), ready);
  assert.equal(view({...engines, protocol_status:'waiting_match'}).source, '卫戍引擎已就绪');
  assert.equal(view({...engines, garrison_enabled:false}).source, '卫戍引擎已关闭');
  assert.equal(view({...engines, protocol_status:'finished'}).source, '卫戍对局已结束');
  assert.equal(view(null).source, '等待卫戍采集状态');
});

test('an independent garrison clock only accepts samples from the active match and board', () => {
  const engines = {protocol_tool:'enhanced', protocol_status:'capturing', garrison_enabled:true};
  const scene = {clockGeneration:2, captureSessionId:'new', status:'active',
    meta:{target:'pc', captureMode:'enhanced', collectionState:'current'},
    battleClock:{sourceFrame:1, seconds:0}};
  const sample = {clockGeneration:2, captureSessionId:'new', battleClock:{sourceFrame:3, seconds:.1}};
  assert.deepEqual(pcGarrisonClock(engines, scene, true, sample), {time:'00:00.10', frame:'F3', source:''});
  for (const stale of [null, {...sample, captureSessionId:'old'}, {...sample, clockGeneration:1}]) {
    assert.equal(pcGarrisonClock(engines, scene, true, stale).source, '卫戍引擎已就绪');
  }
  assert.equal(pcGarrisonClock(engines, scene, false, sample).frame, '—');
});
