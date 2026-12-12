import {preference, reportDiagnostic, requestJson} from '../api/diagnostics.mjs';

const toggles = {
  deploymentFollow: ['breeze.roguelike.follow.deployment', 'on', 'off', true],
  simulatorFollow: ['breeze.roguelike.follow.simulator', 'on', 'off', true],
  simulatorShowRange: [null, null, null, false],
  simulatorShowTimers: [null, null, null, false],
  simulatorShowSpeedIcon: [null, null, null, true],
  simulatorShowTimeline: [null, null, null, true],
  preparationReminder: ['garrison.preparationReminder', 'true', 'false', false],
  showStartupAnnouncement: [null, null, null, true],
};
const endpoint = '/api/ui/workbench-toggles';
function send(values, onlyMissing) {
  return requestJson(endpoint, {method:'POST', keepalive:true, headers:{'Content-Type':'application/json'},
    body:JSON.stringify({values, onlyMissing}), signal:AbortSignal.timeout(5000)}, '无法保存工作台开关');
}

let values = {};
let saves = Promise.resolve();
export async function loadWorkbenchToggles() {
  const legacy = {};
  for (const [name, [key, on, off]] of Object.entries(toggles)) {
    if (key === null) continue;
    const value = preference(() => localStorage.getItem(key), null);
    if (value === on || value === off) legacy[name] = value === on;
  }
  try {
    // The server applies a legacy value only if no newer preference exists.
    const stored = Object.keys(legacy).length ? await send(legacy, true) :
      await requestJson(endpoint, {signal:AbortSignal.timeout(5000)}, '无法读取工作台开关');
    if (!stored || typeof stored !== 'object' || Array.isArray(stored) ||
        Object.entries(stored).some(([name,value]) => !Object.hasOwn(toggles,name) || typeof value !== 'boolean')) {
      throw new Error('工作台开关的响应格式无效');
    }
    values = stored;
    for (const [name, enabled] of Object.entries(legacy)) {
      if (!Object.hasOwn(values,name)) continue;
      const [key,on,off] = toggles[name];
      preference(() => {
        if (localStorage.getItem(key) === (enabled ? on : off)) localStorage.removeItem(key);
      });
    }
  } catch (error) {
    void reportDiagnostic('ui.preference_unavailable', error);
  }
}

export function bindWorkbenchToggle(control, name) {
  control.checked = workbenchToggle(name);
  return () => saveWorkbenchToggle(name, control.checked);
}

export function workbenchToggle(name) {
  return values[name] ?? toggles[name][3];
}

export function saveWorkbenchToggle(name, checked) {
  values[name] = checked;
  saves = saves.then(() => send({[name]:checked}, false)).catch(error => {
    void reportDiagnostic('ui.preference_unavailable', error);
  });
  return saves;
}
