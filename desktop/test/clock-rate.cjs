// Compare produced, delivered and displayed clock frames in a foreground window.
const {fixture, open, desktop} = require('./harness.cjs');
const {setTimeout: delay} = require('node:timers/promises');
const fs = require('node:fs/promises');
const path = require('node:path');
const assert = require('node:assert/strict');

async function measure(name, service) {
  const host = await open(name, service, {width:1280, height:800}, 1);
  try {
    const page = host.p;
    await page.addInitScript(() => {
      window.rateSamples = {received: [], displayed: []};
      const Original = window.EventSource;
      window.EventSource = class extends Original {
        constructor(url, options) {
          super(url, options);
          if (!String(url).includes('/stream/clock')) return;
          this.addEventListener('message', event => {
            const {data} = JSON.parse(event.data);
            if (data?.qaMs) window.rateSamples.received.push([data.fixedFrame, data.qaMs]);
          });
        }
      };
      window.addEventListener('DOMContentLoaded', () => {
        const frame = document.querySelector('#global-frame');
        new MutationObserver(() => {
          const match = frame.textContent.match(/\d+$/);
          if (match) window.rateSamples.displayed.push(Number(match[0]));
        }).observe(frame, {childList:true, subtree:true, characterData:true});
      });
    });
    await page.reload();
    await page.locator('img.dshwv-img').waitFor();
    await page.locator('#overview-global > summary').click();
    await page.bringToFront();
    service.command('start');
    await delay(1200);
    await page.evaluate(() => { window.rateSamples = {received: [], displayed: []}; });
    await delay(10000);
    service.command('pause');
    await delay(150);
    const {received, displayed} = await page.evaluate(() => window.rateSamples);
    assert.ok(received.length > 20);
    const [first, start] = received[0], [last, end] = received.at(-1);
    const span = (end - start) / 1000;
    const unique = frames => new Set(frames.filter(x => x >= first && x <= last)).size;
    return {sourceHz:(last-first)/span, receivedHz:(unique(received.map(x=>x[0]))-1)/span,
      displayHz:(unique(displayed)-1)/span, sourceFrames:last-first+1};
  } finally {
    service.command('pause');
    await host.close();
  }
}

(async () => {
  const service = await fixture();
  const runs = [];
  try {
    for (const name of ['Chrome','Electron','Electron','Chrome','Chrome','Electron']) {
      runs.push({name, ...await measure(name, service)});
    }
    const directory = path.join(desktop,'out','qa');
    await fs.mkdir(directory,{recursive:true});
    await fs.writeFile(path.join(directory,'clock-rate.json'),JSON.stringify(runs,null,2));
    console.table(runs);
  } finally { await service.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
