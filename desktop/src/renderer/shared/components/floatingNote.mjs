import {createFloatingNoteDock} from './floatingNoteDock.mjs';

const dragThreshold = 6;

export function createFloatingNotes(view, {onError, onReturn, onAction} = {}) {
  const desktop = view.breezeDesktop;
  const document = view.document;
  const panels = new Map();
  const transfers = new Map();
  let gesture;
  let currentMode = 'overview';
  let closed = false;
  let pendingDraw, frame, frameView;
  const call = (action, entry, values) => desktop.floatingNote(action, {
    id:entry?.panel.id, token:entry?.token, ...values,
  });
  const report = error => { if (!closed) onError?.(error); };
  const forgetGesture = () => {
    const active = gesture;
    if (!active) return;
    gesture = undefined;
    active.listeners.abort();
    dockZone.clear();
    if (active.grip.hasPointerCapture(active.pointer)) active.grip.releasePointerCapture(active.pointer);
    return active;
  };

  function find(id) {
    for (const entry of transfers.values()) {
      if (!entry.floated) continue;
      const node = entry.panel.id === id ? entry.panel : entry.root?.ownerDocument.getElementById(id);
      if (node) return node;
    }
    return null;
  }

  if (!desktop?.floatingNote || !desktop?.onFloatingNoteState) return {
    find, setMode() {}, focusWorkbench() {}, isOpen: () => false,
    schedule: draw => view.requestAnimationFrame(draw),
  };
  const dockZone = createFloatingNoteDock(view);

  function notifyDocument(panel) {
    panel.dispatchEvent(new Event('breeze-note-document-changed'));
  }

  function isOpen(id) {
    const entry = transfers.get(id);
    return Boolean(entry?.floated && entry.mode === currentMode && entry.panel.open && !entry.child.closed &&
      !entry.child.document.hidden);
  }

  function wakeDrawing() {
    if (!pendingDraw || closed) return;
    const next = document.hidden
      ? [...transfers.values()].find(entry => isOpen(entry.panel.id))?.child
      : view;
    if (frameView === next && frame != null) return;
    if (frame != null && frameView && !frameView.closed) frameView.cancelAnimationFrame(frame);
    frame = null;
    frameView = next;
    if (next) frame = next.requestAnimationFrame(() => {
      frame = null;
      const draw = pendingDraw;
      pendingDraw = null;
      draw?.();
    });
  }
  document.addEventListener('visibilitychange', wakeDrawing);

  function gripFor(summary, label) {
    const grip = document.createElement('button');
    grip.className = 'floating-note-grip';
    grip.type = 'button';
    grip.setAttribute('aria-label', label);
    grip.title = label;
    grip.addEventListener('click', event => {
      event.preventDefault();
      event.stopPropagation();
    });
    summary.append(grip);
    return grip;
  }

  function visibleTarget(element) {
    if (!element?.isConnected) return;
    const box = element.getBoundingClientRect();
    const x = Math.max(0, box.left), y = Math.max(0, box.top);
    const width = Math.min(view.innerWidth, box.right) - x, height = Math.min(view.innerHeight, box.bottom) - y;
    if (width > 0 && height > 0) return {x, y, width, height};
  }

  function snapshotScroll(panel) {
    return [...panel.querySelectorAll('*')].filter(node => node.scrollLeft || node.scrollTop)
      .map(node => [node, node.scrollLeft, node.scrollTop]);
  }

  function restoreScroll(entries) {
    for (const [node, left, top] of entries ?? []) {
      if (node.isConnected) node.scrollTo(left, top);
    }
  }

  function createEntry(panel) {
    const token = crypto.randomUUID();
    const url = new URL('/floating-note/', view.location.href);
    url.searchParams.set('panel', panel.id);
    url.searchParams.set('key', token);
    const child = view.open(url.href, `floating-note-${token}`);
    if (!child) throw new Error('无法创建悬浮便签');
    let resolve;
    const ready = new Promise(set => { resolve = set; });
    const entry = {panel, token, child, ready, resolve, mode:currentMode};
    entry.timeout = view.setTimeout(() => {
      entry.resolve(false);
      if (transfers.get(panel.id) === entry && !entry.floated) {
        transfers.delete(panel.id);
        report(new Error('独立便签未在预期时间内完成加载'));
        void call('dispose', entry).catch(report);
      }
    }, 5500);
    transfers.set(panel.id, entry);
    return entry;
  }

  function previewMarkup(entry) {
    const preview = document.createElement('details');
    preview.className = entry.panel.className;
    const summary = entry.panel.querySelector(':scope > summary').cloneNode(true);
    summary.querySelector('.floating-note-grip')?.remove();
    summary.removeAttribute('id');
    summary.querySelectorAll('[id]').forEach(node => node.removeAttribute('id'));
    preview.append(summary);
    return preview;
  }

  function measure(entry) {
    if (!entry.floated || entry.mode !== currentMode || entry.child.closed) return;
    const height = entry.panel.open
      ? Math.ceil(entry.summary.getBoundingClientRect().height + entry.content.scrollHeight + 2)
      : 51;
    const key = `${entry.panel.open}/${height}`;
    if (entry.layout === key) return;
    entry.layout = key;
    void call('layout', entry, {open:entry.panel.open, height}).catch(report);
  }

  function requestMeasure(entry) {
    if (entry.paint != null || entry.child.closed) return;
    entry.paint = entry.child.requestAnimationFrame(() => {
      entry.paint = null;
      measure(entry);
    });
  }

  function addResizeEdges(entry, options) {
    const {child, root} = entry;
    for (const edge of ['n','ne','e','se','s','sw','w','nw']) {
      const handle = child.document.createElement('span');
      handle.className = 'floating-note-resize';
      handle.dataset.edge = edge;
      handle.setAttribute('aria-hidden','true');
      root.append(handle);
      handle.addEventListener('pointerdown', event => {
        if (event.button !== 0 || !event.isPrimary || gesture) return;
        event.preventDefault();
        try { handle.setPointerCapture(event.pointerId); }
        catch (error) { report(error); return; }
        const drag = new AbortController();
        const listeners = {signal:drag.signal};
        const start = call('resize-start',entry,{edge});
        const finish = async cancelled => {
          if (drag.signal.aborted) return;
          drag.abort();
          if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
          try {
            if (await start) await call(cancelled ? 'resize-cancel' : 'resize-end',entry);
          } catch (error) { report(error); }
        };
        void start.then(started => { if (!started) void finish(true); }, () => void finish(true));
        handle.addEventListener('pointerup', up => {
          if (up.pointerId === event.pointerId) void finish(false);
        },listeners);
        handle.addEventListener('pointercancel', () => void finish(true),listeners);
        handle.addEventListener('lostpointercapture', () => void finish(true),listeners);
        child.addEventListener('blur', () => void finish(true),listeners);
        child.addEventListener('keydown', key => {
          if (key.key !== 'Escape') return;
          key.preventDefault();
          key.stopImmediatePropagation();
          void finish(true);
        },{...listeners,capture:true});
        const abort = () => { void finish(true); };
        options.signal.addEventListener('abort',abort,{once:true,signal:drag.signal});
      },options);
    }
  }

  function mount(entry) {
    const {panel, root, child} = entry;
    entry.dockOpen = panel.open;
    entry.scroll = snapshotScroll(panel);
    entry.summary = panel.querySelector(':scope > summary');
    entry.placeholder = previewMarkup(entry);
    const placeholderHeading = entry.placeholder.firstElementChild;
    const placeholderGrip = gripFor(placeholderHeading, '定位悬浮便签');
    const locate = event => {
      event.preventDefault();
      void call('locate', entry).catch(report);
    };
    placeholderGrip.addEventListener('click', locate);
    placeholderHeading.addEventListener('click', locate);
    panel.before(entry.placeholder);
    panel.open = false;
    entry.content = document.createElement('div');
    entry.content.className = 'floating-note-content';
    entry.viewport = document.createElement('div');
    entry.viewport.className = 'floating-note-viewport';
    for (const item of [...panel.childNodes]) {
      if (item !== entry.summary) entry.content.append(item);
    }
    entry.viewport.append(entry.content);
    panel.append(entry.viewport);
    entry.floated = true;
    root.replaceChildren(panel);
    notifyDocument(panel);
    entry.floatingEvents = new AbortController();
    const options = {signal:entry.floatingEvents.signal};
    panels.get(panel.id)?.grip.addEventListener('dblclick', event => {
      if (event.button !== 0 || gesture) return;
      event.preventDefault();
      event.stopPropagation();
      dock(entry, {focus:true});
    }, options);
    addResizeEdges(entry,options);
    child.document.addEventListener('visibilitychange', wakeDrawing, options);
    root.addEventListener('click', event => onAction?.(event, panel.id), options);
    child.addEventListener('pagehide', () => dock(entry), options);
    panel.addEventListener('toggle', () => {
      requestMeasure(entry);
      wakeDrawing();
      if (panel.open && entry.scroll) {
        const remembered = entry.scroll;
        entry.scroll = null;
        child.requestAnimationFrame(() => restoreScroll(remembered));
      } else if (!panel.open) entry.scroll = snapshotScroll(panel);
    }, options);
    entry.observer = new child.ResizeObserver(() => requestMeasure(entry));
    entry.observer.observe(entry.content);
    entry.titleObserver = new child.MutationObserver(() => {
      const title = entry.summary.querySelector('strong');
      const target = entry.placeholder.querySelector('summary > strong');
      if (title && target && target.textContent !== title.textContent) target.textContent = title.textContent;
    });
    entry.titleObserver.observe(entry.summary, {subtree:true, childList:true, characterData:true});
    root.dataset.preview = 'false';
  }

  function dock(entry, {notify = true, focus = false} = {}) {
    if (transfers.get(entry.panel.id) !== entry) return;
    if (gesture?.entry === entry) forgetGesture();
    transfers.delete(entry.panel.id);
    view.clearTimeout(entry.timeout);
    entry.resolve(false);
    if (entry.floated) {
      const scroll = entry.panel.open ? snapshotScroll(entry.panel) : entry.scroll;
      entry.floatingEvents?.abort();
      entry.observer?.disconnect();
      entry.titleObserver?.disconnect();
      if (entry.paint != null && !entry.child.closed) entry.child.cancelAnimationFrame(entry.paint);
      entry.viewport.replaceWith(...entry.content.childNodes);
      entry.placeholder.replaceWith(entry.panel);
      entry.panel.open = entry.dockOpen;
      entry.floated = false;
      notifyDocument(entry.panel);
      if (!closed) {
        try { onReturn?.(); }
        catch (error) { report(error); }
      }
      restoreScroll(scroll);
      if (focus) {
        void call('focus-workbench').then(() => panels.get(entry.panel.id)?.grip.focus({preventScroll:true}), report);
      }
    }
    wakeDrawing();
    if (notify) void call('dispose', entry).catch(report);
  }

  async function commit(entry, keyboard = false) {
    if (!await entry.ready || transfers.get(entry.panel.id) !== entry || currentMode !== entry.mode) {
      dock(entry);
      return;
    }
    try {
      mount(entry);
      if (!await call('commit', entry, {focus:keyboard})) {
        dock(entry);
        return;
      }
      view.clearTimeout(entry.timeout);
      if (keyboard) panels.get(entry.panel.id)?.grip.focus({preventScroll:true});
    } catch (error) {
      dock(entry);
      report(error);
    }
  }

  function begin(event, panel, grip) {
    if (event.button !== 0 || !event.isPrimary || gesture) return;
    const listeners = new AbortController();
    const active = {id:crypto.randomUUID(), panel, grip, pointer:event.pointerId, x:event.screenX, y:event.screenY,
      listeners, entry:transfers.get(panel.id)};
    if (active.entry && !active.entry.floated) return;
    gesture = active;
    try { grip.setPointerCapture(active.pointer); }
    catch (error) { forgetGesture(); report(error); return; }
    const options = {signal:listeners.signal};
    grip.addEventListener('pointermove', move => {
      if (move.pointerId !== active.pointer || active.started ||
          Math.hypot(move.screenX - active.x, move.screenY - active.y) < dragThreshold) return;
      try {
        active.entry ??= createEntry(panel);
        const summary = grip.parentElement.getBoundingClientRect();
        const target = active.entry.floated ? dockZone.prepare(() => {
          if (gesture !== active) return;
          const next = dockZone.rectangle();
          const geometry = JSON.stringify(next);
          if (geometry === active.geometry) return;
          active.geometry = geometry;
          void call('dock-target', active.entry, {gestureId:active.id, target:next}).catch(report);
        }) : undefined;
        active.geometry = JSON.stringify(target);
        active.started = call('start', active.entry, {
          gestureId:active.id,
          x:event.clientX - summary.left + 13,
          y:event.clientY - summary.top,
          target,
        });
        // A quick release still waits for the start reply in finish().
        const resetPending = () => {
          if (gesture !== active) return;
          forgetGesture();
          if (!active.entry.floated) dock(active.entry);
        };
        void active.started.then(started => { if (!started) resetPending(); }, error => {
          if (gesture !== active) return;
          resetPending();
          report(error);
        });
      } catch (error) {
        forgetGesture();
        if (active.entry && !active.entry.floated) dock(active.entry);
        report(error);
      }
    }, options);
    const finish = async cancelled => {
      if (gesture !== active) return;
      const target = cancelled ? undefined : dockZone.rectangle();
      forgetGesture();
      if (!active.started) return;
      const {entry} = active;
      try {
        if (!await active.started) { if (!entry.floated) dock(entry); return; }
        const result = await call(cancelled ? 'cancel' : 'drop', entry, {gestureId:active.id, target});
        if (result === 'float') await commit(entry);
        else if (result === 'dock') dock(entry);
        else if (!entry.floated) dock(entry);
      } catch (error) {
        if (!entry.floated || entry.child.closed) dock(entry);
        report(error);
      }
    };
    grip.addEventListener('pointerup', end => { if (end.pointerId === active.pointer) void finish(false); }, options);
    grip.addEventListener('pointercancel', () => void finish(true), options);
    grip.addEventListener('lostpointercapture', () => void finish(true), options);
    const win = grip.ownerDocument.defaultView;
    win.addEventListener('blur', () => void finish(true), options);
    win.addEventListener('keydown', key => {
      if (key.key !== 'Escape') return;
      key.preventDefault();
      key.stopImmediatePropagation();
      void finish(true);
    }, {...options, capture:true});
  }

  for (const panel of document.querySelectorAll('details.index-note[id]')) {
    if (panel.parentElement?.closest('details.index-note') ||
        !/^(overview|roguelike|garrison)-[a-z][a-z0-9-]{1,47}$/.test(panel.id)) continue;
    const {id} = panel;
    const summary = panel?.querySelector(':scope > summary');
    if (!summary) continue;
    const grip = gripFor(summary, '拖动签头拉出或放回便签');
    panels.set(id, {panel, grip});
    grip.addEventListener('pointerdown', event => begin(event, panel, grip));
    grip.addEventListener('keydown', async event => {
      if (!['Enter',' '].includes(event.key) || event.repeat || gesture) return;
      event.preventDefault();
      event.stopPropagation();
      let entry = transfers.get(id);
      if (entry?.floated) { dock(entry, {focus:true}); return; }
      if (entry) return;
      try {
        entry = createEntry(panel);
        if (await call('keyboard-float', entry, {target:visibleTarget(summary)})) await commit(entry, true);
        else dock(entry);
      } catch (error) {
        if (entry) dock(entry);
        report(error);
      }
    });
    grip.addEventListener('contextmenu', event => {
      event.preventDefault();
      const entry = transfers.get(id);
      if (entry?.floated) void call('menu', entry).catch(report);
    });
  }

  view.addEventListener('message', event => {
    if (event.origin !== view.location.origin || event.data?.kind !== 'breeze-floating-note-ready') return;
    const entry = [...transfers.values()].find(candidate => candidate.token === event.data.key && candidate.child === event.source);
    if (!entry || entry.root) return;
    try {
      const root = entry.child.document.getElementById('floating-note-root');
      if (!root) throw new Error('独立便签缺少页面容器');
      root.dataset.preview = 'true';
      root.dataset.noteMode = entry.mode;
      root.id = 'page-' + entry.mode;
      entry.root = root;
      root.append(previewMarkup(entry));
      void call('prepare', entry).then(result => entry.resolve(result === true), error => {
        entry.resolve(false);
        report(error);
      });
    } catch (error) {
      dock(entry);
      report(error);
    }
  });
  const unsubscribe = desktop.onFloatingNoteState(({id, token, state, gestureId, phase, pulse, focus}) => {
    const entry = transfers.get(id);
    if (!entry || entry.token !== token) return;
    if (state === 'dock-target' && gesture?.entry === entry && gesture.id === gestureId) {
      dockZone.update(phase, pulse);
    }
    if (state === 'return' || state === 'closed') dock(entry, {notify:state !== 'closed', focus});
  });
  view.addEventListener('pagehide', () => {
    closed = true;
    document.removeEventListener('visibilitychange', wakeDrawing);
    if (frame != null && frameView && !frameView.closed) frameView.cancelAnimationFrame(frame);
    forgetGesture();
    unsubscribe();
    for (const entry of transfers.values()) dock(entry);
  }, {once:true});

  return {
    find,
    isOpen,
    schedule(draw) { pendingDraw = draw; wakeDrawing(); },
    setMode(mode) {
      if (mode === currentMode) return;
      currentMode = mode;
      forgetGesture();
      if (mode === 'overview' || mode === 'roguelike') {
        for (const entry of transfers.values()) {
          if (entry.floated && entry.panel.id.startsWith('overview-')) {
            entry.mode = mode;
            entry.root.id = 'page-' + mode;
            entry.root.dataset.noteMode = mode;
          }
        }
      }
      wakeDrawing();
      void call('mode', null, {mode}).catch(report);
    },
    focusWorkbench() { if (!document.hasFocus()) void call('focus-workbench').catch(report); },
  };
}
