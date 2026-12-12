export function createClockReadout() {
  const element = document.createElement('div');
  element.className = 'dshwv-timeline-clock';
  element.innerHTML = '<small class="dshwv-trowtx dshwv-rgb dshwv-rgb-candy">游戏未链接</small><span class="clock-caption">游戏时钟</span><div class="clock-value"><strong aria-label="游戏时钟"></strong></div><div class="clock-frame">逻辑帧 <b></b></div>';
  const source = element.querySelector('small');
  const time = element.querySelector('strong');
  const frame = element.querySelector('b');
  return {
    element,
    update(sample) {
      if (source.textContent !== sample.source) source.textContent = sample.source;
      if (time.textContent !== sample.time) time.textContent = sample.time;
      if (frame.textContent !== sample.frame) frame.textContent = sample.frame;
    },
  };
}

const preferenceKey = 'timeline.pet.floatingClock';
const defaultWidth = 220;
const minWidth = 170;
const maxWidth = 520;

// Hit-test the visible oval, including its curved sections between the four sides.
function resizeEdge(event, box) {
  const rx = box.width / 2, ry = box.height / 2;
  const x = event.clientX - box.left - rx, y = event.clientY - box.top - ry;
  const rim = event.pointerType === 'touch' ? 18 : 10;
  if (Math.hypot(x / Math.max(1, rx - rim), y / Math.max(1, ry - rim)) < 1) return null;
  const angle = Math.atan2(y / ry, x / rx);
  const axis = (Math.round(angle / (Math.PI / 4)) + 8) % 4;
  return {ux: Math.cos(angle), uy: Math.sin(angle), cursor: ['ew-resize', 'nwse-resize', 'ns-resize', 'nesw-resize'][axis]};
}

export function mountFloatingClock(toggle, onShow, {host, lifetime}) {
  const {preference} = host;
  const readout = createClockReadout();
  const bubble = document.createElement('div');
  bubble.className = 'pet-floating-clock';
  bubble.id = 'pet-floating-clock';
  bubble.tabIndex = 0;
  bubble.setAttribute('role', 'group');
  bubble.setAttribute('aria-label', '独立时钟');
  bubble.title = '拖动中间移动，拖动边缘缩放。键盘可用方向键移动，加减键缩放。';
  bubble.setAttribute('aria-description', bubble.title);
  toggle.setAttribute('aria-controls', bubble.id);
  const saved = preference(() => JSON.parse(localStorage.getItem(preferenceKey)), null);
  let position = Number.isFinite(saved?.x) && Number.isFinite(saved?.y) ? {x: saved.x, y: saved.y} : null;
  let width = Number.isFinite(saved?.width) ? Math.max(minWidth, Math.min(maxWidth, saved.width)) : defaultWidth;
  bubble.style.setProperty('--clock-width', width + 'px');
  toggle.checked = saved?.enabled !== false;
  bubble.hidden = !toggle.checked;
  bubble.append(readout.element);
  lifetime.own(bubble);
  document.body.append(bubble);

  function persist() {
    preference(() => localStorage.setItem(preferenceKey, JSON.stringify({enabled: toggle.checked, width, ...position})));
  }
  function place(x, y) {
    const maxX = document.documentElement.clientWidth - bubble.offsetWidth;
    const maxY = document.documentElement.clientHeight - bubble.offsetHeight;
    position = {
      x: Math.max(0, Math.min(x ?? maxX - 16, maxX)),
      y: Math.max(0, Math.min(y ?? 80, maxY)),
    };
    bubble.style.left = position.x + 'px';
    bubble.style.top = position.y + 'px';
  }
  function fit() {
    if (!bubble.hidden) place(position?.x, position?.y);
  }
  function resize(box, requestedWidth, anchorX, anchorY) {
    const viewportLimit = Math.min(document.documentElement.clientWidth, document.documentElement.clientHeight * box.width / box.height);
    width = Math.min(viewportLimit, maxWidth, Math.max(minWidth, requestedWidth));
    bubble.style.setProperty('--clock-width', width + 'px');
    place(box.left + (box.width - bubble.offsetWidth) * anchorX, box.top + (box.height - bubble.offsetHeight) * anchorY);
  }
  fit();
  lifetime.listen(window, 'resize', fit);
  toggle.addEventListener('change', () => {
    bubble.hidden = !toggle.checked;
    fit();
    persist();
    if (toggle.checked) onShow?.();
  });

  let drag;
  bubble.addEventListener('pointerdown', event => {
    if (drag || !event.isPrimary || event.button !== 0) return;
    const box = bubble.getBoundingClientRect();
    const edge = resizeEdge(event, box);
    drag = {id: event.pointerId, box, edge, x: event.clientX, y: event.clientY};
    bubble.style.cursor = edge?.cursor ?? 'grabbing';
    bubble.setPointerCapture(event.pointerId);
  });
  bubble.addEventListener('pointermove', event => {
    if (!drag) {
      bubble.style.cursor = resizeEdge(event, bubble.getBoundingClientRect())?.cursor ?? 'grab';
      return;
    }
    if (drag.id !== event.pointerId) return;
    const {box, edge} = drag;
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (!edge) {
      place(box.left + dx, box.top + dy);
      return;
    }
    // Project the drag onto the oval's diameter, keeping the opposite rim anchored.
    const vx = edge.ux * box.width, vy = edge.uy * box.height;
    const scale = 1 + (dx * vx + dy * vy) / (vx * vx + vy * vy);
    resize(box, box.width * scale, (1 - edge.ux) / 2, (1 - edge.uy) / 2);
  });
  bubble.addEventListener('lostpointercapture', () => {
    drag = null;
    bubble.style.removeProperty('cursor');
    persist();
  });
  const arrows = {ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0]};
  bubble.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const delta = arrows[event.key];
    if (event.key === '+' || event.key === '=' || event.key === '-') {
      const box = bubble.getBoundingClientRect();
      resize(box, box.width + (event.key === '-' ? -12 : 12), .5, .5);
    } else if (delta) {
      place(position.x + delta[0] * 8, position.y + delta[1] * 8);
    } else return;
    event.preventDefault();
    persist();
  });
  return {visible: () => !bubble.hidden, update: sample => { if (!bubble.hidden) readout.update(sample); }, destroy:() => bubble.remove()};
}
