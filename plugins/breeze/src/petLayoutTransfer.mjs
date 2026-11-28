const kind = 'breeze-pet-layout';
const numeric = Number.isFinite;
const zone = value => value && ['L', 'T', 'R', 'B', 'F'].every(k => numeric(value[k]));
const schema = {
  'timeline.whale.role': v => typeof v === 'string' && v.length <= 256,
  'timeline.whale.pos': v => v?.v === 2 && ['left', 'right'].includes(v.hAnchor)
    && ['top', 'bottom'].includes(v.vAnchor) && numeric(v.hDist) && numeric(v.vDist),
  'timeline.whale.snap': v => v?.v === 3 && ['px', 'ratio', 'off'].includes(v.mode)
    && zone(v.ratio) && zone(v.px),
  'timeline.pet.floatingClock': v => typeof v?.enabled === 'boolean' && numeric(v.width)
    && ((v.x === undefined && v.y === undefined) || (numeric(v.x) && numeric(v.y))),
};

class LayoutFileError extends Error {}

function validate(payload) {
  if (payload?.kind !== kind || payload.version !== 1 || !payload.values || Array.isArray(payload.values)
      || typeof payload.values !== 'object') throw new LayoutFileError('请选择工具包导出的桌宠布局');
  for (const [key, value] of Object.entries(payload.values)) {
    if (!Object.hasOwn(schema, key) || !schema[key](value)) throw new LayoutFileError('布局设置无效，请重新导出');
  }
}

export function exportLayout(storage) {
  const values = {};
  for (const key of Object.keys(schema)) {
    const raw = storage.getItem(key);
    if (raw !== null) values[key] = key === 'timeline.whale.role' ? raw : JSON.parse(raw);
  }
  const payload = {kind, version: 1, values};
  validate(payload);
  return payload;
}

export function importLayout(storage, payload) {
  validate(payload);
  const restored = [];
  try {
    for (const [key, value] of Object.entries(payload.values)) {
      const previous = storage.getItem(key);
      storage.setItem(key, key === 'timeline.whale.role' ? value : JSON.stringify(value));
      restored.push([key, previous]);
    }
  } catch (error) {
    for (const [key, previous] of restored.reverse()) {
      if (previous === null) storage.removeItem(key);
      else storage.setItem(key, previous);
    }
    throw error;
  }
}

export function bindPetLayoutTransfer({download, confirmAction, toast, reportDiagnostic = () => {}}) {
  const file = document.querySelector('#pet-layout-file');
  if (!file) return;
  document.querySelector('#pet-layout-export').onclick = () => {
    try { download('微风的工具包-桌宠布局', exportLayout(localStorage)); }
    catch (error) {
      void reportDiagnostic('ui.export_failed', error);
      toast('桌宠布局导出失败', 'error');
    }
  };
  document.querySelector('#pet-layout-import').onclick = () => file.click();
  file.onchange = async () => {
    const selected = file.files[0];
    file.value = '';
    if (!selected) return;
    if (selected.size > 16384) return toast('布局文件超过 16 KB', 'warn');
    let failureMessage = '读不到布局文件，请重新选择';
    try {
      const contents = await selected.text();
      let payload;
      try { payload = JSON.parse(contents); }
      catch (error) {
        if (error instanceof SyntaxError) return toast('布局文件不是有效的 JSON', 'warn');
        throw error;
      }
      validate(payload);
      if (!Object.keys(payload.values).length) return toast('文件里没有自定义布局', 'info');
      failureMessage = '无法打开导入确认框，请重试';
      if (!await confirmAction({title: '导入桌宠布局？', message: '应用文件中保存的位置与偏好，并刷新当前窗口。', confirmLabel: '导入并刷新'})) return;
      failureMessage = '桌宠布局未保存，请重试';
      importLayout(localStorage, payload);
      failureMessage = '布局已保存，请刷新窗口';
      location.reload();
    } catch (error) {
      if (error instanceof LayoutFileError) return toast(error.message, 'warn');
      void reportDiagnostic('ui.action_failed', error);
      toast(failureMessage, 'error');
    }
  };
}
