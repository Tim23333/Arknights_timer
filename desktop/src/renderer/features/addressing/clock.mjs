import {clockChannelName, createClockReceiver} from '../../shared/api/clockRelay.mjs';
import {formatClock} from '../../shared/data/model.mjs';

const get=id=>document.getElementById(id);
const bridge=window.timerWindow;
function render({clock,connected,status}) {
  const pc=clock?.meta?.captureSource==='pc' || clock?.clockSource==='pc';
  const live=status==='shared' && connected && !pc && clock?.connected && clock.clockSource==='host' &&
    (!clock.meta?.collectionState || clock.meta.collectionState==='current');
  const valid=key=>live && Number.isFinite(clock[key]) &&
    (!clock.fieldStates?.['battle.'+key] || clock.fieldStates['battle.'+key].collectionState==='current');
  const time=valid('gameTime'), frame=valid('fixedFrame');
  get('timer').toggleAttribute('data-active',time || frame);
  get('time').textContent=time ? formatClock(clock.gameTime) : '—';
  get('frame').textContent=frame ? String(clock.fixedFrame) : '—';
  get('source').textContent=time || frame ? '旧版寻址' :
    status==='lost' ? '主窗口已断开' : clock?.clockSource==='guest' ? '当前为自动寻址' :
    pc ? '当前为 PC 端' : '等待旧版时钟';
}
const receiver=createClockReceiver({channel:new BroadcastChannel(clockChannelName),id:crypto.randomUUID(),onChange:render});
function settings({opacity,locked,shortcutAvailable}) {
  get('timer').toggleAttribute('data-locked',locked);
  get('hint').hidden=!locked;
  get('opacity').value=String(Math.round(opacity*100));
  get('percent').textContent=get('opacity').value+'%';
  get('lock').disabled=!shortcutAvailable;
  get('lock').textContent=shortcutAvailable ? '锁定 · Alt+K' : 'Alt+K 已占用';
}
const stop=bridge?.subscribe(settings);
if (bridge) {
  settings(await bridge.control('status'));
  get('lock').onclick=()=>bridge.control('lock',true);
  get('opacity').oninput=event=>bridge.control('opacity',Number(event.target.value)/100);
} else {
  document.querySelector('footer').hidden=true;
}
get('close').onclick=()=>bridge ? bridge.control('close') : window.close();
window.addEventListener('pagehide',()=>{receiver.close();stop?.();},{once:true});
