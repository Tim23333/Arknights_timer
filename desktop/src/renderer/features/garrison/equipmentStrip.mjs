const visibleSlots = 2;

export function createEquipmentStrip(doc, items, {fitCell = false} = {}) {
  const strip = doc.createElement('span');
  strip.className = 'garrison-equipment-strip';
  strip.classList.toggle('garrison-equipment-strip-cell', fitCell);
  strip.setAttribute('role', 'group');
  strip.setAttribute('aria-label', items.length ? '已穿戴装备' : '未装备');
  if (!items.length) {
    for (let slot = 0; slot < visibleSlots; slot += 1) {
      const tile = doc.createElement('span');
      tile.className = 'garrison-equipment-tile garrison-equipment-tile-empty';
      tile.setAttribute('aria-hidden', 'true');
      strip.append(tile);
    }
    return strip;
  }
  for (const {name, src} of items) {
    const tile = doc.createElement('span');
    tile.className = 'garrison-equipment-tile';
    tile.title = name;
    tile.setAttribute('role', 'img');
    tile.setAttribute('aria-label', name);
    if (src) {
      const image = doc.createElement('img');
      image.alt = '';
      image.draggable = false;
      image.addEventListener('error', () => image.remove(), {once:true});
      image.src = src;
      tile.append(image);
    }
    strip.append(tile);
  }
  if (!fitCell && items.length > visibleSlots) strip.tabIndex = 0;
  strip.addEventListener('wheel', event => {
    if (event.ctrlKey || event.shiftKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
    const limit = strip.scrollWidth - strip.clientWidth;
    if (limit <= 0) return;
    const [first, second] = strip.children;
    const step = second ? second.offsetLeft - first.offsetLeft : first.offsetWidth;
    const next = Math.min(limit, Math.max(0, strip.scrollLeft + Math.sign(event.deltaY) * step));
    if (next === strip.scrollLeft) return;
    event.preventDefault();
    strip.scrollLeft = next;
  }, {passive:false});
  return strip;
}

export function renderEquipmentCell(cell, {items, session}) {
  const key = JSON.stringify([session, items]);
  if (cell.firstElementChild?.dataset.equipmentKey === key) return;
  const strip = createEquipmentStrip(cell.ownerDocument, items, {fitCell:true});
  strip.dataset.equipmentKey = key;
  cell.replaceChildren(strip);
}
