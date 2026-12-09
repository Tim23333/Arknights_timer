const maximum = 96 * 1024 * 1024 / 4;
const maps = new Map();
const waiting = new Set();
let pixels = 0;

export function createCanvasBudget(reclaim,wake) {
  const owner = {pixels:0,reclaim};
  function set(next) {
    pixels += next - owner.pixels;
    owner.pixels = next;
    if (next) maps.set(owner,owner);
    else maps.delete(owner);
  }
  function release() {
    waiting.delete(wake);
    const released = owner.pixels > 0;
    set(0);
    if (released) for (const notify of waiting) notify();
  }
  return {
    available(requested) {
      if (pixels - owner.pixels + requested > maximum) {
        for (const other of maps.keys()) {
          if (other !== owner) other.reclaim();
          if (pixels - owner.pixels + requested <= maximum) break;
        }
      }
      const allowed = Math.min(requested,maximum - pixels + owner.pixels);
      if (allowed === requested) waiting.delete(wake);
      else waiting.add(wake);
      return allowed;
    },
    commit(next) {
      const freed = next < owner.pixels;
      set(next);
      if (freed) for (const notify of waiting) if (notify !== wake) notify();
    },
    release,
  };
}

export function canvasBudgetUsage() {return {pixels,maximum,maps:maps.size};}
