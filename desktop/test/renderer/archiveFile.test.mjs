import test from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {importReportFile} from '../../src/renderer/features/garrison/analytics/archiveFile.mjs';

const report = {players:{1:'A'}, rounds:{1:{phase:'prepare'}}};
const row = {round:1, seat:1, seq:1, goodsType:0, kind:'baseline', items:[]};

function zeroLeakReport() {
  const players = {1:'A', 2:'B', 3:'C', 4:'D'};
  const zero = {1:0, 2:0, 3:0, 4:0};
  return {players, capture:{source:'timeline_memory', transport:'pc_memory', self:1}, rounds:{6:{phase:'settle',
    leaks_status:'reported', leaks:zero,
    sourceStates:Object.fromEntries(Object.keys(players).map(seat =>
      ['leaks.' + seat, {collectionState:'current', source:'memory'}]))}}};
}

function legacyReport(source) {
  const value = zeroLeakReport();
  value.capture = {source, self:1};
  delete value.rounds[6].sourceStates;
  return value;
}

const legacyCases = [];
for (const source of ['host_protocol', 'timeline_memory']) {
  for (const [description, change, confirmed] of [
    ['settled four-seat report', () => {}, true],
    ['absent owner', row => { delete row.leaks[2]; }, false],
    ['positive leak', row => { row.leaks[3] = 1; }, false],
    ['unconfirmed summary', row => { delete row.leaks_status; }, false],
    ['inferred zero', row => { row.inferred_no_leak = [2]; }, false],
    ['stale provenance', row => { row.sourceStates = {'leaks.1':{collectionState:'historical', source:'memory'}}; }, false],
    ['incomplete peer result', row => { row.peer_results = {3:{round:6, seat:3, finished:false}}; }, false],
    ['confirmed positive assists', row => { row.assists_others = {2:1}; row.assists_others_status = 'reported'; }, false],
    ['positive protocol leaks', row => { row.protocol_leak_totals = {1:1}; }, false],
    ['protocol conflict', row => { row.protocol_leak_conflict = true; }, false],
    ['protocol seats only', row => { row.protocol_active_seats = [1, 2, 3, 4]; }, false],
    ['protocol totals only', row => { row.protocol_leak_totals = {...row.leaks}; }, false],
    ['invalid participant', row => {
      row.protocol_active_seats = [1, 2, 3, '4'];
      row.protocol_leak_totals = {...row.leaks};
    }, false],
    ['duplicate participant', row => {
      row.protocol_active_seats = [1, 2, 3, 4, 1];
      row.protocol_leak_totals = {...row.leaks};
    }, false],
    ['extra protocol seat', row => {
      row.protocol_active_seats = [1, 2, 3, 4];
      row.protocol_leak_totals = {...row.leaks, 5:0};
    }, false],
    ['observed damage', row => { row.hp_costs = {2:1}; }, false],
    ['all protocol participants', row => {
      row.protocol_active_seats = [4, 2, 1, 3];
      row.protocol_leak_totals = {...row.leaks};
    }, true],
  ]) {
    const value = legacyReport(source);
    change(value.rounds[6]);
    legacyCases.push({name:source + ' ' + description, value, confirmed});
  }
}
legacyCases.push({name:'unknown origin', value:legacyReport('unknown'), confirmed:false});
for (const capture of [{source:'timeline_memory', transport:'pc_memory'}, {source:'host_protocol', captureMode:'enhanced'}]) {
  const value = legacyReport(capture.source);
  value.capture = capture;
  legacyCases.push({name:'enhanced report missing seat proof', value, confirmed:false});
}

test('legacy PC safe and emulator exports require a complete, source-backed zero settlement', async () => {
  for (const {name, value, confirmed} of legacyCases) {
    const file = new Blob([JSON.stringify(value)]);
    const {rounds} = await importReportFile(file);
    assert.equal(rounds[6].assist_confirmation === 'verified_zero_leaks', confirmed, name);
    if (confirmed) assert.deepEqual(rounds[6].assists_others, value.rounds[6].leaks, name);
    if (value.rounds[6].assists_others) assert.deepEqual(rounds[6].assists_others, value.rounds[6].assists_others, name);
  }
});

test('import recovers confirmed zero assists from a completed zero-leak round', async () => {
  const source = zeroLeakReport();
  const file = new Blob([JSON.stringify(source)]);
  const imported = await importReportFile(file);
  assert.deepEqual(imported.rounds[6].assists_others, source.rounds[6].leaks);
  assert.equal(imported.rounds[6].assists_others_status, 'reported');
  assert.equal(imported.rounds[6].assist_confirmation, 'verified_zero_leaks');
  assert.deepEqual(JSON.parse(await file.text()), source);
});

test('offline legacy imports match the backend projection across evidence and roster changes', async () => {
  const cases = [
    () => {},
    (r, six) => { delete six.sourceStates['leaks.3']; },
    (r, six) => { six.sourceStates['leaks.2'].comparisonState = 'different'; },
    (r, six) => { six.leaks[4] = false; },
    (r, six) => { six.leaks[1] = 1; },
    (r, six) => { six.leak_minimums = {1:1}; },
    (r, six) => { six.hp_costs = {3:2}; },
    (r, six) => { six.local_result = {seat:1, round:6, finished:true, escapedIds:[], escaped:0, total:2, killed:1}; },
    (r, six) => { six.inferred_no_leak = [1]; },
    (r, six) => { six.phase = 'assist'; },
    (r, six) => { six.assist_final_conflict = true; },
    (r, six) => { six.assist_pairs = [{owner:3, killer:2, count:1}]; },
    (r, six) => { six.assists_others = {1:2}; six.assists_others_status = 'reported'; },
    (r, six) => { six.assist_confirmation = 'verified_zero_leaks'; six.assists = {1:2}; six.assists_status = 'reported'; },
    (r, six) => { delete r.players[3]; },
    (r, six) => { r.pcEscapeEvidence = {6:[{token:false}]}; },
    (r, six) => { r.pcEscapeEvidence = {6:[{token:true}]}; },
    r => { r.pcEscapeEvidence = null; },
    (r, six) => { six.peer_results = []; },
    (r, six) => { six.local_result = null; },
    (r, six) => { delete six.sourceStates; six.peer_results = Object.fromEntries([1,2,3,4].map(seat =>
      [seat, {seat, round:6, finished:true, escaped:0, escapedIds:[]}])); },
    (r, six) => { six.seat_connections = {2:3}; delete six.leaks[2]; },
    (r, six) => { r.rounds[5] = {phase:'settle', seat_connections:{2:3}}; delete six.leaks[2]; },
    (r, six) => { r.rounds[5] = {phase:'settle', seat_connections:{2:3}}; delete six.leaks[2];
      six.peer_results = {2:{seat:2, round:6}}; },
    (r, six) => { r.rounds[5] = {phase:'settle', seat_connections:{2:3}}; six.seat_connections = {2:1};
      delete six.leaks[2]; },
    (r, six) => { r.eliminated = {3:5}; delete six.leaks[3]; },
    (r, six) => { r.eliminated = {3:5}; six.assist_participants = [3]; delete six.leaks[3]; },
    (r, six) => { r.eliminated = {3:6}; delete six.leaks[3]; },
    (r, six) => { r.capture.boss_rounds = [6]; },
    (r, six) => { six.boss_uplink_rows = [{}]; },
    (r, six) => { six.assist_confirmation = 'verified_zero_leaks'; six.assists_status = 'reported';
      six.assists = {1:0}; r.capture.boss_rounds = [6]; },
    r => { delete r.capture.transport; },
  ].map(change => {
    const r = zeroLeakReport();
    change(r, r.rounds[6]);
    return r;
  });
  cases.push(...legacyCases.map(example => example.value));
  const expected = JSON.parse(execFileSync(process.env.BREEZE_PYTHON ?? process.env.PYTHON ?? 'python', ['-B', '-c',
    'import json,sys; from backend.app.services.garrison_round_integrity import project_settled_assists; print(json.dumps([project_settled_assists(r) for r in json.load(sys.stdin)]))'],
  {input:JSON.stringify(cases), encoding:'utf8', windowsHide:true, timeout:10000}));
  for (const [index, value] of cases.entries()) {
    const file = new Blob([JSON.stringify(value)]);
    assert.deepEqual(await importReportFile(file), expected[index], 'case ' + index);
  }
});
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
  const file = new Blob(['\ufeff{"shopArchiveVersion":1,"report":', JSON.stringify(zeroLeakReport()), ',"rows":[\r\n',
    Array(8).fill(JSON.stringify(paddedRow)).join(',\r\n'), '\r\n]}\r\n']);
  assert.ok(file.size > 8 * 1024 * 1024);
  const imported = await importReportFile(file);
  assert.equal(imported.shopHistory.rows.length, 8);
  assert.deepEqual(imported.shopHistory.rows[7], paddedRow);
  assert.equal(imported.rounds[6].assist_confirmation, 'verified_zero_leaks');
});
