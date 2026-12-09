import {reportDiagnostic} from '../../../../../shared/api/diagnostics.mjs';

// Preserve the upstream fallback while recording the calling site only once per reporting interval.
const playbackStack = () => new Error('播放数据降级');

export function reportPlaybackWarning(event = 'ui.action_failed') {
  void reportDiagnostic(event, playbackStack);
}
