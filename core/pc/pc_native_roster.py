"""FFI for the native read-only enemy roster transaction."""

import ctypes as c
from ctypes import wintypes
from functools import lru_cache

from .pc_memory import native_library


_CAPACITY = 256
_NONE = (1 << 32) - 1
_MASK = {'hp': 1, 'es': 2, 'pos': 4, 'life': 8, 'max_hp': 16}


class RosterPlan(c.Structure):
    _fields_ = [(name, c.c_uint64) for name in (
        'type_slot', 'singleton', 'klass', 'clock', 'instance', 'level', 'level_klass', 'level_text',
    )] + [(name, c.c_uint32) for name in (
        'level_length', 'level_offset', 'level_string_offset', 'state_offset', 'speed_offset',
        'manager_offset', 'enemy_list_offset', 'id_offset', 'respawn_offset', 'hp_offset', 'es_offset',
        'position_offset', 'life_offset', 'attributes_offset', 'cached_attributes_offset',
    )]


class RosterClock(c.Structure):
    _fields_ = [('frame', c.c_uint32), ('state', c.c_int32), ('speed', c.c_int32), ('log_time', c.c_float),
                ('fixed_time', c.c_int64), ('count', c.c_size_t), ('calls', c.c_size_t),
                ('started_frame', c.c_uint32)]


class RosterRow(c.Structure):
    _fields_ = [('address', c.c_uint64), ('uid', c.c_uint32), ('respawns', c.c_int32),
                ('hp', c.c_int64), ('es', c.c_int64), ('max_hp', c.c_double),
                ('x', c.c_float), ('y', c.c_float), ('finish', c.c_int32),
                ('fields', c.c_uint32), ('name_length', c.c_uint32), ('name', c.c_uint16 * _CAPACITY)]


@lru_cache(maxsize=1)
def _native_roster_function():
    function = getattr(native_library(), 'pc_read_enemy_roster_v2', None)
    if function is not None:
        function.argtypes = (wintypes.HANDLE, c.POINTER(RosterPlan), c.c_char_p, c.c_int64,
                             c.POINTER(RosterClock), c.POINTER(RosterRow), c.c_size_t)
        function.restype = c.c_int32
    return function


class NativeEnemyRoster:
    def __init__(self, memory, profile):
        self._memory = memory
        self._profile = profile
        self._function = _native_roster_function()
        self._plan_key = None
        self._enabled = False
        self._plan = None
        self._text = None
        self._clock = RosterClock()
        self._rows = (RosterRow * _CAPACITY)()

    def configure(self, key, binding, requests, pointers, text, policy):
        version = key, binding, pointers, text
        if version == self._plan_key:
            return self._enabled
        self._enabled = any(name.startswith('enemy.') for name in policy.collected_ids)
        self._plan_key = version
        if not self._enabled:
            return False
        classes = self._profile['classes']

        def offset(structure, name):
            raw = classes[structure][name]
            return int(raw, 0) if isinstance(raw, str) else raw

        def field(name, policy_id):
            return offset('EntityFields', name) if policy.enabled(policy_id) else _NONE

        klass, clock, singleton = binding
        identity, _generation = key
        instance, level, _ = identity
        self._text = text[4:]
        life = offset('EntityFields', 'FINISH_REASON') if any(policy.enabled('enemy.' + name) for name in
            ('life_status', 'finish_reason', 'end_reason', 'end_frame')) else _NONE
        self._plan = RosterPlan(requests[0][0], singleton, klass, clock + 0x14, instance, level,
            int.from_bytes(pointers[2], 'little'), int.from_bytes(pointers[3], 'little'), len(self._text),
            offset('BattleControllerFields', 'LEVEL_DATA'), offset('LevelDataFields', 'LEVEL_ID'),
            offset('BattleControllerFields', 'M_STATE'),
            offset('BattleControllerFields', 'M_SPEED_LEVEL') if policy.enabled('battle.speedLevel') else _NONE,
            offset('BattleControllerFields', 'UNIT_MANAGER'), offset('UnitManagerFields', 'ENEMIES'),
            offset('EntityFields', 'ID'), offset('EntityFields', 'M_RESPAWN_CNT'),
            field('M_HP', 'enemy.hp'), field('M_ES', 'enemy.es'),
            offset('EnemyFields', 'M_POS_IN_LAST_FRAME') if policy.enabled('enemy.pos') else _NONE,
            life, field('M_ATTRIBUTES', 'enemy.attr_0'), offset('AttributesFields', 'M_CACHED_DATA'))
        return True

    def capture(self, last_frame):
        if self._function is None:
            return None
        with self._memory._active_handle() as handle:
            status = self._function(handle, c.byref(self._plan), self._text,
                last_frame, c.byref(self._clock), self._rows, len(self._rows))
        rows = self._rows[:self._clock.count] if status == 0 else ()
        return status, self._clock, rows


def project_enemy_rows(rows, policy, id_key, names):
    from .pc_domains import _enemy_row_id

    named = policy.enabled('enemy.name')
    result = []
    for row in rows:
        raw = bytes(row.name)[:row.name_length * 2]
        cid = raw.decode('utf-16-le')
        values = {'id': _enemy_row_id(id_key, row.address, cid, row.uid, row.respawns), 'enemyId': cid}
        fields = {'eid'}
        if named:
            values['name'] = (names.get(cid) or {}).get('name') or cid
            fields.add('name')
        if row.fields & _MASK['hp']:
            values['hp'] = row.hp / 2**32
            fields.add('hp')
        if row.fields & _MASK['es']:
            values['elementShield'] = row.es / 2**32
            fields.add('es')
        if row.fields & _MASK['pos']:
            values['position'] = {'x': row.x, 'y': row.y}
            fields.add('pos')
        if row.fields & _MASK['life']:
            values.update(lifecycle='active', finishReason=row.finish,
                          alive=row.finish == 0 and ('hp' not in values or values['hp'] > 0))
            fields.update(('life_status', 'finish_reason'))
        if row.fields & _MASK['max_hp']:
            values['attributes'] = {0: row.max_hp}
            if 'hp' in fields:
                values['maxHp'] = row.max_hp
            fields.add('attr_0')
        if values.get('alive') is not False:
            result.append((values, fields))
    return result
