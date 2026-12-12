const stylesheet = new URL('./prompt.css', import.meta.url).href;
const portrait = '/plugins/breeze/resources/breeze.png';

/** The host owns the modal queue and actions. Breeze supplies the presentation. */
export function createBreezePrompt({document, confirm, anchor}) {
  const view = document.defaultView;
  let ready;

  function loadStyle() {
    if (ready) return ready;
    ready = new Promise(resolve => {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = stylesheet;
      link.addEventListener('load', () => resolve(true), {once:true});
      link.addEventListener('error', () => { link.remove(); ready = null; resolve(false); }, {once:true});
      document.head.append(link);
    });
    return ready;
  }

  function present({layer, panel, parentModal}) {
    layer.dataset.breezePrompt = '';
    layer.classList.toggle('breeze-prompt-nested', Boolean(parentModal));
    const header = document.createElement('div');
    header.className = 'breeze-prompt-header';
    const avatar = document.createElement('img');
    avatar.src = portrait;
    avatar.alt = '';
    const copy = document.createElement('div');
    copy.append(panel.querySelector('h2'), panel.querySelector('#tl-dialog-message'));
    header.append(avatar, copy);
    panel.prepend(header);
    const reference = parentModal?.querySelector('.tl-dialog') ?? parentModal ?? anchor();
    function position() {
      if (!reference?.isConnected || !reference.getClientRects().length) {
        layer.classList.remove('breeze-prompt-placed');
        return;
      }
      const bounds = reference.getBoundingClientRect();
      const viewport = layer.getBoundingClientRect();
      const gap = 12;
      const maxX = Math.max(gap, viewport.width - panel.offsetWidth - gap);
      const maxY = Math.max(gap, viewport.height - panel.offsetHeight - gap);
      const x = bounds.right - viewport.left - panel.offsetWidth - (parentModal ? 16 : 0);
      const desiredTop = parentModal ? bounds.top + 20 : bounds.top - panel.offsetHeight - gap;
      const y = desiredTop - viewport.top;
      panel.style.left = `${Math.max(gap, Math.min(x, maxX))}px`;
      panel.style.top = `${Math.max(gap, Math.min(y, maxY))}px`;
      layer.classList.add('breeze-prompt-placed');
    }
    const resize = new view.ResizeObserver(position);
    resize.observe(panel);
    view.addEventListener('resize', position);
    position();
    return () => {
      resize.disconnect();
      view.removeEventListener('resize', position);
    };
  }

  return {async confirm(options) {
    const available = await loadStyle();
    return confirm({...options, restoreFocus:true, present:available ? present : undefined});
  }};
}
