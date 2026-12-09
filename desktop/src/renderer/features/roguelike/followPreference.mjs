import {preference} from '../../shared/api/diagnostics.mjs';

export function initializeFollowPreference(control, module) {
  const view = control.ownerDocument.defaultView;
  const key = `breeze.roguelike.follow.${module}`;
  control.checked = preference(() => view.localStorage.getItem(key), null) !== 'off';
  return () => preference(() => view.localStorage.setItem(key, control.checked ? 'on' : 'off'));
}
