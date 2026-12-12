const {spawn} = require('node:child_process');
const {createScratch} = require('../test/scratch.cjs');
const path = require('node:path');

async function main([command, ...args]) {
  if (!command) throw new Error('Usage: node desktop/scripts/with-dev-scratch.cjs <executable> [args]');
  if (process.platform === 'win32' && /\.(bat|cmd)$/i.test(command)) {
    throw new Error('Use a Windows executable or run its JavaScript entry point with node: ' + command);
  }
  const scratch = await createScratch('command-');
  let child;
  let interrupted = false;
  let commandError;
  function onInterrupt() {
    interrupted = true;
    // Windows delivers console Ctrl+C to both processes in the inherited console.
    if (process.platform !== 'win32') child?.kill('SIGINT');
  }
  process.on('SIGINT', onInterrupt);
  try {
    const temp = scratch.directory;
    const result = await new Promise((resolve, reject) => {
      // These overrides apply to this command and its children only.
      child = spawn(command, args, {
        stdio:'inherit',
        windowsHide:true,
        env:{...process.env, TEMP:temp, TMP:temp, TMPDIR:temp,
          BREEZE_DATA_ROOT:process.env.BREEZE_DATA_ROOT || path.join(temp,'data')},
      });
      child.once('error', reject);
      child.once('close', (code, signal) => resolve({code, signal}));
    });
    if (result.signal) console.error('Development command stopped by ' + result.signal);
    process.exitCode = interrupted || result.signal === 'SIGINT' ? 130 : result.code ?? 1;
  } catch (error) {
    commandError = error;
    throw error;
  } finally {
    try {
      await scratch.remove();
    } catch (cleanupError) {
      if (commandError) throw new AggregateError([commandError,cleanupError], 'Command startup and scratch cleanup both failed');
      throw cleanupError;
    } finally {
      process.removeListener('SIGINT', onInterrupt);
    }
  }
}

main(process.argv.slice(2)).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
