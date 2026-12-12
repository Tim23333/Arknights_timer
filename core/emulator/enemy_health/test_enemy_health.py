# -*- coding: utf-8 -*-
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.emulator.enemy_health import game_structs as gs
from core.emulator.enemy_health.enemy_reader import (
    EnemyInfo, EnemyReader, spine_track_remaining, summarize_custom_shields,
)
from core.emulator.enemy_health.precise_position import PrecisePositionReader
from core.emulator.enemy_health.update_from_unpack import (
    extract_preunpacked, generated_offsets_match, parse_dump,
)
from core.emulator.enemy_health.memcore import (
    MemCore, TcpChannel, find_running_emulator_adbs, query_adb_devices,
)


class AdbDeviceSelectionTests(unittest.TestCase):
    primary = '127.0.0.1:16384'
    legacy = '127.0.0.1:7555'
    second = '127.0.0.1:16416'
    package = 'com.hypergryph.arknights.bilibili'
    process = ('00000000-0000-0000-0000-000000000001', 100)
    other_process = ('00000000-0000-0000-0000-000000000002', 100)

    @staticmethod
    def _online(*serials):
        return [{'serial': serial, 'state': 'device'} for serial in serials]

    def test_same_game_process_uses_primary_mumu_port(self):
        mc = MemCore('adb.exe', adb_serial='')
        rows = self._online(self.legacy, self.primary)
        identities = {self.legacy: self.process, self.primary: self.process}
        with patch.object(mc, '_device_rows', return_value=rows), \
                patch.object(mc, '_pid_for_known_package', return_value=(self.package, 42)), \
                patch.object(mc, '_read_process_instance',
                             side_effect=lambda pid: identities[mc.adb_serial]) as read_identity:
            mc._select_device()
        self.assertEqual((mc.adb_serial, mc.package), (self.primary, self.package))
        self.assertEqual(read_identity.call_count, 2)

    def test_distinct_or_unidentified_devices_still_require_selection(self):
        cases = {
            'two instances with equal PIDs and start ticks': {
                self.primary: self.process, self.second: self.other_process,
            },
            'one aliased instance alongside another instance': {
                self.primary: self.process, self.legacy: self.process,
                self.second: self.other_process,
            },
            'an unavailable identity': {self.primary: self.process, self.legacy: None},
        }
        for case, identities in cases.items():
            with self.subTest(case=case):
                mc = MemCore('adb.exe', adb_serial='')
                with patch.object(mc, '_device_rows', return_value=self._online(*identities)), \
                        patch.object(mc, '_pid_for_known_package', return_value=(self.package, 42)), \
                        patch.object(mc, '_read_process_instance',
                                     side_effect=lambda pid: identities[mc.adb_serial]):
                    with self.assertRaisesRegex(RuntimeError, '多个在线设备'):
                        mc._select_device()
                self.assertEqual(mc.adb_serial, '')

    def test_truncated_process_stat_requires_manual_selection(self):
        mc = MemCore('adb.exe', adb_serial='')
        rows = self._online(self.primary, self.legacy)
        truncated = self.process[0] + '\n42 (com.hypergryph'
        with patch.object(mc, '_device_rows', return_value=rows), \
                patch.object(mc, '_pid_for_known_package', return_value=(self.package, 42)), \
                patch.object(mc, 'shell', return_value=truncated):
            with self.assertRaisesRegex(RuntimeError, '多个在线设备'):
                mc._select_device()
        self.assertEqual(mc.adb_serial, '')

    def test_single_online_instance_does_not_probe_identity(self):
        mc = MemCore('adb.exe', adb_serial='')
        with patch.object(mc, '_device_rows', return_value=self._online(self.primary)), \
                patch.object(mc, '_pid_for_known_package') as find_game, \
                patch.object(mc, '_read_process_instance') as read_identity:
            mc._select_device()
        self.assertEqual(mc.adb_serial, self.primary)
        find_game.assert_not_called()
        read_identity.assert_not_called()

    def test_one_running_game_among_several_instances_is_selected(self):
        mc = MemCore('adb.exe', adb_serial='')
        rows = self._online(self.primary, self.second)
        with patch.object(mc, '_device_rows', return_value=rows), \
                patch.object(mc, '_pid_for_known_package',
                             side_effect=[('', 0), (self.package, 42)]), \
                patch.object(mc, '_read_process_instance') as read_identity:
            mc._select_device()
        self.assertEqual((mc.adb_serial, mc.package), (self.second, self.package))
        read_identity.assert_not_called()

    def test_manual_legacy_port_stays_selected(self):
        mc = MemCore('adb.exe', adb_serial=self.legacy)
        rows = self._online(self.primary, self.legacy)
        with patch.object(mc, '_require_adb', return_value='adb.exe'), \
                patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=rows), \
                patch.object(mc, '_pid_for_known_package') as find_game, \
                patch.object(mc, '_read_process_instance') as read_identity:
            mc._select_device()
        self.assertEqual(mc.adb_serial, self.legacy)
        find_game.assert_not_called()
        read_identity.assert_not_called()


class _PrecisePositionMemCore:
    @staticmethod
    def is_ptr(value):
        return isinstance(value, int) and value >= 0x1000


class _PrecisePositionChannel:
    def __init__(self, memory):
        self.memory = memory

    def batch_read(self, requests):
        output = []
        for address, size in requests:
            matched = None
            for base, data in self.memory.items():
                if base <= address and address + size <= base + len(data):
                    offset = address - base
                    matched = data[offset:offset + size]
                    break
            output.append(matched)
        return output


class PrecisePositionReaderTests(unittest.TestCase):
    def test_resolves_unity_transform_local_position(self):
        enemy = 0x1000
        component = 0x2000
        game_object = 0x3000
        pairs = 0x4000
        transform = 0x5000
        hierarchy = 0x6000
        trs = 0x7000
        index = 3

        blocks = {address: bytearray(size) for address, size in (
            (enemy, 0x20), (component, 0x40), (game_object, 0x40),
            (pairs, 0x10), (transform, 0x48), (hierarchy, 0x28),
            (trs, 0x200),
        )}
        struct.pack_into('<Q', blocks[enemy], 0x10, component)
        struct.pack_into('<Q', blocks[component], 0x30, game_object)
        struct.pack_into('<Q', blocks[game_object], 0x30, pairs)
        struct.pack_into('<Q', blocks[pairs], 0x08, transform)
        struct.pack_into('<Q', blocks[transform], 0x38, hierarchy)
        struct.pack_into('<i', blocks[transform], 0x40, index)
        struct.pack_into('<Q', blocks[hierarchy], 0x18, trs)
        struct.pack_into('<ff', blocks[trs], index * 0x30, 4.25, 7.5)
        channel = _PrecisePositionChannel(
            {address: bytes(data) for address, data in blocks.items()})
        reader = PrecisePositionReader(_PrecisePositionMemCore(), channel)

        self.assertEqual(reader.read([enemy]), {enemy: (4.25, 7.5)})
        self.assertEqual(reader._value_addrs[enemy], trs + index * 0x30)

    def test_invalid_transform_is_not_faked_from_old_coordinate(self):
        enemy = 0x1000
        channel = _PrecisePositionChannel({enemy: bytes(0x20)})
        reader = PrecisePositionReader(_PrecisePositionMemCore(), channel)

        self.assertEqual(reader.read([enemy]), {})
        self.assertNotIn(enemy, reader._value_addrs)


class EnemyDetailModelTests(unittest.TestCase):
    @staticmethod
    def _skill_memory(active_count=0, all_count=1):
        ep, active, all_skills = 0x1000, 0x2000, 0x3000
        active_items, skill, timer, data, key = 0x4000, 0x5000, 0x6000, 0x7000, 0x8000
        blocks = {}

        active_head = bytearray(0x20)
        struct.pack_into('<Q', active_head, gs.ListInternal.ITEMS, active_items)
        struct.pack_into('<i', active_head, gs.ListInternal.SIZE, active_count)
        blocks[(active, 0x20)] = bytes(active_head)
        if active_count:
            blocks[(active_items + gs.Il2CppArray.ITEMS, active_count * 8)] = \
                struct.pack('<Q', skill) * active_count

        all_head = bytearray(0x20)
        struct.pack_into('<i', all_head, gs.Il2CppArray.MAX_LENGTH, all_count)
        blocks[(all_skills, 0x20)] = bytes(all_head)
        if all_count:
            blocks[(all_skills + gs.Il2CppArray.ITEMS, all_count * 8)] = \
                struct.pack('<Q', skill) * all_count

        skill_block = bytearray(0x90)
        struct.pack_into('<Q', skill_block, gs.EnemySkillFields.M_COOLDOWN_TIMER, timer)
        struct.pack_into('<Q', skill_block, gs.EnemySkillFields.DATA, data)
        blocks[(skill, 0x90)] = bytes(skill_block)
        timer_block = bytearray(0x20)
        struct.pack_into('<Q', timer_block, gs.PeriodicTimerFields.M_PERIOD_TIME,
                         int(30 * gs.FP_ONE))
        struct.pack_into('<Q', timer_block, gs.PeriodicTimerFields.M_REMAINING_TIME,
                         int(12.5 * gs.FP_ONE))
        blocks[(timer, 0x20)] = bytes(timer_block)
        data_block = bytearray(0x28)
        struct.pack_into('<Q', data_block, gs.ESkillDataFields.PREFAB_KEY, key)
        blocks[(data, 0x28)] = bytes(data_block)
        return (ep, active, all_skills, skill, key), blocks

    def test_skill_cd_falls_back_to_all_skills_when_active_list_is_empty(self):
        (ep, active, all_skills, _skill, key), blocks = self._skill_memory()

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

            @staticmethod
            def read_ustring(value):
                return 'FallbackSkill' if value == key else None

            @staticmethod
            def read(addr, size):
                return blocks.get((addr, size))

        reader = EnemyReader(mc=FakeMem())
        enemy_block = bytearray(gs.EnemyFields.READ_SIZE)
        struct.pack_into('<Q', enemy_block, gs.EnemyFields.M_SKILLS, active)
        struct.pack_into('<Q', enemy_block, gs.EnemyFields.M_ALL_SKILLS, all_skills)
        info = EnemyInfo(ep)
        reader._fill_skills(ep, bytes(enemy_block), info)
        self.assertEqual(info.skills, [('FallbackSkill', 12.5, 30.0)])
        self.assertEqual(reader._skill_ptrs[ep], [0x5000])

    def test_skill_cd_keeps_last_value_during_transient_container_read_failure(self):
        (ep, active, all_skills, skill, _key), blocks = self._skill_memory()

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        class FakeChannel:
            @staticmethod
            def batch_read(reqs):
                # 两个容器头和技能块本轮都失败，模拟设备侧一次瞬态空读。
                return [None for _ in reqs]

        reader = EnemyReader(mc=FakeMem())
        reader._chan = FakeChannel()
        reader._skill_lp[ep] = active
        reader._skill_ap[ep] = all_skills
        reader._skill_ptrs[ep] = [skill]
        reader._skill_names[skill] = 'StableSkill'
        reader._skill_cd[ep] = [('StableSkill', 8.0, 30.0)]
        reader._refresh_skills_chan([ep])
        self.assertEqual(reader._skill_cd[ep], [('StableSkill', 8.0, 30.0)])
        self.assertNotIn(ep, reader._skill_sampled)

    def test_stable_enemy_skill_chain_reads_all_layers_in_one_batch(self):
        (ep, active, all_skills, skill, _key), blocks = self._skill_memory(
            active_count=1, all_count=1)
        active_items = 0x4000
        timer = 0x6000

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        calls = []

        class FakeChannel:
            mode = 'srv'

            @staticmethod
            def batch_read(reqs):
                if reqs:
                    calls.append(list(reqs))
                return [blocks.get((addr, size)) for addr, size in reqs]

        reader = EnemyReader(mc=FakeMem())
        reader._chan = FakeChannel()
        reader._skill_lp[ep] = active
        reader._skill_ap[ep] = all_skills
        reader._skill_source_layout[(ep, 'active')] = {
            'ptr': active, 'items': active_items, 'count': 1}
        reader._skill_source_layout[(ep, 'all')] = {
            'ptr': all_skills, 'items': all_skills, 'count': 1}
        reader._skill_ptrs[ep] = [skill]
        reader._active_skill_ptrs[ep] = [skill]
        reader._skill_names[skill] = 'StableSkill'
        reader._skill_static_meta[skill] = {'priority': 0, 'sp_cost': 0}
        reader._skill_runtime_meta[skill] = {
            'trigger_addr': 0, 'timer_addr': timer}
        reader._refresh_skills_chan([ep])
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            reader._skill_cd[ep], [('StableSkill', 12.5, 30.0)])
        self.assertIn(ep, reader._skill_sampled)

    def test_stable_abnormal_buff_chain_reads_all_layers_in_one_batch(self):
        addr, container, double = 0x1000, 0x2000, 0x3000
        list_ptr, items, buff = 0x4000, 0x5000, 0x6000
        state = gs.EnemyState.STUN

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        container_data = bytearray(0x30)
        struct.pack_into('<Q', container_data, gs.BuffContainerFields.M_BUFFS,
                         double)
        double_data = bytearray(0x28)
        struct.pack_into('<Q', double_data,
                         gs.DoubleBufferedListFields.M_INTERNAL_LIST, list_ptr)
        head = bytearray(0x20)
        struct.pack_into('<Q', head, gs.ListInternal.ITEMS, items)
        struct.pack_into('<i', head, gs.ListInternal.SIZE, 1)
        body = struct.pack('<QQ', buff, 0)
        base = gs.BuffFields.M_LIFE_TIME
        size = gs.BuffFields.ABNORMAL_COMBO_MASK + 8 - base
        buff_data = bytearray(size)
        struct.pack_into('<Q', buff_data, 0, int(5 * gs.FP_ONE))
        struct.pack_into('<Q', buff_data,
                         gs.BuffFields.M_REMAINING_TIME - base,
                         int(2 * gs.FP_ONE))
        buff_data[gs.BuffFields.IS_ACTUALLY_ENABLED - base] = 1
        buff_data[gs.BuffFields.IS_VALID - base] = 1
        struct.pack_into('<Q', buff_data,
                         gs.BuffFields.ABNORMAL_FLAG_MASK - base, 1)
        memory = {
            (container, 0x30): bytes(container_data),
            (double, 0x28): bytes(double_data),
            (list_ptr, 0x20): bytes(head),
            (items + gs.Il2CppArray.ITEMS, 0x10): body,
            (buff + base, size): bytes(buff_data),
        }
        calls = []

        class FakeChannel:
            @staticmethod
            def batch_read(reqs):
                if reqs:
                    calls.append(list(reqs))
                return [memory.get(req) for req in reqs]

        reader = EnemyReader(mc=FakeMem())
        reader._chan = FakeChannel()
        reader._status_timer_cache[addr] = {
            'signature': (container, state, 0, None),
            'last_probe': 0, 'double': double, 'list': list_ptr,
            'items': items, 'count': 1, 'buffs': [buff],
        }
        snapshots = {addr: {'action': {}}}
        reader._refresh_status_timers_chan(
            [(addr, container, state, 0, None)], snapshots, 1)
        self.assertEqual(len(calls), 1)
        self.assertAlmostEqual(
            snapshots[addr]['action']['status_remaining'], 2.0)

    def test_adb_commands_are_bound_to_selected_device(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            adb = Path(temp_dir) / 'adb.exe'
            adb.touch()
            completed = subprocess.CompletedProcess([], 0, stdout=b'ok', stderr=b'')
            with patch('core.emulator.enemy_health.memcore.subprocess.run',
                       return_value=completed) as run:
                mc = MemCore(str(adb), adb_serial='127.0.0.1:16384')
                self.assertEqual(mc.adb('shell', 'id'), b'ok')
            self.assertEqual(
                run.call_args.args[0],
                [str(adb), '-s', '127.0.0.1:16384', 'shell', 'id'])

    def test_query_adb_devices_parses_serial_and_state(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            adb = Path(temp_dir) / 'adb.exe'
            adb.touch()
            output = (
                b'List of devices attached\n'
                b'127.0.0.1:16384\tdevice product:MuMu model:MuMu\n'
                b'127.0.0.1:7555\toffline\n')
            completed = subprocess.CompletedProcess([], 0, stdout=output, stderr=b'')
            with patch('core.emulator.enemy_health.memcore.subprocess.run',
                       return_value=completed):
                rows = query_adb_devices(str(adb))
        self.assertEqual(rows[0]['serial'], '127.0.0.1:16384')
        self.assertEqual(rows[0]['state'], 'device')
        self.assertEqual(rows[1]['state'], 'offline')

    def test_game_package_is_auto_detected_on_selected_device(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            adb = Path(temp_dir) / 'adb.exe'
            adb.touch()
            mc = MemCore(str(adb), adb_serial='127.0.0.1:16384')
            mc.shell = lambda command, timeout=30: (
                '4321\n' if command == 'pidof com.hypergryph.arknights.bilibili' else '')
            package, pid = mc._pid_for_known_package()
        self.assertEqual(package, 'com.hypergryph.arknights.bilibili')
        self.assertEqual(pid, 4321)

    def test_running_mumu_process_resolves_new_layout_adb(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / 'MuMu Player 12'
            process = root / 'nx_main' / 'MuMuNxMain.exe'
            adb = root / 'nx_device' / '12.0' / 'shell' / 'adb.exe'
            process.parent.mkdir(parents=True)
            adb.parent.mkdir(parents=True)
            process.touch()
            adb.touch()
            found = find_running_emulator_adbs([
                ('MuMuNxMain.exe', str(process)),
            ])
            self.assertEqual([item['adb_path'] for item in found], [str(adb)])

    def test_running_nx_device_process_resolves_nx_main_adb(self):
        """新版 MuMu 布局: 进程在 nx_device/12.x/shell 下, adb 在 nx_main/ 下。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / 'MuMu Player 12'
            process = root / 'nx_device' / '12.0' / 'shell' / 'MuMuNxDevice.exe'
            adb = root / 'nx_main' / 'adb.exe'
            process.parent.mkdir(parents=True)
            adb.parent.mkdir(parents=True)
            process.touch()
            adb.touch()
            found = find_running_emulator_adbs([
                ('MuMuNxDevice.exe', str(process)),
            ])
            self.assertEqual([item['adb_path'] for item in found], [str(adb)])

    def test_known_mumu_serials_cover_preset_port_table(self):
        from core.emulator.enemy_health.memcore import KNOWN_MUMU_SERIALS
        for i in range(7):
            self.assertIn(f'127.0.0.1:{16384 + 32 * i}', KNOWN_MUMU_SERIALS)
        self.assertIn('127.0.0.1:7555', KNOWN_MUMU_SERIALS)

    def test_find_mumu_adb_prefers_running_emulator_adb(self):
        from core.emulator.enemy_health import memcore
        with tempfile.TemporaryDirectory() as temp_dir:
            adb = Path(temp_dir) / 'MuMu Player 12' / 'nx_main' / 'adb.exe'
            adb.parent.mkdir(parents=True)
            adb.touch()
            detected = [{'adb_path': str(adb), 'process_name': 'MuMuNxDevice.exe',
                         'process_path': ''}]
            with patch.object(memcore, 'load_adb_config', return_value={}), \
                    patch.object(memcore, 'find_running_emulator_adbs',
                                 return_value=detected):
                self.assertEqual(memcore.find_mumu_adb(), str(adb))

    def test_all_current_attributes_are_declared(self):
        self.assertEqual(gs.AttributeType.E_NUM, 38)
        self.assertEqual({idx for idx, _, _ in gs.ATTRIBUTE_DEFS},
                         set(range(0, 9)) | set(range(13, 38)))

    def test_active_version_profile_offsets_are_loaded(self):
        from tools.game_data import load_offsets
        profile = load_offsets('android_arm64')
        if profile is not None:
            for class_name, fields in profile['classes'].items():
                target = getattr(gs, class_name, None)
                if not isinstance(target, type):
                    continue
                for name, value in fields.items():
                    if not hasattr(target, name):
                        continue
                    expected = int(value, 0) if isinstance(value, str) else value
                    if name == 'READ_SIZE':
                        self.assertGreaterEqual(getattr(target, name), expected)
                    else:
                        self.assertEqual(getattr(target, name), expected, f'{class_name}.{name}')
            return
        # Keep the historical baseline check for checkouts without game_data.
        self.assertEqual(gs.EntityFields.M_ATTRIBUTES, 0xB0)
        self.assertEqual(gs.EntityFields.ID, 0x148)
        self.assertEqual(gs.EnemyFields.ROUTE_SPAWN_POS, 0x4B8)
        self.assertEqual(gs.EnemyFields.ATTACK_ABILITY_CASTED, 0x4F0)
        self.assertEqual(gs.EnemyFields.COMBAT_ABILITY_CASTED, 0x4F8)
        self.assertEqual(gs.EnemyFields.COMBAT_NEXT_ESCAPE_TIME, 0x500)
        self.assertEqual(gs.EnemyFields.DATA, 0x518)
        self.assertEqual(gs.EnemyFields.OPTIONS, 0x520)
        self.assertEqual(gs.EnemyFields.ATTACK_WRAPPER, 0x558)
        self.assertEqual(gs.EnemyFields.COMBAT_WRAPPER, 0x560)
        self.assertGreaterEqual(gs.EnemyFields.READ_SIZE,
                                gs.EnemyFields.COMBAT_WRAPPER + 8)
        self.assertEqual(gs.CharacterFields.CARD_UID, 0x528)
        self.assertEqual(gs.CharacterFields.DATA, 0x538)
        self.assertGreaterEqual(gs.CharacterFields.READ_SIZE,
                                gs.CharacterFields.DATA + 8)
        self.assertEqual(gs.AttributesFields.M_ABNORMAL_COMBO_MGR, 0x50)
        self.assertEqual(gs.AttributesFields.M_RAW_DATA, 0x58)
        self.assertEqual(gs.AttributesFields.M_CACHED_DATA, 0x68)
        self.assertGreaterEqual(gs.AttributesFields.READ_SIZE,
                                gs.AttributesFields.M_CACHED_DATA + 8)
        self.assertEqual(gs.BuffFields.M_DATA, 0x78)
        self.assertEqual(gs.BuffFields.IS_ACTUALLY_ENABLED, 0x1FD)
        self.assertEqual(gs.BuffFields.HAS_SHIELD, 0x27C)
        self.assertGreaterEqual(gs.BuffFields.READ_SIZE,
                                gs.BuffFields.HAS_SHIELD + 1)
        self.assertEqual(gs.BuffDataFields.REMAINING_TIME_KEY, 0x88)
        self.assertEqual(gs.BuffDataFields.LIFE_TIME, 0x90)
        self.assertEqual(gs.BuffDataFields.TRIGGER_COUNT, 0x98)
        self.assertEqual(gs.BuffDataFields.BLACKBOARD, 0xC0)
        self.assertGreaterEqual(gs.BuffDataFields.READ_SIZE,
                                gs.BuffDataFields.BLACKBOARD + 8)
        self.assertEqual(gs.AbnormalFlag.E_NUM, 46)
        self.assertEqual(gs.ABNORMAL_FLAG_CN_NAMES[45], '地面束缚')

    def test_generated_offset_check_rejects_stale_layout(self):
        payload = {
            'schema_version': 1,
            'source_sha256': 'new',
            'classes': {'EnemyFields': {'DATA': '0x518'}},
            'enums': {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'generated_offsets.json'
            path.write_text(
                '{"schema_version": 1, "source_sha256": "old", '
                '"classes": {}, "enums": {}}', encoding='utf-8')
            self.assertFalse(generated_offsets_match(path, payload))
            path.write_text(
                '{"schema_version": 1, "source_sha256": "new", '
                '"generated_at": "ignored", "classes": '
                '{"EnemyFields": {"DATA": "0x518"}}, "enums": {}}',
                encoding='utf-8')
            self.assertTrue(generated_offsets_match(path, payload))

    def test_enemy_combat_post_action_uses_exact_deadline_frames(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.COMBAT
        enemy.action = {
            'casting': False,
            'combat_escape_time': 12.0,
        }
        reader._finalize_enemy_action(
            enemy, now=11.5, frame=900, frame_duration=1 / 30)
        self.assertEqual(enemy.action['phase'], 'combat_recovery')
        self.assertEqual(enemy.action['remaining_frames'], 15)
        self.assertAlmostEqual(enemy.action['remaining'], 0.5)
        self.assertEqual(enemy.action['remaining_kind'], '后摇剩余')

    def test_enemy_casting_reports_elapsed_but_does_not_fabricate_remaining(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.ATTACK
        enemy.action = {'casting': True, 'cast_start_frame': 120}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=138, frame_duration=1 / 30)
        self.assertEqual(enemy.action['elapsed_frames'], 18)
        self.assertNotIn('remaining_frames', enemy.action)
        self.assertEqual(enemy.action['remaining_kind'], '动画/能力回调决定')

    def test_sleeping_enemy_shows_sleep_buff_remaining(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.abnormal_combos = [0] * gs.AbnormalCombo.E_NUM
        enemy.abnormal_combos[gs.AbnormalCombo.SLEEPING] = 1
        enemy.action = {'status_remaining': 2.5}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['phase'], 'abnormal_sleep')
        self.assertIn('睡眠', enemy.action['name'])
        self.assertAlmostEqual(enemy.action['remaining'], 2.5)
        self.assertEqual(enemy.action['remaining_frames'], 75)
        self.assertEqual(enemy.action['remaining_kind'], '睡眠剩余')
        self.assertEqual(enemy.action['clock_source'], 'buff')

    def test_sleeping_enemy_without_buff_timer_shows_condition_fallback(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.abnormal_combos = [0] * gs.AbnormalCombo.E_NUM
        enemy.abnormal_combos[gs.AbnormalCombo.SLEEPING] = 1
        enemy.action = {}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['phase'], 'abnormal_sleep')
        self.assertNotIn('remaining_frames', enemy.action)
        self.assertEqual(enemy.action['remaining_kind'], 'Buff/异常条件解除')

    def test_status_timer_matches_sleep_combo_mask(self):
        # BuffContainer -> DoubleBufferedList -> List -> Buff 链,
        # 目标用 (flag_bit=None, combo_bit=SLEEPING), 验证按 combo mask
        # 匹配后把 Buff 剩余时间写入快照。
        container, dbl, lst, items, buff = (
            0x10000, 0x20000, 0x30000, 0x40000, 0x50000)
        blocks = {}
        head = bytearray(0x30)
        struct.pack_into('<Q', head, gs.BuffContainerFields.M_BUFFS, dbl)
        blocks[(container, 0x30)] = bytes(head)
        head = bytearray(0x28)
        struct.pack_into('<Q', head,
                         gs.DoubleBufferedListFields.M_INTERNAL_LIST, lst)
        blocks[(dbl, 0x28)] = bytes(head)
        head = bytearray(0x20)
        struct.pack_into('<Q', head, gs.ListInternal.ITEMS, items)
        struct.pack_into('<i', head, gs.ListInternal.SIZE, 1)
        blocks[(lst, 0x20)] = bytes(head)
        blocks[(items + gs.Il2CppArray.ITEMS, 0x10)] = struct.pack('<Q', buff)
        base = gs.BuffFields.M_LIFE_TIME
        size = gs.BuffFields.ABNORMAL_COMBO_MASK + 8 - base
        record = bytearray(size)
        struct.pack_into('<q', record, 0, int(5.0 * gs.FP_ONE))
        struct.pack_into('<q', record, gs.BuffFields.M_REMAINING_TIME - base,
                         int(2.5 * gs.FP_ONE))
        record[gs.BuffFields.IS_ACTUALLY_ENABLED - base] = 1
        record[gs.BuffFields.IS_VALID - base] = 1
        struct.pack_into('<Q', record, gs.BuffFields.ABNORMAL_COMBO_MASK - base,
                         1 << gs.AbnormalCombo.SLEEPING)
        blocks[(buff + base, size)] = bytes(record)

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        reader._detail_batch_read = (
            lambda reqs: [blocks.get((addr, size)) for addr, size in reqs])
        snapshots = {}
        reader._refresh_status_timers_chan(
            [(0xE000, container, gs.EnemyState.MOVE,
              None, gs.AbnormalCombo.SLEEPING)],
            snapshots, 1)
        action = snapshots[0xE000]['action']
        self.assertAlmostEqual(action['status_remaining'], 2.5)
        self.assertEqual(action['status_source_count'], 1)
        self.assertFalse(action['status_infinite'])

    def test_zero_hp_reborn_enemy_is_not_marked_departed(self):
        class FakeMem:
            @staticmethod
            def is_ptr(_value):
                return False

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.hp = 0.0
        enemy.finish = 0
        reader._copy_runtime(enemy, {'state_id': gs.EnemyState.REBORN})
        self.assertTrue(enemy.alive)
        reader._copy_runtime(enemy, {'state_id': gs.EnemyState.DEAD})
        self.assertFalse(enemy.alive)

    def test_attribute_object_change_invalidates_previous_stage_cache(self):
        reader = EnemyReader(mc=object())
        ep = 0x1000
        reader._attr_ptrs[ep] = 0x2000
        reader._attr_cache[ep] = 0x3000
        reader._attr_snapshot[ep] = {gs.AttributeType.ATK: 100.0}
        self.assertTrue(reader._track_attr_object(ep, 0x4000))
        self.assertNotIn(ep, reader._attr_cache)
        self.assertNotIn(ep, reader._attr_snapshot)
        self.assertEqual(reader._attr_ptrs[ep], 0x4000)

    def test_all_active_abnormal_flags_receive_independent_timers(self):
        addr, container, double = 0x1000, 0x2000, 0x3000
        list_ptr, items, buff = 0x4000, 0x5000, 0x6000

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        container_data = bytearray(0x30)
        struct.pack_into('<Q', container_data, gs.BuffContainerFields.M_BUFFS,
                         double)
        double_data = bytearray(0x28)
        struct.pack_into('<Q', double_data,
                         gs.DoubleBufferedListFields.M_INTERNAL_LIST, list_ptr)
        head = bytearray(0x20)
        struct.pack_into('<Q', head, gs.ListInternal.ITEMS, items)
        struct.pack_into('<i', head, gs.ListInternal.SIZE, 1)
        base = gs.BuffFields.M_LIFE_TIME
        size = gs.BuffFields.ABNORMAL_COMBO_MASK + 8 - base
        buff_data = bytearray(size)
        struct.pack_into('<Q', buff_data, 0, int(5 * gs.FP_ONE))
        struct.pack_into('<Q', buff_data,
                         gs.BuffFields.M_REMAINING_TIME - base,
                         int(2.5 * gs.FP_ONE))
        buff_data[gs.BuffFields.IS_ACTUALLY_ENABLED - base] = 1
        buff_data[gs.BuffFields.IS_VALID - base] = 1
        flag_mask = (1 << 12) | (1 << 23)  # 沉默 + 寒冷
        struct.pack_into('<Q', buff_data,
                         gs.BuffFields.ABNORMAL_FLAG_MASK - base, flag_mask)
        memory = {
            (container, 0x30): bytes(container_data),
            (double, 0x28): bytes(double_data),
            (list_ptr, 0x20): bytes(head),
            (items + gs.Il2CppArray.ITEMS, 0x10): struct.pack('<QQ', buff, 0),
            (buff + base, size): bytes(buff_data),
        }
        reader = EnemyReader(mc=FakeMem())
        reader._detail_batch_read = (
            lambda reqs: [memory.get((address, read_size))
                          for address, read_size in reqs])
        snapshots = {addr: {'state_id': gs.EnemyState.MOVE, 'action': {}}}
        reader._refresh_status_timers_chan(
            [(addr, container, gs.EnemyState.MOVE, (12, 23), ())],
            snapshots, 1)
        timers = snapshots[addr]['status_timers']
        self.assertAlmostEqual(timers['flag:12']['remaining'], 2.5)
        self.assertAlmostEqual(timers['flag:23']['remaining'], 2.5)

        enemy = EnemyInfo(addr)
        enemy.abnormal_flags[12] = 1
        enemy.abnormal_flags[23] = 1
        reader._copy_runtime(enemy, snapshots[addr])
        self.assertIn('沉默（2.50s）', enemy.status_text())
        self.assertIn('寒冷（2.50s）', enemy.status_text())

    def test_poll_stop_closes_channel_and_blocks_new_read(self):
        class FakeChannel:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        reader = EnemyReader(mc=object())
        channel = FakeChannel()
        reader._chan = channel
        reader.request_poll_stop()
        self.assertTrue(channel.closed)
        with self.assertRaises(InterruptedError):
            reader.poll_fast()
        reader.resume_polling()
        self.assertFalse(reader._poll_stop.is_set())

    def test_tcp_channel_close_shutdowns_socket_before_close(self):
        class FakeSocket:
            def __init__(self):
                self.shutdown_how = None
                self.closed = False

            def shutdown(self, how):
                self.shutdown_how = how

            def close(self):
                self.closed = True

        channel = TcpChannel(object())
        sock = FakeSocket()
        channel.sock = sock
        channel.close()
        self.assertEqual(sock.shutdown_how, 2)  # socket.SHUT_RDWR
        self.assertTrue(sock.closed)
        self.assertIsNone(channel.sock)

    def test_spine_non_loop_track_has_exact_scaled_remaining_time(self):
        remaining = spine_track_remaining(
            0.0, 3.0, 1.5, entry_scale=1.0,
            state_scale=1.0, skeleton_scale=2.0, loop=False)
        self.assertAlmostEqual(remaining, 0.75)
        self.assertIsNone(spine_track_remaining(
            0.0, 3.0, 1.5, 1.0, 1.0, 1.0, loop=True))

    def test_enemy_attack_uses_spine_track_and_marks_rule_snapshot(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.ATTACK
        enemy.action = {
            'casting': True, 'cast_start_frame': 100,
            'animation_remaining': 1.2, 'animation_exact': True,
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertAlmostEqual(enemy.action['remaining'], 1.2)
        self.assertEqual(enemy.action['remaining_frames'], 36)
        self.assertEqual(enemy.action['clock_source'], 'spine_track')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_partial')
        self.assertIn('规则候选', enemy.action['next_action'])
        self.assertIn('当前动作尚未结束', enemy.action['next_action_detail'])

    def test_enemy_on_cooldown_skill_is_not_reported_as_next_action(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills = [('短CD技能', 1.0, 10.0), ('长CD技能', 8.0, 20.0)]
        enemy.skills_detail = [
            {'name': '短CD技能', 'remaining': 1.0, 'period': 10.0,
             'priority': 5, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
            {'name': '长CD技能', 'remaining': 8.0, 'period': 20.0,
             'priority': 9, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {
            'attack_base': {'cd_remaining': 0.0},
            'attack_trigger_ready': True,
            'attack_trigger_reason': '测试目标有效',
            'combat_ability_picked': False,
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        # 两个技能都未就绪，逐优先级检查后才回退普通攻击。
        self.assertNotIn('短CD技能', enemy.action['next_action'])
        self.assertNotIn('长CD技能', enemy.action['next_action'])
        self.assertEqual(enemy.action['next_action'], '普通攻击')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_calculated')
        self.assertIn('所有优先级组均未通过', enemy.action['next_action_detail'])

    def test_enemy_attack_lane_candidate_uses_highest_priority(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': '低优先技能', 'remaining': 0.0, 'period': 10.0,
             'priority': 1, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
            {'name': '高优先技能', 'remaining': 0.0, 'period': 30.0,
             'priority': 9, 'max_triggers': 3, 'trigger_count': 1,
             'has_trigger': True, 'trigger_ready': True,
             'trigger_type': 'SelectorTrigger',
             'trigger_reason': '已有有效目标',
             'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {'combat_ability_picked': False}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action'], '技能：高优先技能')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_calculated')
        self.assertIn('priority=9', enemy.action['next_action_detail'])
        self.assertNotIn('低优先技能', enemy.action['next_action'])

    def test_enemy_exhausted_skill_is_not_inferred(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': '次数用尽技能', 'remaining': 0.0, 'period': 10.0,
             'priority': 9, 'max_triggers': 2, 'trigger_count': 2,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {
            'combat_ability_picked': False,
            'attack_base': {'cd_remaining': 0.0},
            'attack_trigger_ready': True,
            'attack_trigger_reason': '测试目标有效',
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertNotIn('次数用尽技能', enemy.action['next_action'])
        self.assertEqual(enemy.action['next_action'], '普通攻击')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_calculated')

    def test_enemy_ready_skill_candidate_notes_trigger_gate(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': '触发器技能', 'remaining': 0.0, 'period': 10.0,
             'priority': 3, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': True, 'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {'combat_ability_picked': False}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action'],
                         '条件待判：触发器技能；否则普通攻击')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_partial')
        self.assertIn('TargetTrigger', enemy.action['next_action_detail'])

    def test_enemy_blocked_uses_combat_lane_and_ignores_attack_only_skill(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': '普攻技能', 'remaining': 0.0, 'period': 10.0,
             'priority': 99, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
            {'name': '阻挡技能', 'remaining': 0.0, 'period': 20.0,
             'priority': 2, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.COMBAT},
        ]
        enemy.action = {
            'blocker_addr': 0x2000, 'combat_ability_picked': False,
            'combat_base': {'cd_remaining': 0.0},
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        # priority=99 的 ATTACK 技能不属于 COMBAT；规则继续检查 priority=2。
        self.assertEqual(enemy.action['next_action'], '技能：阻挡技能')
        self.assertNotIn('普攻技能', enemy.action['next_action'])
        self.assertIn('priority=2', enemy.action['next_action_detail'])

    def test_enemy_picked_combat_ability_is_confirmed_next_action(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.action = {
            'combat_ability_picked': True,
            'combat_wrapper_ability_addr': 0x2000,
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action_confidence'], 'confirmed')
        self.assertIn('战斗能力', enemy.action['next_action'])

    def test_current_combat_pick_is_not_mislabeled_as_next_action(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.COMBAT
        enemy.action = {
            'casting': True,
            'combat_ability_picked': True,
            'combat_wrapper_ability_addr': 0x2000,
            'combat_ability_addr': 0x2000,
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertNotEqual(enemy.action['next_action_confidence'], 'confirmed')
        self.assertIn('当前动作尚未结束', enemy.action['next_action_detail'])

    def test_current_attack_snapshot_chooses_lower_priority_ready_skill(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.ATTACK
        enemy.skills_detail = [
            {'name': '高优先冷却技能', 'remaining': 10.0, 'period': 30.0,
             'priority': 1, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': True, 'trigger_ready': None,
             'family_mask': gs.AbilityFamilyMask.ATTACK},
            {'name': '低优先就绪技能', 'remaining': 0.0, 'period': 20.0,
             'priority': 0, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': True, 'trigger_ready': True,
             'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {
            'attack_base': {'cd_remaining': 0.0},
            'attack_trigger_ready': True,
            'attack_trigger_reason': '已有有效目标',
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action'], '技能：低优先就绪技能')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_snapshot')
        self.assertIn('高优先冷却技能', enemy.action['next_action_detail'])
        self.assertIn('priority=0', enemy.action['next_action_detail'])

    def test_faust_ready_critical_hit_beats_cooling_summon_ballista(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': 'SummonBallis', 'remaining': 28.37, 'period': 30.0,
             'priority': 1, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
            {'name': 'CriticalHit', 'remaining': 0.0, 'period': 30.0,
             'priority': 0, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False, 'family_mask': gs.AbilityFamilyMask.ATTACK},
        ]
        enemy.action = {
            'attack_base': {'cd_remaining': 1.67},
            'attack_trigger_ready': True,
            'attack_trigger_reason': '已有有效目标',
            'combat_ability_picked': False,
        }
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action'], '技能：CriticalHit')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_calculated')
        self.assertEqual(enemy.action['next_action_candidates'], ['CriticalHit'])
        self.assertEqual(enemy.action['next_action_rule'], '技能：SummonBallis')
        self.assertEqual(enemy.action['next_action_rule_candidates'], ['SummonBallis'])
        self.assertIn('SummonBallis：CD 28.37秒',
                      enemy.action['next_action_detail'])
        self.assertIn('priority=0', enemy.action['next_action_detail'])
        self.assertNotIn('CD 28.37秒', enemy.action['next_action_rule_detail'])
        self.assertIn('priority=1', enemy.action['next_action_rule_detail'])

    def test_same_priority_passed_skills_are_rng_candidates(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        enemy = EnemyInfo(0x1000)
        enemy.state_id = gs.EnemyState.MOVE
        enemy.skills_detail = [
            {'name': name, 'remaining': 0.0, 'period': 10.0,
             'priority': 4, 'max_triggers': 0, 'trigger_count': 0,
             'has_trigger': False,
             'family_mask': gs.AbilityFamilyMask.ATTACK}
            for name in ('技能甲', '技能乙')]
        enemy.action = {}
        reader._finalize_enemy_action(
            enemy, now=5.0, frame=130, frame_duration=1 / 30)
        self.assertEqual(enemy.action['next_action'], '随机择一：技能甲 / 技能乙')
        self.assertEqual(enemy.action['next_action_confidence'], 'rule_candidates')
        self.assertIn('战斗 RNG', enemy.action['next_action_detail'])

    def test_dump_parser_tracks_namespace_fields_and_enum_values(self):
        source = (
            '// Namespace: Torappu.Battle\n'
            'public abstract class Entity : Object\n'
            '{\n'
            '    private FP m_hp; // 0x40\n'
            '    private string <id>k__BackingField; // 0x148\n'
            '}\n'
            '// Namespace: Torappu\n'
            'public enum AbnormalFlag\n'
            '{\n'
            '    public int value__; // 0x0\n'
            '    public const AbnormalFlag GROUND_BOUND = 45;\n'
            '    public const AbnormalFlag E_NUM = 46;\n'
            '}\n')
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'dump.cs'
            path.write_text(source, encoding='utf-8')
            classes, enums = parse_dump(path)
        self.assertEqual(classes[('Torappu.Battle', 'Entity')]['m_hp'], 0x40)
        self.assertEqual(classes[('Torappu.Battle', 'Entity')]
                         ['<id>k__BackingField'], 0x148)
        self.assertEqual(enums[('Torappu', 'AbnormalFlag')]['E_NUM'], 46)

    def test_explicit_new_table_wins_over_later_old_hash(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            new_dir, old_dir, output = root / 'new', root / 'old', root / 'out'
            new_dir.mkdir(); old_dir.mkdir()
            (new_dir / 'enemy_databaseaaaaaa.dat').write_bytes(b'new-data')
            (old_dir / 'enemy_databasebbbbbb.bin').write_bytes(b'old-data')
            copied = extract_preunpacked([new_dir, old_dir], output)
            self.assertEqual([path.name for path in copied],
                             ['enemy_databaseaaaaaa.bin'])
            self.assertEqual(copied[0].read_bytes(), b'new-data')

    def test_runtime_name_updates_all_pending_same_id(self):
        reader = EnemyReader(mc=object())
        reader._db = {}
        reader._set_spawn_plan([
            {'key': 'enemy_new'}, {'key': 'enemy_new'}, {'key': 'enemy_other'},
        ])
        name, code = reader._remember_enemy_name('enemy_new', '新版敌人')
        self.assertEqual((name, code), ('新版敌人', ''))
        self.assertEqual([row['info'].name for row in reader._spawn_plan],
                         ['新版敌人', '新版敌人', 'enemy_other'])

    def test_anger_translation_and_damage_value(self):
        self.assertEqual(gs.ELEMENT_CN_NAMES[gs.ElementType.ANGER], '狂躁损伤')
        enemy = EnemyInfo(1)
        enemy.attributes[gs.AttributeType.MAX_EP] = 1000.0
        enemy.ep_remaining[gs.ElementType.ANGER] = 625.5
        self.assertEqual(enemy.element_damage(gs.ElementType.ANGER),
                         (374.5, 625.5, 1000.0))

    def test_runtime_none_slot_overrides_boss_base_ep_limit(self):
        enemy = EnemyInfo(1)
        enemy.attributes[gs.AttributeType.MAX_EP] = 1000.0
        enemy.ep_remaining[gs.ElementType.NONE] = 2000.0
        enemy.ep_remaining[gs.ElementType.SANITY] = 1325.0
        self.assertEqual(enemy.effective_max_ep, 2000.0)
        self.assertEqual(enemy.element_damage(gs.ElementType.SANITY),
                         (675.0, 1325.0, 2000.0))

    def test_fast_poll_snapshot_reports_live_channel_backend(self):
        reader = EnemyReader(mc=object())

        class FakeChannel:
            mode = 'srv'
            srv_version = TcpChannel.PROTOCOL_VERSION

        reader._chan = FakeChannel()
        reader._poll_fast_impl = lambda: {'ok': True}
        snapshot = reader.poll_fast()
        self.assertEqual(snapshot['read_mode'], 'fast')
        self.assertEqual(snapshot['read_backend'], 'srv')

    def test_mouse_king_legacy_magic_shield_sums_three_live_segments(self):
        buffs = []
        for index in 'abc':
            buffs.append({
                'addr': 0x1000 + len(buffs) * 0x100,
                'key': f'mousek_shield[{index}]',
                'enabled': True,
                'valid': True,
                'finished': False,
                'blackboard': [{
                    'key': 'dynamic', 'value': 4667.0,
                    'value_addr': 0x5000 + len(buffs) * 0x100,
                }],
            })
        total, mask, sources = summarize_custom_shields(
            buffs, 'enemy_1509_mousek')
        self.assertEqual(total, 14001.0)
        self.assertEqual(mask, 4)
        self.assertEqual(len(sources), 3)

    def test_finished_custom_shield_segment_is_not_counted(self):
        buff = {
            'addr': 0x1000, 'key': 'mousek_shield[a]',
            'enabled': True, 'valid': True, 'finished': True,
            'blackboard': [{'key': 'dynamic', 'value': 4667.0,
                            'value_addr': 0x5000}],
        }
        total, mask, sources = summarize_custom_shields(
            [buff], 'enemy_1509_mousek')
        self.assertEqual((total, mask), (0.0, 0))
        self.assertFalse(sources[0]['active'])

    def test_common_statuses_are_combined(self):
        enemy = EnemyInfo(1)
        enemy.abnormal_flags[0] = 1       # STUNNED
        enemy.abnormal_flags[23] = 2      # COLD
        enemy.abnormal_flags[16] = 1      # FROZEN
        self.assertEqual(enemy.status_text(), '眩晕、冻结、寒冷')

    def test_short_counter_array_decoder(self):
        data = bytearray(gs.Il2CppArray.ITEMS + gs.AbnormalFlag.E_NUM * 2)
        struct.pack_into('<i', data, gs.Il2CppArray.MAX_LENGTH, gs.AbnormalFlag.E_NUM)
        struct.pack_into('<h', data, gs.Il2CppArray.ITEMS + 23 * 2, 3)
        values = EnemyReader._decode_short_array(bytes(data), gs.AbnormalFlag.E_NUM)
        self.assertEqual(values[23], 3)
        self.assertEqual(len(values), gs.AbnormalFlag.E_NUM)

    def test_status_resistance_uses_inverse_storage(self):
        enemy = EnemyInfo(1)
        enemy.attributes[gs.AttributeType.ONE_MINUS_STATUS_RESISTANCE] = 0.65
        self.assertAlmostEqual(enemy.status_resistance, 0.35)

    def test_spawn_plan_lifecycle_transitions(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([
            {'key': 'enemy_a'}, {'key': 'enemy_a'}, {'key': 'enemy_b'},
        ], 'test/level')
        rows = reader._merge_enemy_roster([], 0)
        self.assertEqual([row.lifecycle for row in rows],
                         ['pending', 'pending', 'pending'])

        first = EnemyInfo(0x1000)
        first.eid = 'enemy_a'
        rows = reader._merge_enemy_roster([first], 1)
        self.assertEqual([row.lifecycle for row in rows],
                         ['active', 'pending', 'pending'])
        self.assertEqual(rows[0].spawn_order, 1)

        rows = reader._merge_enemy_roster([], 1)
        self.assertEqual([row.lifecycle for row in rows],
                         ['departed', 'pending', 'pending'])
        second = EnemyInfo(0x2000)
        second.eid = 'enemy_a'
        rows = reader._merge_enemy_roster([second], 2)
        self.assertEqual([row.lifecycle for row in rows],
                         ['departed', 'active', 'pending'])

    def test_unread_hp_zero_is_not_a_confirmed_kill_and_exit_is_distinct(self):
        # The default HP is zero even when the field was not captured.
        for state, expected in ((gs.EnemyState.REACH_EXIT, 'reach_exit'),
                                (gs.EnemyState.TERMINAL, 'departed')):
            reader = EnemyReader(mc=object())
            reader._set_spawn_plan([{'key': 'enemy_a'}], 'test/level')
            live = EnemyInfo(0x1000)
            live.eid = 'enemy_a'
            reader._merge_enemy_roster([live], 1)
            departed = EnemyInfo(0x1000)
            departed.eid, departed.alive, departed.state_id = 'enemy_a', False, state
            rows = reader._merge_enemy_roster([departed], 1)
            self.assertEqual(rows[0].end_reason, expected)

    def test_departure_freezes_last_complete_live_snapshot(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([{'key': 'enemy_a'}], 'test/level')
        reader._fixed_frame_snap = 100

        live = EnemyInfo(0x1000)
        live.eid = 'enemy_a'
        live.hp = 321.5
        live.max_hp = 1000.0
        live.pos_x, live.pos_y = 4.25, 6.5
        live.precise_pos_x, live.precise_pos_y = 4.375, 6.625
        live.precise_pos_valid = True
        live.shield = 88.0
        live.skills = [('skill_a', 3.0, 10.0)]
        live.buffs = [{'key': 'buff_a', 'remaining': 2.0}]
        rows = reader._merge_enemy_roster([live], 1)
        self.assertEqual(rows[0].lifecycle, 'active')

        # 游戏死亡清理帧已将大部分动态字段清空。
        dead = EnemyInfo(0x1000)
        dead.eid = 'enemy_a'
        dead.hp = 0.0
        dead.alive = False
        dead.state_id = gs.EnemyState.DEAD
        dead.pos_x = dead.pos_y = 0.0
        dead.precise_pos_valid = False
        dead.shield = 0.0
        dead.skills = []
        dead.buffs = []

        rows = reader._merge_enemy_roster([dead], 1)
        frozen = rows[0]
        self.assertEqual(frozen.lifecycle, 'departed')
        self.assertFalse(frozen.alive)
        self.assertEqual(frozen.end_frame, 100)
        self.assertEqual(frozen.end_reason, 'death')
        self.assertEqual(frozen.hp, 321.5)
        self.assertEqual((frozen.pos_x, frozen.pos_y), (4.25, 6.5))
        self.assertTrue(frozen.precise_pos_valid)
        self.assertEqual(
            (frozen.precise_pos_x, frozen.precise_pos_y), (4.375, 6.625))
        self.assertEqual(frozen.shield, 88.0)
        self.assertEqual(frozen.skills, [('skill_a', 3.0, 10.0)])
        self.assertEqual(frozen.buffs[0]['key'], 'buff_a')
        # 离场元数据不应反向修改上一帧活跃快照。
        self.assertEqual(live.lifecycle, 'active')
        self.assertTrue(live.alive)

    def test_finish_reason_preserves_observed_code_and_source_frame(self):
        from backend.app.field_policy import PolicyStore
        store = PolicyStore()
        reader = EnemyReader(mc=object())
        reader.set_capture_policy(store.snapshot())
        self.assertIsNone(EnemyInfo(0x1000).finish_reason)
        for code in (0, 8, 12, 99):
            block = bytearray(gs.EnemyFields.READ_SIZE)
            struct.pack_into('<i', block, gs.EntityFields.FINISH_REASON, code)
            info = reader._parse_enemy_block(0x1000, block, store.snapshot())
            self.assertEqual(info.finish_reason, code)
        reader._set_spawn_plan([{'key': 'enemy_a'}], 'test/level')
        live = EnemyInfo(0x1000)
        live.eid, live.finish_reason, live.hp = 'enemy_a', 0, 321.5
        reader._fixed_frame_snap = 90
        reader._stamp_fields(live, 90)
        reader._merge_enemy_roster([live], 1)
        dead = EnemyInfo(0x1000)
        dead.eid, dead.alive, dead.state_id = 'enemy_a', False, gs.EnemyState.DEAD
        dead.finish, dead.finish_reason = 8, 8
        reader._fixed_frame_snap = 100
        frozen = reader._merge_enemy_roster([dead], 1)[0]
        reader._stamp_fields(frozen, 100, historical=True)
        self.assertEqual(frozen.hp, 321.5)
        self.assertEqual(frozen.finish_reason, 8)
        self.assertEqual(frozen.field_states['enemy.finish_reason']['sourceFrame'], 100)

    def test_midbattle_attach_uses_spawned_prefix(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([{'key': 'enemy_a'} for _ in range(3)])
        live = [EnemyInfo(0x1000), EnemyInfo(0x2000)]
        for enemy in live:
            enemy.eid = 'enemy_a'
        rows = reader._merge_enemy_roster(live, 3)
        self.assertEqual([row.lifecycle for row in rows],
                         ['departed', 'active', 'active'])
        self.assertEqual([row.spawn_order for row in rows], [1, 2, 3])

    def test_spawn_eta_uses_scheduler_fixed_clock(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([{
            'key': 'enemy_a', 'action_ptr': 0x1000, 'spawn_index': 0,
            'wave_index': 0, 'fragment_index': 0,
        }])
        reader._fragment_start_time = 50.0
        reader._action_queue_entries = [{
            'action_ptr': 0x1000, 'occurrence': 0, 'time_offset': 10.0,
        }]
        rows = reader._apply_spawn_timing(
            [reader._spawn_plan[0]['info']], scheduler_time=55.25)
        self.assertAlmostEqual(rows[0].spawn_eta, 4.75)
        self.assertEqual(rows[0].spawn_condition, '按当前调度计时')

    def test_spawn_eta_adds_off_map_route_entry_time(self):
        reader = EnemyReader(mc=object())
        reader._route_meta = {
            0: {'start': (2, 11), 'entry': (2, 9), 'distance': 2.0,
                'fixed_wait': 0.0, 'diagonal': False}}
        reader._level_enemy_meta = {
            'enemy_a': {'move_speed': 0.5, 'delay_to_born': 0.0}}
        reader._set_spawn_plan([{
            'key': 'enemy_a', 'action_ptr': 0x1000, 'spawn_index': 0,
            'route_index': 0, 'wave_index': 0, 'fragment_index': 0,
        }])
        reader._fragment_start_time = 50.0
        reader._action_queue_entries = [{
            'action_ptr': 0x1000, 'occurrence': 0, 'time_offset': 10.0,
        }]
        rows = reader._apply_spawn_timing(
            [reader._spawn_plan[0]['info']], scheduler_time=55.25)
        self.assertAlmostEqual(rows[0].spawn_eta, 8.75)
        self.assertIn('4.0 秒进入地图', rows[0].spawn_condition)

    def test_spawned_enemy_stays_pending_until_first_route_entry(self):
        reader = EnemyReader(mc=object())
        reader._route_meta = {
            0: {'start': (2, 11), 'entry': (2, 9), 'distance': 2.0,
                'fixed_wait': 0.0, 'diagonal': False}}
        reader._level_enemy_meta = {'enemy_a': {'move_speed': 0.5}}
        reader._set_spawn_plan([{'key': 'enemy_a', 'route_index': 0}])
        enemy = EnemyInfo(0x1000)
        enemy.eid = 'enemy_a'
        enemy.alive = True
        enemy.mspd = 0.5
        enemy.pos_x, enemy.pos_y = 10.0, 2.0
        rows = reader._merge_enemy_roster([enemy], 1)
        self.assertEqual(rows[0].lifecycle, 'pending')
        self.assertAlmostEqual(rows[0].spawn_eta, 2.0)
        enemy.pos_x = 8.95
        rows = reader._merge_enemy_roster([enemy], 1)
        self.assertEqual(rows[0].lifecycle, 'active')

    def test_on_tile_enemy_is_active_despite_route_projection_mismatch(self):
        # 路线元数据与实体实际路线不匹配时, 投影可能永远 < 0.98, 导致
        # 已在场上的敌人被误判为「地图外进入中」。m_currentTile 非空是
        # 更硬的已出场信号, 必须优先于投影估算。
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        reader._route_meta = {
            0: {'start': (2, 11), 'entry': (2, 9), 'distance': 2.0,
                'fixed_wait': 0.0, 'diagonal': False}}
        reader._level_enemy_meta = {'enemy_a': {'move_speed': 0.5}}
        reader._set_spawn_plan([{'key': 'enemy_a', 'route_index': 0}])
        enemy = EnemyInfo(0x1000)
        enemy.eid = 'enemy_a'
        enemy.alive = True
        enemy.mspd = 0.5
        enemy.pos_x, enemy.pos_y = 10.0, 2.0   # 投影距进场点仍约 2 秒
        enemy.current_tile_ptr = 0x50000       # 但实体已站在地图格子上
        rows = reader._merge_enemy_roster([enemy], 1)
        self.assertEqual(rows[0].lifecycle, 'active')
        self.assertEqual(rows[0].spawn_eta, 0.0)
        self.assertEqual(rows[0].spawn_condition, '已出场')

    def test_apply_spawn_timing_corrects_on_tile_pending_record(self):
        # pending 计划项已绑定存活实体且实体在格子上时, 即使调度计时
        # 对不上, 也要直接纠为已出场而不是继续显示未出场倒计时。
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

        reader = EnemyReader(mc=FakeMem())
        reader._route_meta = {
            0: {'start': (2, 11), 'entry': (2, 9), 'distance': 2.0,
                'fixed_wait': 0.0, 'diagonal': False}}
        reader._level_enemy_meta = {'enemy_a': {'move_speed': 0.5}}
        reader._set_spawn_plan([{'key': 'enemy_a', 'route_index': 0}])
        record = reader._spawn_plan[0]
        enemy = record['info']
        enemy.addr = 0x1000
        enemy.alive = True
        enemy.mspd = 0.5
        enemy.pos_x, enemy.pos_y = 10.0, 2.0
        enemy.current_tile_ptr = 0x50000
        record['addr'] = 0x1000
        rows = reader._apply_spawn_timing([enemy], None)
        self.assertEqual(rows[0].lifecycle, 'active')
        self.assertEqual(rows[0].spawn_eta, 0.0)
        self.assertEqual(rows[0].spawn_condition, '已出场')

    def test_parse_enemy_block_reads_current_tile_ptr(self):
        blk = bytearray(gs.EnemyFields.READ_SIZE)
        struct.pack_into('<Q', blk, gs.EnemyFields.M_CURRENT_TILE, 0x50000)
        info = EnemyReader._parse_enemy_block(0x1000, bytes(blk))
        self.assertEqual(info.current_tile_ptr, 0x50000)

    def test_obscured_float_v2_byte_swap(self):
        # 现网 Faust moveSpeed=0.5 的 AttributesData 原始字节。
        self.assertAlmostEqual(gs.decrypt_obscured_float(
            0x001DD4F8, 0x3FD41DF8), 0.5)

    def test_future_wave_does_not_guess_specific_death_trigger(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([
            {'key': 'enemy_a', 'wave_index': 0, 'fragment_index': 0},
            {'key': 'enemy_b', 'wave_index': 1, 'fragment_index': 0,
             'wave_max_wait': 15.0},
        ])
        reader._current_wave_index = 0
        rows = reader._apply_spawn_timing(
            [record['info'] for record in reader._spawn_plan], None)
        self.assertEqual(rows[1].spawn_condition,
                         '等待上一波清场或最长等待 15 秒后进入下一波')
        self.assertNotIn('enemy_a', rows[1].spawn_condition)

    def test_summoned_enemy_does_not_claim_same_key_scheduled_slot(self):
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([
            {'key': 'enemy_a', 'spawn_kind': 'scheduled'},
            {'key': 'enemy_a', 'spawn_kind': 'summoned'},
        ])
        enemy = EnemyInfo(0x1000)
        enemy.eid = 'enemy_a'
        enemy.is_summon = True
        rows = reader._merge_enemy_roster([enemy], 0)
        self.assertEqual([row.lifecycle for row in rows], ['pending', 'active'])

    def test_dynamic_row_reclaims_pending_plan_record(self):
        # 首帧 ID 瞬读失败 -> 计划内敌人被落成动态行, 计划项卡「未出场」;
        # 后续帧 ID 解析成功后必须能重新认领该计划项。
        reader = EnemyReader(mc=object())
        reader._set_spawn_plan([{'key': 'enemy_a'}])
        enemy = EnemyInfo(0x1000)
        enemy.eid = ''
        enemy.alive = True
        rows = reader._merge_enemy_roster([enemy], 0)
        self.assertEqual([row.lifecycle for row in rows], ['pending', 'active'])
        self.assertFalse(rows[1].planned)

        enemy.eid = 'enemy_a'
        rows = reader._merge_enemy_roster([enemy], 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].lifecycle, 'active')
        self.assertTrue(rows[0].planned)
        self.assertEqual(rows[0].spawn_order, 1)

    def test_empty_eid_is_not_cached_for_retry(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

            @staticmethod
            def read(addr, size):
                return None

        class DeadChannel:
            @staticmethod
            def batch_read(reqs):
                return [None for _ in reqs]

        reader = EnemyReader(mc=FakeMem())
        reader._chan = DeadChannel()
        ep = 0x1000
        info = EnemyInfo(ep)
        info.id_ptr = 0x2000
        info.attr_ptr = 0x3000
        info.data_ptr = 0x4000
        reader._fill_new_enemies_chan([ep], {ep: info})
        self.assertNotIn(ep, reader._names)

    def test_identity_diagnostics_reports_invalid_name_and_attribute_pointers(self):
        ep = 0x123450

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value >= 0x1000

            @staticmethod
            def read_klass_name(_addr):
                return 'BattleEnemy'

        messages = []
        reader = EnemyReader(mc=FakeMem(), log=messages.append, diagnostics=True)
        info = EnemyInfo(ep)
        info.hp = 42.0
        info.id_ptr = 0
        info.attr_ptr = 0
        info.data_ptr = 0

        reader._log_identity_diagnostics([ep], {ep: info})

        joined = '\n'.join(messages)
        self.assertIn('缺 ID 1', joined)
        self.assertIn('缺属性 1', joined)
        self.assertIn('class=BattleEnemy', joined)
        self.assertIn('id_ptr=0(invalid)', joined)

    def test_unit_manager_and_scheduler_sources_are_stably_deduplicated(self):
        self.assertEqual(
            EnemyReader._union_enemy_ptrs([3, 1, 2], [1, 4, 3]),
            [3, 1, 2, 4])


class FastPollRetryTests(unittest.TestCase):
    """同帧补读: 通道瞬态失败不应被渲染成敌人消失或整帧失效。"""

    EP = 0x7000001000
    LIST = 0x7000002000
    ITEMS = 0x7000003000

    @classmethod
    def _enemy_block(cls, hp=5000.0):
        block = bytearray(gs.EnemyFields.READ_SIZE)
        struct.pack_into('<Q', block, gs.EntityFields.M_HP, int(hp * gs.FP_ONE))
        return bytes(block)

    @classmethod
    def _list_header(cls, cnt=1):
        head = bytearray(0x20)
        struct.pack_into('<Q', head, gs.ListInternal.ITEMS, cls.ITEMS)
        struct.pack_into('<i', head, gs.ListInternal.SIZE, cnt)
        struct.pack_into('<i', head, gs.ListInternal.VERSION, 1)
        return bytes(head)

    def _make_reader(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and 0x1000 <= value < 0x800000000000

        reader = EnemyReader(mc=FakeMem())
        reader.list_addr = self.LIST
        reader._names[self.EP] = ('enemy_x', '敌人X', '')
        reader._attr_snapshot[self.EP] = {gs.AttributeType.MAX_HP: 5000.0}
        reader._runtime_snapshot[self.EP] = {}
        reader._f_ptrs = [self.EP]
        return reader

    def test_all_enemy_runtime_groups_are_configured_for_every_frame(self):
        self.assertEqual(
            (EnemyReader.LIST_EVERY, EnemyReader.ATTR_EVERY,
             EnemyReader.BC_EVERY, EnemyReader.SKILL_EVERY,
             EnemyReader.STATUS_EVERY, EnemyReader.SPAWN_QUEUE_EVERY),
            (1, 1, 1, 1, 1, 1))

    def _flaky_channel(self, fail_all_once):
        block, head, arr = (self._enemy_block(), self._list_header(),
                            struct.pack('<Q', self.EP))
        state = {'fail_all_once': fail_all_once, 'calls': 0}
        ep, list_addr, items_addr = self.EP, self.LIST, self.ITEMS

        class FlakyChannel:
            mode = 'srv'

            @staticmethod
            def batch_read(reqs):
                state['calls'] += 1
                if state['fail_all_once']:
                    state['fail_all_once'] = False
                    return [None] * len(reqs)   # 整批瞬态失败一次
                out = []
                for addr, _size in reqs:
                    if addr == list_addr:
                        out.append(head)
                    elif addr == items_addr + gs.Il2CppArray.ITEMS:
                        out.append(arr)
                    elif addr <= ep < addr + _size:
                        out.append(block)
                    else:
                        out.append(None)
                return out

        return FlakyChannel(), state

    def test_poll_diagnoses_attributes_after_the_current_frame_refresh(self):
        reader = self._make_reader()
        messages = []
        reader.log = messages.append
        reader.diagnostics = True
        attr_ptr, cached_ptr = 0x7000010000, 0x7000012000
        reader._attr_ptrs[self.EP] = attr_ptr
        reader._attr_cache[self.EP] = cached_ptr
        block = bytearray(self._enemy_block())
        struct.pack_into('<Q', block, gs.EntityFields.M_ATTRIBUTES, attr_ptr)
        data = bytearray(0x20 + gs.AttributeType.E_NUM * gs.OBSCURED_FP_SIZE)
        struct.pack_into('<i', data, gs.Il2CppArray.MAX_LENGTH, gs.AttributeType.E_NUM)
        channel, _ = self._flaky_channel(fail_all_once=False)
        batch_read = channel.batch_read

        def with_attributes(requests):
            return [bytes(data) if address == cached_ptr else
                    bytes(block) if address <= self.EP < address + size else raw
                    for (address, size), raw in zip(requests, batch_read(requests))]

        reader._chan = channel
        with patch.object(channel, 'batch_read', side_effect=with_attributes), \
             patch.object(reader, '_apply_cached_data',
                          side_effect=lambda _, info, indices: info.attributes.update({0: 5000.0})):
            snapshot = reader._poll_fast_impl()

        self.assertTrue(snapshot['ok'])
        self.assertEqual(snapshot['enemies'][0].max_hp, 5000.0)
        self.assertTrue(any('实体解析健康' in message and '属性 1' in message for message in messages))
        self.assertFalse(any('缺属性' in message for message in messages))

    def test_transient_failures_are_reread_in_the_same_frame(self):
        reader = self._make_reader()
        reader._fast_tick = 4          # 本帧 tick=5, 触发 List 头读取
        chan, state = self._flaky_channel(fail_all_once=True)
        reader._chan = chan
        snap = reader._poll_fast_impl()
        self.assertTrue(snap['ok'])
        self.assertEqual(snap['msg'], '')
        self.assertEqual(len(snap['enemies']), 1)
        self.assertEqual(snap['enemies'][0].hp, 5000.0)
        self.assertEqual(reader._stale_cnt, 0)
        roster_ids = [enemy.roster_id for enemy in snap['enemies']]

        # 下一帧再来一次整批瞬态失败: 同帧补读成功, 身份与位置不变
        state['fail_all_once'] = True
        reader._fast_tick = 6          # tick=7 稳态帧, 只读敌人簇
        snap2 = reader._poll_fast_impl()
        self.assertTrue(snap2['ok'])
        self.assertEqual(
            [enemy.roster_id for enemy in snap2['enemies']], roster_ids)
        self.assertEqual(snap2['enemies'][0].hp, 5000.0)

    def test_enemy_unreadable_after_retry_is_missing_not_faked(self):
        head = self._list_header()
        arr = struct.pack('<Q', self.EP)
        list_addr, items_addr = self.LIST, self.ITEMS

        class DeadChannel:
            mode = 'srv'

            @staticmethod
            def batch_read(reqs):
                return [
                    head if addr == list_addr else
                    arr if addr == items_addr + gs.Il2CppArray.ITEMS else
                    None
                    for addr, _size in reqs
                ]

        reader = self._make_reader()
        reader._fast_tick = 6          # tick=7 稳态帧, 只读敌人簇
        reader._chan = DeadChannel()
        snap = reader._poll_fast_impl()
        # 补读仍失败 = 本帧确实读不到: 帧有效但该敌人不渲染 (不编造数据)
        self.assertTrue(snap['ok'])
        self.assertEqual(snap['enemies'], [])

    def test_read_enemy_rereads_transient_block_failure(self):
        block = self._enemy_block()
        state = {'fail': True}

        class FlakyChannel:
            @staticmethod
            def batch_read(_reqs):
                if state['fail']:
                    state['fail'] = False
                    return [None]
                return [block]

        class FakeMem:
            @staticmethod
            def is_ptr(_value):
                return False

        reader = EnemyReader(mc=FakeMem())
        reader._chan = FlakyChannel()
        reader._names[self.EP] = ('enemy_x', '敌人X', '')
        info = reader._read_enemy(self.EP, with_runtime=False)
        self.assertTrue(info.alive)
        self.assertEqual(info.hp, 5000.0)


class TcpChannelFrameStatsTests(unittest.TestCase):
    def test_frame_stats_accumulate_batches_and_reset(self):
        channel = TcpChannel(object())
        channel.sock = object()
        channel.mode = 'srv'
        channel.srv_version = TcpChannel.PROTOCOL_VERSION
        channel._batch_srv = lambda reqs: [bytes(size) for _addr, size in reqs]
        channel.batch_read([(0x1000, 8), (0x2000, 12)])
        channel.batch_read([(0x3000, 4)])
        stats = channel.frame_stats()
        self.assertEqual(stats['batches'], 2)
        self.assertEqual(stats['requests'], 3)
        self.assertEqual(stats['requested_bytes'], 24)
        self.assertEqual(stats['returned_bytes'], 24)
        self.assertGreaterEqual(stats['io_ms'], 0.0)
        channel.reset_frame_stats()
        self.assertEqual(channel.frame_stats()['batches'], 0)

    def test_v4_resident_plan_executes_each_frame_and_rebuilds_after_miss(self):
        channel = TcpChannel(object())
        channel.sock = object()
        channel.mode = 'srv'
        channel.srv_version = TcpChannel.PROTOCOL_VERSION
        calls = []
        generation = {'value': 0}

        def execute(operations):
            generation['value'] += 1
            calls.append(('execute', list(operations)))
            return ([struct.pack('<Q', generation['value'] * 100 + addr)
                     for _kind, addr, _size in operations],
                    {'attempts': 1, 'start': 50, 'end': 50,
                     'complete': True})

        def live(requests):
            calls.append(('live', list(requests)))
            return [struct.pack('<Q', generation['value'] * 1000 + addr)
                    for addr, _size in requests]

        channel.execute_frame_plan = execute
        channel.upload_frame_plan = lambda ops: calls.append(
            ('upload', list(ops)))
        channel._batch_read_live = live
        channel._prefetch_plan = [(0x1000, 8), (0x2000, 8)]
        channel._prefetch_ops = [
            ('direct', 0x1000, 8), ('direct', 0x2000, 8)]
        channel._plan_uploaded = True
        channel._capture_topology = False

        self.assertTrue(channel.begin_frame_prefetch())
        first = channel.batch_read([(0x1000, 8), (0x3000, 8)])
        self.assertEqual(struct.unpack('<Q', first[0])[0], 100 + 0x1000)
        self.assertEqual(struct.unpack('<Q', first[1])[0], 1000 + 0x3000)
        channel.end_frame_prefetch()
        self.assertTrue(channel._capture_next_frame)

        self.assertTrue(channel.begin_frame_prefetch())
        second = channel.batch_read([(0x1000, 8), (0x3000, 8)])
        channel.end_frame_prefetch()
        # 新帧重新执行设备计划；拓扑捕获帧结束后只上传一次新计划。
        self.assertEqual(struct.unpack('<Q', second[0])[0], 200 + 0x1000)
        self.assertEqual(calls[-1][0], 'upload')
        self.assertEqual(channel._prefetch_plan,
                         [(0x1000, 8), (0x3000, 8)])

    def test_force_live_guard_bypasses_prefetch_and_is_not_remembered(self):
        channel = TcpChannel(object())
        channel.sock = object()
        channel.mode = 'srv'
        channel.srv_version = TcpChannel.PROTOCOL_VERSION
        channel._prefetch_active = True
        channel._prefetch_values = {(0x1000, 8): b'prefetch'}
        calls = []
        channel._batch_read_live = lambda reqs: (
            calls.append(list(reqs)) or [b'live1234'])

        value = channel.batch_read(
            [(0x1000, 8)], force_live=True, remember=False)
        self.assertEqual(value, [b'live1234'])
        self.assertEqual(calls, [[(0x1000, 8)]])
        self.assertEqual(channel._frame_plan, [])

    def test_v4_frame_plan_tracks_current_pointer_dependencies(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return 0x7000000000 <= value < 0x7100000000

        channel = TcpChannel(FakeMem())
        root = 0x7000001000
        child = 0x7000002000
        root_data = bytearray(0x20)
        struct.pack_into('<Q', root_data, 0x10, child)
        channel._batch_read_live = lambda reqs: [
            bytes(root_data) if addr == root else bytes(size)
            for addr, size in reqs]

        channel.batch_read([(root, 0x20)])
        channel.batch_read([(child + 0x48, 0x18)])
        self.assertEqual(channel._frame_ops[0], ('direct', root, 0x20))
        self.assertEqual(
            channel._frame_ops[1], ('deref', 0, 0x10, 0x48, 0x18))


class BuffSourceNameTests(unittest.TestCase):
    """Buff 来源实体名称解析: 敌人走 _names, 干员/召唤物读 Entity.id。"""

    SRC = 0x7000005000
    IDP = 0x7000006000

    @classmethod
    def _fake_mem(cls, text='char_4235_thumpy'):
        id_blk = bytearray(gs.EntityFields.ID + 8)
        struct.pack_into('<Q', id_blk, gs.EntityFields.ID, cls.IDP)
        str_blk = bytearray(gs.Il2CppString.CHARS + 512 * 2)
        encoded = text.encode('utf-16-le')
        struct.pack_into('<i', str_blk, gs.Il2CppString.LENGTH, len(text))
        str_blk[gs.Il2CppString.CHARS:gs.Il2CppString.CHARS + len(encoded)] = encoded
        src, idp = cls.SRC, cls.IDP

        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and 0x1000 <= value < 0x800000000000

            @staticmethod
            def read(addr, _size, timeout=30):
                if addr == src:
                    return bytes(id_blk)
                if addr == idp:
                    return bytes(str_blk)
                return None

            def channel(self):
                owner = self

                class Channel:
                    @staticmethod
                    def batch_read(reqs):
                        return [owner.read(addr, size) for addr, size in reqs]

                return Channel()

        return FakeMem

    def test_resolves_character_entity_via_char_names(self):
        class CountingMem(self._fake_mem()):
            reads = 0

            def read(self_, addr, _size, timeout=30):
                self_.reads += 1
                return super().read(addr, _size, timeout)

        mc = CountingMem()
        reader = EnemyReader(mc=mc)
        reader._chan = mc.channel()
        reader._db = {}
        reader._char_names = {'char_4235_thumpy': '珊比'}
        names = reader._resolve_buff_source_names([self.SRC])
        self.assertEqual(names[self.SRC], '珊比')
        # 第二次命中地址缓存, 不再读内存
        before = mc.reads
        self.assertEqual(
            reader._resolve_buff_source_names([self.SRC])[self.SRC], '珊比')
        self.assertEqual(mc.reads, before)

    def test_enemy_source_hits_names_without_extra_reads(self):
        class FakeMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value > 0

            @staticmethod
            def read(_addr, _size, timeout=30):
                raise AssertionError('敌人来源命中 _names, 不应再读内存')

        reader = EnemyReader(mc=FakeMem())
        reader._names[self.SRC] = ('enemy_x', '敌人X', '')
        self.assertEqual(
            reader._resolve_buff_source_names([self.SRC])[self.SRC], '敌人X')

    def test_unknown_entity_falls_back_to_id_text(self):
        mc = self._fake_mem('enemy_9999_unknown')()
        reader = EnemyReader(mc=mc)
        reader._chan = mc.channel()
        reader._db = {}
        reader._char_names = {}
        names = reader._resolve_buff_source_names([self.SRC])
        self.assertEqual(names[self.SRC], 'enemy_9999_unknown')

    def test_read_strings_retries_failed_read_once(self):
        text = 'conveyor_speed'
        str_blk = bytearray(gs.Il2CppString.CHARS + 512 * 2)
        encoded = text.encode('utf-16-le')
        struct.pack_into('<i', str_blk, gs.Il2CppString.LENGTH, len(text))
        str_blk[gs.Il2CppString.CHARS:gs.Il2CppString.CHARS + len(encoded)] = encoded
        state = {'fail': True}
        idp = self.IDP

        class FlakyMem:
            @staticmethod
            def is_ptr(value):
                return isinstance(value, int) and value > 0

            @staticmethod
            def read(addr, _size, timeout=30):
                if addr != idp:
                    return None
                if state['fail']:
                    state['fail'] = False
                    return None
                return bytes(str_blk)

            def channel(self):
                owner = self

                class Channel:
                    @staticmethod
                    def batch_read(reqs):
                        return [owner.read(addr, size) for addr, size in reqs]

                return Channel()

        mc = FlakyMem()
        reader = EnemyReader(mc=mc)
        reader._chan = mc.channel()
        out = reader._read_strings([self.IDP])
        self.assertEqual(out[self.IDP], 'conveyor_speed')


if __name__ == '__main__':
    unittest.main()
