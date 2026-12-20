// Run with node --test after building the reference data.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {analyze, parseInput} = require('./evaluate.cjs');
const db = require('../../docs/knowledge/generated/planning.json');
const {records} = require('../../docs/knowledge/generated/index.json');
const stage = id => records.find(r=>r.kind==='stage' && r.id===id);
const run = (input, id='main_01-07', opt) => analyze(stage(id),db,parseInput(input),opt);
const pick = (plan, role) => plan.picks.find(p=>p.role===role)?.id;

test('two users do not share operators or mutate stage data',()=>{
  const data=JSON.stringify(db.stages['main_01-07']);
  const a=run('芬 0 40 6 1 4\n克洛丝 1 55 6 1 7');
  const b=run('风笛 2 90 6 3 10\n极境 2 80 6 1 10');
  assert.equal(pick(a,'拦截'),'char_123_fang');
  assert.equal(pick(b,'拦截'),'char_222_bpipe');
  assert.equal(pick(b,'回费'),'char_401_elysm');
  assert.equal(a.units[0].cost,7);
  assert.equal(b.units[0].cost,11);
  assert.match(b.steps[0],/还差 1 费/);
  assert.equal(JSON.stringify(db.stages['main_01-07']),data);
  assert.ok(!JSON.stringify(b).includes('克洛丝'));
  assert.ok(!JSON.stringify(a).includes('风笛'));
});

test('same two operators, different training and fees change the opening',()=>{
  assert.equal(pick(run('芬 1 55 6 1 7\n德克萨斯 0 10 1 1 1'),'拦截'),'char_123_fang');
  assert.equal(pick(run('芬 1 55 1 1 7\n德克萨斯 0 50 6 1 4'),'拦截'),'char_102_texas');
  assert.equal(pick(run('芬 1 55 1 1 7 8\n德克萨斯 0 50 6 1 4 12'),'拦截'),'char_123_fang');
});

test('zero-based Timer skill, missing fields and explicit assist',()=>{
  const text=JSON.stringify({data:{squad:[
    {charId:'char_401_elysm@skin',phase:2,level:80,skillIndex:0,skillLvl:10,potentialRank:5},
    {charName:'芬',phase:0,level:20,isAssistChar:true},
    {charName:'风笛',available:false}
  ]}});
  const a=run(text);
  assert.equal(a.units.length,1);
  assert.equal(pick(a,'拦截'),undefined);
  assert.match(a.units[0].skill.effect,/18点/);
  assert.equal(a.units[0].skill.cost,26);
  const b=run(text,'main_01-07',{allowSupport:true});
  assert.equal(pick(b,'拦截'),'char_123_fang');
  assert.equal(b.units[1].potential,null);
  assert.equal(b.units[1].skill,null);
});

test('unavailable or impossible training is never silently promoted',()=>{
  for (const text of ['风笛 1 80 6 3 7','芬 0 40 6 1 7','克洛丝 2 1',
    '极境 1 50 6 1 10','极境 2 80 7 1 7','芬 0 40\n芬 0 2','[]','不存在的角色 0 1']) {
    assert.throws(()=>run(text));
  }
});

test('same roster, different stage. Missing level and map conflict stay explicit',()=>{
  const roster='芬 1 55 6 1 7\n克洛丝 1 55 6 1 7';
  assert.equal(pick(run(roster),'对空'),undefined);
  assert.equal(pick(run(roster,'main_02-08'),'对空'),'char_124_kroos');
  assert.ok(run(roster,'main_01-07#f#').warnings.some(w=>w.includes('减半')));
  assert.deepEqual(run(roster,'main_03-07').environment.chokes,{});
  const noLevel=records.find(r=>r.kind==='stage'&&!r.hasLevel);
  assert.equal(run(roster,noLevel.id).picks.length,0);
});
