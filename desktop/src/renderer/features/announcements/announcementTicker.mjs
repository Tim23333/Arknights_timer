const pixelsPerSecond = 52;
const repeatGap = 56;

export function createAnnouncementTicker(banner) {
  const doc = banner.ownerDocument;
  const view = doc.defaultView;
  const viewport = banner.querySelector('.announcement-ticker-viewport');
  const track = banner.querySelector('.announcement-ticker-track');
  const [text, repeat] = track.children;
  const motion = view.matchMedia('(prefers-reduced-motion: reduce), (forced-colors: active)');
  let message = '', animation, distance = 0;
  let hovered = false, visible = false;

  function updatePlayback() {
    const paused = hovered || !visible || doc.hidden || motion.matches;
    banner.toggleAttribute('data-motion-paused',paused);
    if (paused) animation?.pause();
    else animation?.play();
  }

  function measure() {
    if (!message || motion.matches) return;
    const width = text.getBoundingClientRect().width;
    if (!width || !viewport.clientWidth) return;
    const nextDistance = Math.ceil(Math.max(viewport.clientWidth,width + repeatGap));
    track.style.columnGap = (nextDistance - width) + 'px';
    if (distance !== nextDistance) {
      const duration = nextDistance / pixelsPerSecond * 1000;
      const time = Number(animation?.currentTime ?? 0);
      animation?.cancel();
      animation = track.animate({transform:['translateX(0)',`translateX(-${nextDistance}px)`]},
        {duration,iterations:Infinity,easing:'linear'});
      animation.currentTime = time % duration;
      distance = nextDistance;
    }
    updatePlayback();
  }

  function showMode() {
    banner.toggleAttribute('data-static',motion.matches);
    if (motion.matches) updatePlayback();
    else measure();
  }

  const resize = new view.ResizeObserver(measure);
  const intersection = new view.IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    updatePlayback();
  });
  viewport.addEventListener('pointerenter', event => {
    if (event.pointerType === 'touch') return;
    hovered = true;
    updatePlayback();
  });
  viewport.addEventListener('pointerleave', () => {
    hovered = false;
    updatePlayback();
  });
  doc.addEventListener('visibilitychange',updatePlayback);
  motion.addEventListener('change',showMode);
  view.addEventListener('pagehide', () => {
    resize.disconnect();
    intersection.disconnect();
    animation?.cancel();
    doc.removeEventListener('visibilitychange',updatePlayback);
    motion.removeEventListener('change',showMode);
  },{once:true});
  resize.observe(viewport);
  resize.observe(text);
  intersection.observe(banner);

  return next => {
    if (next === message) return;
    animation?.cancel();
    animation = undefined;
    distance = 0;
    message = next;
    if (!message) hovered = false;
    text.textContent = repeat.textContent = message;
    banner.hidden = !message;
    showMode();
  };
}
