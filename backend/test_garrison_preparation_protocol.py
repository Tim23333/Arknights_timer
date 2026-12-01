"""Current-session preparation inventory published to the shop/hand consumer."""
import unittest
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

from backend.app.services.garrison_protocol_report import MatchScope, ProtocolAnalysis
from backend.app.services.garrison_protocol_capture import GarrisonProtocolCapture
from backend.app.services.garrison_packets import StreamOutput


class PreparationInventoryTests(unittest.TestCase):
    def setUp(self):
        self.analysis = ProtocolAnalysis()
        self.scope = MatchScope('match', 'mode', 'stage', 2, 3, 2, stage_seed=12)
        self.analysis.synchronize(self.scope)
        self.hand = [{'id': 17, 'kind': 'equipment', 'templateId': 92, 'slot': 3}]
        self.inventory = {'seat': 2, 'round': 2, 'goodsType': 1, 'refreshSeq': 4,
                          'hand': self.hand, 'unplacedCount': 2}
        self.scene([self.inventory])

    def scene(self, inventories, number=2, phase=3):
        self.analysis._event({'kind': 'scope', 'seats': (1, 2), 'phase': phase,
                              'round': number, 'scene_inventories': inventories})

    def delta(self, inventory, seat=2, number=2):
        self.analysis._event({'kind': 'preparation_pieces', 'round': number,
                              'seat': seat, 'rows': [], 'inventory': inventory})

    def get(self, status='connected'):
        return self.analysis.snapshot(status).get('preparationInventory')

    def test_snapshot_contains_only_current_own_seat_and_original_observation_time(self):
        first = self.get()
        self.assertIsNotNone(first)
        self.assertIsNotNone(datetime.fromisoformat(first['observedAt']).tzinfo)
        self.assertEqual({key: val for key, val in first.items() if key != 'observedAt'},
                         {**self.inventory, 'session': 'match', 'phase': 3, 'source': 'protocol_preparation'})
        self.scene([{**self.inventory, 'seat': 1}, self.inventory])
        self.delta(self.inventory)
        self.assertIs(self.get(), first)
        other = {**self.inventory, 'seat': 1, 'hand': []}
        self.delta(other, seat=1)
        self.delta(None, seat=1)
        self.assertIs(self.get(), first)
        self.delta({**self.inventory, 'refreshSeq': 5, 'hand': []})
        self.assertEqual(self.get()['hand'], [])
        self.assertEqual(self.get()['refreshSeq'], 5)
        self.assertNotIn('preparationInventory', self.analysis.snapshot('connected')['capture'])

    def test_own_invalid_delta_full_missing_duplicate_or_unknown_seat_clears_value(self):
        for send in (lambda: self.delta(None), lambda: self.delta(None, seat=None),
                     lambda: self.scene([{**self.inventory, 'seat': 1}]),
                     lambda: self.scene([self.inventory, self.inventory])):
            self.scene([self.inventory])
            send()
            self.assertIsNone(self.get())

    def test_phase_unscoped_connection_and_transport_gaps_invalidate(self):
        self.assertIsNone(self.get('stopped'))
        self.analysis.synchronize(None)
        self.assertIsNone(self.get())
        self.analysis.synchronize(self.scope)
        self.assertIsNone(self.get())
        self.scene([self.inventory])
        self.analysis._consume('up', StreamOutput(gap=4))
        self.assertIsNone(self.get())
        self.scene([self.inventory])
        self.analysis.synchronize(replace(self.scope, phase=4))
        self.assertIsNone(self.get())
        self.delta(self.inventory)
        self.assertIsNone(self.get())
        self.analysis.synchronize(replace(self.scope, session='next'))
        self.assertIsNone(self.get())

    def test_verified_newer_full_scene_wins_over_older_deferred_delta(self):
        with patch('backend.app.services.garrison_preparation_observation.monotonic', return_value=100.):
            self.scene([{**self.inventory, 'round': 3}], number=3)
            self.delta({**self.inventory, 'round': 3, 'refreshSeq': 5}, number=3)
            self.scene([{**self.inventory, 'round': 3, 'refreshSeq': 6}], number=3)
        self.assertIsNone(self.get())
        self.analysis.synchronize(replace(self.scope, round=3))
        self.assertEqual(self.get()['refreshSeq'], 6)

    def test_public_view_loses_inventory_immediately_after_stop_or_match_replacement(self):
        capture = GarrisonProtocolCapture(lambda: (None, None))
        capture._enabled = True
        capture._publish(0, self.analysis, 'connected')
        self.assertEqual(capture.snapshot('match')['preparationInventory']['hand'], self.hand)
        capture.configure(None, enabled=False)
        self.assertIsNone(capture.snapshot('match')['preparationInventory'])
        self.analysis.synchronize(replace(self.scope, session='other'))
        self.scene([self.inventory])
        capture._publish(1, self.analysis, 'connected')
        self.assertIsNone(capture.snapshot('match')['preparationInventory'])
        self.assertEqual(capture.snapshot('other')['preparationInventory']['session'], 'other')


if __name__ == '__main__':
    unittest.main()
