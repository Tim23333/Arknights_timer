import {pcStatusDetails} from '../data/targetStatus.mjs';

const RESPONSE_TIMEOUT_MS = 8000;

export function bindPcConnectionDetails(root, detect) {
  const button = root.querySelector('#pc-redetect');
  const buttonLabel = root.querySelector('.pc-redetect-label');
  const banner = root.querySelector('#pc-status-stream');
  const client = root.querySelector('#pc-client-status');
  const access = root.querySelector('#pc-access-status');
  let pending = null;
  let feedback = '';
  let current = {};

  function finish(message) {
    clearTimeout(pending?.timer);
    pending = null;
    feedback = message;
  }

  function write(element, text) {
    if (element.textContent !== text) element.textContent = text;
  }

  function update(values) {
    current = values;
    const {engines, online} = values;
    const status = pcStatusDetails(engines);
    const binding = engines?.pc_capture?.connection;
    if (pending && !status.canDetect) finish('');
    if (pending?.id != null && binding?.completedId >= pending.id) finish('已重新检测客户端');
    button.disabled = !status.canDetect || Boolean(pending);
    if (pending) button.setAttribute('aria-busy', 'true');
    else button.removeAttribute('aria-busy');
    write(buttonLabel, pending ? '检测中…' : '重新检测');
    const transport = engines ? '' : online ? '等待客户端状态同步…' : '正在等待工具包状态连接恢复…';
    const notice = transport || [feedback, status.detail].filter(Boolean).join(' · ');
    banner.hidden = !notice;
    write(banner, notice);
    write(client, status.connection);
    write(access, status.access);
  }

  button.onclick = async () => {
    if (pending || button.disabled) return;
    const request = {id:null, timer:setTimeout(() => {
      finish('尚未收到检测结果，可重新检测');
      update(current);
    }, RESPONSE_TIMEOUT_MS)};
    pending = request;
    feedback = '';
    update(current);
    try {
      const result = await detect();
      // The drawer may have closed, lost its connection or issued a newer request.
      if (pending !== request) return;
      if (result?.accepted !== true) finish('检测请求未被受理，请重试');
      else if (result.requestId == null) finish('已请求卫戍引擎重新检测协议连接');
      else request.id = result.requestId;
    } catch (error) {
      if (pending !== request) return;
      finish(error.message || '检测请求失败，请重试');
    }
    update(current);
  };
  return {update, close() { finish(''); button.onclick = null; }};
}
