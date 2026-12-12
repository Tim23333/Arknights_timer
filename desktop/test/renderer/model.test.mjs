import test from "node:test";
import assert from "node:assert/strict";
import {assessField, pathValues, metaLabel, metaParts, formatClock, policyFields, entityColumnValue, createEnemyRosterProjection} from "../../src/renderer/shared/data/model.mjs";
import {createEnemyLiveFieldProjection, enemyLiveDetail, readEntityColumnInput, formatEntityColumnInput} from '../../src/renderer/shared/data/model.mjs';

test('independent PC enemy fields keep their own frames and reject old sessions and retired units', () => {
  const project = createEnemyLiveFieldProjection();
  const meta = (sourceFrame, extra = {}) => ({sourceFrame, sessionId:'battle', policyGeneration:4,
    collectionState:'current', captureSource:'pc', ...extra});
  const source = sourceFrame => ({collectionState:'current', sourceFrame});
  const base = {meta:meta(202), items:[{id:'a',hp:750,fieldStates:{'enemy.hp':source(202)}},
    {id:'b',lifecycle:'departed'}]};
  const skills = {meta:meta(201),items:[{id:'a',skills:[{name:'技能'}],fieldStates:{'enemy.skill':source(201)}},
    {id:'b',skills:[{}],fieldStates:{'enemy.skill':source(201)}}]};
  const paths = {meta:meta(203),items:[{id:'a',pathing:{sampleFrame:203},fieldStates:{'enemy.current_route':source(203)}}]};
  const result = project(base, skills, paths);
  assert.equal(result.items[0].fieldStates['enemy.hp'].sourceFrame, 202);
  assert.equal(result.items[0].fieldStates['enemy.skill'].sourceFrame, 201);
  assert.equal(result.items[0].fieldStates['enemy.current_route'].sourceFrame, 203);
  assert.equal(result.items[1].skills, undefined);
  assert.equal(project(base, {...skills,meta:meta(210,{sessionId:'other'})},null), base);
  const buffs = {meta:meta(204),items:[{id:'a',buffs:[{key:'buff'}],fieldStates:{'enemy_detail.buffs':source(204)}}]};
  const detail = enemyLiveDetail(undefined,base.meta,'a',skills,buffs);
  assert.equal(detail.row.fieldStates['enemy_detail.skills'].sourceFrame, 201);
  assert.equal(detail.row.fieldStates['enemy_detail.buffs'].sourceFrame, 204);
  assert.equal(enemyLiveDetail(undefined,base.meta,'different',skills,buffs).row, undefined);
});

test('PC list joins the same roster without restamping slow values or rolling back after a failed fast read', () => {
  const project = createEnemyRosterProjection();
  const meta = (sourceFrame, overrides = {}) => ({
    sourceFrame, latestKnownFrame: sourceFrame, captureSource: 'pc', collectionState: 'current',
    sessionId: 'battle-1', policyGeneration: 2, ...overrides,
  });
  const full = {meta: meta(100), items: [
    {id:'a',hp:10,maxHp:20,skills:[{id:'skill'}],fieldStates:{
      'enemy.hp':{collectionState:'current',sourceFrame:100},
      'enemy.skill':{collectionState:'current',sourceFrame:99},
    }},
    {id:'departed',lifecycle:'departed'},
  ]};
  const fast = {meta:meta(102),items:[{
    id:'a',hp:9,fieldStates:{'enemy.hp':{collectionState:'current',sourceFrame:102}},
  }]};
  const state = project(full, fast);
  assert.equal(state.meta.sourceFrame,102);
  assert.equal(state.items[0].hp,9);
  assert.equal(state.items[0].maxHp,undefined);
  assert.deepEqual(state.items[0].fieldStates['enemy.skill'], {collectionState:'last_known',sourceFrame:99});
  assert.equal(state.items[1].id,'departed');

  const failed = {items:[],meta:meta(null,{latestKnownFrame:103,collectionState:'unavailable',reason:'frame_inconsistent'})};
  assert.equal(project(full,failed).meta.collectionState,'unavailable');
  const caughtUp = {...full,meta:meta(103)};
  assert.equal(project(caughtUp,failed),caughtUp);
  assert.equal(project(caughtUp,{...fast,meta:meta(104,{sessionId:'old-battle'})}),caughtUp);
});

test('positions display only x and y at the selected decimal precision', () => {
  const enemy = {position:{x:9.025027275, y:6}, precisePosition:{x:-1.5, y:0}, columns:{pos:'(9.025, 6)'}};
  assert.equal(entityColumnValue(enemy, {key:'pos', path:'enemies.items[].position'}, 0), '(9.03, 6.00)');
  assert.equal(entityColumnValue(enemy, {key:'precise_pos'}, 0, 3), '(-1.500, 0.000)');
  const character = {position:{row:2, col:1, x:1, y:2}};
  assert.equal(entityColumnValue(character, {key:'pos', path:'characters.items[].position'}, 0, 1), '(1.0, 2.0)');
  assert.equal(entityColumnValue({position:{row:2, col:0}}, {key:'pos'}, 0, 0), '(0, 2)');
  assert.equal(entityColumnValue({position:{row:2}}, {key:'pos'}, 0), '—');
});

test('deferred formatting matches entity display for sampled, missing and preformatted values', () => {
  const cases = [
    [{key:'hp'}, {hp:0}],
    [{key:'hp'}, {columns:{hp:null}}],
    [{key:'active', path:'characters.items[].active'}, {active:false}],
    [{key:'list'}, {list:[]}],
    [{key:'skill', path:'skills[].name'}, {skills:[{name:'技能'}]}],
    [{key:'missing', path:'absent.nested'}, {}],
    [{key:'pos'}, {position:{col:0,row:1.345}}],
    [{key:'pos'}, {position:{col:1},columns:{pos:'(1, 3)'}}],
  ];
  for (const [column,row] of cases) {
    const input = readEntityColumnInput(row, column, 0);
    assert.equal(formatEntityColumnInput(input, column, 3), String(entityColumnValue(row, column, 0, 3)));
  }
});

test("WS probe accepts zero and empty status list but not null or missing fields", () => {
  const field = {id: "enemy.hp", domain: "enemy", paths: ["items[].hp"], collect: true};
  assert.equal(assessField(field, {items: [{hp: 0}]}).status, "received");
  assert.equal(assessField(field, {items: [{hp: null}]}).status, "unavailable");
  assert.equal(assessField(field, {items: []}).status, "no_entities");
  assert.equal(assessField({...field, collect: false}, {items: [{hp: 15}]}).status, "not_collected");
  assert.equal(assessField({...field, paths: ["items[].abnormal"]}, {items: [{abnormal: []}]}).status, "received");
  assert.equal(assessField(field, {items: [{hp: 15, fieldStates: {"enemy.hp": {collectionState: "unavailable"}}}]}).status, "unavailable");
  assert.equal(assessField(field, {items: [{hp: 15, fieldStates: {"enemy.hp": {collectionState: "unavailable"}}}, {hp: 0, fieldStates: {"enemy.hp": {collectionState: "current"}}}]}).status, "received");
});

test("actual registry paths resolve per entity and wildcard RNG role", () => {
  assert.equal(assessField({id: "enemy.hp", domain: "enemy", paths: ["hp"], collect: true}, {items: [{hp: 0}]}).status, "received");
  assert.equal(assessField({id: "rng.history", domain: "rng", paths: ["by_role.*.history"], collect: true}, {by_role: {imp: {history: []}}}).status, "received");
  const result = policyFields({generation: 2, registry: [{id: "enemy.hp", label: "生命"}], fields: {"enemy.hp": {collect: false, display: true, publish: false}}});
  assert.equal(result.fields[0].collect, false);
  assert.equal(result.fields[0].label, "生命");
});

test("registered nested paths fan out without counting transport heartbeat as game data", () => {
  assert.deepEqual(pathValues({items: [{pathing: {route: 0}}, {pathing: {route: 2}}]}, "items[].pathing.route"), [0, 2]);
  assert.equal(assessField({id: "clock", domain: "battle", paths: ["gameTime"], collect: true}, {heartbeat: true}).status, "unavailable");
});

test("source and completion clock stay visibly distinct and unknown clock is not zero", () => {
  assert.match(metaLabel({sourceFrame: 100, latestKnownFrame: 101, state: "current"}), /来源帧 100.*最近已知帧 101/);
  assert.equal(formatClock(null), "—");
  assert.equal(formatClock(64), "01:04.00");
  assert.equal(formatClock(64.033), "01:04.03");
  assert.equal(formatClock(59.999), "00:59.99");
  assert.match(metaLabel({collectionState: 'static', sourceFrame: null}), /已验证静态数据.*来源帧 —/);
  assert.match(metaLabel({collectionState: 'historical', sourceFrame: 91}), /最后已知历史值.*来源帧 91/);
});

// ROOT CAUSE: one variable-width metadata string moves every label when a
// numeric frame changes to unknown. Separate values are rendered in fixed slots.
test('metadata provides independent frame values, preserving zero and unknown', () => {
  assert.deepEqual(metaParts({collectionState:'current', sourceFrame:0, latestKnownFrame:null}),
    {status:'本次读取成功', source:'0', latest:'—'});
  assert.deepEqual(metaParts({collectionState:'unavailable', sourceFrame:null, latestKnownFrame:2147483647}),
    {status:'读取不可用', source:'—', latest:'2147483647'});
  assert.deepEqual(metaParts(null), {status:'来源状态待确认', source:'—', latest:'—'});
});
