import {protocolStateText} from '../../features/garrison/protocol.mjs';
import {formatClock} from './model.mjs';

const garrisonReady = new Set(['waiting_match', 'connected', 'capturing', 'finished']);
const garrisonOffline = new Set(['waiting_game', 'worker_failed', 'capture_unavailable', 'device_error']);

function pcGarrisonStatus(engines) {
  const status = engines.protocol_status;
  if (engines.garrison_enabled === false || status === 'disabled') {
    return {tone:'idle', caption:'卫戍引擎已关闭'};
  }
  const tone = garrisonReady.has(status) ? 'online'
    : garrisonOffline.has(status) || engines.protocol_code ? 'offline' : 'pending';
  const caption = status === 'finished' ? '卫戍对局已结束' : protocolStateText(engines);
  return {tone, caption:caption !== '—' && caption ? caption : '等待卫戍采集状态'};
}

export function targetStatus(engines, service, {adbCurrent, pcCurrent, page}) {
  if (engines?.source === 'pc') {
    if (page === 'garrison' && pcCurrent) return {label:'PC端', ...pcGarrisonStatus(engines)};
    const status = pcCurrent ? engines.pc_capture : null;
    const tone = ['current', 'waiting_battle'].includes(status?.state) ? 'online'
      : ['waiting_game', 'read_failed', 'unsupported_layout', 'platform_unsupported'].includes(status?.state) ? 'offline' : 'pending';
    const caption = status?.state === 'idle' ? '通用采集已关闭' : status?.message || '等待 PC 客户端状态';
    return {label:'PC端', tone, caption};
  }
  const presence = adbCurrent ? service?.adb?.presence : null;
  const caption = presence === 'device' ? '已连接'
    : ['offline', 'absent'].includes(presence) ? '未连接' : '连接尚未确认';
  return {label:'模拟器', tone:presence === 'device' ? 'online' : 'offline', caption:'ADB ' + caption};
}

const pcStates = new Map([
  ['idle', ['等待检测', '待确认']],
  ['scanning', ['正在扫描', '待确认']],
  ['waiting_game', ['等待确认客户端', '待确认']],
  ['authorizing', ['已发现客户端', '等待 Windows 确认']],
  ['needs_authorization', ['已发现客户端', '需要只读授权']],
  ['authorization_cancelled', ['已发现客户端', '只读授权已取消']],
  ['authorization_timeout', ['已发现客户端', '只读授权已超时']],
  ['authorization_ipc_failed', ['已发现客户端', '只读授权连接断开']],
  ['connected', ['已连接', '已取得只读权限']],
  ['read_failed', ['读取中断，正在重试', '待确认']],
  ['unsupported_layout', ['采集数据包不匹配', '待确认']],
  ['platform_unsupported', ['需要 Windows x64', '待确认']],
]);

export function pcStatusDetails(engines) {
  if (engines?.source !== 'pc') return {connection:'待确认', access:'待确认', detail:'', canDetect:false};
  if (engines.general_enabled === false && !engines.garrison_enabled) {
    return {connection:'采集引擎已关闭', access:'未请求', detail:'', canDetect:false};
  }
  if (engines.general_enabled === false && engines.protocol_tool === 'safe') {
    const active = engines.protocol_status === 'capturing';
    return {connection:active ? '正在接收卫戍协议' : '通过卫戍协议检测', access:'安全模式无需只读授权',
      detail:active ? '' : protocolStateText(engines), canDetect:true};
  }
  const binding = engines.pc_capture?.connection;
  if (binding?.state === 'connected' && binding.verified !== true) {
    return {connection:'正在核验客户端', access:'待确认', detail:'', canDetect:true};
  }
  const [connection, access] = pcStates.get(binding?.state) ?? ['待确认', '待确认'];
  return {connection, access, detail:binding?.verified ? '' : binding?.message || '', canDetect:true};
}

export function pcGarrisonClock(engines, scene, sceneCurrent, fastSample) {
  const waiting = {time:'—', frame:'—', source:'等待卫戍采集状态'};
  if (!engines) return waiting;
  const {tone, caption} = pcGarrisonStatus(engines);
  if (tone !== 'online' || engines.protocol_status === 'finished') return {...waiting, source:caption};

  if (engines.protocol_tool === 'enhanced' && engines.protocol_status === 'capturing'
      && sceneCurrent && scene?.status === 'active'
      && scene.meta?.target === 'pc' && scene.meta.captureMode === 'enhanced'
      && scene.meta.collectionState === 'current') {
    const clock = garrisonClockSample(scene, fastSample);
    if (Number.isSafeInteger(clock?.sourceFrame) && clock.sourceFrame >= 0
        && Number.isFinite(clock.seconds) && clock.seconds >= 0) {
      return {time:formatClock(clock.seconds), frame:'F' + clock.sourceFrame, source:''};
    }
  }
  return {...waiting, source:'卫戍引擎已就绪'};
}

function garrisonClockSample(scene, fastSample) {
  if (Number.isSafeInteger(scene.clockGeneration)) {
    if (fastSample?.clockGeneration === scene.clockGeneration && scene.captureSessionId
        && fastSample.captureSessionId === scene.captureSessionId) return fastSample.battleClock;
    return null;
  }
  // Older backends may still provide only the independently verified scene sample.
  const field = scene.fieldStates?.battleClock;
  return field?.collectionState === 'current' && field.sourceFrame === scene.battleClock?.sourceFrame
    ? scene.battleClock : null;
}

export function pcClockStatus(state) {
  if (state === 'idle') return '通用采集已关闭';
  if (state === 'waiting_battle') return '等待进入战斗';
  if (state === 'waiting_game') return '等待 PC 客户端';
  if (state === 'scanning') return '正在连接 PC 端';
  if (state === 'authorizing' || state === 'needs_authorization' || state?.startsWith('authorization_')) return '等待只读授权';
  if (state === 'unsupported_layout' || state === 'platform_unsupported') return 'PC 采集不兼容';
  if (state === 'read_failed' || state === 'frame_inconsistent') return 'PC 读取中断';
  return '游戏未链接';
}
