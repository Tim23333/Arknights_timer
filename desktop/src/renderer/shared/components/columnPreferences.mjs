import {reportDiagnostic, requestJson} from '../api/diagnostics.mjs';
/** Program-owned preferences, not browser storage. Load once before constructing
 * tables; only explicit reorder/reset gestures enqueue writes. Different tables
 * merge on the server, while changes to the same table use last-write-wins.
 */
export const columnPreferencesChannel='timeline-column-preferences-v1';

function documentOrders(data){
  const values=data?.columnOrders;
  if(data?.version!==1||!values||typeof values!=='object'||Array.isArray(values)||
    Object.values(values).some(order=>!Array.isArray(order)||order.some(key=>typeof key!=='string')))
    throw Error('列顺序配置格式不兼容');
  return new Map(Object.entries(values).map(([table,order])=>[table,[...order]]));
}

export function createColumnPreferences(request, report = reportDiagnostic, {
  channel=null,id=globalThis.crypto?.randomUUID?.()||String(Math.random()),target=globalThis.window,
  channelFactory=target&&typeof BroadcastChannel==='function'?()=>new BroadcastChannel(columnPreferencesChannel):null,
}={}) {
  let orders=new Map(),error='',tail=Promise.resolve(),closed=false,sequence=0,writeEpoch=0,readEpoch=0,refreshing=false;
  const listeners=new Set(),dirty=new Set(),seen=new Map();
  // A forgotten popup destroy must not keep its table/renderer alive through a
  // singleton store. Active controllers own their callback, never vice versa.
  const finalizer=new FinalizationRegistry(record=>listeners.delete(record));
  function notify(table,source,reason){
    for(const record of listeners){
      const listener=record.listener.deref();
      if(!listener){listeners.delete(record);continue;}
      if(record.table===table){
        try{listener({table,source,error:reason});}
        catch(failure){void report('ui.action_failed',failure);}
      }
    }
  }
  function assign(table,order,source){
    const before=orders.get(table)??null;
    if(order===null)orders.delete(table);else orders.set(table,[...order]);
    if(JSON.stringify(before)!==JSON.stringify(order))notify(table,source);
  }
  async function refresh(){
    if(refreshing||closed)return;refreshing=true;
    try{
      while(dirty.size&&!closed){
        const tables=[...dirty],pending=tail;dirty.clear();await pending;if(closed)return;
        if(pending!==tail){for(const table of tables)dirty.add(table);continue;}
        const epoch=writeEpoch;
        try{
          const current=documentOrders(await request());if(closed)return;
          if(epoch!==writeEpoch){for(const table of tables)dirty.add(table);continue;}
          for(const table of tables)assign(table,current.get(table)??null);
          error='';
        }catch(reason){
          error=reason.message||String(reason);void report('ui.preference_unavailable',reason);
          for(const table of tables)notify(table,undefined,error);
        }
      }
    }finally{refreshing=false;}
  }
  function receive({data}){
    if(closed||data?.type!=='changed'||data.sender===id||typeof data.sender!=='string'||data.sender.length>128||
      !Number.isSafeInteger(data.sequence)||data.sequence<=0||typeof data.table!=='string'||
      !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(data.table)||(seen.get(data.sender)??0)>=data.sequence)return;
    seen.set(data.sender,data.sequence);if(seen.size>64)seen.delete(seen.keys().next().value);
    readEpoch++;
    dirty.add(data.table);void refresh();
  }
  function connect(){
    if(closed||channel)return;
    try{channel=channelFactory?.()||null;if(channel)channel.onmessage=receive;}
    catch(reason){void report('ui.preference_unavailable',reason);}
  }
  if(channel)channel.onmessage=receive;
  function save(table,order,source) {
    if(closed)return Promise.reject(Error('列顺序配置窗口已关闭'));
    writeEpoch++;
    const body={table,order:order===null?null:[...order]};
    // Preserve rapid move/reset order, even when an earlier save failed.
    const pending=tail.then(async()=>{
      const result=await request(body);
      // A recreated view must never mistake an unsaved draft for disk state.
      // The active controller independently keeps its layout and error label.
      if(!closed){
        assign(table,body.order,source);
        // Only a confirmed user write invalidates other windows. Receivers
        // reread the authoritative file; no draft or sampled values cross here.
        try{connect();channel?.postMessage({type:'changed',sender:id,sequence:++sequence,table});}
        catch(reason){void report('ui.preference_unavailable',reason);}
      }
      return result;
    });
    tail=pending.catch(()=>{});
    return pending;
  }
  function close(){
    if(closed)return;closed=true;dirty.clear();seen.clear();
    for(const record of listeners)finalizer.unregister(record);listeners.clear();
    if(channel){channel.onmessage=null;channel.close();channel=null;}
    target?.removeEventListener('pagehide',close);
  }
  target?.addEventListener('pagehide',close,{once:true});
  return {
    async load() {
      connect();
      try {
        // Listen before the initial GET. A confirmed edit while a late popup is
        // loading must not be lost before its controllers have subscribed.
        while(!closed){
          const pending=tail;await pending;if(pending!==tail)continue;
          const epoch=writeEpoch,remote=readEpoch,values=documentOrders(await request());
          if(closed)return false;
          if(epoch!==writeEpoch||remote!==readEpoch)continue;
          const tables=new Set([...orders.keys(),...values.keys()]);
          for(const table of tables)assign(table,values.get(table)??null);
          error='';return true;
        }
        return false;
      } catch(reason) {
        void report('ui.preference_unavailable', reason);
        error=reason.message||String(reason);
        return false;
      }
    },
    get(table) {const order=orders.get(table);return order?[...order]:null;},
    get error() {return error;},
    set:(table,order,source)=>save(table,order,source),
    remove:(table,source)=>save(table,null,source),
    subscribe(table,listener){
      if(closed)return()=>{};connect();
      const record={table,listener:new WeakRef(listener)};listeners.add(record);finalizer.register(listener,record,record);
      return()=>{listeners.delete(record);finalizer.unregister(record);};
    },
    close,
  };
}

function request(body) {
  return requestJson('/api/ui/column-order', {method:body ? 'POST' : 'GET', signal:AbortSignal.timeout(5000),
    ...(body ? {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {})}, '列顺序配置暂不可用');
}
export const columnPreferences=createColumnPreferences(request);
export const initializeColumnPreferences=()=>columnPreferences.load();
