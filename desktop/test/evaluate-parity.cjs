const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');

async function evaluate(out, baseline, python = process.env.BREEZE_PYTHON || 'python') {
  assert.ok(baseline, 'Set BREEZE_PARITY_BASELINE to the reviewed pre-change screenshots');
  const pixels = spawnSync(python, [path.join(__dirname, 'compare.py'), out, path.resolve(baseline)], {encoding:'utf8'});
  if (pixels.error) throw pixels.error;
  if (pixels.status !== 0) throw Error(pixels.stderr || pixels.stdout);
  const metrics = JSON.parse(await fs.readFile(path.join(out, 'timings.json'), 'utf8'));
  const results = {baseline:path.resolve(baseline), metrics, comparisons:JSON.parse(pixels.stdout)};
  await fs.writeFile(path.join(out, 'results.json'), JSON.stringify(results, null, 2));
  assert.equal(results.comparisons.length, 42);
  for (const row of results.comparisons) assert.ok(row.fractionChannelDeltaOver24 < .01,
    'Same-host visual deviation exceeds 1% for ' + row.screen);
  for (const [name, result] of Object.entries(metrics)) {
    assert.ok(result.workbenchInputMs.p95 <= 100, name + ' workbench feedback P95 exceeds 100 ms');
    for (const run of result.runs) {
      assert.ok(run.receiveToDomMs.p95 <= 50, name + ' received clock to DOM P95 exceeds 50 ms');
      assert.ok(run.tableMs.p95 <= 8, name + ' table update/layout P95 exceeds 8 ms');
    }
  }
  return results;
}
module.exports = {evaluate};
if (require.main === module) evaluate(process.argv[2], process.argv[3]).then(result => {
  console.log(JSON.stringify({screens:result.comparisons.length,
    maxChangedFraction:Math.max(...result.comparisons.map(row => row.fractionChannelDeltaOver24)),
    metrics:result.metrics}, null, 2));
}).catch(error => {console.error(error); process.exitCode = 1;});
