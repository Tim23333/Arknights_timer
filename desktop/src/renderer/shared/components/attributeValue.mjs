// Presentation budgets in game logic frames. Fields without a budget follow
// their producer's verdict (e.g. event-driven wave/round changes and identities).
// An individual column can override maxLagFrames, including null to disable it.
const fieldBudgets = {
  'enemy.pos': 15, 'enemy.hp': 15, 'character.hp': 15, 'character.sp': 15,
  'enemy.attr_1': 60, 'enemy.attr_2': 60, 'enemy.attr_3': 60,
};

const failedReasons = new Set(['read_failed', 'detail_read_failed', 'frame_inconsistent',
  'character_read_failed', 'inconsistent_capture', 'binding_invalid', 'source_unavailable', 'address_invalid']);
const failedCodes = new Set(['CAPTURE.READ_FAILED', 'CAPTURE.DETAIL_READ_FAILED', 'CAPTURE.FRAME_INCONSISTENT',
  'CAPTURE.SOURCE_UNAVAILABLE', 'ADB.ADDRESS_INVALID', 'ADB.ROOT_MISSING', 'ADB.DEVICE_OFFLINE',
  'ADB.FORWARD_FAILED', 'ENGINE.IPC_FAILED', 'ENGINE.WORKER_CRASH_LOOP', 'ENGINE.ARCH_UNSUPPORTED',
  'DATA.OFFSETS_MISMATCH', 'CONTRACT.SCHEMA_INVALID']);
export const sourceStopped = record => ['session_changed','adb_changed'].includes(record?.reason)
  || (record?.code ? record.code === 'CAPTURE.SOURCE_STOPPED' : record?.reason === 'source_stopped');
const labels = {live:'有效实时值', held:'最后有效值（非当前值）', error:'采集异常',
  off:'尚无有效样本', static:'静态资料', historical:'历史记录', not_collected:'未采集'};
const isFrame = n => Number.isSafeInteger(n) && n >= 0;

const hasValue = text => text != null && text !== '' && text !== '—' && text !== '不可用';

// Use when a producer publishes one evidence record for a group of properties.
export function observedAttribute(text, record = {}, retained = false, fieldId) {
  const missing = !hasValue(text);
  const state = record.collectionState || record.state;
  return {text:String(text ?? '—'), fieldId, code:record.code, reason:record.reason,
    sourceFrame:record.sourceFrame, latestKnownFrame:record.latestKnownFrame,
    freshness:missing ? (state === 'unavailable' ? state : 'unverified')
      : retained && state !== 'static' && state !== 'not_collected' ? 'last_known' : state || 'unverified'};
}

export function attributeState(evidence, policy = {}) {
  const {freshness, code, reason, fieldId, sourceFrame, latestKnownFrame} = evidence;
  if (policy.confirmedWhenPresent && hasValue(evidence.text)) return 'live';
  if (freshness === 'last_known' || freshness === 'historical') return 'held';
  if (freshness === 'unavailable' && (code ? failedCodes.has(code) : failedReasons.has(reason))) return 'error';
  if (freshness !== 'current') return 'off';
  if (code ? code === 'DATA.NOT_PROVIDED' : ['not_applicable', 'not_provided', 'selection_pending'].includes(reason)) return 'off';
  const limit = Object.hasOwn(policy, 'maxLagFrames') ? policy.maxLagFrames : fieldBudgets[fieldId];
  if (isFrame(limit) && isFrame(sourceFrame) && isFrame(latestKnownFrame)
      && latestKnownFrame - sourceFrame > limit) return 'held';
  return 'live';
}

// Only visible state enters the table's render signature. Advancing evidence
// frames alone never cause a DOM write or appear in a tooltip.
export function attributePresentation(evidence, policy) {
  const state = attributeState(evidence, policy);
  if (policy?.confirmedWhenPresent && state === 'live') {
    return {state, title: `${evidence.text} · 已读取的预告值`};
  }
  const label = !evidence.code && evidence.reason === 'not_applicable' ? '当前不适用'
    : labels[evidence.freshness] || labels[state];
  return {state, title: evidence.text ? `${evidence.text} · ${label}` : label};
}

export function paintAttribute(node, state, title) {
  if (state && !node.classList.contains('attribute-value')) node.classList.add('attribute-value');
  if (state && node.dataset.attributeState !== state) node.dataset.attributeState = state;
  else if (!state && node.dataset.attributeState) delete node.dataset.attributeState;
  if (node.title !== title) node.title = title;
}
