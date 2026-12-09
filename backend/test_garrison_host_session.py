"""Replay owned TCP segments through the same host session entry point as Npcap."""
from struct import pack

import pytest

from backend.app.services.garrison_host_session import HostSession
from backend.app.services.garrison_packets import Endpoint, Flow, Segment
from backend.test_garrison_scene_fields import preparation, string


FLOW = Flow(Endpoint('127.0.0.1', 50014), Endpoint('127.0.0.2', 6101))
OTHER = Flow(Endpoint('127.0.0.1', 50015), FLOW.remote)
NAMES = ['第一席', '本席']


def frame(message, body):
    return pack('!II', len(body), message) + body


def scene(number, phase, damage=(72, 28)):
    players = b''.join(pack('!BBBBhBBBBi', seat, 0, 1, 0, 23, 0, 0, 0, 0, value)
                       for seat, value in enumerate(damage, 1))
    return pack('!bBBqH', 1, phase, number, 0, len(damage)) + players + bytes(20)


def full(seed, number, phase, names=NAMES, *, damage=(72, 28), accounts=('account', 'account'), self_seat=2):
    entries = b''.join(string(accounts[seat - 1]) + pack('!bH', seat, 0) + string('skin') + string(name)
                       + bytes(10 + 5 + 2 + 1 + 2 + 2) for seat, name in enumerate(names, 1))
    return (string('mode_multi_normal') + string('act3autochess_m05') + bytes(4)
            + pack('!iBHH', seed, self_seat, 0, len(names)) + entries + scene(number, phase, damage))


class Replay:
    def __init__(self):
        self.session = HostSession()
        self.seq = {}

    def send(self, data, flow=FLOW, flags=16, now=100.):
        start = self.seq.get(flow, 1000)
        self.seq[flow] = start + len(data) + bool(flags & 2)
        return self.session.offer(flow, Segment(flow.remote, flow.local, start, flags, data), now)


def test_enhanced_rejoin_matches_downstream_scene_and_keeps_same_match():
    from hashlib import sha256
    accounts = ('a', 'b')
    trace = Replay()
    trace.send(frame(300, full(42, 2, 3, accounts=accounts)))
    initial = trace.session.snapshot()['captureSessionId']
    trace.session.reset()
    body = bytearray(scene(3, 3))
    body[3:11] = pack('!q', 123456789)
    trace.send(frame(302, body), OTHER)
    players = [dict(name=name, seat=i, hp=23, gameStateCode=0, connectionCode=1,
                    gameFinished=False, _accountDigest=sha256(accounts[i-1].encode()).hexdigest())
               for i, name in enumerate(NAMES, 1)]
    sample = dict(stageId='act3autochess_m05', modeId='mode_multi_normal', selfSeat=2,
                  stageSeed=42, sceneId='scene', observedSeatCode=2, round=3, phase=3,
                  players=players, forceEndTime=123456789)
    for wrong in ({'forceEndTime': 5}, {'players': players[:1]}, {'phase': 4}):
        trace.session.apply_pc_scene({**sample, **wrong})
        assert trace.session.snapshot() is None
    trace.session.apply_pc_scene(sample)
    current = trace.session.snapshot()
    assert (current['captureSessionId'], current['round']) == (initial, 3)
    assert set(current['betaReport']['rounds']) == {2, 3}
    assert current['betaReport']['capture']['protocol_status'] == 'capturing'
    assert '_accountDigest' not in repr(current)
    # A cold attachment also works, but cannot invent the unobserved rounds.
    cold = Replay()
    cold.send(frame(302, body))
    cold.session.apply_pc_scene(sample)
    assert set(cold.session.snapshot()['betaReport']['rounds']) == {3}

    evidence = Replay()
    evidence.session = HostSession(evidence_only=True)
    evidence.send(frame(302, body))
    assert evidence.session.verified_evidence() is None
    assert evidence.session.apply_pc_scene(sample) is True
    _, scope, verified_roster, _, _ = evidence.session.verified_evidence()
    assert scope.round == 3
    assert verified_roster == tuple((i, sha256(name.encode()).hexdigest()) for i, name in enumerate(accounts, 1))
    assert evidence.session.snapshot()['betaReport']  # Same complete business provider, independent of publication mode.


@pytest.mark.parametrize('number,phase,flags,finished', [
    (15, 7, 1, True), (15, 7, 4, False), (15, 6, 1, False), (14, 7, 1, False),
])
def test_hidden_boss_close_requires_the_final_settlement_and_fin(number, phase, flags, finished):
    trace = Replay()
    trace.send(frame(300, full(42, number, 6)))
    trace.send(frame(302, scene(number, phase)), flags=flags)
    final, = trace.session.take_closed()
    assert bool(final.get('finished')) is finished
    assert final['phase'] == phase
    if finished:
        assert final['betaReport']['settlement']['source'] == 'hidden_boss_settlement_tcp_fin'
        trace.send(frame(300, full(42, number, 7)), OTHER)
        assert trace.session.snapshot() is None


@pytest.mark.parametrize('phase,round_number,terminal,source,finished', [
    (7, 14, True, 'synchronized', True),
    (7, 13, True, 'synchronized', False),
    (7, 14, False, 'synchronized', False),
    (7, 14, True, 'pending', False),
    (5, 14, True, 'synchronized', False),
])
def test_disconnect_with_synchronized_terminal_result(monkeypatch, phase, round_number, terminal, source, finished):
    trace = Replay()
    trace.send(frame(300, full(42, 14, phase)))
    history = trace.session._history
    refresh = history.refresh_protocol

    def with_settlement(*args):
        report = refresh(*args)
        return {**report, 'settlement': {'round': round_number, 'terminal': terminal, 'bossesSource': source}}

    monkeypatch.setattr(history, 'refresh_protocol', with_settlement)
    trace.send(b'', flags=1)
    final, = trace.session.take_closed()
    assert bool(final.get('finished')) is finished


def test_pc_refresh_counts_share_a_round_sequence_across_goods_types_and_reconnect():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))

    def shelf(number, sequence, goods_type, flow):
        packet = bytearray(preparation([]))
        packet[3], packet[8], packet[13] = number, goods_type, sequence  # Round, shelf type, sequence (empty offers).
        trace.send(frame(306, packet), flow)
        shop = trace.session.snapshot()['shop']
        assert 'paidRefreshCount' not in shop and 'freeRefreshUsedCount' not in shop
        return shop['observedRefreshCount'], shop['observedRefreshTotal']

    assert shelf(8, 12, 0, FLOW) == (0, 0)
    assert shelf(8, 13, 2, FLOW) == (1, 1)
    trace.send(b'', flags=4)
    trace.send(frame(300, full(42, 8, 3)), OTHER)
    assert shelf(8, 12, 0, OTHER) == (1, 1)
    assert shelf(8, 15, 0, OTHER) == (3, 3)
    trace.send(frame(302, scene(9, 3)), OTHER)
    assert shelf(9, 16, 0, OTHER) == (0, 3)


def test_scope_requires_roster_then_attributes_boss_settlement_to_the_verified_round():
    trace = Replay()
    trace.send(frame(302, scene(14, 6)))
    opening = frame(300, full(42, 14, 6))
    trace.send(opening[:12])
    assert trace.session.snapshot() is None
    trace.send(opening[12:])
    active = trace.session.snapshot()
    assert active['phase'] == 6 and active['selfSeat'] == 2
    assert [p['name'] for p in active['players']] == NAMES
    assert active['players'][0]['hp'] == 23
    assert active['meta']['collectionState'] == 'current'
    assert active['betaReport']['capture']['source'] == 'host_protocol'
    trace.send(frame(302, scene(14, 7)) + frame(302, scene(15, 3)))
    result = trace.session.snapshot()
    assert result['captureSessionId'] == active['captureSessionId']
    assert result['round'] == 15
    assert result['betaReport']['rounds'][14]['boss_settlement'] == {1: 72, 2: 28}
    assert 'boss_settlement' not in result['betaReport']['rounds'][15]


def test_other_socket_reconnect_and_new_seed_do_not_mix_records():
    trace = Replay()
    trace.send(frame(300, full(1, 14, 6)))
    trace.send(frame(302, scene(14, 7)))
    first = trace.session.snapshot()['captureSessionId']
    trace.send(frame(302, scene(4, 4)), OTHER)
    assert trace.session.snapshot()['captureSessionId'] == first
    trace.send(frame(300, full(2, 8, 3)), OTHER)
    second = trace.session.snapshot()
    assert second['captureSessionId'] != first
    assert set(second['betaReport']['rounds']) == {8}
    trace.send(frame(300, full(1, 14, 7)))
    assert trace.session.snapshot()['captureSessionId'] == second['captureSessionId']
    trace.send(b'', OTHER, flags=1)
    trace.send(frame(302, scene(9, 3)), OTHER)
    assert trace.session.snapshot() is None
    trace.send(frame(300, full(3, 1, 3)), OTHER)
    assert set(trace.session.snapshot()['betaReport']['rounds']) == {1}
    trace.session.reset()
    assert trace.session.snapshot() is None


def test_preparation_delta_is_local_and_expires_at_battle():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    body = preparation([(114, 1, 0), (87, -65534, 1)])
    trace.send(frame(306, body))
    state = trace.session.snapshot()
    assert state['preparationInventory']['session'] == state['captureSessionId']
    assert state['preparationInventory']['hand'][0]['id'] == 87
    assert state['lineup'][0]['id'] == 114
    assert state['lineup'][0]['position']['x'] == 1
    assert state['shop']['level'] == 4
    trace.send(frame(306, b'\x01' + body[1:]))
    assert trace.session.snapshot()['preparationInventory'] == state['preparationInventory']
    trace.send(frame(302, scene(8, 4)))
    assert trace.session.snapshot().get('preparationInventory') is None
    assert trace.session.snapshot().get('lineup') is None


def test_socket_retirement_forgets_candidates_and_requires_identity_on_reuse():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    first = trace.session.snapshot()['captureSessionId']
    trace.send(frame(302, scene(1, 3)), OTHER)
    assert not trace.session.drop(OTHER)
    assert trace.session.snapshot()['captureSessionId'] == first
    assert trace.session.drop(FLOW)
    assert not trace.session.drop(FLOW)
    trace.send(frame(302, scene(14, 8)))
    assert trace.session.snapshot() is None
    assert trace.session.take_closed()[0]['captureSessionId'] == first


def test_archive_retains_coalesced_terminal_scene_and_shop_receipts():
    trace = Replay()
    trace.send(frame(300, full(8, 8, 3)))
    trace.send(frame(306, preparation([(114, 1, 0)])))
    trace.send(frame(302, scene(14, 6)) + frame(302, scene(14, 8)), flags=17)
    assert trace.session.snapshot() is None
    (final,) = trace.session.take_closed()
    assert final['phase'] == 8
    report = final['betaReport']
    assert report['rounds'][14]['boss_settlement'] == {1: 72, 2: 28}
    assert report['shopHistory']['rows'][0]['seq'] == 11
    assert trace.session.take_closed() == ()


def test_same_connection_handoff_and_late_numbered_settlement():
    trace = Replay()
    trace.send(frame(300, full(1, 8, 3)))
    first = trace.session.snapshot()['captureSessionId']
    trace.send(frame(300, full(2, 14, 6)) + frame(302, scene(15, 3)) + frame(302, scene(14, 7)))
    view = trace.session.snapshot()
    assert view['round'] == 15 and view['phase'] == 3
    assert set(view['betaReport']['rounds']) == {14, 15}
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 72, 2: 28}
    assert trace.session.take_closed()[0]['captureSessionId'] == first
    trace.send(frame(302, scene(15, 6)) + frame(302, scene(15, 7)) + frame(302, scene(0, 8)))
    assert trace.session.snapshot()['round'] == 15
    assert trace.session.snapshot()['betaReport']['capture']['round'] == 15


def test_live_updates_and_operations_stay_scoped_to_the_local_seat():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    changed = pack('!HBBBBhBBBBi', 1, 2, 0, 1, 0, 22, 2, 0, 0, 0, 0)
    trace.send(frame(310, changed))
    ready = bytearray(changed)
    ready[8] = 3
    trace.send(frame(310, ready))
    view = trace.session.snapshot()
    assert view['players'][1]['ready'] and view['players'][1]['hp'] == 22
    assert [row['type'] for row in view['records']] == ['准备就绪']
    assert view['betaReport']['records'] == view['records']
    trace.send(frame(310, changed[:2] + b'\x04' + changed[3:]))
    assert trace.session.snapshot()['players'][1]['ready']


def test_inconsistent_identity_from_another_socket_cannot_interrupt_verified_game():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    session_id = trace.session.snapshot()['captureSessionId']
    # The second socket claims two registered seats but supplies a third runtime seat.
    invalid = full(43, 9, 3)[:-len(scene(9, 3))] + scene(9, 3, (15, 20, 30))
    trace.send(frame(300, invalid), OTHER)
    trace.send(frame(300, full(42, 8, 3)), OTHER)
    assert trace.session.snapshot()['captureSessionId'] == session_id
    assert trace.session.take_closed() == ()
    trace.send(frame(302, bytes(34)))
    trace.send(frame(302, scene(8, 3)))
    assert trace.session.snapshot() is None


def test_queued_previous_match_uplink_cannot_be_attributed_to_the_next_boss():
    trace = Replay()
    trace.send(frame(300, full(41, 14, 6)))
    def uplink(sequence, payload):
        trace.session.offer(FLOW, Segment(FLOW.local, FLOW.remote, sequence, 16, payload), 100.)

    baseline = frame(1, bytes(12))
    old_hit = frame(341, pack('!iBHBH4i', 30, 2, 1, 3, 4, 100, 7, 1, 2))
    uplink(1000, baseline)
    uplink(1000 + len(baseline) + 1, old_hit)
    trace.send(frame(300, full(42, 14, 6)))
    uplink(1000 + len(baseline), b'x')
    assert 'boss_uplink' not in trace.session.snapshot()['betaReport']['rounds'][14]
    new_hit = frame(341, pack('!iBHBH4i', 1, 2, 1, 3, 4, 40, 1, 1, 2))
    uplink(1000 + len(baseline) + 1 + len(old_hit), new_hit)
    assert trace.session.snapshot()['betaReport']['rounds'][14]['boss_uplink'] == {2: 40}


@pytest.mark.parametrize('old_closes_first', [False, True], ids=['overlap', 'after-fin'])
def test_reconnect_preserves_verified_match_and_completed_round(old_closes_first):
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    trace.send(frame(302, scene(14, 7, (173, 57))))
    match = trace.session.snapshot()['captureSessionId']
    if old_closes_first:
        trace.send(b'', flags=17)
        assert trace.session.snapshot() is None

    trace.send(frame(300, full(42, 15, 3)), OTHER)
    active = trace.session.snapshot()
    assert active['round'] == 15
    assert active['captureSessionId'] == match
    assert active['betaReport']['rounds'][14]['boss_settlement'] == {1: 173, 2: 57}

    if not old_closes_first:
        # A delayed identity, result and FIN on the old stream cannot take the match back.
        trace.send(frame(300, full(42, 14, 6)) + frame(302, scene(14, 7, (999, 999))), flags=17)
    trace.send(frame(302, scene(15, 6)) + frame(302, scene(15, 7, (140, 16))), OTHER)
    active = trace.session.snapshot()
    assert active['captureSessionId'] == match
    rounds = active['betaReport']['rounds']
    assert rounds[14]['boss_settlement'] == {1: 173, 2: 57}
    assert rounds[15]['boss_settlement'] == {1: 140, 2: 16}


def test_late_roster_recovers_numbered_boss_results_only_on_the_owned_stream():
    trace = Replay()
    trace.send(frame(302, scene(14, 6)) + frame(302, scene(14, 7, (173, 57))))
    trace.send(frame(302, scene(14, 6)) + frame(302, scene(14, 7, (999, 999))), OTHER)
    assert trace.session.snapshot() is None
    assert trace.session.take_closed() == ()

    trace.send(frame(300, full(42, 15, 3)))
    view = trace.session.snapshot()
    assert (view['round'], view['phase'], view['selfSeat']) == (15, 3, 2)
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 173, 2: 57}
    assert 'boss_settlement' not in view['betaReport']['rounds'][15]


def test_same_phase_reconnect_continues_without_a_second_full_state():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    match = trace.session.snapshot()['captureSessionId']
    trace.send(frame(300, full(42, 14, 6)), OTHER)
    trace.send(b'', flags=17)
    trace.send(frame(302, scene(14, 7, (173, 57))), OTHER)
    view = trace.session.snapshot()
    assert view is not None
    assert view['captureSessionId'] == match
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 173, 2: 57}


def test_standby_does_not_rewind_to_battle_after_the_old_socket_settled():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    match = trace.session.snapshot()['captureSessionId']
    trace.send(frame(300, full(42, 14, 6)), OTHER)
    trace.send(frame(302, scene(14, 7, (90, 15))), flags=17)
    view = trace.session.snapshot()
    assert view is None or view['phase'] == 7
    trace.send(frame(302, scene(15, 3)), OTHER)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == match and view['round'] == 15
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 90, 2: 15}


def test_anonymous_round_from_prior_match_is_not_backfilled_after_round_resets():
    trace = Replay()
    trace.send(frame(302, scene(14, 6)) + frame(302, scene(14, 7, (999, 999))))
    trace.send(frame(300, full(43, 1, 3)))
    assert set(trace.session.snapshot()['betaReport']['rounds']) == {1}


def test_conflicting_roster_cannot_inherit_closed_match_even_with_same_seed_and_seat():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    trace.send(frame(302, scene(14, 7, (173, 57))))
    match = trace.session.snapshot()['captureSessionId']
    trace.send(b'', flags=17)
    trace.send(frame(300, full(42, 15, 3, names=['其他队友', '另一本席'])), OTHER)
    view = trace.session.snapshot()
    assert view['captureSessionId'] != match
    assert set(view['betaReport']['rounds']) == {15}


def test_verified_accounts_restore_blank_names_but_do_not_merge_lookalike_rosters():
    import json

    accounts = ('private-a', 'private-b')
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6, accounts=accounts)))
    match = trace.session.snapshot()['captureSessionId']
    trace.send(b'', flags=17)
    trace.send(frame(300, full(42, 14, 7, names=['', ''], accounts=accounts)), OTHER)
    resumed = trace.session.snapshot()
    assert resumed['captureSessionId'] == match
    assert [p['name'] for p in resumed['players']] == NAMES
    assert 'private-' not in json.dumps(resumed)
    trace.send(b'', OTHER, flags=17)
    trace.send(frame(300, full(42, 15, 3, accounts=('private-x', 'private-y'))))
    different = trace.session.snapshot()
    assert different['captureSessionId'] != match
    assert set(different['betaReport']['rounds']) == {15}


def test_reconnected_boss_uplink_replay_counts_each_hit_once():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    match = trace.session.snapshot()['captureSessionId']

    def hit(sequence, amount):
        return frame(341, pack('!iBHBH4i', sequence, 2, 1, 3, 4, amount, 7, 1, 2))

    original, repeated, latest = hit(29, 16), hit(30, 100), hit(31, 40)
    trace.session.offer(FLOW, Segment(FLOW.local, FLOW.remote, 10_000, 16, original + repeated), 100.)
    assert trace.session.snapshot()['betaReport']['rounds'][14]['boss_uplink'] == {2: 116}

    trace.send(b'', flags=17)
    trace.send(frame(300, full(42, 14, 6)), OTHER)
    trace.session.offer(OTHER, Segment(OTHER.local, OTHER.remote, 20_000, 16, repeated + latest), 101.)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == match
    row = view['betaReport']['rounds'][14]
    assert row['boss_uplink'] == {2: 156}
    assert [entry['sequence'] for entry in row['boss_uplink_rows']] == [29, 30, 31]


@pytest.mark.parametrize('old_closes_first', [False, True], ids=['overlap', 'after-fin'])
def test_reconnecting_full_state_itself_can_settle_boss(old_closes_first):
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6, damage=(0, 0))))
    match = trace.session.snapshot()['captureSessionId']
    if old_closes_first:
        trace.send(b'', flags=17)
    trace.send(frame(300, full(42, 14, 7, damage=(913, 74))), OTHER)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == match and view['phase'] == 7
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 913, 2: 74}


def test_first_full_state_can_settle_boss_observed_before_its_roster():
    trace = Replay()
    trace.send(frame(302, scene(14, 6, (0, 0))))
    assert trace.session.snapshot() is None
    trace.send(frame(300, full(42, 14, 7, damage=(913, 74))))
    assert trace.session.snapshot()['betaReport']['rounds'][14]['boss_settlement'] == {1: 913, 2: 74}


def test_both_boss_settlements_survive_until_the_last_roster_on_the_same_socket():
    trace = Replay()
    for number in (14, 15):
        trace.send(frame(302, scene(number, 6)) + frame(302, scene(number, 7, (number, 42))))
    trace.send(frame(300, full(42, 15, 7, damage=(15, 42))))
    rows = trace.session.snapshot()['betaReport']['rounds']
    assert rows[14]['boss_settlement'] == {1: 14, 2: 42}
    assert rows[15]['boss_settlement'] == {1: 15, 2: 42}


def test_roster_at_an_earlier_phase_cannot_claim_an_anonymous_settlement():
    trace = Replay()
    trace.send(frame(302, scene(14, 6)) + frame(302, scene(14, 7, (913, 74))))
    trace.send(frame(300, full(42, 14, 3)))
    assert 'boss_settlement' not in trace.session.snapshot()['betaReport']['rounds'][14]


def test_contradictory_seats_from_standby_cannot_take_over_the_active_battle():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    match = trace.session.snapshot()['captureSessionId']
    trace.send(frame(300, full(42, 14, 6)), OTHER)
    trace.send(frame(302, scene(14, 7, (10, 20, 30))), OTHER)
    trace.send(frame(302, scene(14, 7, (913, 74))))
    view = trace.session.snapshot()
    assert view is not None
    assert view['captureSessionId'] == match
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 913, 2: 74}


def test_soft_source_reset_recovers_split_settlement_without_a_second_roster():
    trace = Replay()
    trace.send(b'', flags=2)
    trace.send(frame(300, full(42, 14, 6)))
    session = trace.session
    original = session.snapshot()['captureSessionId']
    assert session.snapshot()['betaReport']['capture']['capture_coverage'] == 'observed'
    settlement = frame(302, scene(14, 7, (173, 57)))
    trace.send(settlement[:15])
    session.reset('adapter_drops', preserve_transport=True)
    session.reset('discovery_unavailable', preserve_transport=True)
    assert session.snapshot() is None
    (partial,) = session.take_closed()
    assert partial['captureSessionId'] == original and partial['phase'] == 6
    assert partial['betaReport']['capture']['capture_last_close']['reason'] == 'adapter_drops'
    # An unrelated connection and an old TCP retransmission cannot reopen the report.
    trace.send(settlement, OTHER)
    prefix = Segment(FLOW.remote, FLOW.local, trace.seq[FLOW] - 15, 16, settlement[:15])
    assert not session.offer(FLOW, prefix, 100.)
    assert session.snapshot() is None
    # The tail arrives out of order. Only the missing bytes may release the pending frame.
    middle = trace.seq[FLOW]
    session.offer(FLOW, Segment(FLOW.remote, FLOW.local, middle + 5, 16, settlement[20:]), 100.)
    assert session.snapshot() is None
    assert session.suspended_transport == (FLOW, None, middle, (('down', middle + 5, settlement[20:]),))
    trace.send(settlement[15:], now=105.)
    trace.send(frame(302, scene(15, 3)), now=106.)
    active = session.snapshot()
    assert (active['captureSessionId'], active['round']) == (original, 15)
    assert active['betaReport']['rounds'][14]['boss_settlement'] == {1: 173, 2: 57}
    capture = active['betaReport']['capture']
    assert capture['capture_coverage'] == 'partial'
    assert (capture['capture_windows'], capture['capture_windows_closed']) == (2, 1)
    assert session.take_closed() == ()


@pytest.mark.parametrize('barrier', ['owner', 'drop', 'syn', 'syn_ack', 'fin', 'rst', 'gap', 'invalid_scope',
                                    'bad_framing', 'wrong_seats', 'round_regression', 'phase_regression'])
def test_soft_source_reset_requires_roster_after_a_transport_or_scope_contradiction(barrier):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    session = trace.session
    original = session.snapshot()['captureSessionId']
    session.reset('adapter_drops', preserve_transport=True)
    if barrier == 'owner':
        session.reset('owner_changed')
    elif barrier == 'drop':
        session.drop(FLOW)
    elif barrier in ('syn', 'syn_ack', 'fin', 'rst'):
        trace.send(b'', flags={'syn': 2, 'syn_ack': 18, 'fin': 17, 'rst': 20}[barrier])
    elif barrier == 'gap':
        trace.seq[FLOW] += 20
        trace.send(frame(302, scene(5, 6)))
        session.offer(FLOW, Segment(FLOW.remote, FLOW.local, trace.seq[FLOW], 16, b''), 103.)
    elif barrier == 'invalid_scope':
        trace.send(frame(300, b'x'))
    elif barrier == 'bad_framing':
        trace.send(b'\xff' * 10 + frame(302, scene(5, 6)))
    elif barrier == 'wrong_seats':
        trace.send(frame(302, scene(5, 6, (1, 2, 3))))
    elif barrier == 'round_regression':
        trace.send(frame(302, scene(4, 5)))
    else:
        trace.send(frame(302, scene(5, 3)))
    session.reset('adapter_reopened', preserve_transport=True)
    trace.send(frame(302, scene(6, 3)))
    assert session.snapshot() is None
    trace.send(frame(300, full(42, 6, 3)))
    assert session.snapshot()['captureSessionId'] == original


def test_match_change_on_suspended_transport_starts_a_new_report_and_terminal_cannot_resume():
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    session = trace.session
    first = session.snapshot()['captureSessionId']
    session.reset('discovery_unavailable', preserve_transport=True)
    trace.send(frame(300, full(43, 5, 5)) + frame(302, scene(5, 8)))
    closed = session.snapshot()
    assert closed['captureSessionId'] != first and closed['stageSeed'] == 43
    trace.send(frame(300, full(43, 5, 5)) + frame(302, scene(6, 3)))
    assert session.snapshot()['phase'] == 8
    session.reset('adapter_drops', preserve_transport=True)
    trace.send(frame(300, full(43, 6, 3)) + frame(302, scene(6, 3)))
    assert session.snapshot() is None
    trace.send(frame(300, full(44, 1, 3)))
    assert session.snapshot()['captureSessionId'] != closed['captureSessionId']


def test_partial_roster_after_hard_reset_waits_for_proof_and_preserves_original_report():
    trace = Replay()
    known = dict(names=[*NAMES, '第三席'], accounts=('a', 'b', 'c'), damage=(1, 2, 3))
    trace.send(frame(300, full(42, 5, 5, **known)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('owner_changed')
    # A partial roster can have independently valid seat/account pairs.
    trace.send(frame(300, full(42, 6, 3, accounts=('a', 'b'))), OTHER)
    trace.send(frame(300, full(42, 6, 3, names=['', NAMES[1]], accounts=('', ''))), OTHER)
    trace.send(frame(300, full(42, 6, 3, **{**known, 'accounts': ('a', '', 'c')})), OTHER)
    trace.send(frame(302, scene(6, 4)), OTHER)
    assert trace.session.snapshot() is None
    trace.send(frame(300, full(42, 6, 4, **known)), OTHER)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == original and set(view['betaReport']['rounds']) == {5, 6}


def test_soft_reset_full_state_with_coalesced_scene_reopens_exactly_one_window():
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('discovery_unavailable', preserve_transport=True)
    trace.send(frame(300, full(42, 14, 7, damage=(190, 45))) + frame(302, scene(15, 3)))
    view = trace.session.snapshot()
    assert view['captureSessionId'] == original and view['round'] == 15
    assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 190, 2: 45}
    assert view['betaReport']['capture']['capture_windows'] == 2


@pytest.mark.parametrize('old_accounts', [('a', 'b'), ('a', '')], ids=['complete', 'partial'])
@pytest.mark.parametrize('incoming', [('z', ''), ('z', 'z')], ids=['missing', 'duplicate'])
def test_partial_account_conflict_cannot_be_overridden_by_matching_names(old_accounts, incoming):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5, accounts=old_accounts)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('owner_changed')
    trace.send(frame(300, full(42, 6, 3, accounts=incoming)), OTHER)
    view = trace.session.snapshot()
    assert view['captureSessionId'] != original and set(view['betaReport']['rounds']) == {6}


@pytest.mark.parametrize('suspend', [False, True], ids=['active', 'suspended'])
def test_duplicate_handshake_and_retired_control_do_not_close_a_verified_tcp_epoch(suspend):
    trace = Replay()
    trace.seq[FLOW] = 0xfffffff0
    handshake = Segment(FLOW.remote, FLOW.local, trace.seq[FLOW], 18, b'')
    trace.send(b'', flags=18)
    trace.send(frame(300, full(42, 5, 5)))
    match = trace.session.snapshot()['captureSessionId']
    if suspend:
        trace.session.reset('adapter_drops', preserve_transport=True)
    trace.session.offer(FLOW, handshake, 101.)
    for flags in (17, 20):
        trace.session.offer(FLOW, Segment(FLOW.remote, FLOW.local, 0xfffffff5, flags, b''), 101.)
    trace.send(frame(302, scene(6, 3)), now=102.)
    assert trace.session.snapshot()['captureSessionId'] == match
    # A distinct handshake on the original four-tuple starts another TCP epoch.
    trace.session.offer(FLOW, Segment(FLOW.remote, FLOW.local, 88, 18, b''), 103.)
    trace.send(frame(302, scene(6, 4)), now=104.)
    assert trace.session.snapshot() is None


def test_confirmed_downstream_gap_is_recorded_in_the_last_good_archive_sample():
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    original = trace.session.snapshot()['captureSessionId']
    trace.seq[FLOW] += 17
    trace.send(frame(302, scene(6, 3)))
    trace.send(b'', now=104.)
    (last,) = trace.session.take_closed()
    assert (last['captureSessionId'], last['round'], last['phase']) == (original, 5, 5)
    capture = last['betaReport']['capture']
    assert capture['capture_last_close']['reason'] == 'sequence_gap'
    assert capture['tcp_gaps'] == 1
    assert capture['tcp_gap_details'][-1] == {'direction': 'down', 'status': 'sequence_gap', 'missing_bytes': 17}
    assert trace.session.snapshot() is None


@pytest.mark.parametrize('number', [7, 9])
def test_continuous_downstream_can_confirm_a_later_round_without_inventing_the_intervening_rounds(number):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('adapter_drops', preserve_transport=True)
    assert trace.session.suspended_transport == (FLOW, None, trace.seq[FLOW], ())
    trace.send(frame(1, bytes(12)) + frame(302, scene(number, 3)))
    view = trace.session.snapshot()
    assert (view['captureSessionId'], view['round']) == (original, number)
    assert set(view['betaReport']['rounds']) == {5, number}
    assert trace.session.suspended_transport is None


@pytest.mark.parametrize('close', [False, True], ids=['fresh-scene-follows', 'final-result-and-fin'])
def test_late_numbered_boss_result_can_update_the_suspended_archive_without_republishing_old_state(close):
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)) + frame(302, scene(15, 3)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('adapter_drops', preserve_transport=True)
    trace.session.take_closed()
    result = frame(302, scene(14, 7, (79, 13)))
    trace.send(result, flags=17 if close else 16)
    assert trace.session.snapshot() is None
    (revised,) = trace.session.take_closed()
    assert (revised['captureSessionId'], revised['round'], revised['phase']) == (original, 15, 3)
    assert revised['betaReport']['rounds'][14]['boss_settlement'] == {1: 79, 2: 13}
    assert 'boss_settlement' not in revised['betaReport']['rounds'][15]
    if close:
        assert trace.session.suspended_transport is None
    else:
        trace.send(result)
        assert trace.session.take_closed() == ()
        trace.send(frame(302, scene(15, 4)))
        view = trace.session.snapshot()
        assert (view['captureSessionId'], view['round'], view['phase']) == (original, 15, 4)
        assert view['betaReport']['rounds'][14]['boss_settlement'] == {1: 79, 2: 13}


def test_expired_previous_boss_window_cannot_claim_totals_or_revoke_current_transport(monkeypatch):
    from backend.app.services import garrison_protocol_report

    now = 100.
    monkeypatch.setattr(garrison_protocol_report, 'monotonic', lambda: now)
    trace = Replay()
    trace.send(frame(300, full(42, 14, 6)) + frame(302, scene(15, 3)))
    original = trace.session.snapshot()['captureSessionId']
    trace.session.reset('adapter_drops', preserve_transport=True)
    trace.session.take_closed()
    now += 60.
    trace.send(frame(302, scene(14, 7, (79, 13))))
    assert trace.session.take_closed() == () and trace.session.snapshot() is None
    trace.send(frame(302, scene(15, 4)))
    view = trace.session.snapshot()
    assert view['captureSessionId'] == original and view['phase'] == 4
    assert 'boss_settlement' not in view['betaReport']['rounds'][14]


@pytest.mark.parametrize('suspend', [False, True], ids=['capturing', 'source-paused'])
def test_gap_inside_a_known_business_payload_can_resume_at_its_exact_end(suspend):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 3)))
    match = trace.session.snapshot()['captureSessionId']
    damaged = frame(306, preparation([(114, 1, 0)]))
    trace.send(damaged[:16])
    if suspend:
        trace.session.reset('adapter_drops', preserve_transport=True)
        trace.session.take_closed()
    trace.seq[FLOW] += 5
    trace.send(damaged[21:26])
    trace.send(b'', now=104.)
    assert trace.session.snapshot() is None
    (closed,) = trace.session.take_closed()
    gap = closed['betaReport']['capture']['tcp_gap_details'][-1]
    assert gap == {'direction': 'down', 'status': 'sequence_gap', 'missing_bytes': 5, 'discarded_message': 306}
    assert trace.session.suspended_transport is not None
    fresh = frame(302, scene(9, 3))
    trace.send(damaged[26:] + fresh[:7], now=105.)
    assert trace.session.snapshot() is None
    trace.send(fresh[7:], now=106.)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == match and view['round'] == 9 and view.get('shop') is None
    capture = view['betaReport']['capture']
    assert capture['capture_coverage'] == 'partial' and capture['tcp_gaps'] == 1


@pytest.mark.parametrize('barrier', ['identity', 'scene', 'unknown', 'partial_header', 'crosses_frame',
                                    'invalid_length', 'boundary_corrupt', 'unknown_after_gap', 'partial_scene'])
def test_gap_cannot_hide_a_scope_or_an_unverified_frame_boundary(barrier):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    session = trace.session
    match = session.snapshot()['captureSessionId']
    following = frame(302, scene(8, 3))
    packet = frame(2, bytes(12))
    offset, missing = 10, 4
    if barrier == 'identity':
        packet = frame(300, full(43, 1, 3))
    elif barrier == 'scene':
        packet = frame(302, scene(0, 8))
    elif barrier == 'unknown':
        packet = frame(545, bytes(12))
    elif barrier == 'partial_header':
        offset = 7
    elif barrier == 'crosses_frame':
        offset, missing = len(packet) - 2, 4
    elif barrier == 'invalid_length':
        packet = frame(310, bytes(12))
    elif barrier == 'boundary_corrupt':
        following = bytes(9) + following
    elif barrier == 'unknown_after_gap':
        following = frame(545, bytes(12)) + following
    elif barrier == 'partial_scene':
        following = frame(302, scene(8, 3)[:-20])
    trace.send(packet[:offset])
    trace.seq[FLOW] += missing
    trace.send((packet + following)[offset + missing:])
    trace.send(b'', now=103.)
    trace.send(frame(302, scene(9, 3)), now=104.)
    assert session.snapshot() is None and session.suspended_transport is None
    trace.send(frame(300, full(42, 9, 3)), now=105.)
    assert session.snapshot()['captureSessionId'] == match


def test_opaque_tail_of_a_damaged_business_frame_is_never_scanned_for_a_match():
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    match = trace.session.snapshot()['captureSessionId']
    embedded = frame(300, full(99, 2, 3)) + frame(302, scene(3, 4))
    business = frame(306, bytes(16) + embedded + bytes(7))
    trace.send(business[:12])
    trace.seq[FLOW] += 3
    trace.send(business[15:] + frame(302, scene(9, 3)))
    trace.send(b'', now=104.)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == match and view['round'] == 9
    assert set(view['betaReport']['rounds']) == {5, 9}


def test_multiple_holes_in_the_same_known_frame_can_end_exactly_at_the_next_header():
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    original = trace.session.snapshot()['captureSessionId']
    business = frame(306, preparation([(114, 1, 0)]))
    trace.send(business[:10])
    trace.seq[FLOW] += 3
    trace.send(business[13:16])
    trace.send(b'', now=104.)
    assert trace.session.snapshot() is None
    trace.seq[FLOW] += len(business) - 16
    trace.send(frame(302, scene(7, 3)), now=105.)
    trace.send(b'', now=108.)
    view = trace.session.snapshot()
    assert view['captureSessionId'] == original and view['round'] == 7
    gaps = view['betaReport']['capture']['tcp_gap_details']
    assert [(gap['discarded_message'], gap['missing_bytes']) for gap in gaps] == [(306, 3), (306, len(business) - 16)]


@pytest.mark.parametrize('fill', [False, True], ids=['unfilled-times-out', 'filled-in-released-batch'])
def test_first_packet_after_ownership_pause_restarts_both_existing_reorder_timers_once(fill):
    trace = Replay()
    trace.send(frame(300, full(42, 5, 5)))
    session = trace.session
    original = session.snapshot()['captureSessionId']
    code = frame(302, scene(6, 3))
    down = trace.seq[FLOW]
    session.offer(FLOW, Segment(FLOW.remote, FLOW.local, down + 5, 16, code[5:]), 100.)
    beat = frame(1, bytes(12))
    up = 2000
    session.offer(FLOW, Segment(FLOW.local, FLOW.remote, up, 16, beat), 100.)
    up += len(beat)
    session.offer(FLOW, Segment(FLOW.local, FLOW.remote, up + 5, 16, beat[5:]), 100.)
    session.reset('ownership_discovery_failed', preserve_transport=True)
    session.offer(FLOW, Segment(FLOW.local, FLOW.remote, up, 16, beat[:5]), 105.)
    assert session.suspended_transport is not None and session.snapshot() is None
    if fill:
        session.offer(FLOW, Segment(FLOW.remote, FLOW.local, down, 16, code[:5]), 105.01)
        assert session.snapshot()['captureSessionId'] == original
        assert session.snapshot()['betaReport']['capture']['tcp_gaps'] == 0
    else:
        session.offer(FLOW, Segment(FLOW.local, FLOW.remote, up + len(beat), 16, b''), 108.)
        assert session.suspended_transport is None and session.snapshot() is None

def test_host_message_rate_replay_distinguishes_transport_duplicates_pause_and_reconnect():
    from backend.app.services.garrison_message_rate import HostMessageRate

    now = [0.]
    published = []
    rate = HostMessageRate(published.append, clock=lambda: now[0])
    trace = Replay()
    trace.session = HostSession(message_rate=rate)
    trace.send(frame(302, scene(14, 6)))
    assert rate.latest is None
    opening = frame(300, full(42, 14, 6))
    sequence = trace.seq[FLOW]
    trace.send(opening)
    session = trace.session.snapshot()['captureSessionId']
    trace.session.offer(FLOW, Segment(FLOW.remote, FLOW.local, sequence, 16, opening), 100.)
    trace.send(frame(2, bytes(12)))
    trace.send(frame(302, scene(14, 6)), OTHER)
    now[0] = 1.
    trace.send(frame(302, scene(14, 6)))
    now[0] = 3.
    rate.tick()
    first = rate.latest
    assert first['messageHz'] == pytest.approx(2 / 3)
    assert first['messages'] == 2 and first['metricLabel'] == '已解码业务消息'
    assert first['lastNewAt'] == 1.
    now[0] = 6.
    rate.tick()
    assert rate.latest['messageHz'] == 0 and rate.latest['lastNewAt'] == 1.
    now[0] = 7.
    trace.send(frame(302, scene(14, 6)))
    rate.tick()
    now[0] = 8.
    trace.send(frame(302, scene(14, 9)))
    assert rate.latest['mode'] == 'paused' and rate.latest['messageHz'] is None
    assert published[-2]['messageHz'] == .5 and published[-2]['seconds'] == 2.
    paused_segment = rate.latest['segmentId']
    for now[0] in (11., 14., 17.):
        rate.tick()
        assert rate.latest['measuredAt'] == now[0] and rate.latest['segmentId'] == paused_segment
    assert rate.latest['mode'] == 'paused'
    trace.send(frame(302, scene(14, 6)))
    assert rate.latest['segmentId'] != first['segmentId']
    trace.send(b'', flags=4)
    assert published[-1] is None and rate.latest is None
    trace.send(frame(300, full(42, 15, 6)), OTHER)
    assert trace.session.snapshot()['captureSessionId'] == session
    assert rate.latest['segmentId'] != first['segmentId'] and rate.latest['messageHz'] is None
    now[0] += 3.
    rate.tick()
    assert rate.latest['messageHz'] == pytest.approx(1 / 3)


@pytest.mark.parametrize(('tick', 'end', 'measured'), [(True, 2., True), (False, 2., False), (True, 8., False)])
def test_disconnect_seals_only_a_witnessed_listening_window(tick, end, measured):
    from backend.app.services.garrison_message_rate import HostMessageRate

    now = [0.]
    published = []
    rate = HostMessageRate(published.append, clock=lambda: now[0])
    rate.observe(6, complete=True)
    if tick:
        now[0] = 1.
        rate.tick()
    now[0] = end
    rate.disconnect()
    assert published[-1] is None
    assert [p['messageHz'] for p in published[:-1]] == ([None, .5] if measured else [None])
