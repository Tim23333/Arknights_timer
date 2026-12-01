import {createEnemyMiniReceiver} from '../../shared/api/enemyMiniRelay.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {sourceStopped} from '../../shared/components/attributeValue.mjs';
import {initializeColumnPreferences} from '../../shared/components/columnPreferences.mjs';
import {createPager} from '../../shared/components/pagination.mjs';
import {createTableRenderer} from '../../shared/components/tableRenderer.mjs';
import {createFieldDisplay} from '../../shared/data/fieldDisplay.mjs';
import {entityColumnValue,monitorStatus} from '../../shared/data/model.mjs';
import {createSourceMeta} from '../../shared/data/sourceMeta.mjs';

/** Consume every accepted message before DOM coalescing. A late mini may seed
 * missing history from the main window's existing projection, but only within
 * the exact source/session/policy/format scope. Once subscribed, its newer
 * accepted evidence must never be overwritten by an older main-window paint. */
export function createEnemyMiniProjection(){
  let display=createFieldDisplay(),scope=null,last=null,latest=null;
  function project(message,allowSeed=true){
    const snapshot=message.snapshot;
    if(!snapshot)return {rows:[],columns:[],cell:()=>'',heldCount:0,payload:{},connected:false,status:message.status,sender:message.sender};
    const policy=snapshot.policy,meta=snapshot.payload.meta||{};
    const precision=Number.isInteger(snapshot.precision)&&snapshot.precision>=0&&snapshot.precision<=12?snapshot.precision:2;
    const stopped=sourceStopped(meta)||meta.collectionState==='not_collected';
    const generation=meta.policyGeneration??policy.generation;
    const next=JSON.stringify([message.sender,meta.sessionId,generation,policy.generation,precision,stopped]);
    const columns=snapshot.columns.filter(column=>column&&typeof column.key==='string'&&
      !['detail','history'].includes(column.key)&&policy.fields.find(field=>field.id===(column.fieldId??`enemy.${column.key}`))?.display!==false);
    const context={kind:'enemy',policy,precision,retained:!message.connected||message.status!=='shared'};
    const valueOf=(row,column,index)=>entityColumnValue(row,column,index,precision);
    if(next!==scope){
      display=createFieldDisplay();scope=next;
      const old=snapshot.projectionMeta;
      const sameScope=allowSeed&&!stopped&&typeof meta.sessionId==='string'&&old?.sessionId===meta.sessionId&&
        (old.policyGeneration??policy.generation)===generation&&generation===policy.generation&&
        snapshot.projectionPrecision===precision&&!sourceStopped(old)&&
        (!Number.isFinite(snapshot.expiresInMs)||snapshot.expiresInMs>0);
      if(sameScope&&snapshot.retainedCells){
        const rawRows=new Map((snapshot.payload.items||[]).map(row=>[String(row.id),row]));
        const retained=new Map((snapshot.retainedRows||[]).map(row=>[String(row.id),row]));
        const rows=Object.entries(snapshot.retainedCells).map(([id,evidence])=>{
          const row=rawRows.get(id)||retained.get(id)||{id};const values={},states={};
          for(const column of columns){
            const cell=evidence?.[column.key],fieldId=column.fieldId??`enemy.${column.key}`;
            const field=policy.fields.find(value=>value.id===fieldId);
            const current=row.fieldStates?.[fieldId];
            if(!cell||!['current','static','historical','last_known'].includes(cell.freshness)||
              field?.collect===false||field?.display===false||current?.collectionState==='not_collected')continue;
            values[column.key]=cell.text;
            states[fieldId]={collectionState:cell.freshness==='static'?'static':'last_known',sourceFrame:cell.sourceFrame??null};
          }
          return {...row,id,columns:values,fieldStates:states};
        });
        display.project({meta:{...old,collectionState:'historical',frameConsistent:true},items:rows},context,columns,valueOf);
      }
    }
    const payload=stopped?{...snapshot.payload,items:[]}:snapshot.payload;
    const view=display.project(payload,context,columns,valueOf);
    return {...view,columns,payload,connected:message.connected,status:message.status,sender:message.sender,
      expiresInMs:snapshot.expiresInMs??null};
  }
  return {
    accept(message){last=message;latest=project(message);return latest;},
    expire(){scope=null;latest=last?project(last,false):latest;return latest;},
    get current(){return latest;},
  };
}

/** Transport-only lost notifications reuse a snapshot and cannot renew its
 * remaining display budget. Each newly accepted snapshot owns one deadline. */
export function createEnemyMiniExpiry({expire,timers=globalThis}){
  let snapshot,timeout=null;
  return {update(value,budget){
    if(value===snapshot)return;snapshot=value;timers.clearTimeout(timeout);timeout=null;
    if(Number.isFinite(budget))timeout=timers.setTimeout(expire,Math.max(0,budget));
  },close(){timers.clearTimeout(timeout);timeout=null;snapshot=undefined;}};
}

async function startEnemyMini(){
  const get=id=>document.getElementById(id),model=createEnemyMiniProjection();
  const native=typeof window.breezeDesktop?.enemyMini==='function';
  const lifecycle=new AbortController();let closed=false,receiver=null,frame=null,areaFrame=null,table=null,pager=null,locked=false;
  let areaObserver=null,unsubscribeState=null,unsubscribeInput=null,lastArea=null;
  const expiry=createEnemyMiniExpiry({expire:()=>{model.expire();schedule();}});
  const source=createSourceMeta(get('enemy-mini-meta'));
  function set(id,text){const node=get(id);if(node.textContent!==text)node.textContent=text;}
  function error(reason){void reportDiagnostic('ui.action_failed',reason);set('enemy-mini-action-status',reason.message||String(reason));}
  window.addEventListener('error',event=>{if(event.error)error(event.error);},{signal:lifecycle.signal});
  window.addEventListener('unhandledrejection',event=>{if(event.reason?.name!=='AbortError')error(event.reason);},{signal:lifecycle.signal});
  function draw(){
    frame=null;if(closed||!table)return;const view=model.current;
    if(!view)return;
    const rows=get('enemy-mini-hide-departed').checked?view.rows.filter(row=>!['departed','dead','removed'].includes(row.lifecycle)):view.rows;
    const page=locked?{items:rows,offset:0}:pager.slice(rows);table.update(view.columns,page.items,view.cell,page.offset);
    for(const item of page.items){
      const row=table.rowFor(item.id);if(!row)continue;
      if(row.dataset.enemyId!==String(item.id))row.dataset.enemyId=String(item.id);
      if(!row.hasAttribute('tabindex'))row.tabIndex=0;
    }
    const active=view.connected&&view.status==='shared';
    get('enemy-mini-source-lamp').dataset.state=active?'live':view.status==='waiting'?'waiting':'held';
    set('enemy-mini-source',view.status==='waiting'?'等待主工作台共享':view.status==='lost'?'主工作台共享已中断 · 最后已知值':
      active?'主工作台共享 · 已连接':'后端连接中断 · 最后已知值');
    source.update(view.payload.meta,active?undefined:view.status==='waiting'?'等待主工作台共享':'最后已知值（非当前值）');
    set('enemy-mini-monitor',monitorStatus(view.payload,undefined,view.heldCount));
    set('enemy-mini-count',`${rows.length} 个敌人`);
    scheduleArea();
  }
  function schedule(){if(!closed&&frame===null)frame=requestAnimationFrame(draw);}
  function state(value){
    if(!value||closed)return;
    if(typeof value.locked==='boolean'){
      locked=value.locked;
      get('enemy-mini-lock').setAttribute('aria-pressed',String(value.locked));
      const shortcut=value.shortcutAvailable===true;
      set('enemy-mini-lock', value.locked?'已锁定':shortcut?'锁定（Alt+K）':'锁定 / 鼠标穿透');
      set('enemy-mini-lock-hint', shortcut?'已锁定 · Alt+K 解锁':'已锁定 · 从托盘解锁');
      document.body.classList.toggle('mini-locked',value.locked);
      schedule();scheduleArea();
    }
    if(typeof value.opacity==='number'){
      const opacity=Math.round((value.opacity<=1?value.opacity:value.opacity/100)*100);
      get('enemy-mini-opacity').value=String(opacity);set('enemy-mini-opacity-value',`${opacity}%`);
      document.body.style.setProperty('--mini-opacity',String(Math.max(.25,Math.min(1,opacity/100))));
    }
    if(typeof value.alwaysOnTop==='boolean')set('enemy-mini-top',value.alwaysOnTop?'始终置顶':'敌人迷你窗口');
  }
  async function action(name,value){
    try{if(typeof window.breezeDesktop?.enemyMini!=='function')throw Error('窗口控制仅在桌面应用中可用');
      const result=await window.breezeDesktop.enemyMini(name,value);state(result);return result;
    }catch(reason){error(reason);return null;}
  }
  function scheduleArea(){
    if(closed||areaFrame!==null)return;
    areaFrame=requestAnimationFrame(()=>{
      areaFrame=null;if(closed||!table)return;
      const bounds=get('enemy-mini-table').parentElement.getBoundingClientRect();
      const area={x:Math.max(0,bounds.left),y:Math.max(0,bounds.top),
        width:Math.max(0,Math.min(innerWidth,bounds.right)-Math.max(0,bounds.left)),
        height:Math.max(0,Math.min(innerHeight,bounds.bottom)-Math.max(0,bounds.top))};
      const signature=JSON.stringify(area);if(signature===lastArea)return;lastArea=signature;
      if(window.breezeDesktop?.enemyMini)void action('hit-area',area);
    });
  }
  function detail(target){
    const row=target?.closest?.('#enemy-mini-table tbody tr[data-enemy-id]');if(!row)return;
    const sent=receiver?.requestDetail(row.dataset.enemyId);
    if(window.breezeDesktop?.enemyMini)void action('detail',row.dataset.enemyId);
    else if(!sent)error(Error('主工作台共享不可用，请恢复主工作台后查看详情'));
  }
  function nativeInput(input){
    if(closed||!table||!input||!Number.isFinite(input.x)||!Number.isFinite(input.y))return;
    const target=document.elementFromPoint(input.x,input.y),scroll=target?.closest?.('.table-scroll');
    if(scroll!==get('enemy-mini-table').parentElement)return;
    if(input.type==='wheel'&&Number.isFinite(input.deltaY))scroll.scrollBy({top:input.deltaY,left:input.deltaX||0,behavior:'auto'});
    if(input.type==='contextmenu')detail(target);
  }
  const closeWindow=()=>native?void action('close'):window.close();
  const refreshState=()=>{if(native)void action('status');};
  get('enemy-mini-close').addEventListener('click',closeWindow,{signal:lifecycle.signal});
  get('enemy-mini-lock').addEventListener('click',async()=>{
    const current=await action('status');if(current)void action('lock',!current.locked);
  },{signal:lifecycle.signal});
  get('enemy-mini-opacity').addEventListener('input',()=>{
    const opacity=Number(get('enemy-mini-opacity').value);set('enemy-mini-opacity-value',`${opacity}%`);
    document.body.style.setProperty('--mini-opacity',String(opacity/100));
  },{signal:lifecycle.signal});
  get('enemy-mini-opacity').addEventListener('change',()=>{if(native)void action('opacity',Number(get('enemy-mini-opacity').value)/100);},{signal:lifecycle.signal});
  get('enemy-mini-hide-departed').addEventListener('change',()=>{pager?.first();schedule();},{signal:lifecycle.signal});
  window.addEventListener('keydown',event=>{if(event.key==='Escape')closeWindow();},{signal:lifecycle.signal});
  const dispose=()=>{if(closed)return;closed=true;lifecycle.abort();receiver?.close();
    if(frame!==null)cancelAnimationFrame(frame);if(areaFrame!==null)cancelAnimationFrame(areaFrame);
    expiry.close();table?.destroy();areaObserver?.disconnect();unsubscribeState?.();unsubscribeInput?.();};
  window.addEventListener('pagehide',event=>{
    dispose();
    if(event.persisted)window.addEventListener('pageshow',()=>location.reload(),{once:true});
  },{once:true,signal:lifecycle.signal});
  window.addEventListener('beforeunload',dispose,{once:true,signal:lifecycle.signal});
  window.addEventListener('focus',refreshState,{signal:lifecycle.signal});
  document.addEventListener('pointerenter',refreshState,{signal:lifecycle.signal});
  window.addEventListener('resize',scheduleArea,{signal:lifecycle.signal});
  document.addEventListener('scroll',scheduleArea,{signal:lifecycle.signal,capture:true});
  unsubscribeState=window.breezeDesktop?.onEnemyMiniState?.(state);
  unsubscribeInput=window.breezeDesktop?.onEnemyMiniInput?.(nativeInput);
  if(native)refreshState();
  else {get('enemy-mini-lock').disabled=true;get('enemy-mini-lock').title='桌面应用支持锁定与鼠标穿透';set('enemy-mini-top','浏览器浮窗');}
  await initializeColumnPreferences();if(closed)return;
  table=createTableRenderer(get('enemy-mini-table'),{orderKey:'enemy-table',showFit:true,enemyPortraits:true,
    emptyMessage:'等待主工作台共享敌人数据。'});
  pager=createPager('敌人迷你窗口',schedule,10);get('enemy-mini-pager').append(pager.element);
  const element=get('enemy-mini-table');
  element.addEventListener('contextmenu',event=>{event.preventDefault();detail(event.target);},{signal:lifecycle.signal});
  element.addEventListener('dblclick',event=>detail(event.target),{signal:lifecycle.signal});
  element.addEventListener('keydown',event=>{
    if(event.key==='ContextMenu'||(event.shiftKey&&event.key==='F10')){event.preventDefault();detail(event.target);}
  },{signal:lifecycle.signal});
  areaObserver=new ResizeObserver(scheduleArea);areaObserver.observe(element.parentElement);scheduleArea();
  try{
    receiver=createEnemyMiniReceiver({onChange:message=>{
      const view=model.accept(message);expiry.update(message.snapshot,view.expiresInMs);
      schedule();
    }});
  }catch(reason){error(reason);set('enemy-mini-source','窗口共享不可用，请保留同源主工作台');}
}

if(globalThis.document?.querySelector('[data-enemy-mini]'))void startEnemyMini();
