const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {chromium} = require('playwright-core');

async function paintedDepths(page, percent) {
  const track = page.locator('.beta-contribution-track').first();
  await track.evaluate((node, share) => {
    // Expose a whole moving strip at once. All horizontal geometry and mask compositing are production CSS.
    const fill = node.firstElementChild;
    // Use whole device pixels so a partial screenshot row cannot sample the page outside the track.
    const tileHeight = parseFloat(getComputedStyle(fill).getPropertyValue('--wave-height'));
    const height = Math.ceil(tileHeight / 4) * 4 + 'px';
    Object.assign(node.style, {position:'fixed', left:'0', top:'0', width:'200px', height,
      margin:'0', background:'black', borderRadius:'0', boxShadow:'none', zIndex:'5'});
    fill.style.transition = 'none';
    node.setAttribute('aria-valuenow', String(share));
    node.style.setProperty('--share', String(share / 100));
  }, percent);
  const png = await track.screenshot();
  return page.evaluate(async ({png, percent}) => {
    const bytes = Uint8Array.from(atob(png), c => c.charCodeAt(0));
    const bitmap = await createImageBitmap(new Blob([bytes], {type:'image/png'}));
    const ctx = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d');
    ctx.drawImage(bitmap, 0, 0);
    const {data} = ctx.getImageData(0, 0, bitmap.width, bitmap.height);
    const edges = [];
    for (let y = 0; y < bitmap.height; y++) {
      let x = bitmap.width - 1;
      while (x >= 0 && data[4 * (y * bitmap.width + x)] < 48) x--;
      edges.push((x + 1) * 200 / bitmap.width - 2 * percent);
    }
    // A short secant measures the flank without treating one antialiased device pixel as a step.
    const stride = Math.round(4 * bitmap.width / 200);
    const distance = stride * 200 / bitmap.width;
    const slope = Math.max(...edges.slice(stride).map((edge, i) => Math.abs(edge - edges[i]) / distance));
    bitmap.close();
    return {share:percent, min:Math.min(...edges), max:Math.max(...edges), slope};
  }, {png:png.toString('base64'), percent});
}

test('the Boss contribution wave keeps its profile and speed across the loop and report updates', async t => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const page = await browser.newPage({deviceScaleFactor:1.25});
    await page.route('http://wave.test/**', route => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === '/') return route.fulfill({contentType:'text/html',
        headers:{'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:"}, body:
        '<link rel="stylesheet" href="/shared/components/colorFlow.css">' +
        '<link rel="stylesheet" href="/features/garrison/analytics/report.css"><div id="rounds-host"></div>'});
      return route.fulfill({path:pathname.startsWith('/resources/') ? path.resolve(__dirname, '../..', pathname.slice(1)) : path.join(__dirname, '../src/renderer', pathname),
        contentType:pathname.endsWith('.mjs') ? 'text/javascript' : pathname.endsWith('.svg') ? 'image/svg+xml' : 'text/css'});
    });
    await page.goto('http://wave.test/');
    const sample = await page.evaluate(async () => {
      const {roundMatrixTable} = await import('/features/garrison/analytics/tables.mjs');
      // Fix the phase choices so the geometry assertions have a reproducible input.
      let seed = 2407;
      Math.random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2**32);
      const draw = roundMatrixTable(document.querySelector('#rounds-host'));
      const render = percent => draw([{id:15, round:15, phase:'end', boss:true,
        seat1:{damage:120, percent, stateLabel:'断联'}, seat2:{damage:12, percent:9}}],
        [{key:'round', label:'Round'}, {key:'seat1', label:'Player'}, {key:'seat2', label:'Teammate'}], null);
      render(91);
      const button = document.querySelector('.beta-boss-seat[data-boss-seat="1"]');
      const contribution = button.children[2].textContent;
      const accessibleLabel = button.getAttribute('aria-label');
      const track = document.querySelector('.beta-contribution-track');
      track.firstElementChild.style.transition = 'none';
      const getWave = () => track.getAnimations({subtree:true}).find(a => a.animationName === 'beta-contribution-wave');
      const wave = getWave();
      wave.pause();
      await wave.ready;
      const {target} = wave.effect;
      const {duration, delay} = wave.effect.getTiming();
      const yAt = offset => {
        wave.currentTime = duration + delay + offset;
        return new DOMMatrix(getComputedStyle(target).transform).m42;
      };
      const before = yAt(-16), edge = yAt(0), after = yAt(16);
      const style = getComputedStyle(target);
      const [waveWidth, period] = style.maskSize.split(',').pop().trim().split(/\s+/).map(parseFloat);
      // Sample the actual mask at the rendered scale relative to the 91% mark.
      const image = new Image();
      image.src = style.maskImage.match(/url\("([^"]+)"\)/)[1];
      await image.decode();
      const canvas = new OffscreenCanvas(100, Math.round(period * 4));
      const ctx = canvas.getContext('2d');
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      const overhang = parseFloat(getComputedStyle(target.parentElement).width) - .91 * parseFloat(getComputedStyle(track).width);
      const edgeX = Array.from({length:canvas.height}, (_, y) => {
        let coverage = 0;
        for (let x=0; x<canvas.width; x++) coverage += pixels[(y * canvas.width + x) * 4 + 3] / 255;
        return overhang - waveWidth * coverage / canvas.width;
      });
      // A broad trough may span the viewport, but its rounded bottom should be visible within it.
      const depths = [], gaps = [], visible = [];
      const windowRows = Math.floor(parseFloat(getComputedStyle(track).height) * canvas.height / period);
      const mouths = edgeX.flatMap((x, i) => x < 0 && edgeX.at(i - 1) >= 0 ? [i] : []);
      const wrapped = edgeX.concat(edgeX);
      for (const [j, start] of mouths.entries()) {
        const end = mouths[j + 1] ?? mouths[0] + edgeX.length;
        const valley = wrapped.slice(start, end);
        gaps.push((end - start) * period / canvas.height);
        depths.push(Math.min(...valley));
        const bottom = valley.filter(x => x < depths.at(-1) / 2);
        if (bottom.length > 0 && bottom.length <= windowRows) visible.push(start);
      }
      const other = document.querySelectorAll('.beta-contribution-liquid')[1];
      const mask = style.maskImage;
      const independent = getComputedStyle(other).maskImage !== mask;
      render(84);
      const kept = getWave() === wave && getComputedStyle(target).maskImage === mask;
      render(100);
      return {before, edge, after, period, kept, independent, fullHasWave:!!getWave(), depths, gaps, contribution, accessibleLabel,
        visible:visible.length, crest:Math.max(...edgeX), mean:edgeX.reduce((a,b) => a + b, 0) / edgeX.length};
    });
    // Both samples advance 16 ms at 8 CSS px/s, modulo one complete mask tile.
    assert.ok(Math.abs(sample.edge - sample.before + sample.period - .128) < .005, 'discontinuous wrap');
    assert.ok(Math.abs(sample.after - sample.edge - .128) < .005, 'speed changed after wrap');
    assert.ok(sample.kept, 'a data update restarted the wave');
    assert.equal(sample.fullHasWave, false);
    assert.equal(sample.contribution, '贡献 91%');
    assert.doesNotMatch(sample.accessibleLabel, /断联/);
    const painted = [];
    for (const share of [25, 91, 98]) painted.push(await paintedDepths(page, share));
    t.diagnostic('Painted edges: ' + painted.map(p => `${p.share}% [${p.min.toFixed(1)}, ${p.max.toFixed(1)}] px, slope ${p.slope.toFixed(2)}`).join(', '));
    assert.ok(painted.every(p => p.min < -2 && p.max >= 1 && p.max - p.min <= 6.5 && p.slope <= 1),
      'each painted edge should have a small excursion and gentle flanks: ' + JSON.stringify(painted));
    assert.ok(sample.independent, 'each player should have a distinct contour');
    assert.ok(sample.period / 8 >= 48, 'the wave train repeats too soon');
    assert.ok(sample.depths.length >= 15 && sample.visible >= sample.depths.length / 2, 'troughs should read at track scale');
    assert.ok(Math.max(...sample.gaps) - Math.min(...sample.gaps) > 6, 'wave spacing is uniform');
    assert.ok(Math.max(...sample.depths) - Math.min(...sample.depths) > 1, 'trough depths are uniform');
    assert.ok(Math.min(...sample.depths) < -2.5 && Math.max(...sample.depths) < -.5, 'troughs should visibly recess');
    assert.ok(sample.crest > 1 && sample.crest < 2.4, 'keep the outward crests low: ' + sample.crest);
    assert.ok(Math.abs(sample.mean) < .15, 'the wave biases the reported share');
  } finally {
    await browser.close();
  }
});
