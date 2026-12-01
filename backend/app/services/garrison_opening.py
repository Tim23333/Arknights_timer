"""Read the guest's registered multiplayer service and controller during loading."""
from struct import unpack_from

_SERVER = 'Torappu.UI.AutoChess.Server'
_SERVICE_BASE = 'Torappu.SocketNetwork.SvrCom'


def _ptr(raw: bytes | None, offset: int = 0) -> int:
    return unpack_from('<Q', raw, offset)[0] if raw else 0


class OpeningRoots:
    def __init__(self, discovery, battle_class: int):
        self.discovery = discovery
        self.battle_class = battle_class
        battle_base = self._parent(battle_class, ('SingletonMonoBehaviour`1', 'Torappu'))
        self.battle_slot = self._slot(battle_base)
        self.service_class = None
        self.service_slot = None
        self._offsets = {}
        self._last_reloaded_root = None
        self._last_reloaded_scene = None
        self.scene_address: int | None = None

    def attach_service(self, service_class: int) -> None:
        service_base = self._parent(service_class, ('ServiceBase`2', _SERVICE_BASE))
        service_core = self._parent(service_base, ('ServiceCoreBase`1', _SERVICE_BASE))
        self.service_slot = self._slot(service_core)
        self.service_class = service_class

    def _parent(self, klass: int, expected: tuple[str, str]) -> int:
        raw, = self.discovery.read([(klass + 0x58, 8)])
        parent = _ptr(raw)
        if self.discovery.describe(parent)[:2] != expected:
            raise ValueError('garrison opening singleton parent changed')
        return parent

    def _slot(self, klass: int) -> int:
        raw, = self.discovery.read([(klass + 0xB8, 8)])
        address = _ptr(raw)
        if not self.discovery.memory.is_ptr(address):
            raise ValueError('garrison opening singleton slot unavailable')
        return address

    def _read(self, address: int, size: int, witnesses: list) -> bytes | None:
        if not 0x10000 <= address < (1 << 63):
            return None
        request = (address, size)
        raw, = self.discovery.read([request])
        if raw is not None:
            witnesses.append((request, raw))
        return raw

    def _owner(self, address: int, name: str, field: str, witnesses: list) -> int:
        class_raw = self._read(address, 8, witnesses)
        klass = _ptr(class_raw)
        if not klass:
            return 0
        concrete, namespace, fields = self.discovery.describe(klass)
        if (concrete, namespace) != (name, _SERVER):
            return 0
        key = klass, field
        if key not in self._offsets:
            offset, = self.discovery.fields(klass, fields, (field,), limit=30)
            self._offsets[key] = offset
        offset = self._offsets[key]
        raw = self._read(address, offset + 8, witnesses)
        return _ptr(raw, offset) if _ptr(raw) == klass else 0

    def _phase(self, root: bytes, layout: tuple, witnesses: list) -> int:
        scene = _ptr(root, layout[5])
        for name in ('AutoChessBattleSceneData', 'AutoChessBattleSceneStateData', 'SceneStateData'):
            raw, offsets = self.discovery.object(scene, name)
            witnesses.append(((scene, len(raw)), raw))
            if name == 'SceneStateData':
                return unpack_from('<i', raw, offsets[1])[0]
            scene = _ptr(raw, offsets[1])
        raise ValueError('garrison opening phase unavailable')

    def sample(self) -> tuple[int, int, bool, tuple, int | None]:
        """Return direct addresses only for the current verified multiplayer scene."""
        self.scene_address = None
        d = self.discovery
        if self.service_slot is None:
            battle, = d.read([(self.battle_slot, 8)])
            return _ptr(battle), 0, False, (), None
        requests = [(self.battle_slot, 8), (self.service_slot, 8)]
        roots = d.read(requests)
        battle, service = map(_ptr, roots)
        if not service:
            return 0, 0, False, (), None
        witnesses = list(zip(requests, roots, strict=True))
        try:
            if _ptr(self._read(service, 8, witnesses)) != self.service_class:
                return 0, 0, False, (), None
            mode = self._owner(service, 'AutoChessService', 'm_mode', witnesses)
            server = self._owner(mode, 'AutoChessServiceMode', 'm_battleSvr', witnesses)
            root = self._owner(server, 'AutoChessBattleServer', '<battleInfo>k__BackingField', witnesses)
            if not root:
                return 0, 0, False, (), None
            if not d.memory.is_ptr(root):
                # A new scene can allocate fresh regions after our initial maps read.
                if root != self._last_reloaded_root:
                    self._last_reloaded_root = root
                    d.memory.reload_maps()
            raw, layout = d.object(root, 'AutoChessServiceBattleInfo')
            if raw[layout[1]] != 1:
                return 0, 0, False, (), None
            scene = _ptr(raw, layout[5])
            if scene and not d.memory.is_ptr(scene) and scene != self._last_reloaded_scene:
                self._last_reloaded_scene = scene
                d.memory.reload_maps()
            if not d.memory.is_ptr(scene):
                return 0, 0, False, (), None
            witnesses.append(((root, len(raw)), raw))
            phase = self._phase(raw, layout, witnesses)
            checked = tuple(witnesses)
            if not self.verify(checked):
                return 0, 0, False, (), None
            self.scene_address = scene
            return battle, root, True, checked, phase
        except ValueError:
            return 0, 0, False, (), None

    def verify(self, witnesses: tuple) -> bool:
        requests, values = zip(*witnesses, strict=True)
        return tuple(self.discovery.read(requests)) == values
