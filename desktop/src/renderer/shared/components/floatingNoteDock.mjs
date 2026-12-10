const svgNamespace = 'http://www.w3.org/2000/svg';
const arrowDuration = 180;
const letterDelay = 30;

function dockGraphic(document, className, viewBox, paths) {
  const svg = document.createElementNS(svgNamespace, 'svg');
  svg.setAttribute('class', className);
  svg.setAttribute('viewBox', viewBox);
  for (const data of paths) {
    const path = document.createElementNS(svgNamespace, 'path');
    path.setAttribute('d', data);
    svg.append(path);
  }
  return svg;
}

/** Keep the visual card's geometry and the native drop target aligned. */
export function createFloatingNoteDock(view) {
  const {document} = view;
  const overlay = document.createElement('div');
  overlay.className = 'floating-note-dock';
  overlay.setAttribute('popover', 'manual');
  overlay.setAttribute('aria-hidden', 'true');
  const target = document.createElement('div');
  target.className = 'floating-note-dock-target';
  const light = document.createElement('span');
  light.className = 'floating-note-dock-light';
  const icon = dockGraphic(document, 'floating-note-dock-icon', '0 0 30 30', [
    'M11 5H4v20h7',
    'M24 5v3q0 7-7 7h-7m4-4-4 4 4 4',
  ]);
  const arrow = icon.lastElementChild;
  arrow.classList.add('floating-note-dock-arrow');
  const ornament = dockGraphic(document, 'floating-note-dock-ornament', '0 0 16 42', [
    'M8 2v4m0 30v4 M8 8l3 3-3 3-3-3Z M8 16l5 5-5 5-5-5Z M8 28l3 3-3 3-3-3Z',
  ]);
  const endOrnament = ornament.cloneNode(true);
  endOrnament.classList.add('floating-note-dock-ornament-end');
  const message = document.createElement('div');
  message.className = 'floating-note-dock-message';
  const label = document.createElement('span');
  label.className = 'floating-note-dock-label';
  const letters = Array.from('拖回此处关闭独立显示', character => {
    const letter = document.createElement('span');
    letter.textContent = character;
    label.append(letter);
    return letter;
  });
  message.append(icon, label);
  target.append(light, ornament, endOrnament, message);
  overlay.append(target);
  let sizeObserver;
  let animations = [];

  function stopAnimations() {
    for (const animation of animations) animation.cancel();
    animations = [];
  }

  function rectangle() {
    if (!overlay.isConnected) return;
    const {x, y, width, height} = target.getBoundingClientRect();
    const cut = Number.parseFloat(view.getComputedStyle(target).borderTopLeftRadius);
    if (width > 0 && height > 0) return {x, y, width, height, cut};
  }

  return {
    rectangle,
    prepare(onResize) {
      document.body.append(overlay);
      overlay.dataset.phase = 'hidden';
      overlay.showPopover();
      sizeObserver = new view.ResizeObserver(onResize);
      sizeObserver.observe(overlay);
      sizeObserver.observe(target);
      return rectangle();
    },
    update(phase, pulse) {
      if (!overlay.isConnected) return;
      overlay.dataset.phase = phase;
      if (phase !== 'armed') {
        stopAnimations();
        return;
      }
      if (!pulse || view.matchMedia('(prefers-reduced-motion: reduce)').matches ||
          view.matchMedia('(forced-colors: active)').matches) return;
      stopAnimations();
      const halo = light.animate([
        {opacity:0, offset:0, easing:'ease-in-out'},
        {opacity:.72, offset:.36, easing:'ease-in-out'},
        {opacity:0, offset:1},
      ], {duration:1100});
      const returnArrow = arrow.animate([
        {transform:'translateX(0)', easing:'ease-out'},
        {transform:'translateX(-3px)', offset:.56, easing:'ease-in-out'},
        {transform:'translateX(0)'},
      ], {duration:arrowDuration});
      const jumps = letters.map((letter, index) => letter.animate([
        {transform:'translateY(0)', easing:'ease-out'},
        {transform:'translateY(-2px)', offset:.42, easing:'ease-in'},
        {transform:'translateY(0)'},
      ], {duration:160, delay:arrowDuration + index * letterDelay}));
      animations = [halo, returnArrow, ...jumps];
    },
    clear() {
      sizeObserver?.disconnect();
      sizeObserver = undefined;
      stopAnimations();
      if (overlay.isConnected) {
        overlay.hidePopover();
        overlay.remove();
      }
    },
  };
}
