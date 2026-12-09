import {requestJson} from './diagnostics.mjs';

export function workspaceRequest(kind, op, data, {revision,scope,signal,eventScope,keepalive} = {}) {
  const deadline = signal ?? (kind === 'deployment' && op !== 'read' ? AbortSignal.timeout(300000) : undefined);
  return requestJson(`/api/workspaces/${kind}`, {
    method:'POST',mode:'same-origin',redirect:'error',signal:deadline,eventScope,keepalive,
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({op,revision,scope,data}),
  },'工作区存储请求失败，请重试');
}
