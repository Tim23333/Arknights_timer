const assert = require('node:assert/strict');
const path = require('node:path');
const {test} = require('node:test');
const {fixture} = require('./harness.cjs');
const {createScratch} = require('./scratch.cjs');

test('each bundled roguelike board retains usable routes for its configured variants', {timeout:120000}, async t => {
  const {directory,remove} = await createScratch('deployment-route-audit-');
  let server;
  t.after(async () => {
    try { await server?.close(); }
    finally { await remove(); }
  });
  const previousRoot = process.env.BREEZE_DATA_ROOT;
  process.env.BREEZE_DATA_ROOT = path.join(directory,'data');
  try {
    server = await fixture();
  } finally {
    if (previousRoot === undefined) delete process.env.BREEZE_DATA_ROOT;
    else process.env.BREEZE_DATA_ROOT = previousRoot;
  }
  const {levelFromNode,matchDeploymentNode} = await import('../src/renderer/features/deployment-planner/liveLevel.mjs');
  const {spawnGroups} = await import('../src/renderer/features/deployment-planner/routes.mjs');
  async function get(route) {
    const response = await fetch(new URL('/api/deployment' + route,server.url),{signal:AbortSignal.timeout(15000)});
    assert.equal(response.status,200,route);
    return response.json();
  }
  const {stages,snapshotId} = await get('/stages');
  assert.ok(snapshotId);
  const scope = /^obt\/roguelike\/ro([1-6])\//;
  const rows = stages.filter(row => scope.test(row.path));
  const themes = new Map();
  const failures = [];
  let next = 0;
  async function audit() {
    for (let index; (index = next++) < rows.length;) {
      const row = rows[index];
      const theme = scope.exec(row.path)[1];
      const totals = themes.get(theme) ?? {boards:0,normal:0,elite:0,replacementBoards:0};
      themes.set(theme,totals);
      totals.boards++;
      if (row.path.includes('/levelreplacers/')) totals.replacementBoards++;
      try {
        const record = await get(`/stage?id=${encodeURIComponent(row.path)}&snapshot=${encodeURIComponent(snapshotId)}`);
        assert.equal(matchDeploymentNode(rows,{levelId:row.path}),row);
        const hasElite = [row.id,...row.aliases].some(id => /^ro[1-6]_e_|#f#/.test(id)) ||
          record.hard || record.runes.some(rule => rule.difficultyMask === 'FOUR_STAR');
        for (const variant of hasElite ? ['normal','elite'] : ['normal']) {
          const level = levelFromNode({levelId:row.path,variant},record,snapshotId);
          assert.ok(level,variant);
          const groups = spawnGroups(level);
          assert.ok(groups.length,`${variant} has no spawn groups`);
          for (const {branch,route} of groups) {
            const [,index] = route.split(':');
            const target = (branch ? level.extraRoutes : level.routes)[Number(index)];
            assert.ok(target?.startPosition && target.endPosition && !['E_NUM','2',2].includes(target.motionMode),
              `${variant} has an unusable spawn route ${route}`);
          }
          totals[variant]++;
        }
      } catch (error) {
        failures.push({path:row.path,error:error.message});
      }
    }
  }
  await Promise.all(Array.from({length:6},audit));
  t.diagnostic(JSON.stringify({snapshotId,themes:Object.fromEntries(themes),failures}));
  assert.equal(themes.size,6);
  assert.deepEqual(failures,[]);
});
