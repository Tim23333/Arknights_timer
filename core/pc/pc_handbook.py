"""PC handbook locator with the shared checked dictionary decoder."""

from core.emulator.enemy_health.enemy_handbook import EnemyHandbook
from core.emulator.stage_global_state.memory import ReadFailure


class PcHandbook(EnemyHandbook):
    def __init__(self, memory, typed, type_slot):
        super().__init__(memory)
        self.typed = typed
        self.type_slot = type_slot

    def _batch(self, requests):
        return self.mc.batch_read(requests)

    def _types(self, objects):
        return {address: self.mc.read_klass_name(address) for address in objects}

    def codes(self):
        m = self.mc
        klass = m.pointer(self.type_slot)
        if self.typed.class_identity(klass) != ('EnemyHandBookDB', 'Torappu'):
            raise ReadFailure('binding_invalid')
        table_base = m.pointer(klass + 0x58)
        singleton = m.pointer(table_base + 0x58)
        if self.typed.class_identity(singleton) != ('SingletonAbstractTable`1', 'Torappu.DB'):
            raise ReadFailure('binding_invalid')
        slot = m.pointer(singleton + 0xB8)
        table = m.pointer(slot)
        if not table or m.pointer(table) != klass:
            raise ReadFailure('binding_invalid')
        # PC il2cpp.h lays out ConstTable<EnemyHandBookDataGroup,...>.m_data
        # after the AbstractTable fields and the aligned initialized byte.
        group = m.pointer(table + 0x50)
        signature = self._header(group)
        if signature is None:
            raise ReadFailure('binding_invalid')
        key = (table, group, signature)
        if key != self._signature:
            codes = self._read_codes(group, signature)
            if codes is None:
                raise ReadFailure('inconsistent_capture')
            self._signature, self._codes = key, codes
        if m.pointer(slot) != table or m.pointer(table + 0x50) != group:
            raise ReadFailure('inconsistent_capture')
        return self._codes
