import {defineConfig} from 'vite';
import vue from '@vitejs/plugin-vue';
import {svelte} from '@sveltejs/vite-plugin-svelte';
import {readdir, readFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createDevProxy} from './scripts/dev-proxy.mjs';

const desktop = path.dirname(fileURLToPath(import.meta.url));
const repository = path.dirname(desktop);
const renderer = path.join(desktop, 'src/renderer');
const tomimi = path.join(renderer, 'features/stage-simulator/original');
const tomimiEntry = path.join(tomimi, 'entry.mjs');
const searchVendor = 'shared/search/vendor.mjs';

async function sourceFiles(directory) {
  const files = [];
  for (const entry of await readdir(directory, {withFileTypes:true})) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) files.push(...await sourceFiles(file));
    else if (entry.isFile()) files.push(file);
  }
  return files;
}

// Retain the workbench's production ESM and stylesheet boundaries. The Vue
// editor is compiled by the same build, sharing one application and dependency lock.
function workbenchModules() {
  return {
    name: 'breeze-workbench-modules',
    async generateBundle() {
      for (const file of await sourceFiles(renderer)) {
        const relative = path.relative(renderer, file).split(path.sep).join('/');
        if (relative.startsWith('features/timeline/') || relative.startsWith('timeline-tool/')) continue;
        if (relative.startsWith('features/stage-simulator/original/')) continue;
        if (relative === searchVendor) continue;
        if (!/\.(?:html|css|mjs)$/.test(relative)) continue;
        this.emitFile({type:'asset', fileName:relative, source:await readFile(file)});
      }
      for (const notice of ['upstream.json','SPINE-RUNTIMES-LICENSE.txt','THIRD-PARTY-NOTICES.txt']) {
        this.emitFile({type:'asset', fileName:`features/stage-simulator/original/${notice}`,
          source:await readFile(path.join(tomimi, 'vendor', notice))});
      }
      const pluginRoot = path.join(repository, 'plugins/breeze');
      for (const file of await sourceFiles(path.join(pluginRoot, 'src'))) {
        const relative = path.relative(pluginRoot, file).split(path.sep).join('/');
        if (!/\.(?:css|mjs|json)$/.test(relative)) continue;
        this.emitFile({type:'asset', fileName:'plugins/breeze/' + relative, source:await readFile(file)});
      }
    },
  };
}

export default defineConfig({
  root: renderer,
  publicDir: false,
  resolve: {alias:{'/plugins/breeze/src':path.join(repository, 'plugins/breeze/src'),
    $lib:path.join(tomimi, 'vendor/lib')}},
  base: '/',
  plugins: [vue(), svelte(), workbenchModules()],
  build: {
    outDir: path.join(desktop, 'dist/renderer'),
    emptyOutDir: true,
    assetsInlineLimit: 0,
    manifest: true,
    rollupOptions: {
      preserveEntrySignatures:'strict',
      input:{timeline:path.join(renderer, 'timeline-tool/index.html'), tomimi:tomimiEntry,
        searchVendor:path.join(renderer, searchVendor)},
      output:{entryFileNames:chunk => chunk.name === 'tomimi' ?
        'features/stage-simulator/original/entry.mjs' : chunk.name === 'searchVendor' ? searchVendor : 'assets/[name]-[hash].js'},
    },
  },
  server: {
    host: '127.0.0.1',
    fs: {allow: [repository]},
    proxy: {
      '/api': createDevProxy(process.env.BREEZE_DEV_BACKEND),
      '/resources': createDevProxy(process.env.BREEZE_DEV_BACKEND),
      '/plugins/breeze/resources': createDevProxy(process.env.BREEZE_DEV_BACKEND),
    },
  },
});
