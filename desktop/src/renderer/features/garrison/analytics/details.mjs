import {seats} from './fields.mjs';
import {protocolLabel, sceneDiagnosticRows, sceneStatusText} from '../protocol.mjs';
import {bossSummary, display, displayLeaks, displayWavePower, playerName, reportBossRounds, roundEntries} from './report.mjs';

const rows = value => Array.isArray(value) ? value : [];
const number = value => typeof value === 'number' && Number.isFinite(value);
const measure = values => {
  const known = values.filter(number);
  return known.length ? known.reduce((sum, item) => sum + item, 0).toLocaleString('zh-CN', {maximumFractionDigits:2}) : '—';
};
const coverage = {unobserved: '尚无已归属的报文', observed: '已观察到报文', partial: '部分覆盖'};
const kernelStats = {unavailable: '未取得', observed: '已取得', partial: '部分采集窗口未取得'};
const closeReasons = {
  window_closed: '对局窗口结束', session_changed: '换局', process_changed: '游戏进程切换',
  socket_changed: '连接切换或失效', stopped: '已停止或切换设备',
  invalid_capture: '设备捕获流异常', unexpected_eof: '设备捕获流提前结束',
  source_reset: '采集源重置（未记录具体原因）',
  adapter_drop_count_changed: '网卡丢包计数发生变化', adapter_removed: '采集网卡已移除',
  adapter_read_failed: '读取网卡报文失败', adapter_stats_failed: '读取网卡统计失败',
  adapter_enumeration_failed: '读取网卡列表失败', worker_failed: '采集线程异常',
  ownership_discovery_failed: '系统未能核实游戏连接归属', ownership_discovery_timeout: '核验游戏连接归属超时',
  process_exited: '游戏进程已退出', target_ambiguous: '无法确定唯一的游戏进程或连接',
  owned_flows_empty: '游戏进程已无连接', owned_flows_disjoint: '游戏进程的连接已全部更换',
  paused_flow_retired: '核验期间原连接已消失', paused_socket_restarted: '核验期间原连接已重新建立',
  paused_socket_unverified_close: '核验期间收到无法归属的关闭报文',
  ownership_buffer_limit: '核验期间暂存报文超出上限', ownership_buffer_backlog: '核验时网卡仍有积压报文',
  ownership_buffer_adapter_loss: '核验期间网卡采集再次中断', ownership_buffer_sequence_gap: '核验期间 TCP 字节不连续',
  ownership_buffer_conflicting_bytes: '核验期间相同序号的字节不一致',
  sequence_gap: 'TCP 字节缺失', wire_scope_lost: '报文边界或对局身份无法核实',
  socket_closed: '原套接字已关闭', tcp_close: '收到 TCP 关闭报文', tcp_reset: '收到 TCP 重置报文',
  connection_restarted: '连接已重新建立', connection_handoff: '对局切换至新连接',
  identity_mismatch: '对局身份不符', roster_unverified: '玩家名单无法核实',
  match_changed: '已切换对局', seat_mismatch: '本局席位不符', round_regressed: '收到更早的回合',
  capture_reconfigured: '采集模式已切换', capture_disabled: '采集已关闭', application_closed: '工具包已关闭',
};
const label = (labels, value) => Object.hasOwn(labels, value) ? labels[value] : undefined;

export const meta = (label, value) => [label, display(value)];

export function captureDetails(report) {
  const c = report?.capture ?? {};
  const end = c.capture_last_close;
  const memoryOnly = c.transport === 'pc_memory' && !(c.messages > 0);
  const evidence = report?.evidenceState;
  const differences = Object.entries(report?.rounds ?? {}).flatMap(([round, row]) =>
    Object.entries(row?.sourceStates ?? {}).filter(([, state]) => state?.comparisonState === 'different')
      .map(([field, state]) => `第 ${round} 回合 ${field} · ${state.source === 'memory' ? '采用内存' : '采用协议'}`));
  return [
    ...(evidence ? [meta('关键证据保存', ({pending:'待提交',committed:'已提交',failed:'保存失败'})[evidence.persistenceState]),
      meta('证据提交水位', `${evidence.committedWatermark ?? 0} / ${evidence.evidenceWatermark ?? 0}`),
      meta('证据容量缺口', evidence.evidenceGaps)] : []),
    ...(differences.length ? [meta('来源差异', differences)] : []),
    ...(c.source === 'timeline_memory' ? [meta('采集来源', c.messages > 0 ? '内存采样与实时协议' : '微风的工具包内存采样')] : []),
    ...(c.source === 'host_protocol' ? [meta('采集来源', '本机网卡协议采集')] : []),
    ...(c.captureMode === 'enhanced' && c.target === 'pc' ? [
      meta('卫戍采集方式', '增强模式'), meta('最近场景状态', sceneStatusText(c.sceneStatus)),
      ...sceneDiagnosticRows(c),
    ] : []),
    ...(!memoryOnly && c.protocol_status ? [meta('实时协议', protocolLabel(c.protocol_status))] : []),
    ...(!memoryOnly && c.protocol_code ? [meta('协议错误码', c.protocol_code)] : []),
    meta('对局识别', c.match), meta('当前回合', c.round), meta('本席', c.self),
    ...(memoryOnly ? [] : [
      meta('服务端端口', typeof c.server === 'object' ? c.server?.port : c.server),
      meta('数据包', c.packets), meta('卫戍消息', c.messages), meta('中途接入', c.tcp_midstream),
      meta('协议解析错误', c.parse_errors), meta('TCP 重组重置', c.tcp_errors),
      meta('TCP 缺失片段', c.tcp_gaps), meta('未识别消息', mapCounts(c.unknown_messages)),
      meta('捕获连接数', c.connections), meta('TCP 重传', c.retransmissions),
      meta('截断的数据包', c.truncated_packets), meta('等待对局归属的消息', c.unscoped_messages),
      meta('协议覆盖状态', label(coverage, c.capture_coverage)),
      meta('采集窗口', c.capture_windows), meta('已结束的窗口', c.capture_windows_closed),
      meta('内核抓包统计', label(kernelStats, c.capture_kernel_stats)),
      meta('抓包工具捕获数', c.capture_packets), meta('抓包工具收到的包', c.capture_received),
      meta('内核丢包', c.capture_kernel_dropped), meta('网卡丢包', c.capture_interface_dropped),
      meta('本地接收队列丢包', c.capture_queue_dropped), meta('抓包传输异常', c.capture_errors),
      meta('最近停采原因', label(closeReasons, end?.reason) ?? end?.reason), meta('抓包工具退出码', end?.exit_code),
      meta('停采时尚未处理的包', end?.pending_packets),
      meta('停采时未重组的字节', end?.unresolved_bytes),
      meta('对局归属冲突', c.scope_mismatches), meta('重复 Boss 上报', c.replayed_hits),
      meta('未纳入战报的协议记录', c.report_dropped),
      meta('解析错误明细', errors(c.parse_error_details, ['direction','message_id','reason','offset'])),
      meta('传输缺失明细', errors(c.tcp_gap_details, ['status','missing_bytes'])),
    ]),
  ];
}

function mapCounts(value) {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? Object.entries(value).filter(([, count]) => number(count)).map(([key,count]) => key + ' ×' + count) : value;
}

function errors(items, keys) {
  return rows(items).slice(-12).map(item => keys.map(key => item?.[key]).filter(value => value != null).map(display).join(' / '));
}

export function waveDetails(report, round) {
  const row = report?.rounds?.[round] ?? {};
  const wave = row.wave_power;
  const batches = rows(wave?.rows).filter(item => item && typeof item === 'object');
  const players = wave?.boss_groups ? [...new Set(batches.map(item => item.player).filter(number))] : seats;
  const powers = players.map(player => displayWavePower(row, player));
  const summary = players.map((player, index) => {
    const own = batches.filter(batch => batch.player === player);
    return [
      wave?.boss_groups ? '战区 ' + player : playerName(report, player),
      '漏怪 ' + (wave?.boss_groups ? '—' : displayLeaks(row, player)),
      '计划 ' + (own.every(item => number(item.planned)) ? measure(own.map(item => item.planned)) : '—'),
      '战力 ' + powers[index],
    ];
  });
  const assist = {reported:'结算上报', observed:'已观察到的击杀', skipped:'跳过协防'};
  return {
    summary,
    details: [
      meta('编排', wave?.boss_groups ? 'Boss 战区' : wave ? '逐席' : undefined),
      meta('逐只漏怪席位', Array.isArray(wave?.confirmed_players) ? wave.confirmed_players.length + '/4' : undefined),
      meta('漏怪战力合计', powers.every(value => value !== '—') ? measure(powers.map(Number)) : undefined),
      meta('批次未定位', wave?.boss_groups ? undefined : measure(batches.filter(item => item.action === -2).map(item => item.leaked))),
      meta('缺战力', measure(batches.map(item => item.unpriced))),
      meta('Token 战力', Object.keys(row.tokenStats?.power ?? {}).length ? '按赛季敌人模板估算' : undefined),
      meta('Token 缺战力', Object.keys(row.tokenStats?.unpriced ?? {}).length ? measure(Object.values(row.tokenStats.unpriced)) : undefined),
      meta('协防依据', row.assist_confirmation === 'verified_zero_leaks' ? '在场席位均已确认零漏怪' : assist[row.assists_others_status ?? row.assists_status]),
    ],
  };
}

export function miniDetails(report, round, overview) {
  const row = report?.rounds?.[round];
  const rounds = reportBossRounds(report);
  const boss = rounds.includes(round) && ['boss','settle','end'].includes(row?.phase);
  const stats = bossSummary(report,round,rounds);
  const current = overview.find(item => item.round === round);
  const previous = overview.find(item => item.round === round - 1);
  const columns = ['玩家', ...(boss ? ['贡献','伤害'] : ['漏怪','协防','扣血'])];
  const data = seats.map((seat, index) => {
    const values = stats[index]['round' + round]?.split(' · ') ?? [];
    const contribution = values[0]?.includes('%') ? values[0] : '—';
    const damage = contribution === '—' ? values[0] : values[1];
    return [playerName(report, seat), ...(boss ? [contribution, damage]
      : ['leaks','assist','hp'].map(key => current?.[key + seat]))];
  });
  const previousRound = roundEntries(report).find(([key]) => key === round - 1)?.[1];
  let footer = '';
  if (previousRound) {
    const wasBoss = rounds.includes(round - 1) && ['boss','settle','end'].includes(previousRound.phase);
    footer = '上回合 · ' + (wasBoss
      ? '贡献 ' + stats.map(item => item['round' + (round - 1)] ?? '—').join(' / ')
      : ['漏怪','协防','扣血'].map((label, index) =>
        label + ' ' + seats.map(seat => previous?.[['leaks','assist','hp'][index] + seat] ?? '—').join(' / ')).join('　'));
  }
  return {columns, data, alert: row?.all_players_leaked === true ? '全员漏怪' : '', footer};
}
