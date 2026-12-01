// Accepted worktable snapshots only. Presence is independent of sampled frames;
// a paused producer never becomes a synthetic clock or a second capture client.
export const enemyMiniChannelName='timeline-enemy-mini-v1';
const LEASE_MS=5000;
const validSnapshot=value=>value===null||Boolean(value&&typeof value==='object'&&
  value.payload&&typeof value.payload==='object'&&!Array.isArray(value.payload)&&
  (value.payload.items===undefined||Array.isArray(value.payload.items))&&
  Array.isArray(value.columns)&&Array.isArray(value.policy?.fields)&&typeof value.connected==='boolean');

/** Snapshot construction and the channel's structured clone happen only while a
 * receiver holds a lease. readSnapshot reads the main window's accepted mirror,
 * independently of requestAnimationFrame or whether that window is visible. */
export function createEnemyMiniPublisher({readSnapshot,onDetail,channel=new BroadcastChannel(enemyMiniChannelName),
  id=crypto.randomUUID(),timers=globalThis,now=()=>performance.now()}){
  const receivers=new Map();let closed=false,latest,revision=0;
  function prune(){for(const [receiver,seen] of receivers)if(now()-seen>=LEASE_MS)receivers.delete(receiver);}
  function send(target){
    prune();if(closed||!receivers.size)return false;
    const snapshot=latest===undefined?readSnapshot():latest;
    if(!validSnapshot(snapshot??null))return false;
    channel.postMessage({type:'snapshot',sender:id,target,revision,snapshot:snapshot??null});return true;
  }
  channel.onmessage=({data})=>{
    if(closed||!data||typeof data.sender!=='string'||data.sender===id)return;
    if(data.target&&data.target!==id){
      if(data.type==='request'||data.type==='presence')receivers.delete(data.sender);
      return;
    }
    if(data.type==='closed'){receivers.delete(data.sender);return;}
    if(data.type==='detail'){
      prune();if(receivers.has(data.sender)&&typeof data.entityId==='string'&&data.entityId.length>0&&data.entityId.length<=256)void onDetail?.(data.entityId);
      return;
    }
    if(data.type==='request'||data.type==='presence'){
      const fresh=!receivers.has(data.sender);receivers.set(data.sender,now());
      if(data.type==='request'||fresh)send(data.sender);
    }
  };
  const heartbeat=timers.setInterval(()=>{
    prune();if(!closed&&receivers.size)channel.postMessage({type:'heartbeat',sender:id,revision});
  },1000);
  return {
    publish(snapshot){if(closed)return false;latest=snapshot;revision++;return send();},
    close(){if(closed)return;closed=true;channel.postMessage({type:'closed',sender:id});
      latest=undefined;receivers.clear();timers.clearInterval(heartbeat);channel.onmessage=null;channel.close();},
  };
}

/** One worktable owns a receiver until its explicit close or lease timeout.
 * Lost-source reports retain the untouched snapshot and its original evidence;
 * only the transport flag changes. Heartbeats never repeat/clone enemy rows. */
export function createEnemyMiniReceiver({onChange,channel=new BroadcastChannel(enemyMiniChannelName),
  id=crypto.randomUUID(),timers=globalThis,now=()=>performance.now()}){
  let source=null,owner=null,lastSeen=0,snapshot=null,closed=false,status='waiting';
  const post=(type,target,extra={})=>{if(!closed)channel.postMessage({...extra,type,sender:id,target});};
  function notify(){onChange({snapshot,sender:owner,status,connected:status==='shared'&&Boolean(snapshot?.connected)});}
  function lost(){source=null;if(status==='lost'||status==='waiting')return;status='lost';notify();}
  channel.onmessage=({data})=>{
    if(closed||!data||typeof data.sender!=='string'||data.sender===id||(data.target&&data.target!==id))return;
    if(data.type==='closed'&&source===data.sender){lost();post('request');return;}
    if(data.type==='heartbeat'&&source===data.sender){lastSeen=now();return;}
    if(data.type!=='snapshot'||!validSnapshot(data.snapshot))return;
    if(source&&source!==data.sender&&now()-lastSeen<LEASE_MS){post('closed',data.sender);return;}
    source=owner=data.sender;lastSeen=now();snapshot=data.snapshot;status='shared';notify();post('presence',source);
  };
  notify();
  const heartbeat=timers.setInterval(()=>{
    if(closed)return;
    if(source&&now()-lastSeen>=LEASE_MS)lost();
    post(source?'presence':'request',source);
  },1000);
  post('request');
  return {requestDetail(entityId){
    if(closed||!source||typeof entityId!=='string'||!entityId||entityId.length>256)return false;
    post('detail',source,{entityId});return true;
  },close(){if(closed)return;post('closed',source);closed=true;
    snapshot=null;source=owner=null;timers.clearInterval(heartbeat);channel.onmessage=null;channel.close();}};
}
