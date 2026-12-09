const fs = require('node:fs/promises');
const path = require('node:path');

const scratchRoot = path.resolve(__dirname, '../out/dev-scratch');

async function createScratch(prefix) {
  if (!/^[a-z][a-z0-9-]*-$/.test(prefix)) {
    throw new Error('Invalid development scratch prefix: ' + prefix);
  }

  await fs.mkdir(scratchRoot, {recursive:true});
  const root = await fs.realpath(scratchRoot);
  if (path.relative(scratchRoot, root) !== '') {
    throw new Error('Development scratch has been redirected outside its expected path: ' + root);
  }
  const directory = await fs.mkdtemp(path.join(root, prefix));
  return {
    directory,
    async remove() {
      try {
        const resolved = await fs.realpath(directory);
        if (path.dirname(resolved) !== root || resolved !== directory) {
          throw new Error('Development scratch has been redirected: ' + directory);
        }
        await fs.rm(resolved, {recursive:true, force:true, maxRetries:5, retryDelay:150});
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
    },
  };
}

module.exports = {createScratch};
