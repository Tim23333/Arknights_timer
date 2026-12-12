import test from 'node:test';
import assert from 'node:assert/strict';
import {chartSegments, cursorPoint, rateOf, rateText} from '../../src/renderer/shared/components/operationsTrend.mjs';
import {sourceRows} from '../../src/renderer/shared/components/operationsDrawer.mjs';
import {comparisonSeries} from '../../src/renderer/shared/components/operationsComparison.mjs';

const general = {mode:'running', segmentId:'battle', seconds:3, measuredAt:50, effectiveHz:2/3};
const pause = {...general, mode:'paused', effectiveHz:null, measuredAt:53};
const gap = {mode:'gap', segmentId:'battle', measuredAt:54};
const recovered = {...general, segmentId:'reconnected', effectiveHz:0, measuredAt:65};
const points = [general,pause,gap,recovered];

test('comparison starts each source at its own first observed time and rate', () => {
  const frames = {key:'general', unit:'帧/秒', points:[{...general,effectiveHz:10},pause,gap,recovered]};
  const device = {key:'device', unit:'帧/秒', points:[
    {...general,mode:'combat',measuredAt:62,effectiveHz:0},
    {...general,mode:'combat',measuredAt:65,effectiveHz:5},
  ]};
  const [first, second] = comparisonSeries([frames,device], 65);
  assert.equal(first.origin,47);
  assert.equal(first.baseline,10);
  assert.deepEqual(first.segments, [[[0,0],[3,0]], [[15,-10],[18,-10]]]);
  assert.equal(second.origin,59);
  assert.equal(second.baseline,0);
  assert.deepEqual(second.segments, [[[0,0],[3,0],[6,5]]]);
});

test('comparison ignores expired and unavailable samples and keeps protocol rates in messages per second', () => {
  const expired = {...general,measuredAt:10};
  const frames = {key:'general',unit:'帧/秒',points:[expired,{...pause,measuredAt:400}]};
  const protocol = {key:'protocol',unit:'条/秒',points:[
    {mode:'listening',seconds:0,segmentId:'pc',messageHz:null,measuredAt:395},
    {mode:'listening',seconds:3,segmentId:'pc',messageHz:12,measuredAt:398},
    {mode:'listening',seconds:3,segmentId:'pc',messageHz:3,measuredAt:401},
  ]};
  const [empty, messages] = comparisonSeries([frames,protocol],401);
  assert.equal(empty.origin,null);
  assert.deepEqual(empty.segments,[]);
  assert.equal(messages.baseline,12);
  assert.deepEqual(messages.segments,[[[0,0],[3,0],[6,-9]]]);
});

test('plot preserves measured peaks, observed zero, and gaps after pause or rebind', () => {
  const segments = chartSegments(points, 'general', 66);
  assert.equal(segments.length,2);
  assert.deepEqual(segments[0], [[47,2/3],[50,2/3]]);
  assert.deepEqual(segments[1], [[62,0],[65,0]]);
  assert.equal(rateText(rateOf(cursorPoint(points,49),'general')), '0.67');
  assert.equal(rateOf(cursorPoint(points,50.5),'general'),null);
  assert.equal(cursorPoint(points,60),null);
  assert.equal(rateOf(cursorPoint(points,65),'general'),0);
  const switched = {...general,segmentId:'b',measuredAt:53};
  assert.equal(chartSegments([general,switched],'general',53).length,2);
  assert.equal(chartSegments([general,{...general,measuredAt:65}],'general',65).length,2);
});

test('global source and capture tool select the garrison lane while stale rates expire', () => {
  const engines = {source:'pc',general_enabled:true,garrison_enabled:true,protocol_tool:'safe',protocol_status:'capturing'};
  const protocol = [{mode:'listening',segmentId:'host',messageHz:0,seconds:3,measuredAt:65,metricLabel:'已解码业务消息'}];
  const history = {series:{general:points,device:[],protocol}};
  const lanes = sourceRows(engines,{},history,65,true);
  assert.equal(lanes[0].unit,'帧/秒');
  assert.equal(lanes[1].axis,'已解码业务消息/秒');
  assert.equal(lanes[1].status,'监听中');
  const enhanced = {...engines, protocol_tool:'enhanced'};
  const tracked = {meta:{captureMode:'enhanced',sceneStatus:'current'}};
  assert.equal(sourceRows(enhanced,tracked,history,65,true)[1].status,'监听中 · 场景已同步');
  const partial = {meta:{captureMode:'enhanced',sceneStatus:'partial',sceneCode:'CAPTURE.SOURCE_UNAVAILABLE',
    sceneIssues:{battleEnemies:'CAPTURE.FRAME_INCONSISTENT'}}};
  const partialLane = sourceRows(enhanced,partial,history,65,true)[1];
  assert.equal(partialLane.status,'监听中 · 部分场景可用');
  assert.equal(partialLane.scene.sceneIssues.battleEnemies,'CAPTURE.FRAME_INCONSISTENT');
  assert.equal(sourceRows(engines,partial,history,65,true)[1].scene,undefined);
  assert.equal(sourceRows(enhanced,partial,history,65,false)[1].scene,undefined);
  assert.equal(sourceRows(enhanced,{},history,65,true)[1].status,'监听中 · 等待场景');
  assert.equal(sourceRows(engines,tracked,history,65,true)[1].status,'监听中');
  assert.equal(rateOf(lanes[1].current,'protocol'),0);
  assert.equal(sourceRows(engines,{},history,73,true)[0].current,null);
  assert.equal(sourceRows(engines,{},history,65,false)[1].current,null);
  const emulator = {...engines,source:'emulator'};
  assert.equal(sourceRows(emulator,{},history,65,true)[1].name,'卫戍模拟器');
  assert.equal(sourceRows({...emulator,protocol_tool:'auto'},{},history,65,true)[1].key,'device');
  assert.deepEqual(sourceRows({general_enabled:false,garrison_enabled:false},{},history,65,true),[]);
});

test('device startup errors supersede a still-fresh window from before the failure', () => {
  const engines = {garrison_enabled:true, protocol_tool:'auto'};
  const device = [{...general, mode:'combat'}];
  const snapshot = {status:'waiting', meta:{code:'ENGINE.BINARY_MISSING', reason:'engine_missing'}};
  const [row] = sourceRows(engines,snapshot,{series:{device}},51,true);
  assert.equal(row.current,null);
  assert.equal(row.status,'缺少卫戍引擎');
  assert.equal(row.code,'ENGINE.BINARY_MISSING');
  assert.deepEqual(row.points,device);
});

test('PC metrics are independent of simulator history and require enabled capture and a live PC clock', () => {
  const engines = {source:'pc', general_enabled:true, pc_capture:{state:'current',
    metrics:{clock_publish:{uniqueFrameHz:32}}}};
  const clock = {connected:true, meta:{collectionState:'current', captureSource:'pc'}};
  const history = {series:{general:points}};
  const lanes = sourceRows(engines,{},history,65,true,clock);
  assert.equal(lanes.length,1);
  const [lane] = lanes;
  assert.equal(lane.key,'pc');
  assert.deepEqual(lane.points,[]);
  assert.equal(rateOf(lane.current,'pc'),32);
  assert.equal(sourceRows(engines,{},history,65,false,clock)[0].current,null);
  assert.deepEqual(sourceRows({...engines,general_enabled:false},{},history,65,true,clock),[]);
});
