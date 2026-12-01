const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {chromium} = require('playwright-core');

const assets = path.resolve(__dirname, '../src/renderer/features/garrison/analytics');
const origin = 'http://meteor.test';

test('the moving meteor paints its tapered wake without a parallel line', async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:900,height:220}, deviceScaleFactor:1.25});
    await page.route(origin + '/**', route => {
      const name = new URL(route.request().url()).pathname.slice(1);
      if (name) return route.fulfill({path:name.startsWith('resources/') ? path.resolve(__dirname, '../..', name) : path.join(assets, name),
        contentType:name.endsWith('.mjs') ? 'text/javascript' : name.endsWith('.svg') ? 'image/svg+xml' : 'text/css'});
      return route.fulfill({contentType:'text/html', body:`<!doctype html><link rel="stylesheet" href="/report.css">
        <style>body{background:rgb(225,215,205)}#frame{left:32px;top:60px;width:816px;height:88px}
        .beta-round-frame::before,.beta-frame-light,.beta-meteor-star,.beta-meteor-spark{visibility:hidden}</style>
        <div id="frame" class="beta-round-frame"></div>`});
    });
    await page.goto(origin);
    await page.evaluate(async () => {
      const {createRoundMeteors} = await import('/roundMeteors.mjs');
      const frame = document.getElementById('frame');
      createRoundMeteors(frame)(816,88);
      // Isolate one straight segment from the legitimate selection border and sparks.
      const wake = frame.querySelectorAll('.beta-meteor-edge')[2].querySelector('.beta-meteor-trail');
      for (const other of frame.querySelectorAll('.beta-meteor-trail')) other.hidden = other !== wake;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      frame.dataset.paused = '';
      for (const animation of frame.getAnimations({subtree:true})) animation.pause();
    });

    for (const offset of [0,.2,.4,.6,.8]) {
      for (const phase of [.19,.34]) {
        const center = await page.evaluate(({offset,phase}) => {
          const frame = document.getElementById('frame');
          frame.style.top = (60 + offset) + 'px';
          const wake = frame.querySelector('.beta-meteor-trail:not([hidden])');
          for (const animation of frame.getAnimations({subtree:true})) {
            animation.currentTime = phase * animation.effect.getTiming().duration;
          }
          const rect = wake.getBoundingClientRect();
          return {x:Math.floor(rect.x), y:rect.y + rect.height/2};
        }, {offset,phase});
        // Check the middle of the wake, well behind the wider nose.
        const clip = {x:center.x+32, y:Math.floor(center.y)-8, width:96, height:16};
        const bytes = await page.screenshot({clip, scale:'device'});
        const result = await page.evaluate(async ({png, relativeY}) => {
          const image = new Image();
          image.src = 'data:image/png;base64,' + png;
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = image.width; canvas.height = image.height;
          const ctx = canvas.getContext('2d');
          ctx.drawImage(image,0,0);
          const {data} = ctx.getImageData(0,0,canvas.width,canvas.height);
          let fringe = 0, body = 0;
          for (let y=0; y<canvas.height; y++) {
            const outside = Math.abs((y+.5)/devicePixelRatio - relativeY) > 3.5;
            let run = 0;
            for (let x=0; x<canvas.width; x++) {
              const green = data[4 * (y * canvas.width + x) + 1];
              run = Math.abs(green-215) > 14 ? run+1 : 0;
              if (outside) fringe = Math.max(fringe,run);
              else body = Math.max(body,run);
            }
          }
          return {fringe,body};
        }, {png:bytes.toString('base64'),relativeY:center.y-clip.y});
        assert.ok(result.body > 25, 'The wake itself must remain visible');
        assert.ok(result.fringe < 25, 'Parallel line at offset ' + offset + ', phase ' + phase + ': ' + result.fringe + 'px');
      }
    }
  } finally {
    await browser.close();
  }
});
