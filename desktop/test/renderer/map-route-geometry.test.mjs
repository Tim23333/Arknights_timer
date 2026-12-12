import assert from 'node:assert/strict';
import {test} from 'node:test';
import {buildRouteGeometry, routeMotion, routePoints, routeTravelSeconds}
  from '../../src/renderer/shared/map/routeGeometry.mjs';

test('route geometry keeps disappear and reappear as separate visible stretches', () => {
  const points = [
    {kind:'start',row:1,col:0},
    {type:0,row:1,col:1},
    {type:5},
    {type:0,row:1,col:2},
    {type:'APPEAR_AT_POS',row:2,col:3},
    {type:'WAIT_CURRENT_WAVE_TIME',seconds:3},
    {kind:'end',row:2,col:4},
  ];
  const {legs,markers,length} = buildRouteGeometry(points);
  assert.equal(length,2);
  assert.deepEqual(legs.map(leg => [leg.from.col,leg.to.col]),[[0,1],[3,4]]);
  assert.deepEqual(markers.map(marker => [marker.kind,marker.at]),[
    ['start',0],['checkpoint',1],['disappear',1],['appear',1],['wait',1],['end',2],
  ]);
  assert.equal(markers.find(marker => marker.kind === 'wait').label,'波次 3s');
});

test('a missing checkpoint breaks geometry, and a failed path remains separate from animated distance', () => {
  const points = routePoints({
    startPosition:{row:0,col:0},spawnOffset:{x:0.25},
    checkpoints:[{type:'MOVE',position:{row:0,col:1}},{type:'MOVE'},
      {type:'MOVE',position:{row:0,col:3}},{type:'MOVE',position:{row:0,col:4}}],
    endPosition:{row:0,col:5},
  });
  const {legs,length} = buildRouteGeometry(points,(from) => from.col === 3 ? null : []);
  assert.deepEqual(legs.map(leg => [leg.from.col,leg.to.col,leg.fallback,leg.at]),
    [[0.25,1,false,0],[3,4,true,0.75],[4,5,false,0.75]]);
  assert.equal(length,1.75);
});

test('duration scales by drawn grid distance and unsupported movement remains unknown', () => {
  assert.equal(routeTravelSeconds(0,'normal'),0);
  assert.equal(routeTravelSeconds(8,'normal'),0.8 / 1.5);
  assert.ok(routeTravelSeconds(12,'slow') > routeTravelSeconds(12,'normal'));
  assert.ok(routeTravelSeconds(12,'constant') > routeTravelSeconds(6,'constant'));
  assert.equal(routeMotion(1),'air');
  assert.equal(routeMotion('WALK'),'ground');
  assert.equal(routeMotion(undefined),'unknown');
});

test('wait checkpoint placeholder coordinates never appear as a visit in the route list', () => {
  const points = routePoints({startPosition:{row:2,col:4},endPosition:{row:2,col:5},
    checkpoints:[{type:1,time:5,position:{row:0,col:0}}]});
  assert.equal(points[1].row,undefined);
  assert.equal(points[1].type,'WAIT_FOR_SECONDS');
  assert.deepEqual(buildRouteGeometry(points).markers[1],{kind:'wait',row:2,col:4,label:'5s',at:0});
});
