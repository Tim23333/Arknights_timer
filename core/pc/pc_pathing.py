"""Run the shared enemy path decoder on a verified Windows pointer walk."""

import struct

from core.emulator.enemy_health import game_structs as layouts
from core.emulator.enemy_health.enemy_reader import EnemyReader


PATH_FIELDS = {
    'intentEnd': 'intent_end', 'route': 'current_route', 'nextWaypoint': 'next_waypoint',
    'nextCheckpoint': 'next_checkpoint', 'checkpointCountdown': 'checkpoint_countdown',
}

_COMPATIBLE_FIELDS = {
    'LevelDataFields': ('ROUTES', 'EXTRA_ROUTES'),
    'EnemyFields': ('M_CURSOR', 'M_CACHED_ROUTE', 'M_CACHED_CURSOR_INDEX', 'M_TRACE_TARGET_CURSOR', 'ROUTE_END_POS'),
    'BasicCursorFields': ('M_ROUTE', 'M_CURSOR', 'M_CHECKPOINTS', 'SNAPSHOT'),
    'DirectionCursorFields': ('M_NEXT_GRID', 'READ_SIZE'),
    'RouteFields': ('M_DATA', 'READ_SIZE'),
    'RouteDataFields': ('START_POSITION', 'END_POSITION', 'CHECKPOINTS', 'READ_SIZE'),
    'RouteCheckpointFields': ('TYPE', 'TIME', 'POSITION', 'READ_SIZE'),
    'SchedulerSnapshotFields': ('WAVE_START_TIME', 'FRAGMENT_START_TIME'),
    'RuntimeCheckpointFields': ('DATA', 'READ_SIZE'),
    'WaitForSecondsCheckpointFields': ('M_TIME',),
}


def _compatible(profile):
    classes = profile['classes']
    return all(int(classes[structure][field], 0) == getattr(getattr(layouts, structure), field)
               for structure, fields in _COMPATIBLE_FIELDS.items() for field in fields)


class PcPathReader:
    def __init__(self, memory, profile):
        self.memory = memory
        self._compatible = _compatible(profile)
        self._decoder = EnemyReader(mc=memory)
        self._level = None

    def _configured_routes(self, level):
        if self._level == level:
            return
        self._level = level
        decoder = self._decoder
        decoder._route_by_data = {}
        main_count = 0
        for kind, offset in (('main', layouts.LevelDataFields.ROUTES),
                             ('extra', layouts.LevelDataFields.EXTRA_ROUTES)):
            slot = self.memory.read(level + offset, 8)
            if not slot:
                continue
            array = struct.unpack('<Q', slot)[0]
            if self.memory.read_klass_name(array) != 'RouteData[]':
                continue
            header = self.memory.read(array + 0x18, 8)
            count = struct.unpack('<Q', header)[0] if header else 0
            if not 0 < count <= 4096:
                continue
            pointers = self.memory.read(array + 0x20, count * 8)
            if not pointers:
                continue
            for index, route in enumerate(struct.unpack(f'<{count}Q', pointers)):
                raw = self.memory.read(route + layouts.RouteDataFields.START_POSITION, 16)
                if self.memory.read_klass_name(route) == 'RouteData' and raw:
                    values = struct.unpack('<4i', raw)
                    decoder._route_by_data[route] = {'kind': kind, 'index': index, 'ordinal': index + 1,
                        'global_index': index + (main_count if kind == 'extra' else 0),
                        'route_data_ptr': route, 'start': values[:2], 'end': values[2:]}
            if kind == 'main':
                main_count = count

    def capture(self, address, clock, static_fields, policy):
        return self.capture_many([address], clock, static_fields, policy).get(address)

    def capture_many(self, addresses, clock, static_fields, policy):
        if not self._compatible:
            return {}
        delta_data = self.memory.read(static_fields + 0x48, 8)
        if delta_data is None:
            return {}
        delta = struct.unpack('<q', delta_data)[0] / 2**32
        if not 0.000001 <= delta <= 1.0:
            return {}
        self._configured_routes(clock.identity[1])
        decoder = self._decoder
        decoder.set_capture_policy(policy)
        paths = {}
        for start in range(0, len(addresses), 128):
            first_ops, verification_ops = [], []
            layouts = {address: decoder._append_path_chain(first_ops, address)
                       for address in addresses[start:start + 128]}
            for address in layouts:
                decoder._append_path_chain(verification_ops, address)
            results = self._execute(first_ops) + self._execute(verification_ops)
            for address, first in layouts.items():
                second = {name: index + len(first_ops) for name, index in first.items()}
                try:
                    paths[address] = decoder._decode_path_record(results, first, second, clock.frame, clock.game_time, delta)
                except (ValueError, TypeError, IndexError, struct.error):
                    continue
        return paths

    def _execute(self, operations):
        native = getattr(getattr(self.memory, 'memory', None), 'execute_native_chain', None)
        values = native(operations) if native is not None else None
        if values is not None:
            return values
        results = []
        for kind, *arguments in operations:
            if kind == 'direct':
                results.append(self.memory.read(*arguments))
                continue
            reference, ptr_offset, *remaining = arguments
            source = results[reference]
            if source is None:
                results.append(None)
                continue
            pointer = struct.unpack_from('<Q', source, ptr_offset)[0]
            if not self.memory.is_ptr(pointer):
                results.append(None)
                continue
            if kind == 'deref':
                addend, size = remaining
                results.append(self.memory.read(pointer + addend, size))
            elif kind == 'array_ptr':
                index = struct.unpack_from('<i', source, remaining[0])[0]
                count = self.memory.read(pointer + 0x18, 8)
                size = struct.unpack('<Q', count)[0] if count is not None else 0
                item = self.memory.read(pointer + 0x20 + index * 8, 8) if 0 <= index < size <= 4096 else None
                results.append(item)
            else:
                raise ValueError(f'unsupported path operand: {kind}')
        return results
