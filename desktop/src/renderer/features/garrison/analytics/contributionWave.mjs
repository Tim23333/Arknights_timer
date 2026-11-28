// One closed wave train per meter. Only the translation runs during animation.
const TAU = 2 * Math.PI;
const STEP = 1.5;

function sampleTrain(count, waves) {
  const phases = Array.from({length:8}, () => Math.random() * TAU);
  return Array.from({length:count}, (_, i) => {
    const angle = TAU * i / count;
    // Whole harmonics carry a group of longer and shorter swells around the seam.
    const phase = waves * angle + phases[0]
      + .70 * Math.sin(3 * angle + phases[1]) + .42 * Math.sin(7 * angle + phases[2]);
    const lean = .20 * Math.sin(4 * angle + phases[3]);
    const swell = (1 - Math.cos(phase + lean * (1 - Math.cos(phase)))) / 2;
    const depth = 4.1 + .85 * Math.sin(3 * angle + phases[4]) + .55 * Math.sin(8 * angle + phases[5]);
    const ripple = .17 * Math.sin((waves - 3) * angle + phases[6]) + .09 * Math.sin((waves + 4) * angle + phases[7]);
    // Blend a cosine swell with its square to ease into and out of each trough.
    return ripple - depth * (.45 * swell + .55 * swell ** 2);
  });
}

function makeContour(samples) {
  const count = samples.length;
  const mean = samples.reduce((sum, v) => sum + v, 0) / count;
  // Measure the train in CSS pixels and leave room on both sides for rasterization.
  const inset = Math.ceil(mean - Math.min(...samples)) + 2;
  const outset = Math.ceil(Math.max(...samples) - mean) + 2;
  const width = inset + outset;
  const x = i => inset + samples[(i + count) % count] - mean;
  const format = v => Number(v.toFixed(3));
  // A periodic cubic B-spline shares position, tangent and curvature at every join.
  const knot = i => format((x(i - 1) + 4 * x(i) + x(i + 1)) / 6);
  const segments = samples.map((_, i) => {
    const y = i * STEP;
    const first = format((2 * x(i) + x(i + 1)) / 3);
    const second = format((x(i) + 2 * x(i + 1)) / 3);
    return `C${first} ${y + STEP / 3} ${second} ${y + 2 * STEP / 3} ${knot(i + 1)} ${y + STEP}`;
  });
  // The region to the right of the contour is cut out of the entire colored fill.
  const path = `M${width} 0H${knot(0)}${segments.join('')}H${width}Z`;
  return {path, width, outset};
}

export function createContributionWave() {
  const waves = 18 + Math.floor(Math.random() * 4);
  const height = 6 * Math.round(waves * (27 + Math.random() * 2) / 6);
  const {path, width, outset} = makeContour(sampleTrain(height / STEP, waves));
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none"><path d="${path}"/></svg>`;
  return {height, width, outset, mask:`url("data:image/svg+xml,${encodeURIComponent(svg)}")`};
}
