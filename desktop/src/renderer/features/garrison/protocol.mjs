const labels = {
  disabled: '已关闭', waiting_device: '等待卫戍引擎和 ADB 设备', waiting_game: '等待游戏进程',
  waiting_match: '等待进入卫戍对局',
  opening_armed: '开局采集已就绪',
  waiting_socket: '等待卫戍连接', ambiguous_socket: '等待唯一卫戍连接',
  connected: '已捕获连接，等待确认对局', capturing: '正在采集本局协议',
  capture_unavailable: '抓包工具不可用：需要 ADB Root + tcpdump/内置抓包器 + ss',
  worker_failed: '协议采集已暂停',
  invalid_capture: '协议采集流不可用', device_error: 'ADB 协议采集暂不可用',
  waiting_connection: '等待游戏建立网络连接',
  ambiguous_target: '检测到多个游戏连接，等待确定本局连接',
  waiting_adapter: '等待匹配游戏连接的网卡',
  npcap_missing: '未检测到 Npcap，可在运行设置的依赖管理中安装',
  npcap_permission: '当前账户无权使用 Npcap，请检查驱动访问权限',
  discovery_unavailable: '暂时无法检测本机游戏连接', host_capture_unavailable: '本机网卡采集不可用',
};

export const protocolTools = Object.freeze({auto:'包内 tcpdump', builtin:'内置抓包器', safe:'安全模式', enhanced:'增强模式'});
const sourceTools = {pc:['safe','enhanced'], emulator:['auto','builtin','safe']};
export const toolsForSource = source => Object.hasOwn(sourceTools, source) ? sourceTools[source] : [];

const sceneStatuses = {
  waiting:'等待场景', current:'场景已同步', partial:'部分场景可用', unavailable:'场景读取不可用',
  scope_mismatch:'等待场景与对局匹配',
};
export function sceneStatusText(status) {
  return Object.hasOwn(sceneStatuses, status) ? sceneStatuses[status] : status ? '未知场景状态' : '等待场景';
}
const sceneDomains = {
  shop:'本席商店', enemyPreview:'战备敌人预告', lineup:'战备阵容', battleClock:'战斗时钟',
  battleEnemies:'战时敌人', previewUnits:'预览敌人实体', chessState:'棋子布置', map:'关卡地图',
  reportEvidence:'战报依据', shopIdentities:'商品身份', players:'玩家席位',
  enemyForecast:'敌人预测', battleArea:'战区范围', previewSkills:'预览敌人技能',
};
export function sceneDiagnosticRows(meta) {
  const rows = [];
  if (typeof meta?.sceneCode === 'string' && meta.sceneCode) rows.push(['场景状态码',meta.sceneCode]);
  if (meta?.sceneIssues && typeof meta.sceneIssues === 'object' && !Array.isArray(meta.sceneIssues)) {
    for (const [key,code] of Object.entries(meta.sceneIssues)) {
      if (typeof code === 'string' && code) rows.push([Object.hasOwn(sceneDomains,key) ? sceneDomains[key] : key,code]);
    }
  }
  return rows;
}
export const protocolLabel = value => Object.hasOwn(labels, value) ? labels[value] : '—';

export function protocolFailure(status, code) {
  if (!['worker_failed','npcap_missing','npcap_permission','discovery_unavailable','host_capture_unavailable'].includes(status)) return '';
  return protocolLabel(status) + (typeof code === 'string' && /^[A-Z]+\.[A-Z_]{1,60}$/.test(code) ? ' · ' + code : '');
}

export function protocolStateText(engines) {
  if (!engines) return '';
  const {protocol_status:status, protocol_tool:tool} = engines;
  if (engines.garrison_enabled === false) return '卫戍引擎已关闭';
  const pc = engines.source === 'pc';
  if (pc && tool === 'enhanced' && status === 'capturing') return '正在读取本局 PC 客户端状态';
  if (pc && tool === 'enhanced' && status === 'worker_failed') return 'PC 只读采集已暂停';
  const host = tool === 'safe' || pc;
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
  return engines?.protocol_enabled === true && engines.garrison_enabled !== false && engines.source === 'emulator'
    && engines.protocol_status === 'capture_unavailable' && ['auto','builtin'].includes(engines.protocol_tool)
    ? engines.protocol_tool : null;
}
