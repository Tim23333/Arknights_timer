// Only the caller supplies a roster. No saved profiles, files or network requests.
const fs = require('node:fs');
const path = require('node:path');
const {analyze, parseInput, format} = require('./evaluate.cjs');

try {
  const {stage, version, roster, allowSupport} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const db = JSON.parse(fs.readFileSync(
    path.join(__dirname, '../../docs/knowledge/generated/planning.json'), 'utf8'));
  if (db.version !== version) throw new Error('分析资料与关卡版本不一致，请重新构建。');
  const result = analyze(stage, db, parseInput(roster), {allowSupport});
  process.stdout.write(JSON.stringify({...result, markdown:format(stage,result)}));
} catch (error) {
  process.stderr.write(error.message);
  process.exitCode = 2;
}
