import test from 'node:test';
import assert from 'node:assert/strict';
import {importReportFile} from '../../src/renderer/features/garrison/analytics/archiveFile.mjs';

const report = {players:{1:'A'}, rounds:{1:{phase:'prepare'}}};
const row = {round:1, seat:1, seq:1, goodsType:0, kind:'baseline', items:[]};
test('Windows line endings and an optional BOM preserve the segmented shop history', async () => {
  const source = '\ufeff{"shopArchiveVersion":1,"report":' + JSON.stringify(report)
    + ',"rows":[\r\n' + JSON.stringify(row) + '\r\n]}\r\n';
  const imported = await importReportFile(new Blob([source]));
  assert.deepEqual(imported.shopHistory, {schema:1, rows:[row]});
});

test('a small reformatted archive retains its rows, and flags damaged rows', async () => {
  const file = rows => new Blob([JSON.stringify({shopArchiveVersion:1,report,rows}, null, 2)]);
  assert.deepEqual((await importReportFile(file([row]))).shopHistory?.rows, [row]);
  const damaged = await importReportFile(file([null]));
  assert.equal(damaged.shopHistoryStatus, 'unavailable');
  assert.deepEqual(damaged.rounds, report.rounds);
});

test('archives over the whole-file limit accept Windows line endings and a BOM while streaming', async () => {
  const paddedRow = {...row, padding:'x'.repeat(1024 * 1024)};
  const file = new Blob(['\ufeff{"shopArchiveVersion":1,"report":', JSON.stringify(report), ',"rows":[\r\n',
    Array(8).fill(JSON.stringify(paddedRow)).join(',\r\n'), '\r\n]}\r\n']);
  assert.ok(file.size > 8 * 1024 * 1024);
  const imported = await importReportFile(file);
  assert.equal(imported.shopHistory.rows.length, 8);
  assert.deepEqual(imported.shopHistory.rows[7], paddedRow);
});
