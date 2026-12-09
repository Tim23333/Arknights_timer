import {bindWorkbenchToggle} from '../../shared/components/workbenchToggles.mjs';

export function initializeFollowPreference(control, module) {
  return bindWorkbenchToggle(control, module + 'Follow');
}
