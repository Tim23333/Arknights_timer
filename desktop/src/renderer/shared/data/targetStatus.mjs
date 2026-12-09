export function targetStatus(engines, service, {adbCurrent, pcCurrent}) {
  if (engines?.source === 'pc') {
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
  ['idle', ['通用采集已关闭', '通用采集已关闭']],
  ['scanning', ['正在扫描', '待确认']],
  ['waiting_game', ['等待确认客户端', '待确认']],
  ['authorizing', ['已发现客户端', '等待 Windows 确认']],
  ['needs_authorization', ['已发现客户端', '需要只读授权']],
  ['authorization_cancelled', ['已发现客户端', '只读授权已取消']],
  ['authorization_timeout', ['已发现客户端', '只读授权已超时']],
  ['authorization_ipc_failed', ['已发现客户端', '只读授权连接断开']],
  ['waiting_battle', ['已连接', '已取得只读权限']],
  ['current', ['已连接', '已取得只读权限']],
  ['frame_inconsistent', ['已连接', '已取得只读权限']],
  ['read_failed', ['读取中断，正在重试', '待确认']],
  ['unsupported_layout', ['采集数据包不匹配', '待确认']],
  ['platform_unsupported', ['需要 Windows x64', '待确认']],
]);

export function pcStatusDetails(status) {
  const [connection, access] = pcStates.get(status?.state) ?? ['待确认', '待确认'];
  return {connection, access};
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
