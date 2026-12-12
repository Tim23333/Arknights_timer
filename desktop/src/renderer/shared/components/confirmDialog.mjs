import {reportDiagnostic} from '../api/diagnostics.mjs';
/**
 * Reusable centered confirmation dialog for the Timeline Web UI.
 *
 * Contract (WAI-ARIA APG, modal dialog pattern):
 *   - role="alertdialog" + aria-modal, labelled/described by its own text;
 *   - focus moves into the dialog, Tab/Shift+Tab stay inside, Escape cancels;
 *   - everything outside is inert while open, focus returns to the caller;
 *   - one dialog at a time; concurrent callers queue in FIFO order.
 *
 * Motion: the panel drops in from above with two small settling wobbles, and
 * leaves faster than it arrives (entrance 460 ms, exit 140 ms). Users with
 * `prefers-reduced-motion: reduce` get a plain fade - no drop, no wobble.
 *
 * Usage (from webui/app.mjs):
 *   const ok = await confirmAction({title: '…', message: '…', confirmLabel: '允许'});
 *
 * Styles ship with the module so it can be dropped into any page unchanged.
 */
const LAYER_CLASS = 'tl-dialog-layer';
const LINK_ID = 'tl-confirm-dialog-style';
const HREF = new URL('./confirmDialog.css', import.meta.url).href;

let stylesPromise = null;

/**
 * CSP 是 `style-src 'self'`，内联 <style> 会被拦，所以样式走同源外链。
 * 首次导入即预取，等到弹窗要打开时通常已经就绪，不会闪一下无样式。
 */
function ensureStyles() {
  if (stylesPromise) return stylesPromise;
  const existing = document.getElementById(LINK_ID);
  if (existing) {
    stylesPromise = Promise.resolve();
    return stylesPromise;
  }
  const link = document.createElement('link');
  link.id = LINK_ID;
  link.rel = 'stylesheet';
  link.href = HREF;
  stylesPromise = new Promise(resolve => {
    link.addEventListener('load', resolve, {once: true});
    link.addEventListener('error', () => { void reportDiagnostic('ui.asset_unavailable'); resolve(); }, {once: true});
  });
  document.head.append(link);
  return stylesPromise;
}

ensureStyles();
let active = null;
const queue = [];

function focusables(root) {
  return [...root.querySelectorAll('button,[href],input,select,textarea,[tabindex]:not([tabindex="-1"])')]
    .filter(node => !node.disabled && node.offsetParent !== null);
}

function build(entry) {
  // 用原生 <dialog> + showModal()：与运维抽屉等 showModal 弹层共享 top layer，
  // 浏览器统一处理 inert 与焦点，避免普通 div 被压在 <dialog> 之下而不可见。
  const layer = document.createElement('dialog');
  layer.className = LAYER_CLASS;
  layer.dataset.state = 'open';
  layer.innerHTML = `
    <div class="tl-dialog-backdrop"></div>
    <div class="tl-dialog" role="alertdialog" aria-modal="true"
         aria-labelledby="tl-dialog-title" aria-describedby="tl-dialog-message" tabindex="-1">
      <h2 id="tl-dialog-title"></h2>
      <p id="tl-dialog-message"></p>
      ${entry.detail ? '<p class="tl-dialog-detail"></p>' : ''}
      ${entry.onConfirm ? '<p class="tl-confirm-error" role="alert" hidden></p>' : ''}
      <div class="tl-dialog-actions">
        <button type="button" class="tl-cancel"></button>
        <button type="button" class="tl-confirm"></button>
      </div>
    </div>`;
  const panel = layer.querySelector('.tl-dialog');
  panel.querySelector('h2').textContent = entry.title;
  panel.querySelector('#tl-dialog-message').textContent = entry.message;
  if (entry.detail) panel.querySelector('.tl-dialog-detail').textContent = entry.detail;
  const cancel = panel.querySelector('.tl-cancel');
  const confirm = panel.querySelector('.tl-confirm');
  cancel.textContent = entry.cancelLabel;
  confirm.textContent = entry.confirmLabel;
  if (entry.tone === 'danger') confirm.dataset.tone = 'danger';
  return {layer, panel, cancel, confirm};
}

export function animateDialogClose(layer, done) {
  layer.dataset.state = 'closing';
  const timeout = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 140 : 150;
  setTimeout(done, timeout);
}

// The plugin uses body-level palettes and pickers. Both native dialogs and
// those editor layers use this lifecycle without moving the editor's children.
export function bindDialogMotion(layer, panel, show, hide) {
  let generation = 0;
  layer.classList.add('tl-motion-layer');
  panel.classList.add('tl-motion-panel');
  function open() {
    ++generation;
    layer.dataset.state = 'open';
    panel.inert = false;
    show();
  }
  function close() {
    if (layer.dataset.state !== 'open') return false;
    const closing = ++generation;
    panel.inert = true;
    animateDialogClose(layer, () => {
      if (closing !== generation) return;
      hide();
      layer.dataset.state = 'closed';
    });
    return true;
  }
  return {open, close};
}

const contentLayers = [];
function moveToastStack(stack, parent) {
  if (!stack || stack.parentElement === parent) return;
  // A state-preserving move keeps running animations and keyboard focus.
  if (parent.moveBefore) parent.moveBefore(stack, null);
  else parent.append(stack);
}
export function bindContentDialog(layer, onDismiss) {
  const toastStack = document.getElementById('toast-stack');
  const motion = bindDialogMotion(layer, layer.querySelector('.tl-dialog'), () => {
    if (layer.open) return;
    layer.showModal();
    contentLayers.push(layer);
    moveToastStack(toastStack, layer);
  }, () => {
    layer.close();
    contentLayers.splice(contentLayers.indexOf(layer), 1);
    if (toastStack?.parentElement === layer) moveToastStack(toastStack, contentLayers.at(-1) ?? document.body);
  });
  function close() {
    if (motion.close()) onDismiss?.();
  }
  layer.addEventListener('cancel', event => { event.preventDefault(); close(); });
  layer.addEventListener('click', event => {
    if (event.target.closest('[data-dialog-dismiss]')) close();
  });
  return {open: motion.open, close};
}

function settle(entry, value) {
  if (entry.settled) return;
  entry.settled = true;
  entry.signal?.removeEventListener('abort', entry.abort);
  if (!entry.layer) {
    // 样式未就绪时被 closeConfirm() 收尾：直接兑现，避免 promise 永远悬挂。
    if (active === entry) { active = null; const next = queue.shift(); if (next) open(next); }
    else {
      const index = queue.indexOf(entry);
      if (index !== -1) queue.splice(index, 1);
    }
    entry.resolve(value);
    return;
  }
  const done = () => {
    entry.disposePresentation?.();
    if (entry.layer.open) entry.layer.close();
    entry.layer.remove();
    if (entry.restoreFocus && entry.previousFocus?.isConnected) entry.previousFocus.focus({preventScroll:true});
    if (active === entry) {
      active = null;
      const next = queue.shift();
      if (next) open(next);
    }
    entry.resolve(value);
  };
  animateDialogClose(entry.layer, done);
}

function open(entry) {
  // 先占住 active，样式加载完成前再来一次调用会进队列，不会叠出两个弹窗。
  active = entry;
  ensureStyles().then(() => {
    if (active === entry && !entry.settled) mount(entry);
  }).catch(error => {
    void reportDiagnostic('ui.action_failed', error);
    entry.signal?.removeEventListener('abort', entry.abort);
    entry.disposePresentation?.();
    entry.layer?.remove();
    entry.settled = true;
    entry.reject(new Error('确认窗口打开失败，请重试'));
    if (active === entry) {
      active = null;
      const next = queue.shift();
      if (next) open(next);
    }
  });
}

function mount(entry) {
  entry.previousFocus = document.activeElement;
  const parentModal = entry.previousFocus?.closest('dialog:modal') ??
    Array.from(document.querySelectorAll('dialog:modal')).at(-1);
  const {layer, panel, cancel, confirm} = build(entry);
  entry.layer = layer;
  const dismiss = () => { if (entry.dismissible && !entry.pending) settle(entry, false); };
  layer.addEventListener('mousedown', event => {
    if (event.target === layer.querySelector('.tl-dialog-backdrop')) dismiss();
  });
  cancel.addEventListener('click', () => { if (!entry.pending) settle(entry, false); });
  confirm.addEventListener('click', async () => {
    if (entry.pending || entry.settled) return;
    if (!entry.onConfirm) { settle(entry, true); return; }
    const error = panel.querySelector('.tl-confirm-error');
    error.hidden = true;
    entry.pending = cancel.disabled = confirm.disabled = true;
    panel.setAttribute('aria-busy', 'true');
    panel.focus({preventScroll:true});
    try {
      await entry.onConfirm(entry.signal);
      settle(entry, true);
    } catch (failure) {
      if (entry.settled) return;
      error.textContent = failure instanceof Error && failure.message ? failure.message : '操作失败，请重试';
      error.hidden = false;
      entry.pending = cancel.disabled = confirm.disabled = false;
      panel.removeAttribute('aria-busy');
      confirm.focus({preventScroll:true});
    }
  });
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      dismiss();
      return;
    }
    if (event.key !== 'Tab') return;
    const items = focusables(panel);
    if (!items.length) { event.preventDefault(); return; }
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
  document.body.append(layer);
  layer.showModal();
  entry.disposePresentation = entry.present?.({layer, panel, parentModal});
  layer.addEventListener('cancel', event => {
    event.preventDefault();        // 自己控制关闭动画与焦点归还
    dismiss();
  });
  (entry.initialFocus === 'confirm' ? confirm : cancel).focus();
}

/** Show a centered confirmation dialog; resolves true only when confirmed. */
export function confirmAction({
  title = '确认操作',
  message = '',
  detail = '',
  confirmLabel = '允许',
  cancelLabel = '取消',
  tone = 'primary',
  dismissible = true,
  initialFocus = 'cancel',
  onConfirm,
  present,
  signal,
  restoreFocus = false,
} = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { resolve(false); return; }
    const entry = {title, message, detail, confirmLabel, cancelLabel, tone,
      dismissible, initialFocus, onConfirm, present, signal, restoreFocus, resolve, reject, settled:false};
    entry.abort = () => settle(entry, false);
    signal?.addEventListener('abort', entry.abort, {once:true});
    if (active) queue.push(entry); else open(entry);
  });
}

/** Programmatic close of the current dialog (used by shutdown flows). */
export function closeConfirm(value = false) {
  if (active) settle(active, value);
}

export function confirmOpen() {
  return active !== null;
}
