const assert = require('node:assert/strict');
const {writeFile} = require('node:fs/promises');
const path = require('node:path');
const {test} = require('node:test');
const {fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

test('each bundled simulator selection resolves to its own stage in the same snapshot', {timeout:120000}, async t => {
  const {directory,remove} = await createScratch('stage-match-audit-');
  let server;
  t.after(async () => {
    try { await server?.close(); }
    finally { await remove(); }
  });
  const priorDataRoot = process.env.BREEZE_DATA_ROOT;
  process.env.BREEZE_DATA_ROOT = path.join(directory,'data');
  try {
    server = await fixture();
  } finally {
    if (priorDataRoot === undefined) delete process.env.BREEZE_DATA_ROOT;
    else process.env.BREEZE_DATA_ROOT = priorDataRoot;
  }
  const {levelPath,matchRoguelikeStage,selector,stageQuery,stageSearchIdentifiers,supportsRoguelikeStage} =
    await import('../src/renderer/features/stage-simulator/stageMatch.mjs');
  const {createSearchIndex,normalizeStageSearch} = await import('../src/renderer/shared/search/index.mjs');
  async function get(route) {
    const response = await fetch(new URL('/api/stage-simulator' + route, server.url),
      {signal:AbortSignal.timeout(15000)});
    assert.equal(response.status,200,route);
    return response.json();
  }
  const {stages,snapshotId} = await get('/stages');
  assert.ok(snapshotId && stages.length);
  assert.equal(new Set(stages.map(selector)).size,stages.length);
  const search = createSearchIndex(stages,{identifier:{priority:true,values:stage => [selector(stage),
    ...stageSearchIdentifiers(stage)]}},{normalize:normalizeStageSearch});
  const byId = new Map();
  for (const stage of stages) {
    const keys = byId.get(stage.id) ?? new Set();
    keys.add(stage.canonicalSelector ?? selector(stage));
    byId.set(stage.id,keys);
  }

  const rows = new Array(stages.length);
  let next = 0;
  async function audit() {
    for (let index; (index = next++) < stages.length;) {
      const stage = stages[index];
      const key = selector(stage);
      const report = {selector:key,id:stage.id,levelId:stage.levelId,
        fullPath:stage.levelPath ?? '',nodeSelection:'',result:'通过'};
      try {
        assert.deepEqual(search.exact(key).map(selector),[key]);
        if (byId.get(stage.id).size === 1) {
          assert.deepEqual(search.exact(stage.id).map(selector),[stage.canonicalSelector ?? key]);
        }
        const detail = await get(stageQuery(key,snapshotId));
        assert.equal(detail.snapshotId,snapshotId);
        assert.equal(selector(detail.selection),key);
        assert.equal(detail.selection.id,stage.id);
        assert.equal(levelPath(detail.selection.levelPath),levelPath(stage.levelPath));
        assert.equal(detail.config.id,stage.id);
        assert.equal(levelPath(detail.config.levelId),levelPath(stage.levelId));
        if (stage.levelPath) {
          const topicId = /^obt\/roguelike\/ro([1-6])\//.exec(levelPath(stage.levelPath))?.[1];
          const target = {levelId:stage.levelPath,stageId:stage.id,topicId:'rogue_' + topicId};
          const selected = matchRoguelikeStage(stages,target);
          assert.ok(selected, '局外节点未找到唯一的正式关卡');
          assert.equal(selector(selected),stage.canonicalSelector ?? key);
          assert.ok(supportsRoguelikeStage(detail,target,stage,snapshotId));
          report.nodeSelection = selector(selected);
        }
      } catch (error) {
        report.result = error.message;
      }
      rows[index] = report;
    }
  }
  await Promise.all(Array.from({length:6},audit));
  const failures = rows.filter(row => row.result !== '通过');
  const nodes = rows.filter(row => row.nodeSelection).length;
  const reportPath = process.env.BREEZE_STAGE_MATCH_REPORT;
  if (reportPath) {
    const fields = ['selector','id','levelId','fullPath','nodeSelection','result'];
    await writeFile(reportPath, '\uFEFF' + [fields.join('\t'), ...rows.map(row =>
      fields.map(field => row[field].replace(/[\t\r\n]/g,' ')).join('\t'))].join('\n') + '\n');
  }
  t.diagnostic(JSON.stringify({snapshotId,recorded:rows.length,nodeMatches:nodes,
    manualOnly:rows.length-nodes-failures.length,failures}));
  assert.deepEqual(failures,[]);
});
