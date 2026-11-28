"""Boss uplinks at the boundary between independently delivered scenes."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from backend.app.services.garrison_protocol_report import MatchScope, ProtocolAnalysis
from backend.app.services.garrison_report import BattleReportHistory


def scene(number, phase):
    return {'kind': 'scope', 'round': number, 'phase': phase, 'seats': (1, 2, 3, 4)}


def step(kind, sequence, rows=(), sender=2):
    return {'kind': kind, 'steps': [{'sequence': sequence, 'sender': sender, 'rows': rows}]}


class BossBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.scope = MatchScope('match-a', 'mode', 'stage', 14, 6, 2, stage_seed=42)
        self.analysis = ProtocolAnalysis()
        self.analysis.synchronize(self.scope)
        self.analysis._event(scene(14, 6))
        self.analysis._event(step('boss_rank', 250))
        self.hit(250)

    def hit(self, sequence, sender=2):
        hit = (sequence, 41, 1, 2)
        self.analysis._event(step('boss_uplink', sequence, [(0, hit)], sender=sender))

    def final_steps(self):
        for sequence in (254, 260, 261):
            self.analysis._event(step('boss_rank', sequence))

    def stored_steps(self):
        rows = self.analysis.snapshot('connected')['rounds'][14]['boss_uplink_rows']
        return [row['sequence'] for row in rows]

    def test_memory_switches_before_last_downstream_steps(self):
        self.analysis.synchronize(replace(self.scope, round=15, phase=3))
        self.final_steps()
        self.analysis._event(step('boss_rank', 261, [(0, [(2, 9, 1000)])]))
        self.hit(254)
        self.analysis._event(scene(15, 3))
        self.hit(260)
        self.hit(260)
        self.assertEqual(self.stored_steps(), [250, 254, 260])
        row = self.analysis.snapshot('connected')['rounds'][14]
        self.assertEqual(row['boss_protocol_rank'][0]['damage'], 1000)
        self.assertNotIn('boss_uplink_rows', self.analysis.snapshot('connected')['rounds'].get(15, {}))

    def test_terminal_scene_allows_only_observed_final_steps_and_verified_sender(self):
        self.final_steps()
        self.analysis._event(scene(14, 7))
        self.analysis.synchronize(replace(self.scope, phase=8))
        self.hit(260, sender=3)
        self.hit(260)
        self.hit(262)
        self.assertEqual(self.stored_steps(), [250, 260])

    def test_next_preparation_anchor_can_arrive_before_the_memory_sample(self):
        self.final_steps()
        self.analysis._event(scene(15, 3))
        self.hit(260)
        self.analysis.synchronize(replace(self.scope, round=15, phase=3))
        self.assertEqual(self.stored_steps(), [250, 260])

    def test_tail_expires_and_resets_on_transport_loss(self):
        self.final_steps()
        with patch('backend.app.services.garrison_protocol_report.monotonic', return_value=100):
            self.analysis._event(scene(14, 7))
        with patch('backend.app.services.garrison_protocol_report.monotonic', return_value=130):
            self.hit(254)
        self.analysis.restart()
        self.analysis.synchronize(replace(self.scope, phase=7))
        self.analysis._event(scene(14, 7))
        self.hit(260)
        self.assertEqual(self.stored_steps(), [250])

    def test_new_session_next_boss_and_mismatched_identity_isolate_late_hits(self):
        self.final_steps()
        self.analysis.synchronize(replace(self.scope, stage_seed=99, round=15, phase=3))
        self.hit(254)
        self.analysis.synchronize(replace(self.scope, round=15, phase=6))
        self.hit(255)
        self.assertEqual(self.stored_steps(), [250])
        self.analysis._event(scene(15, 6))
        self.hit(1)
        self.assertEqual(self.analysis.snapshot('connected')['rounds'][15]['boss_uplink_rows'][0]['sequence'], 1)
        self.analysis.synchronize(replace(self.scope, session='match-b', phase=7))
        self.hit(260)
        self.assertEqual(self.analysis.snapshot('connected')['rounds'], {})


class SquadArchiveTests(unittest.TestCase):
    squad = ((1, 'chess_char_4_02_b', 'char_401_a'),
             (2, 'chess_char_4_02_b', 'char_330_blaze'))

    def setUp(self):
        self.analysis = ProtocolAnalysis()
        self.scope = MatchScope('session', 'mode', 'stage', 1, 3, 2, stage_seed=12)
        self.analysis.synchronize(self.scope)
        self.history = BattleReportHistory()

    def observe(self, session='session', seed=12):
        return self.history.observe(session, {'round': 1, 'phase': 3, 'stageId': 'stage'},
                                    seed=seed, protocol=self.analysis.snapshot('connected'))

    def full(self, names, seed=12):
        self.analysis._event({**scene(1, 3), 'scene_squad_names': names, 'identity': ('mode', 'stage', seed, 2)})

    def test_verified_full_state_only_and_same_seat_conflicts(self):
        self.analysis._event({**scene(1, 3), 'scene_squad_names': self.squad})
        self.assertFalse(self.observe()['capture'].get('protocol_squad_names'))
        self.full(self.squad, seed=11)
        self.assertFalse(self.observe()['capture'].get('protocol_squad_names'))
        self.full(self.squad)
        self.assertEqual(tuple(self.observe()['capture']['protocol_squad_names']), self.squad)
        self.full([(1, 'chess_char_4_02_b', 'char_200_b')])
        self.full(self.squad)
        self.assertEqual(tuple(self.observe()['capture']['protocol_squad_names']), self.squad[1:])
        self.assertFalse(self.observe('different')['capture'].get('protocol_squad_names'))

    def test_resumed_archive_retains_qualified_names_and_conflicts(self):
        self.full(self.squad)
        self.full([(1, 'chess_char_4_02_b', 'char_200_b')])
        previous = self.observe()
        self.history = BattleReportHistory()
        self.history.set_resume(previous)
        self.analysis = ProtocolAnalysis()
        self.analysis.synchronize(replace(self.scope, session='new'))
        self.assertEqual(tuple(self.observe('new')['capture']['protocol_squad_names']), self.squad[1:])
        self.full(self.squad)
        self.assertEqual(tuple(self.observe('new')['capture']['protocol_squad_names']), self.squad[1:])


if __name__ == '__main__':
    unittest.main()
