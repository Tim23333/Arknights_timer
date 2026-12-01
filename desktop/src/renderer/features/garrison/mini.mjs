import {observePageErrors} from '../../shared/api/diagnostics.mjs';
import {miniature} from './analytics/tables.mjs';

observePageErrors(window, message => { document.getElementById('footer').textContent = message; });
const channel = new BroadcastChannel('breeze.garrison.mini');
channel.onmessage = ({data}) => {
  if (!Array.isArray(data?.mini?.columns) || !Array.isArray(data.mini.data)) return;
  document.getElementById('source').textContent = data.source;
  document.getElementById('waiting').hidden = true;
  document.getElementById('title').hidden = false;
  document.getElementById('title').textContent = data.title;
  document.getElementById('footer').textContent = data.mini.footer;
  miniature(document.getElementById('table'), data.mini);
};
channel.postMessage('ready');
window.addEventListener('pagehide', () => channel.close(), {once:true});
