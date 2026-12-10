// Build the rectangular track only when its dimensions change. During a lap the
// compositor moves pre-painted sprites; no per-frame JS or style variables.
const SPEED = 260;
const TAIL = 168;
const translate = (x, y) => `translate(${x}px, ${y}px)`;
const emissions = [
  {kind:'near', lag:19, drift:7, shift:.03}, {kind:'far', lag:44, drift:-10, shift:.13},
  {kind:'near', lag:31, drift:-6, shift:.22}, {kind:'streak', lag:37, drift:8, shift:.31},
  {kind:'far', lag:62, drift:11, shift:.39}, {kind:'near', lag:25, drift:8, shift:.48},
  {kind:'far', lag:52, drift:-9, shift:.56}, {kind:'near', lag:35, drift:-7, shift:.65},
  {kind:'streak', lag:48, drift:-8, shift:.73}, {kind:'far', lag:70, drift:10, shift:.81},
  {kind:'near', lag:21, drift:6, shift:.89}, {kind:'far', lag:56, drift:-11, shift:.97},
];

// Anchor each burst where the wake passed. Only transform and opacity change
// during playback; a particle never turns the corner after leaving the tail.
function emissionFrames(corners, distances, shots, lag, drift, shift, lifetime) {
  const lap = distances[4], frames = [];
  for (let shot = 0; shot < shots; shot++) {
    const d = (((shot - shift) / shots * lap - lag) % lap + lap) % lap;
    const side = distances.slice(1).findIndex(end => d < end);
    const along = d - distances[side];
    const [dx, dy] = [[-1,0],[0,1],[1,0],[0,-1]][side];
    const x = corners[side][0] + dx * along, y = corners[side][1] + dy * along;
    for (const [age, opacity] of [[0,0],[.12,1],[.55,.82],[1,0]]) {
      const advance = 12 * age, outward = drift * age;
      frames.push({offset:(shot + age * lifetime) / shots, opacity,
        transform:translate(x + dx*advance - dy*outward, y + dy*advance + dx*outward)
          + ` rotate(${[180,90,0,-90][side]}deg) scale(${1 - .4*age})`});
    }
  }
  return [...frames, {...frames[0], offset:1}];
}

export function createRoundMeteors(frame) {
  const doc = frame.ownerDocument;
  const effects = [];
  let activeDocument, reduced, intersection;
  let visible = false;
  let lastWidth, lastHeight;

  function add(className, parent = frame) {
    const node = doc.createElement('span');
    node.className = className;
    parent.append(node);
    return node;
  }

  const stars = [add('beta-meteor-star'), add('beta-meteor-star')];
  const wakes = stars.map(() => emissions.map(({kind}) => add('beta-meteor-spark beta-spark-' + kind)));
  const sides = [12, 2, 12, 2].map(count => {
    const edge = add('beta-meteor-edge');
    const tails = stars.map(() => {
      const tail = add('beta-meteor-trail', edge);
      add('beta-meteor-heat', tail);
      return tail;
    });
    const sparks = Array.from({length: count}, (_, index) => {
      const spark = add('beta-frame-light');
      spark.style.animationDelay = `-${((index * .618 + count * .271) % 1) * 3.3}s`;
      return spark;
    });
    return {edge, tails, sparks};
  });

  function syncPlayback() {
    const paused = !visible || frame.hidden || activeDocument.hidden || reduced.matches;
    frame.toggleAttribute('data-paused', paused);
    for (const motion of effects) {
      if (paused && motion.playState === 'running') motion.pause();
      if (!paused && motion.playState === 'paused') motion.play();
    }
  }

  function observeDocument(next) {
    intersection?.disconnect();
    intersection = undefined;
    activeDocument?.removeEventListener('visibilitychange', syncPlayback);
    reduced?.removeEventListener('change', syncPlayback);
    activeDocument = next;
    const view = next.defaultView;
    reduced = view.matchMedia('(prefers-reduced-motion: reduce)');
    next.addEventListener('visibilitychange', syncPlayback);
    reduced.addEventListener('change', syncPlayback);
    visible = !view.IntersectionObserver;
    if (!view.IntersectionObserver) return;
    intersection = new view.IntersectionObserver(([entry], observer) => {
      if (observer !== intersection) return;
      visible = entry.isIntersecting;
      syncPlayback();
    });
    intersection.observe(frame);
  }

  function sizeTrack(width, height) {
    const w = width - 1, h = height - 1;
    const corners = [[w+.5,.5], [.5,.5], [.5,h+.5], [w+.5,h+.5], [w+.5,.5]];
    const distances = [0, w, w+h, 2*w+h, 2*(w+h)];
    const lap = distances[4];
    const tail = Math.min(TAIL, lap / 4);
    const duration = lap / SPEED * 1000;
    const progress = effects.length
      ? (effects[0].currentTime ?? 0) / effects[0].effect.getTiming().duration % 1 : 0;
    for (const motion of effects) motion.cancel();
    effects.length = 0;

    function animate(node, frames, phase) {
      const motion = node.animate(frames, {duration, iterations: Infinity, easing: 'linear'});
      motion.currentTime = ((progress + phase + 1) % 1) * duration;
      effects.push(motion);
    }

    const orbit = corners.map(([x,y], index) => ({
      transform: translate(x,y), offset: distances[index] / lap,
    }));
    const cycles = Math.max(2, 2 * Math.round(lap / 350));
    stars.forEach((star, index) => {
      animate(star, orbit, index / 2);
      emissions.forEach(({kind, lag, drift, shift}, slot) => {
        const shots = kind === 'streak' ? cycles / 2 : cycles;
        const stagger = (shift + index * .31) % 1;
        animate(wakes[index][slot], emissionFrames(corners, distances, shots, lag, drift, stagger,
          kind === 'streak' ? .38 : .74), index / 2 + stagger / shots);
      });
    });

    sides.forEach(({edge, tails, sparks}, index) => {
      const [x,y] = corners[index];
      const [nextX,nextY] = corners[index+1];
      const length = distances[index+1] - distances[index];
      const angle = [180, 90, 0, -90][index];
      edge.style.width = `${length}px`;
      edge.style.transform = `${translate(x,y)} rotate(${angle}deg) translateY(-50%)`;
      // Clip a physical tail independently on each side. This bends the same
      // tail around the corner without rotating it through the body of the row.
      const end = {transform: translate(length,0)};
      const frames = [{transform: translate(-tail,0), offset: 0},
        {...end, offset: (length+tail)/lap}, {...end, offset: 1}];
      tails.forEach((sprite, head) => {
        sprite.style.width = `${tail}px`;
        animate(sprite, frames, head / 2 - distances[index] / lap);
      });
      sparks.forEach((spark, slot) => {
        const at = (slot+.5)/sparks.length;
        spark.style.left = `${x+(nextX-x)*at}px`;
        spark.style.top = `${y+(nextY-y)*at}px`;
        spark.style.setProperty('--drift-x', `${[0,-5,0,5][index]}px`);
        spark.style.setProperty('--drift-y', `${[-5,0,5,0][index]}px`);
      });
    });
  }

  return (width, height) => {
    const documentChanged = activeDocument !== frame.ownerDocument;
    if (documentChanged) observeDocument(frame.ownerDocument);
    const resized = width > 1 && height > 1 && (width !== lastWidth || height !== lastHeight);
    if (resized) {
      lastWidth = width;
      lastHeight = height;
    }
    // Animation objects retain their old timeline after DOM adoption.
    if ((documentChanged || resized) && lastWidth !== undefined) sizeTrack(lastWidth, lastHeight);
    syncPlayback();
  };
}
