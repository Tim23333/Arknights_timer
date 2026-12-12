import test from 'node:test';
import assert from 'node:assert/strict';
import {createActionFeedback, createReporter, failureText, RequestFailure, requestJson, stackFrames} from '../../src/renderer/shared/api/diagnostics.mjs';
import {createPreviewCalculation} from '../../src/renderer/shared/enemy-preview/calculation.mjs';
import {bindResourceVersionSettings} from '../../src/renderer/shared/components/resourceVersionSettings.mjs';
import {createFieldDisplay} from '../../src/renderer/shared/data/fieldDisplay.mjs';
import {createColumnPreferences} from '../../src/renderer/shared/components/columnPreferences.mjs';
import {protocolFailure} from '../../src/renderer/features/garrison/protocol.mjs';
import {captureDetails} from '../../src/renderer/features/garrison/analytics/details.mjs';
import {observedAttribute, attributePresentation} from '../../src/renderer/shared/components/attributeValue.mjs';

test('explicit feature failures reuse the server code, keep details in the panel and rearm on recovery', async () => {
  const notices = [], reports = [];
  const reporter = createReporter(async (_,init) => reports.push(JSON.parse(init.body)), () => 0, '');
  const feedback = createActionFeedback((...args) => notices.push(args),reporter,() => 0);
  const rejected = new RequestFailure('无法导入选定文件',400,'UI.REQUEST_REJECTED');
  feedback.fail('布置导入失败','ui.action_failed',new DOMException('cancel','AbortError'));
  feedback.fail('布置导入失败','ui.action_failed',rejected);
  feedback.fail('资源包导入失败','ui.action_failed',rejected);
  feedback.recovered('布置导入失败');
  feedback.fail('资源包导入失败','ui.action_failed',rejected);
  feedback.recovered('资源包导入失败');
  feedback.fail('资源包导入失败','ui.action_failed',rejected);
  assert.equal(failureText(rejected,'失败'),'无法导入选定文件 · UI.REQUEST_REJECTED');
  assert.deepEqual(notices,[['布置导入失败','UI.REQUEST_REJECTED'],['资源包导入失败','UI.REQUEST_REJECTED']]);
  assert.deepEqual(reports,[]);
  feedback.fail('布置保存失败','ui.preference_unavailable',new Error('storage'));
  assert.deepEqual(reports,[{event:'ui.preference_unavailable'}]);
});

test('identical failures and recovery remain independent across feature scopes', () => {
  const seen = [];
  const feedback = createActionFeedback((label, code, scope) => seen.push(scope), () => {}, () => 0);
  const fail = scope => feedback.fail('布置载入失败', 'ui.action_failed',
    new RequestFailure('读取失败', 500, 'CAPTURE.READ_FAILED', scope), 'global');
  fail('overview');
  fail('roguelike');
  feedback.recovered('布置载入失败', 'overview');
  fail('overview');
  fail('roguelike');
  assert.deepEqual(seen, ['overview','roguelike','overview']);
});

test('preview worker failure preserves the newest calculation and ignores replies from the retired worker', async () => {
  const reports = [], results = [];
  let stopped = false;
  const worker = {postMessage() {},terminate() {stopped = true;}};
  const run = createPreviewCalculation(item => results.push(item),{
    createWorker:() => worker, calculate:input => input * 2, report:event => reports.push(event),
  });
  const old = run.submit({revision:1,input:1});
  await Promise.resolve();
  const newest = run.submit({revision:2,input:5});
  const late = worker.onmessage;
  worker.onerror({error:new Error('worker failed'),preventDefault() {}});
  await Promise.all([old,newest]);
  late({data:{revision:1,result:0}});
  await run.submit({revision:3,input:2});
  assert.equal(stopped,true);
  assert.deepEqual(results,[{revision:2,result:10},{revision:3,result:4}]);
  assert.deepEqual(reports,['ui.action_failed']);
});

test('archived enhanced scenes expose partial fields independently of the protocol', () => {
  const fields = Object.fromEntries(captureDetails({capture:{source:'host_protocol',target:'pc',captureMode:'enhanced',
    sceneStatus:'partial',sceneCode:'CAPTURE.SOURCE_UNAVAILABLE',sceneIssues:{previewSkills:'CAPTURE.READ_FAILED'},
    protocol_code:'CAPTURE.NPCAP_PERMISSION'}}));
  assert.equal(fields['最近场景状态'],'部分场景可用');
  assert.equal(fields['场景状态码'],'CAPTURE.SOURCE_UNAVAILABLE');
  assert.equal(fields['预览敌人技能'],'CAPTURE.READ_FAILED');
  assert.equal(fields['协议错误码'],'CAPTURE.NPCAP_PERMISSION');
});

test('successful resource installation survives a failed version-list refresh without suggesting a repeat', async t => {
  const nodes = new Map();
  const section = new EventTarget();
  section.querySelector = key => {
    if (!nodes.has(key)) nodes.set(key,Object.assign(new EventTarget(),{options:[],value:''}));
    return nodes.get(key);
  };
  const calls = [], notices = [];
  t.mock.method(globalThis,'fetch',async url => {
    calls.push(url);
    return url.endsWith('/install') ? Response.json({id:'new'}) :
      Response.json({error:'目录读取失败',code:'STORAGE.READ_FAILED'},{status:503});
  });
  const feedback = createActionFeedback(label => notices.push(label));
  bindResourceVersionSettings(section,feedback);
  const file = section.querySelector('[data-resource-file]');
  file.files = [new Blob(['offline sample'])];
  file.dispatchEvent(new Event('change'));
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls,['/api/resources/install','/api/resources/versions']);
  assert.match(section.querySelector('[data-resource-status]').textContent,/已安装.*STORAGE\.READ_FAILED/);
  assert.deepEqual(notices,[]);
});

test('resource directory status preserves codes delivered alongside a usable catalog', async t => {
  const nodes = new Map();
  const section = new EventTarget();
  section.querySelector = key => {
    if (!nodes.has(key)) nodes.set(key,{addEventListener() {},replaceChildren() {},options:[],value:''});
    return nodes.get(key);
  };
  const catalog = {installed:[],problem:'资源激活状态不可读',problemCode:'STORAGE.READ_FAILED'};
  t.mock.method(globalThis,'fetch',async () => Response.json(catalog));
  const refresh = bindResourceVersionSettings(section);
  const status = section.querySelector('[data-resource-status]');
  await refresh();
  assert.equal(status.textContent,'资源激活状态不可读 · STORAGE.READ_FAILED');
  delete catalog.problemCode;
  await refresh();
  assert.equal(status.textContent,'资源激活状态不可读');
  delete catalog.problem;
  await refresh();
  assert.equal(status.textContent,'');
});

test('the report exposes both the specific PC reset cause and legacy source resets', () => {
  const reason = value => Object.fromEntries(captureDetails({capture:{capture_last_close:{reason:value}}}))['最近停采原因'];
  assert.equal(reason('adapter_drop_count_changed'),'网卡丢包计数发生变化');
  assert.equal(reason('ownership_discovery_failed'),'系统未能核实游戏连接归属');
  assert.equal(reason('source_reset'),'采集源重置（未记录具体原因）');
  assert.equal(reason('future_reset_reason'),'future_reset_reason');
});

test('unreadable column preferences keep defaults and report the schema error', async () => {
  const events = [];
  const store = createColumnPreferences(async () => ({version:1,columnOrders:[]}),
    (event, error) => events.push([event, error instanceof Error]));
  assert.equal(await store.load(), false);
  assert.match(store.error, /格式不兼容/);
  assert.equal(store.get('example'), null);
  assert.deepEqual(events, [['ui.preference_unavailable', true]]);
});

test('a producer code wins over a contradictory legacy reason through presentation', () => {
  for (const [code, reason, expected] of [
    ['CAPTURE.READ_FAILED','source_unverified','error'],
    ['DATA.NOT_PROVIDED','read_failed','off'], ['FUTURE.CODE','read_failed','off'],
    [null,'read_failed','error'],
  ]) {
    const cell = observedAttribute(null,{collectionState:'unavailable',code,reason});
    assert.equal(attributePresentation(cell).state,expected);
  }
});

test('reporter restricts frames and events, rate limits and survives its own transport failure', async () => {
  const origin = 'http://localhost:5555';
  const error = new Error('private text');
  error.stack = 'Error: secret\n    at foo ('+origin+'/components/app.mjs?v=private:45:12)\n    at https://example.org/private.js:1:4\n    at C:/secret/user.mjs:2:5';
  assert.equal(stackFrames(error,origin),'app.mjs:45:12');
  const posts = [];
  let now = 0;
  const report = createReporter(async (url, options) => {posts.push(JSON.parse(options.body)); throw Error('offline');}, () => now, origin);
  await report('untrusted text',error);
  let capturedStacks = 0;
  const capture = () => { capturedStacks++; return error; };
  await report('ui.action_failed',capture);
  await report('ui.action_failed',capture);
  assert.equal(capturedStacks,1);
  assert.deepEqual(posts,[{event:'ui.action_failed',stack:'app.mjs:45:12'}]);
  now += 21000;
  await report('ui.action_failed');
  assert.deepEqual(posts[1],{event:'ui.action_failed'});
});

test('server HTTP failure and caller cancellation skip renderer diagnostics, invalid success is recorded', async () => {
  const events = [];
  const report = event => events.push(event);
  const http = async () => new Response('bad',{status:500});
  await assert.rejects(requestJson('/api/test',{},'读取失败',http,report),/读取失败/);
  const rejected = async () => Response.json({error:'配置暂不可读', code:'STORAGE.READ_FAILED'}, {status:500});
  await assert.rejects(requestJson('/api/test', {}, '读取失败', rejected, report),
    error => error.code === 'STORAGE.READ_FAILED' && error.status === 500);
  const aborted = new AbortController();
  aborted.abort();
  await assert.rejects(requestJson('/api/test',{signal:aborted.signal},'读取失败',async () => {throw aborted.signal.reason;},report));
  assert.deepEqual(events,[]);
  await assert.rejects(requestJson('/api/test',{},'读取失败',async () => new Response('private'),report),
    error => error.message === '读取失败' && error.status === 200 && error.code === 'UI.REQUEST_FAILED');
  assert.deepEqual(events,['ui.request_failed']);
});

test('a successful status read preserves the terminal worker error and an explicit command rejection still throws', async () => {
  const terminal = {state:'error', error:'扫描失败', candidateCount:0};
  const events = [];
  const read = value => requestJson('/api/command', {}, '读取失败',
    async () => Response.json(value), event => events.push(event));
  assert.deepEqual(await read(terminal), terminal);
  await assert.rejects(read({ok:false, error:'任务已过期', code:'UI.REQUEST_REJECTED'}),
    error => error.message === '任务已过期' && error.code === 'UI.REQUEST_REJECTED');
  await assert.rejects(read({ok:false, error:{}, code:[]}),
    error => error.message === '读取失败' && error.code === null);
  assert.deepEqual(events, []);
});

test('protocol worker pause is labeled in archived and live metadata and older captures omit the code', () => {
  const status = {protocol_status:'worker_failed',protocol_code:'ENGINE.WORKER_CRASH_LOOP'};
  assert.equal(protocolFailure(status.protocol_status, status.protocol_code), '协议采集已暂停 · ENGINE.WORKER_CRASH_LOOP');
  assert.equal(protocolFailure('capturing'), '');
  const meta = Object.fromEntries(captureDetails({capture:status}));
  assert.equal(meta['实时协议'], '协议采集已暂停');
  assert.equal(meta['协议错误码'], 'ENGINE.WORKER_CRASH_LOOP');
  assert.equal(Object.fromEntries(captureDetails({capture:{protocol_status:'waiting_game'}}))['协议错误码'],undefined);
});

test('host statuses distinguish discovery, waiting for a match, capture and driver failures', async () => {
  const {protocolStateText, deviceFallbackSource} = await import('../../src/renderer/features/garrison/protocol.mjs');
  const pc = {source:'pc', garrison_enabled:true, protocol_enabled:true, protocol_tool:'safe'};
  assert.match(protocolStateText({...pc,protocol_status:'waiting_game'}),/PC/);
  assert.match(protocolStateText({...pc,protocol_status:'npcap_missing'}),/Npcap/);
  assert.match(protocolStateText({...pc,protocol_status:'waiting_match'}),/PC.*等待对局/);
  assert.match(protocolStateText({...pc,source:'emulator',protocol_status:'waiting_match'}),/模拟器.*等待对局/);
  assert.match(protocolStateText({...pc,protocol_status:'capturing'}),/采集/);
  assert.equal(deviceFallbackSource({...pc,protocol_status:'capture_unavailable'}),null);
  assert.equal(deviceFallbackSource({...pc,protocol_tool:'auto',protocol_status:'capture_unavailable'}),null);
  assert.equal(deviceFallbackSource({...pc,source:'emulator',protocol_tool:'auto',protocol_status:'capture_unavailable'}),'auto');
  assert.equal(Object.fromEntries(captureDetails({capture:{source:'host_protocol'}}))['采集来源'],'本机网卡协议采集');
  const enhanced = Object.fromEntries(captureDetails({capture:{source:'host_protocol',target:'pc',
    captureMode:'enhanced',sceneStatus:'scope_mismatch'}}));
  assert.equal(enhanced['卫戍采集方式'],'增强模式');
  assert.equal(enhanced['最近场景状态'],'等待场景与对局匹配');
});

test('PC enhanced status and diagnostics describe read-only scene capture', async () => {
  const {protocolStateText} = await import('../../src/renderer/features/garrison/protocol.mjs');
  const engines = {source:'pc', garrison_enabled:true, protocol_tool:'enhanced', protocol_status:'capturing'};
  assert.equal(protocolStateText(engines), '正在读取本局 PC 客户端状态');
  const fields = Object.fromEntries(captureDetails({capture:{source:'timeline_memory', transport:'pc_memory',
    target:'pc', captureMode:'enhanced', sceneStatus:'current'}}));
  assert.equal(fields['采集来源'], '微风的工具包内存采样');
  assert.equal(fields['最近场景状态'], '场景已同步');
  assert.equal(fields['数据包'], undefined);
});

test('field-table projection preserves a code-only failure while a stopped producer clears the hold', () => {
  const projection = createFieldDisplay();
  const context = {kind:'enemy',precision:2,policy:{generation:1,fields:[]}};
  const column = {key:'hp'};
  const meta = {sessionId:'s',policyGeneration:1,collectionState:'current'};
  function cell(record, value, batch = meta) {
    const row = {id:'e1',fieldStates:{'enemy.hp':record},value};
    const view = projection.project({meta:batch,items:[row]},context,[column],item => item.value);
    return view.cell(row,column);
  }
  const failed = {collectionState:'unavailable',code:'CAPTURE.READ_FAILED',reason:'source_unverified'};
  assert.equal(attributePresentation(cell(failed,'—')).state,'error');
  assert.equal(attributePresentation(cell({collectionState:'current'},'25')).state,'live');
  assert.equal(attributePresentation(cell(failed,'—')).state,'held');
  assert.equal(attributePresentation(cell(failed,'—',{...meta,code:'CAPTURE.SOURCE_STOPPED'})).state,'error');
});
