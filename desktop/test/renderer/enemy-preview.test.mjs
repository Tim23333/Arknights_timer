import assert from 'node:assert/strict';
import {once} from 'node:events';
import test from 'node:test';
import {Worker} from 'node:worker_threads';
import {buildEnemyPreview, retainEnemyObservations} from '../../src/renderer/shared/enemy-preview/model.mjs';
import {enemyPreviewAttributes, tomimiStats} from '../../src/renderer/shared/enemy-preview/details.mjs';

test('the Tomimi interval column uses the base interval and effective attack speed', () => {
  assert.deepEqual(enemyPreviewAttributes.map(([key]) => key),
    ['hp','atk','aspd','range','def','res','weight','ms','lifepoint']);
  assert.equal(tomimiStats({baseAttackTime:3,attackSpeed:150}).aspd,2);
  assert.equal(tomimiStats({baseAttackTime:3,attackSpeed:700}).aspd,0.5);
  assert.equal(tomimiStats({attackSpeed:150}).aspd,null);
  assert.equal(tomimiStats({baseAttackTime:3,attackSpeed:0}).aspd,null);
});

function fixture() {
  const levelId = 'Obt/Roguelike/RO6/level_rogue6_1-4';
  const meta = {sessionId:'battle-17', policyGeneration:5, collectionState:'current', sourceFrame:490};
  const snapshot = {
    levelId,
    meta,
    enemies:[{
      key:'enemy_2134_shrshep',
      template:'enemy_2134_shrshep',
      name:'颂水贤者',
      stats:{hp:9600, atk:400, def:200},
      traits:[],
      types:[],
    }],
    routes:[{id:'extra:4', points:[{row:1, col:1}, {row:1, col:2}]}],
    actions:[{
      enemyKey:'enemy_2134_shrshep',
      routeId:'extra:4',
      wave:2,
      condition:'conditional',
      branch:'boss-alt',
    }],
    context:{
      topicId:'rogue_6', difficulty:0, floor:1, variant:'normal',
      modifiers:[
        {id:'stage-hp', baseIncluded:true, targets:['ALL'], mods:[{key:'hp', mode:'mul', value:1.2}]},
        {id:'hp-down', targets:['ALL'], mods:[{key:'hp', mode:'mul', value:0.6}]},
      ],
      unknown:['branch'],
    },
  };
  return {snapshot, stage:{stage:{levelId}, meta:{...meta}}};
}

test('only joins current snapshots of the same battle, policy and level', () => {
  const {snapshot, stage} = fixture();
  assert.equal(buildEnemyPreview({snapshot, stage}).rows.length, 1);
  for (const stale of [
    {...stage, meta:{...stage.meta, sessionId:'battle-18'}},
    {...stage, meta:{...stage.meta, policyGeneration:6}},
    {...stage, meta:{...stage.meta, collectionState:'unavailable'}},
    {...stage, stage:{levelId:'Obt/Roguelike/RO6/level_rogue6_1-5'}},
  ]) {
    assert.deepEqual(buildEnemyPreview({snapshot, stage:stale}).rows, []);
  }
});

test('uses the scheduler preset once and only applies the outstanding modifier', () => {
  const preview = buildEnemyPreview(fixture());
  const [row] = preview.rows;
  assert.deepEqual(row.base, {hp:9600, atk:400, def:200});
  assert.deepEqual(row.preview, {hp:5760, atk:400, def:200});
});

test('reproduces the recorded D0 global HP and attack modifiers', () => {
  const input = fixture();
  input.snapshot.enemies[0].stats.hp = 8000;
  input.snapshot.context.modifiers = [
    {id:'hp-down', targets:['ALL'], mods:[{key:'hp', mode:'mul', value:0.6000000238418579}]},
    {id:'atk-down', targets:['ALL'], mods:[{key:'atk', mode:'mul', value:0.699999988079071}]},
  ];
  const [row] = buildEnemyPreview(input).rows;
  assert.deepEqual(row.base, {hp:8000, atk:400, def:200});
  assert.deepEqual(row.preview, {hp:4800, atk:280, def:200});
});

test('keeps an unresolved branch as a candidate with its configured route', () => {
  const result = buildEnemyPreview(fixture());
  const [row] = result.rows;
  assert.deepEqual(row.actions.map(({condition, branch, routeId}) => ({condition, branch, routeId})), [
    {condition:'conditional', branch:'boss-alt', routeId:'extra:4'},
  ]);
  assert.equal(result.routes[0]?.id, 'extra:4');
});

test('hypothetical elite replaces configured mortar actions without reusing the real queue', () => {
  const input = fixture();
  const previous = 'enemy_1024_mortar';
  const replacement = 'enemy_1024_mortar_2';
  input.snapshot.enemies.push({key:previous,stats:{hp:3300}}, {key:replacement,stats:{hp:5000}});
  input.snapshot.actions.push(
    {enemyKey:previous,routeId:'normal:1',wave:0,condition:'scheduled'},
    {enemyKey:previous,routeId:'normal:1',wave:null,condition:'confirmed',time:20},
  );
  const preview = buildEnemyPreview({...input,scenario:{variant:'elite'}});
  assert.equal(preview.rows.find(row => row.key === previous), undefined);
  const alternate = preview.rows.find(row => row.key === replacement);
  assert.equal(alternate.preview.hp,3600);
  assert.equal(alternate.actions[0].originalEnemyKey,previous);
  assert.equal(alternate.actions.some(item => item.condition === 'confirmed'),false);
  assert.equal(preview.actualRows.find(row => row.key === previous).actions[1].time,20);
});

test('hypothetical modifier overrides leave the PC conditions and follow mode intact', () => {
  const input = fixture();
  const captured = structuredClone(input.snapshot);
  const hypothetical = buildEnemyPreview({...input, scenario:{modifierOverrides:{'hp-down':false}}});
  assert.equal(hypothetical.hypothetical, true);
  assert.equal(hypothetical.rows[0].preview.hp, 9600);
  assert.deepEqual(input.snapshot, captured);
  assert.equal(buildEnemyPreview(input).rows[0].preview.hp, 5760);
});

test('disabling an embedded modifier without a raw baseline leaves the reported preset unchanged', () => {
  const input = fixture();
  const hypothetical = buildEnemyPreview({...input, scenario:{modifierOverrides:{'stage-hp':false}}});
  const [row] = hypothetical.rows;
  assert.ok(row.missing.includes('缺少未修正的关卡属性'));
  assert.equal(row.base.hp, 9600);
  assert.equal(row.preview.hp, 5760);
  assert.deepEqual(row.groups.map(group => group.id), ['hp-down']);
  assert.equal(input.snapshot.context.modifiers[0].baseIncluded, true);
});

test('the renderer worker entry imports, computes and echoes the request revision', {timeout:4000}, async context => {
  const entry = new URL('../../src/renderer/shared/enemy-preview/worker.mjs', import.meta.url);
  const worker = new Worker(`
    const {parentPort, workerData} = require('node:worker_threads');
    globalThis.self = {
      addEventListener(event, callback) {
        parentPort.on(event, data => callback({data}));
      },
      postMessage(message) {
        parentPort.postMessage(message);
      },
    };
    import(workerData);
  `, {eval:true, workerData:entry.href});
  context.after(() => worker.terminate());
  const message = once(worker, 'message');
  worker.postMessage({revision:9, input:fixture()});
  const [response] = await message;
  assert.equal(response.revision, 9);
  assert.equal(response.result.rows[0].preview.hp, 5760);
});

test('out-of-order observations retain the first valid frame for each attribute and instance', () => {
  const history = new Map();
  retainEnemyObservations(history, [
    {id:'10:0', key:'enemy_a', frame:28, stats:{hp:4800}},
    {id:'10:0', key:'enemy_a', frame:29, stats:{hp:4600, def:200}},
    {id:'10:0', key:'enemy_a', frame:27, stats:{hp:4900, atk:280}},
    {id:'10:0', key:'enemy_b', frame:20, stats:{hp:1000}},
    {id:'11:0', key:'enemy_a', frame:56, stats:{hp:4600}},
  ]);
  assert.deepEqual(history.get('10:0').values, {
    hp:{value:4900, frame:27}, def:{value:200, frame:29}, atk:{value:280, frame:27},
  });
  assert.deepEqual(history.get('11:0').values, {hp:{value:4600, frame:56}});
});
