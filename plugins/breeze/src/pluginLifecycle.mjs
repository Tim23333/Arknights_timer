import {createLifetime} from './lifetime.mjs';

/** Runtime construction is injected here so lifecycle behavior stays independently testable. */
export function createPluginLifecycle({host, mountRuntime, migrate, loadStyles, resourceCatalog}) {
  let runtime, lifetime, mounting, latestClock;
  let generation = 0;
  const pet = {
    onClockOpen:null,
    onBackgroundOpen:null,
    clockVisible:() => runtime?.clockVisible() ?? false,
    updateClock(sample) { latestClock = sample; runtime?.updateClock(sample); },
    close(restoreFocus) { host.closeWorkbench?.(restoreFocus); runtime?.close(); },
  };
  function unmount() {
    if (!lifetime) return;
    ++generation;
    const previous = lifetime;
    lifetime = undefined;
    mounting = undefined;
    const previousRuntime = runtime;
    runtime = undefined;
    // Lifetime disposes in reverse registration order, including after a failed mount.
    previous.add(() => previousRuntime?.destroy?.());
    previous.add(() => host.closeWorkbench?.(false));
    try { previous.dispose(); }
    catch (error) { void host.reportDiagnostic('ui.action_failed', error); }
  }
  function mount() {
    if (mounting) return mounting;
    if (runtime) return Promise.resolve(plugin);
    const current = ++generation;
    lifetime = createLifetime();
    const scope = lifetime;
    const scopedHost = host.forLifetime(scope);
    const pending = (async () => {
      try {
        const styles = loadStyles(scope);
        scope.add(typeof styles === 'function' ? styles : styles.dispose);
        const release = host.registerResources?.(resourceCatalog);
        if (typeof release === 'function') scope.add(release);
        if (styles.ready) await styles.ready;
        if (scope.disposed || current !== generation) return plugin;
        try { await migrate(scopedHost); }
        catch (error) {
          if (scope.disposed) return plugin;
          void host.reportDiagnostic('ui.action_failed', error);
          host.onStatus?.({kind:'warning', message:'旧版桌宠配置未迁移，请检查设置后重试'});
        }
        if (scope.disposed || current !== generation) return plugin;
        runtime = mountRuntime({host, scopedHost, lifetime:scope,
          openWorkbench:anchor => host.openWorkbench?.(anchor),
          onClockOpen:() => { host.onClockOpen?.(); pet.onClockOpen?.(); },
          openBackground:host.desktop || host.openBackground ? () => { host.openBackground?.(); pet.onBackgroundOpen?.(); } : undefined,
        });
        if (latestClock !== undefined) runtime.updateClock(latestClock);
        if (runtime.clockVisible()) { host.onClockOpen?.(); pet.onClockOpen?.(); }
        return plugin;
      } catch (error) {
        if (scope.disposed || current !== generation) return plugin;
        unmount();
        void host.reportDiagnostic('ui.action_failed', error);
        host.onStatus?.({kind:'error', message:'桌宠启动失败，请刷新重试'});
        throw error;
      } finally {
        if (current === generation) mounting = undefined;
      }
    })();
    if (current === generation) mounting = pending;
    return pending;
  }
  const plugin = {id:'breeze', pet, mount, unmount, destroy:unmount,
    clockVisible:pet.clockVisible, updateClock:pet.updateClock, close:pet.close};
  return plugin;
}
