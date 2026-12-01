import {reportDiagnostic} from '../api/diagnostics.mjs';
/** Browser presentation preference only. Keys, never labels or game values,
 * survive renamed/hidden fields. Missing/new columns retain their default order.
 * An injected program preference store handles persistence, independently of
 * the renderer. A failed save keeps the local layout with an explicit warning.
 */
export function createColumnOrder(id, store, {changed}={}) {
  let saved=[],persisted=true,error='',syncError='',generation=0,settled=Promise.resolve(true),destroyed=false,deferred=false;
  const source={};
  try {
    const value=id && store ? store.get(id) : null;
    if(Array.isArray(value)) saved=[...new Set(value.filter(key=>typeof key==='string'))];
  } catch (reason) {
    void reportDiagnostic('ui.preference_unavailable', reason);
    error = '列顺序未恢复';
  }
  function arrange(columns) {
    const byKey=new Map(columns.map(column=>[column.key,column]));
    const result=[];
    for(const key of saved) if(byKey.has(key)){result.push(byKey.get(key));byKey.delete(key);}
    return result.concat([...byKey.values()]);
  }
  function refresh(event={}){
    if(destroyed||event.source===source)return;
    if(!persisted){deferred=true;return;}
    if(event.error){syncError=event.error;changed?.();return;}
    const value=store?.get(id),next=Array.isArray(value)?[...new Set(value.filter(key=>typeof key==='string'))]:[];
    syncError='';
    if(JSON.stringify(next)===JSON.stringify(saved))return;
    saved=next;changed?.();
  }
  const unsubscribe=store?.subscribe?.(id,refresh);
  function persist(reset=false) {
    persisted=false;error='';syncError='';const current=++generation;
    const success=()=>{if(current===generation&&!destroyed){persisted=true;if(deferred){deferred=false;refresh();}}return true;};
    const failure=reason=>{if(current===generation)error=reason.message||String(reason);return false;};
    try {
      if(!id || !store)throw Error('该表未配置持久化存储');
      const pending=reset?store.remove(id,source):store.set(id,[...saved],source);
      settled=pending?.then ? Promise.resolve(pending).then(success,failure) : Promise.resolve(success());
    } catch(reason) {settled=Promise.resolve(failure(reason));}
  }
  return {arrange,refresh,get persisted(){return persisted;},get error(){return error||syncError;},get settled(){return settled;},get customized(){return saved.length>0;},
    move(columns,source,target,side='before') {
      if(destroyed)return false;
      if(source===target || !['before','after'].includes(side) ||
        !columns.some(column=>column.key===source) || !columns.some(column=>column.key===target))return false;
      // Keep hidden keys while moving the visible source next to its target.
      const known=new Set(saved),order=[...saved,...columns.filter(column=>!known.has(column.key)).map(column=>column.key)];
      order.splice(order.indexOf(source),1);
      order.splice(order.indexOf(target)+(side==='after'?1:0),0,source);
      saved=order;persist();return true;
    },
    reset(){if(destroyed)return;saved=[];persist(true);},
    destroy(){if(destroyed)return;destroyed=true;unsubscribe?.();},
  };
}
