"""Bind the seat-scoped native enemy transaction to the existing PC reader."""
import ctypes as c
from ctypes import wintypes
from functools import lru_cache

from .pc_battle import InconsistentPcFrame
from .pc_domains import PcReadError
from .pc_garrison_enemies import _STATS
from .pc_memory import native_library


_CAPACITY = 384
_POSITION = 1 << len(_STATS)
_ERRORS = {
    1: 'binding_invalid',
    3: 'unit_list_changed',
    4: 'unit_kind_unverified',
    5: 'unit_identity_changed',
    6: 'garrison_enemy_roster_overflow',
    7: 'garrison_enemy_header_unavailable',
    8: 'garrison_enemy_area_unavailable',
    9: 'garrison_enemy_identity_invalid',
    10: 'read_failed',
    11: 'garrison_identifier_invalid',
    12: 'garrison_enemy_sample_changed',
    13: 'object_identity_mismatch',
    14: 'invalid_unit_count',
}
_OFFSETS = (
    ('BattleControllerFields', 'LEVEL_DATA'),
    ('BattleControllerFields', 'UNIT_MANAGER'),
    ('UnitManagerFields', 'ENEMIES'),
    ('EnemyFields', 'M_CURRENT_TILE'),
    ('EntityFields', 'ID'),
    ('EntityFields', 'M_HP'),
    ('EntityFields', 'M_ATTRIBUTES'),
    ('EntityFields', 'FINISH_REASON'),
    ('EnemyFields', 'M_POS_IN_LAST_FRAME'),
    ('AttributesFields', 'M_CACHED_DATA'),
    ('AttributesFields', 'M_DIRTY_MASK'),
)


class _Plan(c.Structure):
    _fields_ = [(key, c.c_uint64) for key in ('instance', 'type_slot', 'singleton', 'klass', 'clock', 'level')]
    _fields_ += [('frame', c.c_uint32)] + [(name.lower(), c.c_uint32) for _, name in _OFFSETS]


class _Tile(c.Structure):
    _fields_ = [('address', c.c_uint64), ('local', c.c_uint32)]


class _Row(c.Structure):
    _fields_ = [('uid', c.c_uint32), ('fields', c.c_uint32), ('hp', c.c_int64),
                ('stats', c.c_double * len(_STATS)), ('x', c.c_float), ('y', c.c_float),
                ('id_length', c.c_uint32), ('enemy_id', c.c_ubyte * 160)]


class _Metrics(c.Structure):
    _fields_ = [('count', c.c_size_t), ('calls', c.c_size_t)]


@lru_cache(maxsize=1)
def _function():
    function = getattr(native_library(), 'pc_read_garrison_enemies_v1', None)
    if function is not None:
        function.argtypes = (wintypes.HANDLE, c.POINTER(_Plan), c.POINTER(_Tile), c.c_size_t,
                             c.POINTER(_Metrics), c.POINTER(_Row), c.c_size_t)
        function.restype = c.c_int32
    return function


def capture_self_enemies(reader, domain, identity, frame, tiles):
    """Return None only when this reader has no native transaction available."""
    counted = getattr(reader, '_memory', None)
    process = getattr(counted, 'source', None)
    binding = getattr(reader, '_class_binding', None)
    if not getattr(process, 'native_batches', False) or binding is None:
        return None
    function = _function()
    if function is None:
        return None
    controller, level, _ = identity
    klass, clock, singleton = binding
    plan = _Plan(controller, reader._type_slot, singleton, klass, clock + 0x14, level, frame,
                 *(domain._offset(structure, field) for structure, field in _OFFSETS))
    ownership = (_Tile * len(tiles))(*(_Tile(address, local) for address, local in tiles.items()))
    rows = (_Row * _CAPACITY)()
    metrics = _Metrics()
    with process._active_handle() as handle:
        status = function(handle, c.byref(plan), ownership, len(ownership), c.byref(metrics), rows, len(rows))
    counted.calls += metrics.calls
    if status == 2:
        raise InconsistentPcFrame('卫戍自战敌人采样期间战斗对象或逻辑帧已切换')
    if status != 0:
        raise PcReadError(_ERRORS.get(status, 'read_failed'))
    return [_row(row) for row in rows[:metrics.count]]


def _row(row):
    enemy_id = bytes(row.enemy_id)[:row.id_length].decode('ascii')
    position = {'x': row.x, 'y': row.y} if row.fields & _POSITION else None
    item = dict(enemyId=enemy_id, hp=row.hp / 2**32, id=str(row.uid), position=position)
    item.update((key, row.stats[index]) for index, key in enumerate(_STATS) if row.fields & (1 << index))
    return item
