"""Compare a decoded assist finish and FIN through the same owned TCP stream."""
from hashlib import sha256
from struct import pack

import pytest

from backend.app.services.garrison_host_capture import HostCapture
from backend.app.services.garrison_host_session import HostSession
from backend.app.services.garrison_host_source import SourceLoss
from backend.app.services.garrison_packets import Segment
from backend.app.services.garrison_pc_protocol import PcProtocolLane
from backend.app.services.garrison_pc_session import PcMemorySession
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.test_garrison_host_session import FLOW, frame, full, scene, string


OWNER = (10, 2.)
SEED = 42
ACCOUNTS = ('account-a', 'account-b', 'account-c', 'account-d')
NAMES = ('甲', '乙', '丙', '丁')
ESCAPES = tuple(
    dict(owner=seat, instance=240 + seat, token=False, killer=-1, enemyId='enemy_fixture')
    for seat in (1, 2, 3)
)
OBSERVED_AT = '2026-12-06T18:10:26+08:00'


def memory_sample(number=5, phase=3, **extra):
    players = [dict(seat=seat, name=name, hp=23, gameFinished=False, connectionCode=1,
                    _accountDigest=sha256(account.encode()).hexdigest())
               for seat, (account, name) in enumerate(zip(ACCOUNTS, NAMES), 1)]
    return dict(stageId='act3autochess_m05', modeId='mode_multi_normal', stageSeed=SEED,
                selfSeat=1, observedSeatCode=1, players=players, round=number, phase=phase, **extra)


def _escaped(row):
    return pack('!B', row['owner']) + string(row['enemyId']) + pack('!iBB', row['instance'], 0, 0)


def _assist_finish_frame(number, kills):
    killed = {(row['owner'], row['instance']) for row in kills}
    remaining = [row for row in ESCAPES if (row['owner'], row['instance']) not in killed]
    result = (pack('!BBH', number, 0, len(remaining)) + b''.join(map(_escaped, remaining))
              + pack('!H', len(kills)) + b''.join(pack('!B', row['killer']) + _escaped(row) + bytes(5) for row in kills))
    return frame(313, result)


class AssistTrace:
    verified_owner = OWNER

    def __init__(self, *, kills=(), finish=True, close='fin', finish_round=4, second_kills=None):
        self.kills = kills
        self.finish = finish
        self.close = close
        self.finish_round = finish_round
        self.second_kills = second_kills

    def replay(self, offer, tick, before_last_tick=lambda: None):
        def send(direction, sequence, flags, data, now):
            src, dst = (FLOW.remote, FLOW.local) if direction == 'down' else (FLOW.local, FLOW.remote)
            offer(FLOW, Segment(src, dst, sequence, flags, data), now)

        opening = frame(300, full(SEED, 4, 4, NAMES, accounts=ACCOUNTS, damage=(0, 0, 0, 0), self_seat=1))
        escaped = b''.join(_escaped(row) for row in ESCAPES)
        # Supply the three verified entrants and empty optional scene sections.
        assist = scene(4, 5, (0, 0, 0, 0))[:-20] + bytes(10) + pack('!HH', 1, len(ESCAPES)) + escaped + bytes(6)
        send('up', 2000, 2, b'', 10.)
        send('down', 1000, 16, opening, 10.01)
        assist_frame = frame(302, assist)
        send('down', 1000 + len(opening), 16, assist_frame, 10.02)
        tick(10.1)
        if self.finish_round == 5:
            next_prep = frame(302, scene(5, 3, (0, 0, 0, 0)))
            send('down', 1000 + len(opening) + len(assist_frame), 16, next_prep, 10.14)
        if self.finish:
            result = _assist_finish_frame(self.finish_round, self.kills)
            if self.second_kills is not None:
                result += _assist_finish_frame(self.finish_round, self.second_kills)
            send('up', 2001, 17 if self.close == 'fin' else 16, result, 10.15)
        elif self.close == 'fin':
            send('up', 2001, 17, b'', 10.15)
        before_last_tick()
        tick(10.4)

    def run(self, _stop, offer, _status, _reset, *, on_tick, on_flow_closed, on_source_loss, **_callbacks):
        def close():
            if self.close == 'flow':
                on_flow_closed(FLOW)
                self.verified_owner = None
            elif self.close == 'source':
                self.verified_owner = None
                on_source_loss(SourceLoss('ownership_discovery_failed', preserve_transport=True))

        self.replay(offer, on_tick, close)


class SkippedAssistTrace(AssistTrace):
    def replay(self, offer, tick, before_last_tick=lambda: None):
        opening = frame(300, full(SEED, 4, 4, NAMES, accounts=ACCOUNTS, damage=(0, 0, 0, 0), self_seat=1))
        own_finish = frame(311, pack('!BB', 4, 0) + bytes(8))
        hp_costs = pack('!H', len(NAMES)) + b''.join(pack('!Bh', seat, 0) for seat in range(1, len(NAMES) + 1))
        next_prep = frame(302, scene(5, 3, (0, 0, 0, 0))[:-20] + bytes(14) + hp_costs)
        offer(FLOW, Segment(FLOW.local, FLOW.remote, 2000, 2, b''), 10.)
        offer(FLOW, Segment(FLOW.remote, FLOW.local, 1000, 16, opening), 10.01)
        offer(FLOW, Segment(FLOW.local, FLOW.remote, 2001, 16, own_finish), 10.02)
        tick(10.1)
        offer(FLOW, Segment(FLOW.remote, FLOW.local, 1000 + len(opening), 17, next_prep), 10.15)
        before_last_tick()
        tick(10.4)


class BossTrace(AssistTrace):
    def __init__(self, *, steps=((29, 120, 7, 1), (30, 80, 9, 3))):
        super().__init__()
        self.steps = steps

    def replay(self, offer, tick, before_last_tick=lambda: None):
        opening = frame(300, full(SEED, 14, 6, NAMES, accounts=ACCOUNTS, damage=(0, 0, 0, 0), self_seat=1))
        first, last = (frame(341, pack('!iBHBH4i', seq, 1, 1, 3, 4, dmg, attacker, 1, seat))
                       for seq, dmg, attacker, seat in self.steps)
        offer(FLOW, Segment(FLOW.local, FLOW.remote, 2000, 2, b''), 10.)
        offer(FLOW, Segment(FLOW.remote, FLOW.local, 1000, 16, opening), 10.01)
        offer(FLOW, Segment(FLOW.local, FLOW.remote, 2001, 16, first), 10.02)
        tick(10.1)
        offer(FLOW, Segment(FLOW.local, FLOW.remote, 2001 + len(first), 17, last), 10.15)
        before_last_tick()
        tick(10.4)


def test_enhanced_boss_keeps_the_same_verified_hit_rows_as_pc_safe():
    trace = BossTrace()
    safe = HostSession()
    trace.replay(safe.offer, lambda _now: None)
    closed, = safe.take_closed()
    expected = closed['betaReport']['rounds'][14]
    assert expected['boss_uplink'] == {1: 120, 3: 80}

    lane = PcProtocolLane(None)
    lane._capture(trace)
    session = PcMemorySession()
    session.update(memory_sample(14, 6), OBSERVED_AT, OWNER)
    totals = {'1': 120, '2': 40, '3': 80, '4': 55}
    anchor = memory_sample(14, 7, reportEvidence={'bossDamage': totals})
    session.update(anchor, OBSERVED_AT, OWNER)
    wire = lane.closed_snapshot(anchor, OWNER)
    assert wire is not None
    report = session.refresh_closed_protocol(anchor, OWNER, wire)['betaReport']
    actual = report['rounds'][14]
    assert actual['boss_uplink_rows'] == expected['boss_uplink_rows']
    assert actual['boss_uplink'] == expected['boss_uplink']
    assert actual['boss_uplink_dropped'] == expected['boss_uplink_dropped']
    assert actual['boss_settlement'] == {int(seat): value for seat, value in totals.items()}


def test_enhanced_boss_resume_keeps_old_hits_and_deduplicates_replayed_steps(tmp_path):
    store = GarrisonReportStore(tmp_path)
    anchor = memory_sample(14, 6)
    lane = PcProtocolLane(None)
    lane._capture(BossTrace())
    session = PcMemorySession()
    session.update(anchor, OBSERVED_AT, OWNER)
    wire = lane.closed_snapshot(anchor, OWNER)
    assert wire is not None
    report = session.refresh_closed_protocol(anchor, OWNER, wire)['betaReport']
    store.save(report, finished=False)

    reconnected = PcProtocolLane(None)
    reconnected._capture(BossTrace(steps=((30, 80, 9, 3), (31, 45, 7, 1))))
    resumed = PcMemorySession(resume_report=store.pc_memory_history)
    wire = reconnected.closed_snapshot(anchor, OWNER)
    assert wire is not None
    result = resumed.update(anchor, OBSERVED_AT, OWNER, wire=wire)['betaReport']
    assert result['captureSessionId'] == report['captureSessionId']
    row = result['rounds'][14]
    assert [hit['sequence'] for hit in row['boss_uplink_rows']] == [29, 30, 31]
    assert row['boss_uplink'] == {1: 165, 3: 80}


def test_enhanced_boss_hits_restore_a_round_missed_by_memory():
    lane = PcProtocolLane(None)
    lane._capture(BossTrace())
    later = memory_sample(15, 3)
    wire = lane.closed_snapshot(later, OWNER)
    assert wire is not None
    round_data = PcMemorySession().update(later, OBSERVED_AT, OWNER, wire=wire)['betaReport']['rounds'][14]
    assert round_data['phase'] == 'boss'
    assert round_data['boss_uplink'] == {1: 120, 3: 80}
    assert 'boss_settlement' not in round_data


def test_enhanced_boss_rejects_invalid_archived_hit_rows(tmp_path):
    store = GarrisonReportStore(tmp_path)
    anchor = memory_sample(14, 6)
    report = PcMemorySession().update(anchor, OBSERVED_AT, OWNER)['betaReport']
    report['rounds'][14].update(
        boss_uplink={1: 900}, boss_uplink_dropped=0,
        boss_uplink_rows=[dict(sequence=29, ordinal=0, attacker=7, source=9, player=1, damage=900)],
    )
    store.save(report, finished=False)
    resumed = PcMemorySession(resume_report=store.pc_memory_history).update(anchor, OBSERVED_AT, OWNER)
    assert resumed['captureSessionId'] == report['captureSessionId']
    assert 'boss_uplink' not in resumed['betaReport']['rounds'][14]
    assert 'boss_uplink_rows' not in resumed['betaReport']['rounds'][14]


def _memory_assist_session(assist_observed=True):
    session = PcMemorySession()
    start = {'syncHelpVersion': (100, 200, 4)}
    assist = {'syncHelpVersion': (100, 200, 5), 'escapes': list(ESCAPES),
              'syncHelpInstances': [(row['owner'], row['instance'], row['token']) for row in ESCAPES]}
    session.update(memory_sample(4, 4, reportEvidence=start), OBSERVED_AT, OWNER)
    if assist_observed:
        session.update(memory_sample(4, 5, reportEvidence=assist), OBSERVED_AT, OWNER)
    return session


def _enhanced_round(wire, *, assist_observed=True):
    session = _memory_assist_session(assist_observed)
    return session.update(memory_sample(), OBSERVED_AT, OWNER, wire=wire)['betaReport']['rounds'][4]


@pytest.mark.parametrize('finish_round', [4, 5], ids=['current-round', 'late-next-prep-label'])
@pytest.mark.parametrize('kills', [(), ({**ESCAPES[0], 'killer': 4},)], ids=['zero', 'one-cross-seat-kill'])
def test_assist_frame_and_fin_reach_both_safe_and_enhanced_reports(kills, finish_round):
    trace = AssistTrace(kills=kills, finish_round=finish_round)
    safe = HostSession()
    trace.replay(safe.offer, lambda _now: None)
    closed, = safe.take_closed()
    safe_round = closed['betaReport']['rounds'][4]
    assert safe_round['assists_others_status'] == 'reported'
    assert safe_round['assists_others'] == {1: 0, 2: 0, 3: 0, 4: len(kills)}

    lane = PcProtocolLane(None)
    lane._capture(trace)
    sample = memory_sample()
    assert lane.snapshot(sample, (11, OWNER[1])) is None
    assert lane.snapshot({**sample, 'stageSeed': SEED + 1}, OWNER) is None
    assert lane.snapshot({**sample, 'players': sample['players'][:-1]}, OWNER) is None
    wire = lane.snapshot(sample, OWNER)
    assert wire is not None
    assert wire.preview is None and wire.opening is None
    assert wire.rounds[4]['protocol_help_final'] == tuple((row['owner'], row['instance'], row['killer']) for row in kills)
    enhanced_round = _enhanced_round(wire)
    for field in ('leaks', 'leaks_status', 'assists', 'assists_status', 'assists_others', 'assists_others_status', 'assist_pairs'):
        assert enhanced_round[field] == safe_round[field]


def test_closed_capture_without_a_finish_does_not_turn_unknown_into_zero():
    lane = PcProtocolLane(None)
    lane._capture(AssistTrace(finish=False))
    wire = lane.snapshot(memory_sample(), OWNER)
    if wire is not None:
        assert 'protocol_help_final' not in wire.rounds.get(4, {})
    enhanced_round = _enhanced_round(wire)
    assert enhanced_round['leaks'] == {1: 1, 2: 1, 3: 1, 4: 0}
    assert enhanced_round['assists_others_status'] == 'observed'
    assert enhanced_round['assists_others'] == {}


@pytest.mark.parametrize('close', ['flow', 'source'])
def test_capture_removal_preserves_the_last_verified_assist_result(close):
    lane = PcProtocolLane(None)
    lane._capture(AssistTrace(close=close))
    wire = lane.snapshot(memory_sample(), OWNER)
    assert wire is not None
    assert wire.preview is None and wire.opening is None
    assert wire.rounds[4]['protocol_help_final'] == ()


def test_explicit_skipped_assist_uses_the_same_zero_rules_in_both_modes():
    trace = SkippedAssistTrace()
    safe = HostSession()
    trace.replay(safe.offer, lambda _now: None)
    closed, = safe.take_closed()
    safe_round = closed['betaReport']['rounds'][4]
    assert safe_round['assists_others_status'] == 'skipped'
    assert safe_round['leaks'] == {1: 0, 2: 0, 3: 0, 4: 0}

    lane = PcProtocolLane(None)
    lane._capture(trace)
    wire = lane.snapshot(memory_sample(), OWNER)
    assert wire is not None
    enhanced_round = _enhanced_round(wire, assist_observed=False)
    for field in ('leaks', 'assists', 'assists_status', 'assists_others', 'assists_others_status', 'skip_witness_seats'):
        assert enhanced_round[field] == safe_round[field]


@pytest.mark.parametrize('conflict', [False, True], ids=['same-final', 'conflicting-finals'])
def test_repeated_complete_messages_preserve_or_withdraw_certainty_in_both_modes(conflict):
    hit = {**ESCAPES[0], 'killer': 4}
    repeated = () if conflict else (hit,)
    trace = AssistTrace(kills=(hit,), second_kills=repeated)
    safe = HostSession()
    trace.replay(safe.offer, lambda _now: None)
    closed, = safe.take_closed()
    safe_round = closed['betaReport']['rounds'][4]

    lane = PcProtocolLane(None)
    lane._capture(trace)
    wire = lane.snapshot(memory_sample(), OWNER)
    assert wire is not None
    enhanced_round = _enhanced_round(wire)
    for result in (safe_round, enhanced_round):
        assert result['assists_others_status'] == ('observed' if conflict else 'reported')
        assert bool(result.get('assist_final_conflict')) == conflict
        assert result['assists_others'] == ({} if conflict else {1: 0, 2: 0, 3: 0, 4: 1})


def test_closed_protocol_can_checkpoint_last_verified_scene_while_memory_is_unavailable():
    session = _memory_assist_session()
    anchor = memory_sample(4, 5, battleClock={'sourceFrame': 300, 'seconds': 10.})
    previous = session.update(anchor, OBSERVED_AT, OWNER)
    assert previous['betaReport']['rounds'][4]['assists_others_status'] == 'observed'
    session.interrupt()
    assert session.snapshot() is None

    lane = PcProtocolLane(None)
    lane._capture(AssistTrace(kills=({**ESCAPES[0], 'killer': 4},)))
    wire = lane.closed_snapshot(anchor, OWNER)
    assert wire is not None
    assert session.refresh_closed_protocol(anchor, (OWNER[0], OWNER[1] + 1), wire) is None
    archived = session.refresh_closed_protocol(anchor, OWNER, wire)
    assert archived is not None
    assert session.snapshot() is None
    assert {key: value for key, value in archived.items() if key != 'betaReport'} == {
        key: value for key, value in previous.items() if key != 'betaReport'
    }
    assert archived['betaReport']['rounds'][4]['assists_others'] == {1: 0, 2: 0, 3: 0, 4: 1}
    later = session.update(memory_sample(), OBSERVED_AT, OWNER)
    assert later['betaReport']['rounds'][4]['assists_others_status'] == 'reported'
    assert later['betaReport']['rounds'][4]['assists_others'] == {1: 0, 2: 0, 3: 0, 4: 1}


def test_closed_protocol_is_archived_immediately_without_a_new_memory_sample(tmp_path):
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store)
    host._config, host._enhanced = 'pc', True
    host._pc_memory = _memory_assist_session()
    sample = memory_sample(4, 5, battleClock={'sourceFrame': 300, 'seconds': 10.})
    view = host._pc_memory.update(sample, OBSERVED_AT, OWNER)
    host._hold_memory_transition(view)

    lane = PcProtocolLane(None)
    lane._capture(AssistTrace())
    receipt = host._checkpoint_closed_protocol(lane, (sample, OWNER), None)
    assert receipt is not None and host._writer.flush(2)
    saved = store.read(view['captureSessionId'])
    assert saved['rounds']['4']['assists_others'] == {'1': 0, '2': 0, '3': 0, '4': 0}
    assert host.snapshot()['status'] == 'old'
    assert host.snapshot()['battleClock'] == view['battleClock']
    assert host._checkpoint_closed_protocol(lane, (sample, OWNER), receipt) is receipt
    assert host._revision == 1
