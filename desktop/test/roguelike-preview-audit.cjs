const assert = require('node:assert/strict');
const test = require('node:test');
const {chromium} = require('playwright-core');
const {fixture} = require('./harness.cjs');
const {writeFile} = require('node:fs/promises');
const path = require('node:path');

test('all themed catalogue targets and supplemental levels have exact enemy previews', {timeout:180000}, async t => {
  const service = await fixture();
  let browser;
  t.after(async () => { try { await browser?.close(); } finally { await service.close(); } });
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage();
  await page.route('**/preview-audit',route => route.fulfill({contentType:'text/html',body:'<!doctype html><title>Preview audit</title>'}));
  await page.goto(new URL('/preview-audit',service.url).href);
  const result = await page.evaluate(async () => {
    const {matchRoguelikeStage,selector,hasRoguelikePreview,supportsRoguelikeStage} =
      await import('/features/stage-simulator/stageMatch.mjs');
    const {calculateNodePreview} = await import('/features/stage-simulator/original/entry.mjs');
    const load = async path => {
      const response = await fetch(path);
      if (!response.ok) throw Error(`${path}: ${response.status}`);
      return response.json();
    };
    const directory = await load('/api/stage-simulator/stages');
    const targets = [];
    for (let theme = 1; theme <= 6; theme++) {
      const topicId = `rogue_${theme}`;
      const catalog = await load(`/api/resources/roguelike-catalog?topic=${topicId}`);
      for (const [stageId,row] of Object.entries(catalog.stages)) {
        targets.push({topicId,stageId,levelId:row.levelId,variant:row.variant});
      }
    }
    for (const row of directory.stages.filter(row => row.previewOnly)) {
      const topicId = `rogue_${/\/ro([1-6])\//i.exec(row.levelPath)[1]}`;
      for (const variant of ['normal','elite']) targets.push({topicId,stageId:row.id,levelId:row.levelPath,variant,optionalVariant:true});
    }
    const failures = [], partial = [], checked = new Set(), themes = {};
    for (const target of targets) {
      try {
        const selected = matchRoguelikeStage(directory.stages,target);
        if (!selected) throw Error('No exact stage binding');
        const key = `${selector(selected)}:${target.variant}`;
        if (checked.has(key)) continue;
        const query = new URLSearchParams({id:selector(selected)});
        if (directory.snapshotId) query.set('snapshot',directory.snapshotId);
        const stage = await load('/api/stage-simulator/stage?' + query);
        if (!supportsRoguelikeStage(stage,target,selected,directory.snapshotId)) throw Error('Stage or snapshot identity mismatch');
        // Supplemental boss levels have a single native variant.
        if (!hasRoguelikePreview(stage,target) && target.optionalVariant && target.variant === 'elite') continue;
        if (!hasRoguelikePreview(stage,target)) throw Error('Requested preview variant is unavailable');
        const preview = await calculateNodePreview(stage,{variant:target.variant,difficulty:0,floor:1,configured:true},
          new AbortController().signal);
        if (!preview.map.available || !preview.map.tiles.length) throw Error('Missing terrain');
        const actions = stage.config.waves.flatMap(wave => wave.fragments.flatMap(fragment => fragment.actions));
        if (actions.some(action => action.actionType === 'SPAWN' && action.key) && !preview.enemies.rows.length)
          throw Error('Spawn configuration has no enemy rows');
        if (preview.enemies.issues.enemyDefinitions?.length)
          partial.push({level:target.levelId,enemies:preview.enemies.issues.enemyDefinitions});
        checked.add(key);
        themes[target.topicId] = (themes[target.topicId] ?? 0) + 1;
      } catch (error) { failures.push({...target,error:error.message}); }
    }
    return {themes,checked:checked.size,failures,partial};
  });
  await writeFile(path.resolve(__dirname,'../out/dev-scratch/roguelike-preview-audit.json'),JSON.stringify(result,null,2));
  t.diagnostic(JSON.stringify({...result,failures:result.failures.length,partial:result.partial.length}));
  assert.deepEqual(result.failures,[]);
  assert.equal(Object.keys(result.themes).length,6);
});
