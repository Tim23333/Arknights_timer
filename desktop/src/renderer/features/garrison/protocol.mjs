const labels = {
  disabled: '已关闭', waiting_device: '等待卫戍引擎和 ADB 设备', waiting_game: '等待游戏进程',
  waiting_match: '等待进入卫戍对局',
  opening_armed: '开局采集已就绪',
  waiting_socket: '等待卫戍连接', ambiguous_socket: '等待唯一卫戍连接',
  connected: '已捕获连接，等待确认对局', capturing: '正在采集本局协议',
  capture_unavailable: '抓包工具不可用：需要 ADB Root + tcpdump/内置抓包器 + ss',
  worker_failed: '协议采集已暂停',
  invalid_capture: '协议采集流不可用', device_error: 'ADB 协议采集暂不可用',
  waiting_connection: '等待游戏建立网络连接', pc_connected: 'PC 客户端已连接',
  ambiguous_target: '检测到多个游戏连接，等待确定本局连接',
  waiting_adapter: '等待匹配游戏连接的网卡',
  npcap_missing: '未检测到 Npcap，可在运行设置的依赖管理中安装',
  npcap_permission: '当前账户无权使用 Npcap，请检查驱动访问权限',
  discovery_unavailable: '暂时无法检测本机游戏连接', host_capture_unavailable: '本机网卡采集不可用',
};

export const protocolTools = Object.freeze({auto:'包内 tcpdump', builtin:'内置抓包器', safe:'安全模式'});
export const protocolLabel = value => Object.hasOwn(labels, value) ? labels[value] : '—';

export function protocolFailure(status, code) {
  if (!['worker_failed','npcap_missing','npcap_permission','discovery_unavailable','host_capture_unavailable'].includes(status)) return '';
  return protocolLabel(status) + (typeof code === 'string' && /^[A-Z]+\.[A-Z_]{1,60}$/.test(code) ? ' · ' + code : '');
}

export function protocolStateText(engines) {
  if (!engines) return '';
  const {protocol_status:status, protocol_tool:tool, garrison_pc_only:pc} = engines;
  if (engines.garrison_enabled === false) return '卫戍引擎已关闭';
  const host = tool === 'safe' || pc === true;
  const target = pc ? 'PC 客户端' : '模拟器';
  if (host && status === 'waiting_game') return '等待' + target + '启动';
  if (host && status === 'waiting_connection') return '等待' + target + '建立游戏连接';
  if (host && status === 'waiting_match') return target + '已连接，等待对局';
  if (host && status === 'waiting_device') return '等待本机连接检测就绪';
  if (host && status === 'capture_unavailable') return protocolLabel('host_capture_unavailable');
  if (host && status === 'device_error') return protocolLabel('discovery_unavailable');
  return protocolFailure(status, engines.protocol_code) || protocolLabel(status);
}

export function deviceFallbackSource(engines) {
  return engines?.protocol_enabled === true && engines.garrison_enabled !== false && engines.garrison_pc_only !== true
    && engines.protocol_status === 'capture_unavailable' && ['auto','builtin'].includes(engines.protocol_tool)
    ? engines.protocol_tool : null;
}
