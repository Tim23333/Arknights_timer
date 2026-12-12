export const addressingActive = value => Boolean(value && (
  ['scanning','refining','running','authorizing'].includes(value.state)
  || value.authorization === 'pending' || value.stopping));

/** Reads may be superseded; cancellation also preempts a pending mutation.
 * An HTTP abort does not undo a backend command, so late responses need their
 * own generation check and close() tells the page whether to send cancellation. */
export function createAddressingRequests({request,onState,onError,onPending=()=>{},timers=globalThis,clientId=crypto.randomUUID()}) {
  const mutations=new Set(['start','refine','apply','cancel','authorize']);
  let active=null,version=0,timer=null,closed=false,lastState,operationSequence=0,cancelParameters=null;
  const mutation=()=>({clientId,operationSequence:++operationSequence});
  function poll() {
    if (!closed && addressingActive(lastState)) timer=timers.setTimeout(()=>{timer=null;void perform('status');},350);
  }
  function perform(operation,values={}) {
    if (closed) return Promise.resolve();
    if (active && (operation==='status' || (active.operation!=='status' && operation!=='cancel'))) return active.promise;
    active?.controller.abort();
    timers.clearTimeout(timer);timer=null;
    const current=++version,controller=new AbortController();
    const parameters=mutations.has(operation)?{...values,...mutation()}:values;
    onPending(operation);
    const promise=Promise.resolve().then(()=>{
      if(!closed&&current===version)return request(operation,parameters,controller.signal);
    }).then(value=>{
      if (closed || current!==version) return;
      if(value?.superseded===true)return;
      if(operation==='apply' && typeof value?.ok==='boolean'){
        if(!value.ok) throw new Error(value.message || '地址应用失败');
        value={...lastState,state:'applied',error:'',progress:100};
      }
      if(!value||typeof value!=='object'||typeof value.state!=='string')throw new Error('寻址状态响应格式无效');
      lastState=value;onState(value,operation);
    }).catch(error=>{
      if (!closed && current===version && error?.name!=='AbortError') onError(error);
    }).finally(()=>{
      if (closed || current!==version) return;
      active=null;onPending(null);poll();
    });
    active={operation,controller,promise};
    return promise;
  }
  return {perform,get cancelParameters(){return cancelParameters&&{...cancelParameters};},close(){
    if (closed) return false;
    const cancel=addressingActive(lastState) || Boolean(active && mutations.has(active.operation));
    if(cancel)cancelParameters={...mutation(),onlyOwned:true};
    closed=true;++version;timers.clearTimeout(timer);active?.controller.abort();active=null;return cancel;
  }};
}
