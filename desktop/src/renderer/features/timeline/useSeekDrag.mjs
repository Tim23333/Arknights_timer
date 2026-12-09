import {onBeforeUnmount} from 'vue';

export function useSeekDrag(seek) {
  let controller;
  const cancel = () => {controller?.abort();controller = null;};
  onBeforeUnmount(cancel);
  return (event,frameFromX) => {
    if (!event.isPrimary || event.button !== 0) return;
    cancel();
    const {pointerId,currentTarget} = event;
    const view = currentTarget.ownerDocument.defaultView;
    controller = new AbortController();
    const options = {signal:controller.signal};
    const end = next => {if (next.pointerId === pointerId) cancel();};
    view.addEventListener('pointermove',next => {
      if (next.pointerId === pointerId) seek(frameFromX(next.clientX));
    },options);
    view.addEventListener('pointerup',end,options);
    view.addEventListener('pointercancel',end,options);
    view.addEventListener('blur',cancel,options);
    currentTarget.addEventListener('lostpointercapture',end,options);
    seek(frameFromX(event.clientX));
  };
}
