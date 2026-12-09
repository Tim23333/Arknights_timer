const pulseStates = ['live', 'held', 'error'];

/** A monitor table paints its lamp dots into three opacity layers. Cell values,
 * tooltips and state attributes still belong to the original table cells. */
export function createTableLamps(table) {
  const viewport = table.parentElement;
  const {ownerDocument: doc} = table;
  const view = doc.defaultView;
  const motion = view.matchMedia('(prefers-reduced-motion: no-preference)');
  const dots = new Map();
  const unplaced = new Set();
  const groups = new Map();
  let frame = null;
  const overlay = doc.createElement('div');
  overlay.className = 'table-lamp-overlay';
  overlay.setAttribute('aria-hidden', 'true');
  viewport.classList.add('table-lamp-viewport');
  viewport.prepend(overlay);

  for (const state of pulseStates) {
    const group = doc.createElement('div');
    group.className = 'table-lamp-group';
    group.dataset.attributeState = state;
    group.hidden = true;
    overlay.append(group);
    groups.set(state, group);
  }

  function place(onlyUnplaced = false) {
    if (!motion.matches || !(onlyUnplaced ? unplaced.size : dots.size)) return;
    const box = viewport.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const cells = [...(onlyUnplaced ? unplaced : dots.keys())];
    // Let Chromium resolve the same cell positioning as the original pseudo
    // element, including half-width borders and fractional zoom. A fixed table
    // needs one probe per row and column, with layout read after all insertions.
    const probes = new Map();
    const rows = new Map();
    const columns = new Map();
    function probe(cell) {
      let marker = probes.get(cell);
      if (!marker) {
        marker = doc.createElement('span');
        marker.className = 'table-lamp-probe';
        cell.append(marker);
        probes.set(cell, marker);
      }
      return marker;
    }
    for (const cell of cells) {
      if (!rows.has(cell.parentElement)) rows.set(cell.parentElement, probe(cell));
      if (!columns.has(cell.cellIndex)) columns.set(cell.cellIndex, probe(cell));
    }
    const origin = overlay.getBoundingClientRect();
    const xs = new Map(), ys = new Map();
    for (const [key, marker] of columns) xs.set(key, marker.getBoundingClientRect().left - origin.left);
    for (const [key, marker] of rows) ys.set(key, marker.getBoundingClientRect().top - origin.top);
    for (const marker of probes.values()) marker.remove();
    for (const cell of cells) {
      const dot = dots.get(cell);
      const x = xs.get(cell.cellIndex), y = ys.get(cell.parentElement);
      const left = `${x}px`, top = `${y}px`;
      if (dot.style.left !== left) dot.style.left = left;
      if (dot.style.top !== top) dot.style.top = top;
      if (dot.hidden) {
        dot.hidden = false;
        cell.setAttribute('data-layered-lamp', '');
        unplaced.delete(cell);
      }
    }
  }

  function schedule() {
    if (frame !== null || !motion.matches) return;
    frame = view.requestAnimationFrame(() => { frame = null; place(); });
  }

  function remove(cell) {
    const dot = dots.get(cell);
    if (!dot) return;
    const group = dot.parentElement;
    dot.remove();
    group.hidden = !group.childElementCount;
    cell.removeAttribute('data-layered-lamp');
    dots.delete(cell);
    unplaced.delete(cell);
  }

  function update(cell, state) {
    const target = groups.get(state);
    if (!target) { remove(cell); return; }
    let dot = dots.get(cell);
    const previous = dot?.parentElement;
    if (previous === target) return;
    if (!dot) {
      dot = doc.createElement('span');
      dot.className = 'table-lamp-dot';
      dot.hidden = true;
      dots.set(cell, dot);
      unplaced.add(cell);
    }
    target.append(dot);
    target.hidden = false;
    if (previous) previous.hidden = !previous.childElementCount;
  }

  const resize = new view.ResizeObserver(schedule);
  resize.observe(table);
  resize.observe(viewport);
  motion.addEventListener('change', schedule);
  return {
    update, remove, place,
    destroy() {
      resize.disconnect();
      motion.removeEventListener('change', schedule);
      if (frame !== null) view.cancelAnimationFrame(frame);
      for (const cell of dots.keys()) remove(cell);
      overlay.remove();
      viewport.classList.remove('table-lamp-viewport');
    },
  };
}
