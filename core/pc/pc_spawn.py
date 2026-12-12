"""Show confirmed scheduler entries and explicitly conditional future actions."""

import math

from core.emulator.enemy_health.enemy_db import load_enemy_db
from core.emulator.stage_global_state.memory import ReadFailure


class PcSpawnPlan:
    def __init__(self, memory, fields):
        self.memory = memory
        self.fields = fields
        self.reset()

    def reset(self):
        self._ids = {}
        self._next_id = 0

    def read(self, scheduler, clock, waves, policy, *, wave_reader=None, names=None):
        m = self.memory
        fields = self.fields('SchedulerFields', scheduler, M_ACTION_QUEUE='u64', M_FRAGMENT_START_TIME='i64')
        origin_q32, queue = fields['M_FRAGMENT_START_TIME'], fields['M_ACTION_QUEUE']
        origin = origin_q32 / 2**32
        records = []
        if 0 <= origin <= clock.game_time:
            occurrence = {}
            for index, (action, offset) in enumerate(m.list_records(queue, '<Qf4x', 8192)):
                if not math.isfinite(offset) or not -3600 <= offset <= 86400:
                    raise ReadFailure('invalid_spawn_offset')
                if origin + offset <= clock.game_time:
                    continue
                m.expect(action, 'ActionData')
                spec = self.fields('SpawnActionFields', action, ACTION_TYPE='i32', KEY='u64', ROUTE_INDEX='i32')
                if spec['ACTION_TYPE'] != 0:
                    continue
                enemy_id = m.read_ustring(spec['KEY'])
                if not enemy_id:
                    raise ReadFailure('spawn_identity_missing')
                counter = occurrence.get((action, offset), 0)
                occurrence[action, offset] = counter + 1
                records.append(((origin_q32, action, offset, counter), enemy_id, origin + offset - clock.game_time,
                                '按当前调度计时生成实体', 'timed', 'scheduler',
                                {'route_index': spec['ROUTE_INDEX'], 'queue_index': index}))
        if fields != self.fields('SchedulerFields', scheduler, M_ACTION_QUEUE='u64', M_FRAGMENT_START_TIME='i64'):
            raise ReadFailure('inconsistent_capture')

        try:
            extra = []
            configured = self._configured(scheduler, clock, waves, wave_reader)
            for wave, branch, actions in configured:
                self._append_configured(extra, wave, branch, actions, 8192 - len(records))
            records.extend(extra)
        except (ReadFailure, ValueError):
            # A configuration failure does not invalidate the confirmed queue.
            pass

        rows, ids = [], {}
        names_on = policy.enabled('enemy.name')
        enemy_names = (load_enemy_db() if names is None else names) if records and names_on else {}
        for token, enemy, eta, condition, kind, source, context in records:
            row_id = self._ids.get(token)
            if row_id is None:
                self._next_id += 1
                row_id = f'pc-spawn-{self._next_id}'
            ids[token] = row_id
            values = {'id': row_id, 'enemyId': enemy, 'lifecycle': 'pending', 'alive': False,
                      'planned': True, 'spawnEta': eta, 'spawnCondition': condition,
                      'spawnKind': kind, 'spawnSource': source, 'spawnContext': context}
            usable = {'eid', 'life_status', 'spawn_wait'}
            if names_on:
                values['name'] = (enemy_names.get(enemy) or {}).get('name') or enemy
                usable.add('name')
            rows.append((values, usable))
        return rows, ids

    def _configured(self, scheduler, clock, waves, reader):
        upcoming = (waves.get('nextWave') or {}).get('next')
        if reader is None or 'currentWave' not in waves:
            if upcoming:
                yield upcoming['index'], None, waves.get('nextWaveEnemies') or ()
            return
        m = self.memory
        slot = self.fields('SchedulerFields', scheduler, M_WAVES='u64')['M_WAVES']
        configured_waves = m.reference_array(slot, 'WaveData[]', 1024)
        current = waves['currentWave']['index']
        if not 0 <= current < len(configured_waves) or len(configured_waves) != waves['currentWave']['totalConfigured']:
            raise ReadFailure('binding_invalid')
        gate = waves.get('waveGate') or {}
        if gate.get('kind') in ('pre_delay', 'spawning'):
            start = gate.get('fragmentIndex')
            if gate['kind'] == 'pre_delay' or isinstance(start, int):
                yield current, None, reader._next_enemies(configured_waves[current], 0 if start is None else start + 1)
        for index in range(current + 1, len(configured_waves)):
            if upcoming and index == upcoming['index'] and waves.get('nextWaveEnemies') is not None:
                actions = waves['nextWaveEnemies']
            else:
                m.expect(configured_waves[index], 'WaveData')
                actions = reader._next_enemies(configured_waves[index])
            yield index, None, actions
        if slot != self.fields('SchedulerFields', scheduler, M_WAVES='u64')['M_WAVES']:
            raise ReadFailure('inconsistent_capture')

        level = clock.identity[1]
        table = self.fields('LevelDataFields', level, BRANCHES='u64')['BRANCHES']
        for branch_id, branch in m.list_records(table, '<QQ', 1024, expected='ListDict`2'):
            key = m.read_ustring(branch_id)
            m.expect(branch, 'BranchData')
            phases = m.reference_array(m.pointer(branch + 0x10), 'PhaseData[]', 4096)
            for index, phase in enumerate(phases):
                yield -1, key, reader.configured_fragment(phase, index, 'PhaseData')
        if table != self.fields('LevelDataFields', level, BRANCHES='u64')['BRANCHES']:
            raise ReadFailure('inconsistent_capture')

    @staticmethod
    def _append_configured(records, wave, branch, actions, limit):
        for action in actions:
            enemy_id, count = action['enemyId'], action['count']
            if not enemy_id or not 0 <= count <= limit - len(records):
                raise ReadFailure('invalid_spawn_plan')
            fragment, index = action['fragmentIndex'], action['actionIndex']
            conditional = branch is not None or action['selection'] == 'conditional'
            condition = (f'分支「{branch}」触发时生成' if branch is not None else
                         '等待隐藏条件或随机选择' if conditional else f'等待第 {wave + 1} 波第 {fragment + 1} 段调度')
            for spawn in range(count):
                records.append((('wave', wave, branch, fragment, index, spawn), enemy_id, None, condition,
                    'conditional' if conditional else 'scheduled', branch or 'level_wave',
                    {'wave_index': wave, 'fragment_index': fragment, 'action_index': index,
                     'spawn_index': spawn, 'route_index': action['routeIndex']}))

    def accept(self, ids):
        self._ids = ids
