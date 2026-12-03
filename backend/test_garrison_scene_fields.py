"""Offline check of the roster and Boss scene branches used by the report."""
from struct import pack
import unittest

from backend.app.services.garrison_scene_contract import (
    FIELD_DOMAINS, project_garrison_game_topic, scene_field_states,
)
from backend.app.services.garrison_wire import decode


class GarrisonSceneOutputTests(unittest.TestCase):
    def test_sources_share_domains_without_inventing_frame_evidence(self):
        scene = {
            'shop': {'coin': 0, 'items': []}, 'players': [], 'enemyPreview': None, 'lineup': [],
            'preparationLineup': [], 'battleClock': {'sourceFrame': 0},
            'map': {}, 'battleEnemies': {'sourceFrame': 1, 'items': []},
            'chessState': {'sourceFrame': 2}, 'betaReport': {},
        }
        android = scene_field_states(scene, has_frame_evidence=True)
        pc_protocol = scene_field_states(scene, has_frame_evidence=False)
        self.assertEqual(tuple(android), FIELD_DOMAINS)
        self.assertEqual(tuple(pc_protocol), FIELD_DOMAINS)
        self.assertEqual(android['enemyPreview'], {'collectionState': 'unavailable', 'sourceFrame': None})
        self.assertEqual(android['players'], {'collectionState': 'current', 'sourceFrame': None})
        for key, frame in (('battleClock', 0), ('battleEnemies', 1), ('chessState', 2)):
            self.assertEqual(android[key], {'collectionState': 'current', 'sourceFrame': frame})
        self.assertEqual(pc_protocol, {k: {**state, 'sourceFrame': None} for k, state in android.items()})

    def test_public_projection_keeps_zero_and_omits_stale_or_desktop_only_fields(self):
        scene = {
            'status': 'active', 'captureSessionId': 'match-test', 'selfSeat': 0,
            'shop': {'coin': 0, 'characterIdentities': {'piece': {'characterId': 'test'}}},
            'players': [], 'lineup': [{'characterId': 'previous'}], 'betaReport': {},
            'meta': {'collectionState': 'current', 'sourceFrame': 0, 'source': 'device'},
        }
        scene['fieldStates'] = scene_field_states(scene, has_frame_evidence=True)
        scene['fieldStates']['lineup']['collectionState'] = 'last_known'
        projection = project_garrison_game_topic(scene)
        self.assertEqual(projection['captureSessionId'], 'match-test')
        self.assertEqual(projection['selfSeat'], 0)
        self.assertEqual(projection['meta']['sourceFrame'], 0)
        self.assertEqual(projection['shop'], {'coin': 0})
        self.assertEqual(projection['players'], [])
        self.assertEqual(projection['fieldStates']['lineup']['collectionState'], 'last_known')
        self.assertNotIn('lineup', projection)
        self.assertNotIn('betaReport', projection)
        self.assertNotIn('betaReport', projection['fieldStates'])
        self.assertIn('characterIdentities', scene['shop'])


def string(value: str) -> bytes:
    data = value.encode('utf-8')
    return pack('!H', len(data)) + data


def scene_header() -> bytes:
    runtime = pack('!BBBBhBBBBi', 1, 0, 1, 4, 25, 6, 0, 0, 0, 37)
    return pack('!bBBqH', 1, 4, 14, 0, 1) + runtime


def preparation(positions: list[tuple[int, int, int]], attachment: int = 55, *, offers=()) -> bytes:
    # An operator holds equipment 55, equipment 87 and a trap occupy bench slots.
    store = (bytes([4, 0, 0, 0, 2, 0, 0]) + pack('!H', len(offers))
             + b''.join(pack('!BBHB', *item) for item in offers) + bytes([11]))
    chess = pack('!HiHiHBBB', 1, 114, 1, attachment, 220, 0, 0, 0)
    equipment = pack('!HiHiH', 2, 55, 310, 87, 311)
    traps = pack('!HiH', 1, 45, 313)
    grid = pack('!H', len(positions)) + b''.join(
        pack('!iiBB', inst, coord, kind, 0) for inst, coord, kind in positions)
    return (pack('!BhB', 2, 24, 8) + store + chess + equipment + traps + grid
            + bytes(2 + 2 + 1 + 2 + 2 + 1 + 2 + 2 + 2 + 13))


class GarrisonSceneFieldsTests(unittest.TestCase):
    def test_inventory_is_a_seat_scoped_bench_with_exact_equipment_instances(self):
        rows = [(114, -65535, 0), (87, -65534, 1), (45, -65533, 2)]
        result = decode('down', 306, preparation(rows))
        inv = result['inventory']
        self.assertEqual((inv['seat'], inv['round'], inv['refreshSeq'], inv['goodsType']), (2, 8, 11, 2))
        self.assertEqual(inv['hand'], [
            {'id':114, 'kind':'operator', 'slot':1, 'templateId':220, 'equipmentTemplates':[310]},
            {'id':87, 'kind':'equipment', 'slot':2, 'templateId':311},
            {'id':45, 'kind':'trap', 'slot':3, 'templateId':313},
        ])
        self.assertEqual(result['rows'], [(2, 114, 220)])
        scene = scene_header() + bytes(4) + pack('!H', 1) + preparation(rows) + bytes(14)
        scene = scene[:2] + bytes([8]) + scene[3:]
        self.assertEqual(decode('down', 302, scene)['scene_inventories'], [inv])

    def test_inventory_avoids_double_counting_and_preserves_unknown_equipment(self):
        body = preparation([(114, -65535, 0), (87, 1, 1)], attachment=98)
        inv = decode('down', 306, body)['inventory']
        self.assertEqual(inv['hand'], [{'id':114, 'kind':'operator','slot':1,'templateId':220}])
        self.assertEqual(inv['unplacedCount'], 2)
        sentinel = decode('down', 306, preparation([(114, -1, 0), (87, 1, 1)]))['inventory']
        self.assertEqual(sentinel['hand'], [])
        self.assertEqual(sentinel['unplacedCount'], 2)
        # Contradictory bench locations do not invalidate the independent piece identity list.
        event = decode('down', 306, preparation([(114, -65535, 0), (114, -65534, 0)]))
        self.assertIsNone(event['inventory'])
        self.assertEqual(event['rows'], [(2, 114, 220)])

    def test_board_keeps_equipment_on_its_holder_after_leaving_the_bench(self):
        rows = [(114, 0x10002, 0), (87, -65534, 1)]
        inventory = decode('down', 306, preparation(rows))['inventory']
        self.assertEqual(inventory['board'], [
            {'id': 114, 'kind': 'operator', 'templateId': 220, 'area': 'board',
             'x': 2, 'y': 1, 'direction': 0, 'equipmentTemplates': [310]}
        ])
        self.assertEqual(inventory['hand'], [{'id': 87, 'kind': 'equipment', 'templateId': 311, 'slot': 2}])
        self.assertNotIn('equipmentTemplates', decode('down', 306, preparation(rows, 98))['inventory']['board'][0])

    def test_boss_spawn_group_with_owner_preserves_costs(self):
        group = bytes([2]) + string('enemy_test') + pack('!biHi', 0, 10, 1, 72)
        boss = pack('!HBihH', 1, 1, 100, 0, 1) + group + bytes(2)
        costs = pack('!HBh', 1, 1, 3)
        event = decode('down', 302, scene_header() + bytes(12) + boss + costs + bytes(4))
        self.assertNotIn('scene_report_error', event)
        self.assertEqual(event['scene_hp_costs'], {1: 3})
        self.assertEqual(event['scene_boss_hp'], 100)

    def test_self_selected_squad_is_scoped_to_seat_and_ignores_banned_slots(self):
        def slot(character: str, banned: bool) -> bytes:
            return (string('chess_char_4_02_b') + string(character) + bytes(8)
                    + bytes(3) + bytes(2) + bytes([banned]))

        def seat(number: int, slots: list[bytes]) -> bytes:
            return (string('account') + pack('!bH', number, len(slots)) + b''.join(slots)
                    + bytes(14 + 5 + 2 + 1 + 2 + 2))

        roster = seat(1, [slot('char_first', False), slot('char_banned', True)])
        roster += seat(2, [slot('char_second', False)])
        prefix = (string('mode_multi_normal') + string('act3autochess_m05') + bytes(4)
                  + pack('!iBHH', 22, 1, 0, 2))
        event = decode('down', 300, prefix + roster + scene_header() + bytes(20))
        self.assertEqual(event['scene_squad_names'], [(1, 'chess_char_4_02_b', 'char_first'),
                                                     (2, 'chess_char_4_02_b', 'char_second')])
