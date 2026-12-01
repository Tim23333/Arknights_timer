// The established editor motion is owned by the plugin, including its closing timer.
export function bindDialogMotion(layer, panel, show, hide, lifetime) {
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
    layer.dataset.state = 'closing';
    const timeout = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 140 : 150;
    lifetime.setTimeout(() => {
      if (closing !== generation) return;
      hide();
      layer.dataset.state = 'closed';
    }, timeout);
    return true;
  }
  return {open, close};
}
