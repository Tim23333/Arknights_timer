import type {Writable} from 'node:stream';

export interface NativeMiniInput {
  kind:'wheel'|'right'; x:number; y:number; delta:number; hwnd:string; generation:number;
}

export function createMiniEventParser(onEvent:(value:NativeMiniInput)=>void, onFailure:(error:Error)=>void) {
  const limit=65536;
  let remainder='',dropping=false,closed=false;
  function line(raw:string) {
    try {
      if(raw.length>limit)throw new Error('后台窗口事件超过大小限制');
      const packet=JSON.parse(raw) as {event:string;payload:NativeMiniInput};
      const value=packet?.payload;
      if(packet?.event!=='mini-input'||!value||!['wheel','right'].includes(value.kind)
          ||!Number.isFinite(value.x)||!Number.isFinite(value.y)||!Number.isFinite(value.delta)
          ||!Number.isSafeInteger(value.generation)||value.generation<0
          ||typeof value.hwnd!=='string'||!/^0x[\da-f]+$/i.test(value.hwnd))throw new Error('后台窗口事件无效');
      onEvent(value);
    } catch { onFailure(new Error('后台窗口事件未通过校验')); }
  }
  return {push(chunk:string) {
    if(closed)return;
    if(dropping){const newline=chunk.indexOf('\n');if(newline<0)return;chunk=chunk.slice(newline+1);dropping=false;}
    remainder+=chunk;
    let newline;
    while((newline=remainder.indexOf('\n'))>=0){
      const current=remainder.slice(0,newline);remainder=remainder.slice(newline+1);line(current);
    }
    if(remainder.length>limit){remainder='';dropping=true;onFailure(new Error('后台窗口事件超过大小限制'));}
  },close(){closed=true;remainder='';}};
}

/** Stream.write(false) already queued that record. While it drains, subsequent
 * geometry/settings generations replace one pending configuration instead of
 * growing stdin without a bound. Shutdown owns the separate final quit record. */
export function createLatestMiniWriter(stream:Writable,onFailure:(error:unknown)=>void) {
  let latest:string|undefined,blocked=false,closed=false;
  function close(){
    if(closed)return;closed=true;latest=undefined;
    stream.removeListener('drain',drain);stream.removeListener('close',close);
  }
  function flush(){
    if(closed||blocked||latest===undefined||stream.destroyed||stream.writableEnded)return;
    const encoded=latest;latest=undefined;
    try{blocked=!stream.write(encoded);}catch(error){close();onFailure(error);}
  }
  function drain(){blocked=false;flush();}
  stream.on('drain',drain);stream.once('close',close);
  return {send(configuration:Record<string,unknown>){
    if(closed||stream.destroyed||stream.writableEnded)return;
    try{latest=JSON.stringify({command:'mini-configure',params:configuration})+'\n';flush();}
    catch(error){onFailure(error);}
  },close};
}
