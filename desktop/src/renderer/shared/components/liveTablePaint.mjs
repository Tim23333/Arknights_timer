// Bound DOM work while the input is busy. Sampling and evidence are owned by
// the caller and run before an update is queued here.
export function createLiveTablePaint({now = () => performance.now(), schedule = setTimeout, cancel = clearTimeout,
  normalInterval = 42, interactionInterval = 125, scrollGrace = 120} = {}) {
  const pending = new Map();
  const lastPaint = new Map();
  let pointer = null;
  let dragging = false;
  let scrollUntil = 0;
  let timer = null;
  let wakeAt;

  const interval = time => pointer !== null || dragging || time < scrollUntil ? interactionInterval : normalInterval;
  const due = (id, time) => (lastPaint.get(id) ?? -Infinity) + interval(time);

  function clearTimer() {
    if (timer !== null) cancel(timer);
    timer = null;
  }

  function arm() {
    if (!pending.size) { clearTimer(); return; }
    const time = now();
    let earliest = Infinity;
    for (const id of pending.keys()) earliest = Math.min(earliest,due(id,time));
    // When scrolling becomes idle, a shorter interval may already be due.
    if (pointer === null && !dragging && time < scrollUntil) earliest = Math.min(earliest,scrollUntil);
    const target = Math.max(time,earliest);
    if (timer !== null && wakeAt <= target) return;
    clearTimer();
    wakeAt = target;
    timer = schedule(flush,Math.ceil(target-time));
  }

  function paint(id, draw, time) {
    pending.delete(id);
    lastPaint.set(id,time);
    draw();
  }

  function flush() {
    timer = null;
    const time = now();
    for (const [id,draw] of pending) if (due(id,time) <= time) paint(id,draw,time);
    arm();
  }

  return {
    submit(id, draw, immediate = false) {
      if (immediate) paint(id,draw,now());
      else pending.set(id,draw);
      arm();
    },
    pointerDown(event) {
      if (event.isPrimary && event.button === 0) {pointer = event.pointerId;arm();}
    },
    pointerUp(event) {
      if (pointer === event.pointerId) {pointer = null;arm();}
    },
    dragStart() { dragging=true;arm(); },
    dragEnd() { dragging=false;pointer=null;arm(); },
    scroll() { scrollUntil=now()+scrollGrace;arm(); },
    release() { pointer=null;dragging=false;scrollUntil=0;arm(); },
    close() { pending.clear();lastPaint.clear();clearTimer(); },
  };
}
