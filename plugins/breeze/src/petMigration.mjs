import {bubbleDefaultQueue} from './petBubbleDefaults.mjs';

// One-time import of Timeline's former browser-only pet. Only a pristine companion
// store accepts this transaction. Original browser records remain available.
const marker = 'timeline.whale.imported';
const oldPrefix = 'timeline.pet.';

async function oldMedia() {
  if (!globalThis.indexedDB) return {};
  if (indexedDB.databases && !(await indexedDB.databases()).some(db => db.name === 'timeline-pet-media')) return {};
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('timeline-pet-media');
    open.onblocked = () => reject(new Error('请关闭旧版桌宠窗口再重试'));
    open.onupgradeneeded = () => open.transaction.abort();
    open.onerror = () => open.error?.name === 'AbortError' ? resolve({}) : reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      if (!db.objectStoreNames.contains('media')) { db.close(); resolve({}); return; }
      const tx = db.transaction('media'), records = {};
      for (const key of ['avatar', 'avatarSelection', 'down', 'up']) {
        const req = tx.objectStore('media').get(key);
        req.onsuccess = () => { records[key] = req.result; };
      }
      tx.oncomplete = () => { db.close(); resolve(records); };
      tx.onabort = () => { db.close(); reject(tx.error); };
    };
  });
}

function dataURL(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.onabort = () => reject(new Error('旧版桌宠资源读取中断'));
    reader.readAsDataURL(file);
  });
}

async function legacyClip(file) {
  if (!file) return null;
  // The original fragment library stores PCM WAV. The simplified editor also
  // accepted MP3/OGG. Decode offline, preserving both stereo channels.
  const ctx = new OfflineAudioContext(2, 1, 44100);
  const audio = await ctx.decodeAudioData(await file.arrayBuffer());
  const channels = Math.min(audio.numberOfChannels, 2);
  const length = 2 * channels * audio.length;
  if (length > 8 * 1024 * 1024 - 44) throw Error('旧音效超出片段库容量');
  const wav = new DataView(new ArrayBuffer(44 + length));
  const literal = (offset, text) => [...text].forEach((ch, i) => wav.setUint8(offset+i, ch.charCodeAt(0)));
  literal(0, 'RIFF'); wav.setUint32(4, length + 36, true); literal(8, 'WAVEfmt ');
  wav.setUint32(16,16,true); wav.setUint16(20,1,true); wav.setUint16(22,channels,true);
  wav.setUint32(24,audio.sampleRate,true); wav.setUint32(28,audio.sampleRate * channels * 2,true);
  wav.setUint16(32,channels*2,true); wav.setUint16(34,16,true); literal(36,'data'); wav.setUint32(40,length,true);
  for (let c=0; c<channels; c++) {
    const samples = audio.getChannelData(c);
    for (let i=0; i<samples.length; i++) {
      const value = Math.min(1,Math.max(-1,samples[i]));
      wav.setInt16(44+(i*channels+c)*2,value*(value<0 ? 32768 : 32767),true);
    }
  }
  return {name:file.name || '旧版音效',audio:await dataURL(new Blob([wav.buffer],{type:'audio/wav'}))};
}

function anchors(p, pos) {
  const width=document.documentElement.clientWidth, height=innerHeight;
  const zone = (values, flip) => ({L:values.left,T:values.top,R:values.right,B:values.bottom,F:flip});
  const flip = p.mirror === false ? 0 : (p.flipPercent ?? 50);
  if (p.percent && p.pixels) localStorage.setItem('timeline.whale.snap', JSON.stringify({
    v:3,mode:({pixels:'px',off:'off'})[p.snap] || 'ratio',
    ratio:zone(p.percent, flip),px:zone(p.pixels,Math.round(width*flip/100)),
  }));
  if (!Number.isFinite(pos?.x) || !Number.isFinite(pos?.y)) return;
  const size=Math.min(Math.min(width*.9,height*.95),(width<=660?224:264)*(p.scale??100)/100);
  const x=pos.flip?pos.x:pos.x-size*.40546, y=pos.y-size*.40546;
  localStorage.setItem('timeline.whale.pos',JSON.stringify({v:2,hAnchor:pos.right?'right':'left',
    hDist:pos.right?0:Math.max(0,Math.round(x)),vAnchor:pos.bottom?'bottom':'top',
    vDist:pos.bottom?0:Math.max(0,Math.round(y))}));
}

export async function migratePet({requestJson}) {
  if (localStorage.getItem(marker)) return;
  const prefs = JSON.parse(localStorage.getItem(oldPrefix+'preferences'));
  const pos = JSON.parse(localStorage.getItem(oldPrefix+'position'));
  const muted = localStorage.getItem(oldPrefix+'muted');
  const media = await oldMedia();
  if (!prefs && !pos && muted === null && !media.avatar && !media.down && !media.up) return;
  const state = await requestJson('/api/pet/status.json');
  if (typeof state?.configured !== 'boolean') throw Error('旧版桌宠配置状态不可读');
  if (state.configured) return;
  const p = prefs || {};
  const size = {scale:(p.scale??100)/100,sound:muted!=='true',vol:(p.volume??90)/100,
    bubbleOn:p.bubbles!==false, menuBtnHide:p.showButton===false, scrollGapOn:p.avoidScroll!==false, scrollGapPx:p.gap??8};
  const lines = (p.messages || '').split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
  const bubble = {v:1,tapAdvance:p.advance===true,lib:[],items:lines.length ? [
    {kind:'custom',modules:[{type:'text',text:'游戏时钟与逻辑帧'}]},
    ...lines.map(text=>({kind:'custom',modules:[{type:'text',text,size:p.fontSize??14,color:p.color??'#352e35'}]}))
  ] : bubbleDefaultQueue()};
  const role = media.avatar ? {name:media.avatar.name||'自定义角色',image:await dataURL(media.avatar),
    selected:media.avatarSelection!=='default'} : null;
  const audio = media.down || media.up ? {press:await legacyClip(media.down),release:await legacyClip(media.up)} : null;
  let result;
  try {
    result = await requestJson('/api/pet/import-legacy.json',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({size,bubble,role,audio})});
  } catch (error) {
    if (error.status === 409) return;
    throw error;
  }
  if (result?.ok !== true) throw Error('旧版桌宠配置未导入');
  anchors(p,pos);
  if (role?.selected && result.roleId) localStorage.setItem('timeline.whale.role',result.roleId);
  localStorage.setItem(marker,'1');
}
