import test from 'node:test';
import assert from 'node:assert/strict';
import {pcClockStatus, pcStatusDetails, targetStatus} from '../../src/renderer/shared/data/targetStatus.mjs';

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
});

test('PC connection details distinguish discovery from confirmed read access', () => {
  assert.deepEqual(pcStatusDetails({state:'authorizing'}), {
    connection:'已发现客户端', access:'等待 Windows 确认',
  });
  assert.equal(pcStatusDetails({state:'waiting_battle'}).access, '已取得只读权限');
  assert.equal(pcStatusDetails({state:'read_failed'}).access, '待确认');
  assert.equal(pcStatusDetails(null).connection, '待确认');
});

test('PC read and authorization failures are visible in details and the independent clock', () => {
  assert.equal(pcStatusDetails({state:'authorization_timeout'}).access, '只读授权已超时');
  assert.equal(pcClockStatus('authorization_timeout'), '等待只读授权');
  assert.equal(pcClockStatus('frame_inconsistent'), 'PC 读取中断');
  assert.equal(pcClockStatus('waiting_battle'), '等待进入战斗');
});
