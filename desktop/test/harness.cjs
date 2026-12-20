const path = require('node:path');
const readline = require('node:readline');
const { spawn } = require('node:child_process');
const { chromium, _electron } = require('playwright-core');
const assert = require('node:assert/strict');
const {createScratch} = require('./scratch.cjs');

const desktop = path.resolve(__dirname, '..');
const python = process.env.BREEZE_PYTHON || 'python';
async function fixture({regressions=false,rendererRoot,archive=false,resourcePackage=false} = {}) {
  const flags = [...(regressions ? ['--regressions'] : []),...(archive ? ['--archive'] : []),
    ...(resourcePackage ? ['--resource-package'] : [])];
  const child = spawn(python, [path.join(__dirname, 'replay.py'), ...flags], {
    stdio: ['pipe', 'pipe', 'inherit'],
    env:{...process.env,...(rendererRoot?{BREEZE_UI_ROOT:path.resolve(rendererRoot)}:{})},
  });
  const stopped = new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('close', resolve);
  });
  const output = readline
    .createInterface({ input: child.stdout })
    [Symbol.asyncIterator]();
  const read = async () => {
    const { value, done } = await output.next();
    assert.ok(!done, 'Replay backend exited');
    return JSON.parse(value);
  };
  const { url,packagePath } = await Promise.race([
    read(),
    stopped.then((code) => {
      throw new Error('Replay exited before startup: ' + code);
    })
  ]);
  const command = (name) => child.stdin.write(name + '\n');
  return {
    url,
    pid:child.pid,
    packagePath,
    command,
    counts: async () => {
      command('counts');
      return read();
    },
    soakStats: async () => {
      command('soak-stats');
      return read();
    },
    close: async () => {
      if (child.exitCode === null && !child.stdin.destroyed)
        child.stdin.end('close\n');
      await stopped;
    }
  };
}
async function open(name, service, size, scale) {
  const {directory:profile,remove} = await createScratch('parity-');
  const flags = [
    '--user-data-dir=' + profile,
    '--force-device-scale-factor=' + scale
  ];
  let browser, p;
  async function close() {
    try {
      await browser?.close();
    } finally {
      await remove();
    }
  }
  try {
    if (name === 'Electron') {
      browser = await _electron.launch({
        executablePath: require('electron'),
        args: [...flags, desktop],
        env: {
          ...process.env,
          BREEZE_BACKEND_URL: new URL(service.url).origin
        },
        timeout: 20000
      });
      p = await browser.firstWindow();
    } else {
      browser = await chromium.launchPersistentContext(profile, {
        channel: 'chrome',
        headless: name === 'HeadlessChrome',
        args: flags.slice(1),
        deviceScaleFactor: scale,
        viewport: size
      });
      p = browser.pages()[0];
      await p.goto(service.url);
    }
    await p.waitForURL(service.url);
    if (name === 'Electron') {
      await browser.evaluate(({ BrowserWindow }, size) => {
        const window = BrowserWindow.getAllWindows()[0];
        if (window.isMaximized()) window.unmaximize();
        window.setContentSize(size.width, size.height);
      }, size);
      // Windows can round a native non-client border by one DIP at fractional DPI.
      await p.evaluate(
        () =>
          new Promise((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(resolve))
          )
      );
      const observed = await p.evaluate(() => ({
        width: innerWidth,
        height: innerHeight
      }));
      if (observed.width !== size.width || observed.height !== size.height) {
        await browser.evaluate(
          ({ BrowserWindow }, target) => {
            BrowserWindow.getAllWindows()[0].setContentSize(
              target.width,
              target.height
            );
          },
          {
            width: 2 * size.width - observed.width,
            height: 2 * size.height - observed.height
          }
        );
      }
    }
    await p
      .waitForFunction(
        ({ width, height, scale }) =>
          innerWidth === width &&
          innerHeight === height &&
          devicePixelRatio === scale,
        { ...size, scale },
        { timeout: 5000 }
      )
      .catch(async (err) => {
        const observed = await p.evaluate(() => ({
          width: innerWidth,
          height: innerHeight,
          devicePixelRatio,
          outerWidth,
          outerHeight,
          screen: [screen.availWidth, screen.availHeight]
        }));
        throw new Error(
          'Expected ' +
            JSON.stringify({ ...size, scale }) +
            ', got ' +
            JSON.stringify(observed),
          { cause: err }
        );
      });
    p.setDefaultTimeout(6000);
    // A fresh Electron profile can show the release announcement over the launcher.
    if (name === 'Electron') {
      const dismiss = p.locator('#announcement-dialog[open] .announcement-confirm');
      await dismiss.or(p.locator('img.dshwv-img:visible')).first().waitFor();
      if (await dismiss.isVisible()) await dismiss.click();
    }
    await p.locator('img.dshwv-img').waitFor({ state: 'visible' });
    return {
      p,
      browser,
      close,
    };
  } catch (error) {
    try {
      await close();
    } catch (cleanupError) {
      throw new AggregateError([error,cleanupError], 'Browser launch and scratch cleanup both failed');
    }
    throw error;
  }
}
function quantiles(values) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  const q = (f) =>
    sorted.length
      ? Number(sorted[Math.ceil(sorted.length * f) - 1].toFixed(2))
      : null;
  return {
    count: sorted.length,
    p50: q(0.5),
    p95: q(0.95),
    p99: q(0.99),
    max: q(1)
  };
}
async function approveModeSwitch(page, mode) {
  const target = page.locator(`#page-${mode}.active`);
  const confirmation = page.locator('dialog[data-breeze-prompt] .tl-confirm');
  await target.or(confirmation).first().waitFor();
  if (await confirmation.isVisible()) await confirmation.click();
  await target.waitFor();
}

module.exports = { fixture, open, quantiles, desktop, python, approveModeSwitch };
