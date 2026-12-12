import {createBreezePlugin, createBreezePrompt, pet} from '/plugins/breeze/src/index.mjs';
import {preference, reportDiagnostic, requestJson} from '../shared/api/diagnostics.mjs';
import {registerPluginResources} from '../shared/resources/catalog.mjs';
import {confirmAction} from '../shared/components/confirmDialog.mjs';

export {pet};

const menu = document.getElementById('pet-menu');
let anchor;
export const breezePrompt = createBreezePrompt({
  document, confirm:confirmAction, anchor:() => anchor ?? document.querySelector('.dshwv-img'),
});

function positionMenu() {
  if (!anchor || !menu.matches(':popover-open')) return;
  const bounds = anchor.getBoundingClientRect();
  const maxX = document.documentElement.clientWidth - menu.offsetWidth - 6;
  const maxY = window.innerHeight - menu.offsetHeight - 6;
  menu.style.left = Math.max(6, Math.min(bounds.right - menu.offsetWidth, maxX)) + 'px';
  const above = bounds.top - menu.offsetHeight - 5;
  menu.style.top = Math.max(6, Math.min(above >= 6 ? above : bounds.bottom + 5, maxY)) + 'px';
}

function closeWorkbench(restoreFocus) {
  if (!menu.matches(':popover-open')) return;
  menu.hidePopover();
  if (restoreFocus) anchor?.focus({preventScroll:true});
}

menu.addEventListener('toggle', event => {
  if (!menu.matches(':popover-open')) return;
  if (event.source) anchor = event.source;
  positionMenu();
  (menu.querySelector('[aria-current="page"]') || menu.querySelector('button')).focus({preventScroll:true});
});
menu.querySelector('#pet-dismiss').onclick = () => closeWorkbench(true);
menu.addEventListener('click', event => {
  if (event.target.closest('[data-page],[data-action]')) closeWorkbench(true);
});
window.addEventListener('resize', positionMenu);

const plugin = createBreezePlugin({host:{
  preference, reportDiagnostic, requestJson,
  desktop: Boolean(window.breezeDesktop),
  registerResources: registerPluginResources,
  versionLabel: () => document.getElementById('version')?.textContent,
  openWorkbench(from) { anchor = from; menu.showPopover(); },
  closeWorkbench,
  ...(window.breezeDesktop ? {openBackground() {}} : {}),
  onStatus({kind, message}) {
    const status = document.getElementById('pet-import-status');
    status.textContent = message;
    status.hidden = false;
    if (kind === 'error') document.getElementById('pet-workbench-fallback').hidden = false;
  },
}});

void plugin.mount().catch(error => reportDiagnostic('ui.action_failed', error));
window.addEventListener('pagehide', () => plugin.unmount());
window.addEventListener('pageshow', event => {
  if (event.persisted) void plugin.mount().catch(error => reportDiagnostic('ui.action_failed', error));
});
