import {createHost} from './host.mjs';
import {createPluginLifecycle} from './pluginLifecycle.mjs';
import {mountWhaleRuntime} from './whaleRuntime.mjs';
import {migratePet} from './petMigration.mjs';
import {resourceCatalog} from './resources.mjs';

export {bindPetLayoutTransfer, exportLayout, importLayout} from './petLayoutTransfer.mjs';
export {resourceCatalog} from './resources.mjs';
export {createHost, RequestFailure} from './host.mjs';
export {createBreezePrompt} from './prompt.mjs';

const styles = ['whaleRuntime.css','breezePet.css','petAbout.css','dialogMotion.css'];
let active;
const callbacks = {onClockOpen:null, onBackgroundOpen:null};

/** Original facade remains usable before mounting and after unloading. */
export const pet = {
  get onClockOpen() { return active?.pet.onClockOpen ?? callbacks.onClockOpen; },
  set onClockOpen(value) { callbacks.onClockOpen = value; if (active) active.pet.onClockOpen = value; },
  get onBackgroundOpen() { return active?.pet.onBackgroundOpen ?? callbacks.onBackgroundOpen; },
  set onBackgroundOpen(value) { callbacks.onBackgroundOpen = value; if (active) active.pet.onBackgroundOpen = value; },
  clockVisible:() => active?.pet.clockVisible() ?? false,
  updateClock:sample => active?.pet.updateClock(sample),
  close:restoreFocus => active?.pet.close(restoreFocus),
};

function loadStyles(lifetime) {
  const ready = [];
  const links = styles.map(name => {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = new URL(name, import.meta.url).href;
    link.dataset.breezePlugin = 'style';
    ready.push(new Promise((resolve, reject) => {
      lifetime.listen(link, 'load', resolve, {once:true});
      lifetime.listen(link, 'error', () => reject(new Error('桌宠样式加载失败，请刷新重试')), {once:true});
      lifetime.listen(lifetime.signal, 'abort', resolve, {once:true});
    }));
    document.head.append(link);
    return link;
  });
  return {ready:Promise.all(ready), dispose:() => { for (const link of links) link.remove(); }};
}

/**
 * mount() owns the companion UI. The host owns workbench navigation and supplies
 * shared clock samples through pet.updateClock(sample); no clock subscription is created.
 */
export function createBreezePlugin({host:injected = {}} = {}) {
  const host = createHost(injected);
  const plugin = createPluginLifecycle({host, mountRuntime:mountWhaleRuntime,
    migrate:migratePet, loadStyles, resourceCatalog});
  const mount = plugin.mount, unmount = plugin.unmount;
  plugin.mount = async () => {
    if (active && active !== plugin) throw new Error('小微风已在当前窗口加载');
    active = plugin;
    plugin.pet.onClockOpen ??= callbacks.onClockOpen;
    plugin.pet.onBackgroundOpen ??= callbacks.onBackgroundOpen;
    try { return await mount(); }
    catch (error) { if (active === plugin) active = undefined; throw error; }
  };
  plugin.unmount = plugin.destroy = () => {
    unmount();
    if (active === plugin) active = undefined;
  };
  return plugin;
}

export async function mountBreezePlugin(options) {
  const plugin = createBreezePlugin(options);
  await plugin.mount();
  return plugin;
}
