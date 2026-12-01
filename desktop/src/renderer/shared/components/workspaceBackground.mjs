import {requestJson, RequestFailure, reportDiagnostic} from '../api/diagnostics.mjs';
import {createEmptyState} from './emptyState.mjs';
const api = '/api/background/';
const defaultImage = '/resources/images/backgrounds/workspace-background.webp';
const maximumBytes = 20 * 1024 * 1024;
const opacitySaveDelay = 180;

function request(path, options) {
  return requestJson(api + path, {...options, signal:AbortSignal.timeout(45000)}, '背景设置暂时不可用');
}

function imageUrl(value) {
  const url = new URL(value, location.origin);
  if (url.origin !== location.origin || url.pathname !== api + 'image') {
    throw new Error('背景图片地址无效');
  }
  return url.href;
}

async function loadBackground(value) {
  const response = await fetch(imageUrl(value), {signal: AbortSignal.timeout(15000)});
  if (!response.ok) throw new RequestFailure('背景图片无法读取', response.status);
  const url = URL.createObjectURL(await response.blob());
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return url;
  } catch (error) {
    void reportDiagnostic('ui.asset_unavailable', error);
    URL.revokeObjectURL(url);
    throw new RequestFailure('背景图片无法显示');
  }
}

function createPanel() {
  const root = document.createElement('section');
  root.className = 'background-settings';
  root.innerHTML = `
    <div class="background-current">
      <div class="background-preview"><img alt=""></div>
      <div class="background-current-controls">
        <h3>当前背景</h3>
        <p class="background-name"></p>
        <div class="background-opacity">
          <label for="background-opacity">背景透明度</label>
          <output for="background-opacity"></output>
          <input id="background-opacity" type="range" min="0" max="100" step="1">
        </div>
      </div>
    </div>
    <button class="button background-dropzone" type="button" aria-describedby="background-format">选择或拖入图片</button>
    <input class="background-file" type="file" hidden accept=".png,.jpg,.jpeg,.webp,.gif,.bmp,image/png,image/jpeg,image/webp,image/gif,image/bmp">
    <p id="background-format">PNG、JPG、WebP、BMP、GIF 首帧 · 单张最多 20 MB</p>
    <h3>最近使用</h3>
    <div class="background-history"></div>
    <p class="background-progress" role="status" hidden>正在更新背景…</p>
    <footer class="background-actions">
      <button class="button background-reset" type="button">恢复默认背景</button>
      <button class="button primary background-done" type="button">完成</button>
    </footer>`;
  return root;
}

function historyButton(item, current, select) {
  const button = document.createElement('button');
  button.className = 'button background-history-item';
  button.type = 'button';
  button.dataset.backgroundId = item.id;
  button.title = item.name;
  const active = item.id === current?.id;
  button.setAttribute('aria-pressed', String(active));
  const image = document.createElement('img');
  image.loading = 'lazy';
  image.src = imageUrl(item.thumbnail);
  image.alt = '';
  const label = document.createElement('span');
  label.textContent = item.name;
  button.append(image, label);
  if (active) {
    const badge = document.createElement('span');
    badge.className = 'background-active';
    badge.textContent = '使用中';
    button.append(badge);
  }
  button.onclick = () => select(item.id);
  return button;
}

function setOpacity(value, view) {
  document.body.style.setProperty('--workspace-background-opacity', String(value / 100));
  if (!view) return;
  view.opacity.value = value;
  view.output.value = value + '%';
  view.preview.style.opacity = String(value / 100);
}

function writeSettings(settings) {
  return request('settings', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(settings),
  });
}

export function createWorkspaceBackground({openDialog, closeDialog, reportError}) {
  let saved = {current: null, opacity: 35, history: []};
  let activeUrl = null;
  let busy = false;
  let view;
  let opacityTimer;
  let pendingOpacity = null;
  let writingOpacity = null;
  let opacityWrite = null;

  function committedOpacity() {
    return pendingOpacity ?? writingOpacity ?? saved.opacity;
  }

  async function apply(result) {
    const next = {...saved, ...result};
    if (next.current?.id !== saved.current?.id) {
      const image = next.current ? await loadBackground(next.current.url) : null;
      const style = document.body.style;
      if (image) {
        style.setProperty('--workspace-background-image', `url("${image}")`);
        style.setProperty('--workspace-background-position', 'center');
      } else {
        style.removeProperty('--workspace-background-image');
        style.removeProperty('--workspace-background-position');
      }
      if (activeUrl) URL.revokeObjectURL(activeUrl);
      activeUrl = image;
    }
    saved = next;
    setOpacity(saved.opacity, view);
  }

  function setBusy(value) {
    busy = value;
    if (!view) return;
    view.root.setAttribute('aria-busy', String(value));
    view.progress.hidden = !value;
    for (const control of view.root.querySelectorAll('button:not(.background-done), input')) {
      control.disabled = value;
    }
  }

  function render() {
    if (!view) return;
    const {current, history} = saved;
    const {preview, name, list} = view;
    const source = current ? imageUrl(current.thumbnail) : defaultImage;
    if (preview.getAttribute('src') !== source) preview.src = source;
    preview.classList.toggle('is-default', !current);
    name.textContent = current?.name ?? '默认背景';
    name.title = name.textContent;
    setOpacity(committedOpacity(), view);
    const items = history.map(item => historyButton(item, current, id => save({action: 'select', id})));
    list.replaceChildren(...items);
    if (!items.length) list.append(createEmptyState(list.ownerDocument, '暂无历史背景'));
  }

  async function run(load, quiet = false) {
    if (busy) return;
    const active = document.activeElement;
    const focus = view?.root.contains(active) ? active : null;
    setBusy(true);
    try {
      await flushOpacity();
      await apply(await load());
      render();
    } catch (error) {
      setOpacity(saved.opacity, view);
      void reportDiagnostic('ui.asset_unavailable', error);
      reportError(quiet ? new Error('背景设置未恢复，请在面板重试') : error);
    } finally {
      setBusy(false);
      if (focus && document.activeElement === document.body && view.root.closest('dialog[data-state="open"]')) {
        const target = focus.isConnected ? focus
          : [...view.list.children].find(item => item.dataset.backgroundId === focus.dataset.backgroundId);
        target?.focus({preventScroll: true});
      }
    }
  }

  function save(settings) {
    return run(() => writeSettings(settings));
  }

  async function persistOpacity() {
    while (pendingOpacity !== null) {
      writingOpacity = pendingOpacity;
      pendingOpacity = null;
      try {
        const {opacity} = await writeSettings({action: 'opacity', opacity: writingOpacity});
        saved = {...saved, opacity};
      } catch (error) {
        if (pendingOpacity === null && view?.opacity.valueAsNumber === writingOpacity) {
          setOpacity(saved.opacity, view);
        }
        reportError(error);
      } finally {
        writingOpacity = null;
      }
    }
  }

  function flushOpacity() {
    clearTimeout(opacityTimer);
    if (!opacityWrite && pendingOpacity !== null) {
      opacityWrite = persistOpacity().finally(() => { opacityWrite = null; });
    }
    return opacityWrite;
  }

  function queueOpacity(value) {
    pendingOpacity = value;
    clearTimeout(opacityTimer);
    opacityTimer = setTimeout(flushOpacity, opacitySaveDelay);
  }

  function upload(file) {
    if (!file || busy) return;
    if (!file.size || file.size > maximumBytes) {
      reportError(new Error('请选择不超过 20 MB 的图片'));
      return;
    }
    void run(() => request('upload?' + new URLSearchParams({name: file.name}), {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file,
    }));
  }

  function bindPanel() {
    const root = createPanel();
    const get = selector => root.querySelector(selector);
    view = {
      root, preview: get('.background-preview img'), name: get('.background-name'),
      list: get('.background-history'), opacity: get('#background-opacity'), output: get('output'),
      progress: get('.background-progress'),
    };
    view.opacity.oninput = () => setOpacity(view.opacity.valueAsNumber, view);
    view.opacity.onchange = () => queueOpacity(view.opacity.valueAsNumber);
    get('.background-reset').onclick = () => save({action: 'reset'});
    get('.background-done').onclick = closeDialog;
    const file = get('.background-file');
    const dropzone = get('.background-dropzone');
    dropzone.onclick = () => file.click();
    file.onchange = () => { upload(file.files[0]); file.value = ''; };
    root.ondragover = event => {
      if (!event.dataTransfer.types.includes('Files')) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = busy ? 'none' : 'copy';
      dropzone.classList.toggle('is-drop-target', !busy && dropzone.contains(event.target));
    };
    dropzone.ondragleave = () => dropzone.classList.remove('is-drop-target');
    root.ondrop = event => {
      event.preventDefault();
      dropzone.classList.remove('is-drop-target');
      if (event.dataTransfer.files.length > 1) {
        reportError(new Error('每次可导入一张背景图片'));
        return;
      }
      upload(event.dataTransfer.files[0]);
    };
  }

  // The workbench shows its built-in wallpaper while reading only the current setting.
  const started = run(() => request('state'), true);
  return {
    open() {
      if (!view) bindPanel();
      render();
      openDialog(view.root, () => {
        setOpacity(committedOpacity(), view);
        void flushOpacity();
      });
      setBusy(busy);
      void started.then(() => run(() => request('state?history=1')));
    },
  };
}
