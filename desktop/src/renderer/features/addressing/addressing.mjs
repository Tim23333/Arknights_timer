import {requestJson, observePageErrors, reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {addressingActive,createAddressingRequests} from './requests.mjs';

const byId = id => document.getElementById(id);
const status = byId('addressing-status');
const pending = new AbortController();
let stopped = false, lastState, processRequest, processVersion=0;

function showErrorMessage(message) {
  status.textContent = message;
  status.toggleAttribute('data-error', true);
}
function showError(error) {
  void reportDiagnostic('ui.action_failed',error);
  showErrorMessage(error.message);
}
observePageErrors(window, showErrorMessage);

function parameters() {
  const selected = byId('process').selectedOptions[0];
  return {processName:selected?.dataset.name || '', processId:Number(selected?.value),
    min:Number(byId('minimum').value), max:Number(byId('maximum').value)};
}

function controls(value={}, operation=null) {
  const active=addressingActive(value),writing=Boolean(operation && operation!=='status');
  byId('cancel').disabled=operation==='cancel' || !(active || ['start','refine','authorize'].includes(operation));
  byId('refine').disabled=active || writing || !value.candidateCount;
  byId('start').disabled=active || writing;
  byId('apply').disabled=active || writing;
  byId('process').disabled=active || writing;
  byId('authorize').hidden=!value.requiresAdmin;
  byId('authorize').disabled=value.authorization==='pending' || writing;
}

function openClock() {
  window.open('/addressing/clock.html','_blank','noopener');
}
byId('open-clock').onclick = openClock;

function draw(value,operation) {
  lastState = value;
  controls(value);
  const states = {idle:'等待扫描', scanning:'正在扫描', refining:'正在筛选', running:'正在扫描',
    ready:'扫描完成', completed:'扫描完成', cancelled:'已取消', error:'扫描失败', failed:'扫描失败', applied:'地址已应用', authorizing:'等待授权'};
  status.textContent = value.error || `${states[value.state] || value.state} · ${value.candidateCount || 0} 个候选地址`;
  status.toggleAttribute('data-error', Boolean(value.error));
  byId('progress').value = value.progress || 0;
  const rows = (value.candidates || []).map(address => {
    const row = document.createElement('tr');
    const cell = row.insertCell(); cell.textContent = address;
    const button = document.createElement('button');
    button.className = 'button'; button.type = 'button'; button.textContent = '选择地址';
    button.onclick = () => { byId('address').value = address; };
    row.insertCell().append(button);
    return row;
  });
  byId('candidates').tBodies[0].replaceChildren(...rows);
  if (operation !== 'apply' && value.candidates?.length === 1) byId('address').value = value.candidates[0];
  if (operation==='apply' && value.state==='applied' && !value.error) openClock();
}

const requests=createAddressingRequests({
  request:(operation,values,signal)=>requestJson('/api/command', {method:'POST', signal:AbortSignal.any([pending.signal,signal,AbortSignal.timeout(15000)]),
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'manual-addressing', params:{...values,operation}})}, '寻址操作暂时不可用'),
  onState:draw,onError:showError,onPending:operation=>controls(lastState,operation),
});
function perform(operation,values=parameters()) {
  return requests.perform(operation,values);
}

async function refreshProcesses() {
  if(stopped)return;
  processRequest?.abort();processRequest=new AbortController();const current=++processVersion;
  try {
    const value = await requestJson('/api/command', {method:'POST', signal:AbortSignal.any([pending.signal,processRequest.signal,AbortSignal.timeout(15000)]),
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({action:'manual-addressing', params:{operation:'processes'}})});
    if (stopped || current!==processVersion || addressingActive(lastState)) return;
    const previous = byId('process').value;
    const options = [...(value.processes || [])].sort((a, b) => Number(b.recommended) - Number(a.recommended))
      .map(process => {
        const option = document.createElement('option');
        option.value = String(process.pid); option.dataset.name = process.name;
        option.textContent = `${process.name} · PID ${process.pid}`;
        return option;
      });
    byId('process').replaceChildren(...options);
    if (options.some(option => option.value === previous)) byId('process').value = previous;
  } catch (error) { if (!stopped && current===processVersion && error?.name!=='AbortError') showError(error); }
}

byId('addressing-form').onsubmit = event => { event.preventDefault(); void perform('start'); };
byId('refine').onclick = () => void perform('refine');
byId('cancel').onclick = () => void perform('cancel');
byId('authorize').onclick = () => void perform('authorize');
byId('refresh-processes').onclick = () => void refreshProcesses();
byId('apply-form').onsubmit = event => {
  event.preventDefault(); void perform('apply', {...parameters(), address:byId('address').value});
};
window.addEventListener('pagehide', event => {
  stopped = true; const cancel=requests.close(); pending.abort();
  if(event.persisted)window.addEventListener('pageshow',()=>location.reload(),{once:true});
  if (cancel) {
    void fetch('/api/command', {method:'POST', keepalive:true,signal:AbortSignal.timeout(5000),headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'manual-addressing', params:{operation:'cancel',...requests.cancelParameters}})}).catch(error => reportDiagnostic('ui.action_failed', error));
  }
}, {once:true});
void refreshProcesses();
void perform('status');
