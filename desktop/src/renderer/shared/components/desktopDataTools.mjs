import {requestJson} from '../api/diagnostics.mjs';
export function bindReportDirectory(doc, reportError) {
  const folder = doc.getElementById('beta-open-directory');
  folder.onclick = async () => {
    folder.disabled = true;
    try {
      await requestJson('/api/garrison/open-report-directory', {method:'POST',
        headers:{'Content-Type':'application/json'},body:'{}'}, '战报目录打开失败');
    } catch (error) { reportError(error.message); }
    finally { folder.disabled = false; }
  };
}
