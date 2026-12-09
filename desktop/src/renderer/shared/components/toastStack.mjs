import {EVENT_SCOPE as TOAST_MODE, validEventScope} from '../data/eventScope.mjs';
export {TOAST_MODE};
// Keep the paper and its message stationary until the fade has finished.
const limit = 5;
const motion = {
  open: 343, add: 214, dismiss: 171, close: 229, move: 229, reduced: 114,
  enterEase: 'cubic-bezier(.16,1,.3,1)', exitEase: 'linear',
};
const pose = (y, opacity) => ({transform:`translateY(${y}px)`, opacity});

function currentPose(node) {
  const style = getComputedStyle(node);
  return {transform:style.transform, opacity:style.opacity};
}

function createNote(doc, options, dismiss) {
  const slot = doc.createElement('div');
  slot.className = 'toast-slot';
  const item = doc.createElement('article');
  const copy = doc.createElement('div');
  const heading = doc.createElement('strong');
  const text = doc.createElement('p');
  copy.append(text);
  const close = doc.createElement('button');
  close.type = 'button';
  close.textContent = '×';
  close.setAttribute('aria-label', '关闭提示');
  item.append(copy, close);
  slot.append(item);

  let remaining, started, timer = null;
  let hovered = false, focused = false, stopped = false;
  function stop() {
    if (timer === null) return;
    clearTimeout(timer);
    remaining -= performance.now() - started;
    timer = null;
  }
  function update({message, level = 'info', title, duration}) {
    stop();
    remaining = duration;
    stopped = false;
    item.className = 'toast ' + level;
    item.setAttribute('role', level === 'error' ? 'alert' : 'status');
    if (title) {
      heading.textContent = title;
      if (!heading.parentNode) copy.prepend(heading);
    } else heading.remove();
    text.textContent = message;
    syncTimer();
  }
  function syncTimer() {
    if (stopped || hovered || focused) return stop();
    if (timer !== null) return;
    started = performance.now();
    timer = setTimeout(() => dismiss(note), Math.max(0, remaining));
  }
  item.onpointerenter = () => { hovered = true; syncTimer(); };
  item.onpointerleave = () => { hovered = false; syncTimer(); };
  item.addEventListener('focusin', () => { focused = true; syncTimer(); });
  item.addEventListener('focusout', event => { focused = item.contains(event.relatedTarget); syncTimer(); });
  close.onclick = () => dismiss(note);
  const note = {key:options.key, slot, item, update, expired:() => timer !== null && performance.now() - started >= remaining,
    stop() { stopped = true; stop(); }};
  update(options);
  return note;
}

/**
 * Show notices for the active feature and global notices.
 * Each notice declares one scope. Omitted scopes are global.
 */
export function createToastStack(stack, mode = TOAST_MODE.GLOBAL) {
  if (!validEventScope(mode)) mode = TOAST_MODE.GLOBAL;
  const list = stack.querySelector('.toast-list');
  const reduced = stack.ownerDocument.defaultView.matchMedia('(prefers-reduced-motion: reduce)');
  const active = new Set(), mounted = new Set();
  let frame = 0, shell, closing = false;

  const visibleInMode = scope => scope == null || scope === TOAST_MODE.GLOBAL || scope === mode;

  function schedule() {
    if (!frame) frame = requestAnimationFrame(render);
  }

  function animate(node, from, to, duration, easing) {
    const frames = reduced.matches ? [{opacity:from.opacity}, {opacity:to.opacity}] : [from, to];
    return node.animate(frames, {duration:reduced.matches ? motion.reduced : duration, easing, fill:'both'});
  }

  function animateShell(hide, first = false) {
    const start = first ? pose(-10, 0) : currentPose(stack);
    shell?.cancel();
    closing = hide;
    if (hide) {
      for (const note of mounted) {
        note.itemMotion?.pause();
        note.collapse?.pause();
      }
    }
    const animation = animate(stack, start, hide ? {...start, opacity:0} : pose(0, 1),
      hide ? motion.close : motion.open, hide ? motion.exitEase : motion.enterEase);
    shell = animation;
    animation.onfinish = () => {
      if (shell !== animation) return;
      // A new notification can arrive before the queued render runs.
      if (hide && active.size) { schedule(); return; }
      if (hide) for (const note of mounted) remove(note);
      closing = false;
      shell = null;
      animation.cancel();
    };
  }

  function remove(note) {
    note.slot.remove();
    note.itemMotion?.cancel();
    note.collapse?.cancel();
    mounted.delete(note);
  }

  function dismiss(note) {
    if (!active.delete(note)) return;
    note.stop();
    note.slot.inert = true;
    schedule();
  }

  function withdraw(note) {
    dismiss(note);
    if (mounted.has(note)) remove(note);
  }

  function enter(note) {
    const animation = animate(note.item, pose(-4, 0), pose(0, 1), motion.add, motion.enterEase);
    note.itemMotion = animation;
    animation.onfinish = () => {
      animation.cancel();
      if (note.itemMotion === animation) note.itemMotion = null;
    };
  }

  function exit(note, start) {
    note.itemMotion?.cancel();
    note.itemMotion = animate(note.item, start, {...start, opacity:0}, motion.dismiss, motion.exitEase);
    note.leaving = true;
    note.itemMotion.onfinish = () => {
      if (!mounted.has(note) || closing) return;
      // Only the now-invisible slot collapses. The shared paper edge and the
      // remaining messages follow the same layout all the way to zero height.
      if (reduced.matches) {
        remove(note);
        schedule();
        return;
      }
      note.collapse = note.slot.animate([{height:getComputedStyle(note.slot).height}, {height:'0px'}],
        {duration:motion.move, easing:motion.exitEase, fill:'both'});
      note.collapse.onfinish = () => { remove(note); schedule(); };
    };
  }

  function render() {
    frame = 0;
    // Chromium can defer both timers and paints while the window is minimized.
    // Drop expired queued messages before they can be presented on return.
    for (const note of active) if (note.expired()) dismiss(note);
    if (!active.size) {
      if (mounted.size && !closing) animateShell(true);
      return;
    }
    const first = !mounted.size;
    const returning = closing;
    if (first || returning) animateShell(false, first);

    if (returning) for (const note of mounted) if (!active.has(note)) remove(note);
    for (const note of active) {
      if (mounted.size >= limit) break;
      if (mounted.has(note)) continue;
      mounted.add(note);
      list.append(note.slot);
      if (!first || mounted.size > 1) enter(note);
    }
    for (const note of mounted) {
      if (!active.has(note) && !note.leaving) exit(note, currentPose(note.item));
    }
  }

  reduced.addEventListener('change', () => {
    if (reduced.matches) {
      shell?.finish();
      for (const note of mounted) {
        note.collapse?.finish();
        note.itemMotion?.finish();
      }
    }
    schedule();
  });
  function show(options) {
    const current = options.key && [...active, ...mounted].find(note => note.key === options.key);
    const scope = options.scope ?? (options.modes?.length === 1 ? options.modes[0] : undefined);
    if ((options.modes?.length > 1 && options.scope == null) || !visibleInMode(scope)) {
      if (current) withdraw(current);
      return;
    }
    if (current && active.has(current)) {
      current.scope = scope;
      current.update(options);
      return;
    }
    const note = current || createNote(stack.ownerDocument, options, dismiss);
    note.scope = scope;
    if (current) {
      // The old card may still be fading or collapsing. Reuse its slot and
      // detach its old completion handlers before they can remove the new state.
      for (const animation of [note.itemMotion, note.collapse]) {
        if (!animation) continue;
        animation.onfinish = null;
        animation.cancel();
      }
      note.itemMotion = note.collapse = null;
      note.leaving = false;
      note.slot.inert = false;
      note.update(options);
    }
    active.add(note);
    if (active.size > limit) dismiss(active.values().next().value);
    if (!frame && !mounted.size && !stack.ownerDocument.hidden) render();
    else schedule();
  }
  show.dismissKeys = matches => {
    for (const note of active) if (note.key && matches(note.key)) dismiss(note);
  };
  show.setMode = current => {
    if (!validEventScope(current)) current = TOAST_MODE.GLOBAL;
    if (mode === current) return;
    mode = current;
    // Remove incompatible cards before their next paint, including cards held by focus.
    for (const note of new Set([...active, ...mounted])) {
      if (!visibleInMode(note.scope)) withdraw(note);
    }
  };
  return show;
}
