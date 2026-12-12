import {buildEnemyPreview} from './model.mjs';
import {reportDiagnostic} from '../api/diagnostics.mjs';

self.addEventListener('message', ({data:{revision, input}}) => {
  try {
    self.postMessage({revision, result:buildEnemyPreview(input)});
  } catch (error) {
    void reportDiagnostic('ui.action_failed',error);
    self.postMessage({revision, result:{state:'failed', rows:[], routes:[], conditions:[]}});
  }
});
