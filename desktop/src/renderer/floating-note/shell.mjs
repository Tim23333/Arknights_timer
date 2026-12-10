const key = new URLSearchParams(location.search).get('key');
window.addEventListener('load', () => {
  window.opener?.postMessage({kind:'breeze-floating-note-ready', key}, location.origin);
}, {once:true});
