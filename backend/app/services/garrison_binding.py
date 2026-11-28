"""Discover process-local IL2CPP layouts for the separate garrison reader."""
from collections import defaultdict
from struct import unpack_from, pack

from tools.game_data import load_offsets
from .garrison_opening import OpeningRoots

SCENE_LAYOUT = {
    "AutoChessServiceBattleInfo": ("started", "stageId", "sceneId", "modeId", "battleSceneData"),
    "AutoChessBattleSceneData": ("sceneStateData", "prepareStateData", "sceneGameData",
                                "playerStaticData", "playerRunTimeData", "roundEnemyData"),
    "AutoChessBattleSceneStateData": ("data",),
    "AutoChessBattleScenePrepareStateData": ("data",),
    "SceneStateData": ("state", "round", "obIndex"),
    "PrepareStateData": ("shopData",),
    "ShopData": ("chessGoods", "refreshSeq", "level", "currentCoin", "refreshPrice", "freeRefreshCnt",
                 "goodsType", "specialRefresh"),
    "ChessGoods": ("chessId", "slotId", "price", "isFrozen"),
}
ROOT_TYPE = next(iter(SCENE_LAYOUT))
CONTEXT_LAYOUT = {
    "AutoChessSceneGameData": ("data",),
    "SceneGameData": ("selfIndex",),
    "AutoChessScenePlayerStaticData": ("data",),
    "ScenePlayerStaticData": ("data",),
    "StaticScenePlayerData": ("index", "playerCard", "bandId"),
    "PlayerCard": ("nickName",),
    "AutoChessBattleScenePlayerRunTimeData": ("data",),
    "ScenePlayerRunTimeData": ("data",),
    "RunTimeScenePlayerData": ("index", "playerStatus", "playerBattleData"),
    "RunTimeScenePlayerStatus": ("index", "hp", "gameState", "connectStateType"),
    "AutoChessBattleSceneRoundEnemyData": ("data",),
    "SceneRoundEnemyData": ("roundEnemies",),
    "RoundEnemy": ("enemyType", "enemyKey", "actionIndex", "count", "round"),
    "PlayerBattleData": ("charChesses", "chessPositionInfos"),
    "CharChess": ("instId", "chessId"),
    "ChessPositionInfo": ("instId", "position", "chessType", "direction"),
}
LINEUP_LAYOUT_TYPES = ("RunTimeScenePlayerData", "RunTimeScenePlayerStatus",
                       "PlayerBattleData", "CharChess", "ChessPositionInfo")
CHESS_FIELDS = {
    'AutoChessGameManager': ('dataCenter', 'mapAreaManager'),
    'AutoChessDataCenter': ('battleData',),
    'AutoChessBattleDataModel': ('chessMapInfo',),
    'ChessMapInfo': ('chessInstMap',),
    'ChessInst': ('instId', 'chessId', 'pos', 'chessType', 'playerIndex',
                  'chessSquad', 'character', 'dir'),
    'ChessSquad': ('inst', 'type'),
    'CharacterInst': ('inst',),
}
REPORT_FIELDS = {
    'HelpBattleData': ('escapedEnemyInfos',),
    'EscapedEnemyInfo': ('uidIndex', 'isToken', 'killedByPlayer'),
    'BossBattleData': ('bossHp',),
    'AutoChessBattleStatusDataModel': ('<bossDamageList>k__BackingField',),
    'AutoChessBossDamageDataItemModel': ('uidIndex', 'chessId', 'damage'),
    'RunTimeScenePlayerStatus': ('index', 'bossDamage'),
}
CHUNK = 32 * 1024 * 1024


def ptr(raw, offset=0):
    return unpack_from("<Q", raw, offset)[0] if raw else 0


def cstring(raw):
    return raw.split(b"\0", 1)[0].decode("ascii", errors="replace") if raw else ""


class BindingDiscovery:
    def __init__(self, memory, cancelled):
        self.memory = memory
        self.channel = memory.channel()
        self.cancelled = cancelled
        self.class_cache = {}
        self.opening = None
        self.opening_loading = False
        self._opening_pair = None
        self._opening_service_attempt = None
        self._classes = None

    def read(self, requests):
        reads = list(requests)
        result = []
        for start in range(0, len(reads), 128):
            if self.cancelled():
                raise InterruptedError("garrison discovery stopped")
            result.extend(self.channel.batch_read(reads[start:start + 128], remember=False))
        return result

    def scan(self, regions, needles):
        hits = defaultdict(list)
        if not needles:
            return hits
        for start, end in regions:
            for address in range(start, end, CHUNK):
                if self.cancelled():
                    raise InterruptedError("garrison discovery stopped")
                for needle, values in self.channel.scan(address, min(CHUNK, end - address), needles).items():
                    if len(hits[needle]) + len(values) > 4096:
                        raise ValueError("garrison discovery match budget")
                    hits[needle].extend(values)
        return hits

    @staticmethod
    def managed_heap(region, minimum=0x10000):
        start, end, perms, name = region
        return (start >= 0x10000000000 and end - start >= minimum and perms == "rw-p"
                and (not name or name.startswith("[anon:Mem_") or name == "[anon:.bss]"))

    def describe(self, klass):
        if klass in self.class_cache:
            return self.class_cache[klass]
        raw, = self.read([(klass, 0x90)])
        if not raw or ptr(raw, 0x78) != klass:
            raise ValueError("invalid garrison class metadata")
        name, namespace = map(cstring, self.read([(ptr(raw, 0x10), 64), (ptr(raw, 0x18), 72)]))
        result = (name, namespace, ptr(raw, 0x80))
        self.class_cache[klass] = result
        return result

    def fields(self, klass, fields, required, *, limit=15, maximum=0x200):
        descriptors, = self.read([(fields, limit * 0x20)])
        if not descriptors:
            raise ValueError("missing garrison field descriptors")
        addresses, offsets = [], []
        for pos in range(0, len(descriptors), 0x20):
            if ptr(descriptors, pos + 0x10) != klass:
                break
            addresses.append((ptr(descriptors, pos), 64))
            offsets.append(unpack_from("<i", descriptors, pos + 0x18)[0])
        found = dict(zip(map(cstring, self.read(addresses)), offsets))
        if any(not 0x10 <= found.get(key, -1) < maximum for key in required):
            raise ValueError("garrison field metadata changed")
        return tuple(found[key] for key in required)

    def root_classes(self, wanted):
        needles = {name.encode("ascii") + b"\0": name for name in wanted}
        metadata = [(a, b) for a, b, p, name in self.memory.regions
                    if "r" in p and ("libil2cpp.so" in name or "global-metadata" in name
                                     or (a >= 0x10000000000 and name == "/dev/zero (deleted)"))]
        names = self.scan(metadata, list(needles))
        candidates = [(needle, value) for needle, values in names.items() for value in values]
        if len(candidates) > 4096:
            raise ValueError("garrison class reference budget")
        boundaries = self.read((value - 1, 1) for _, value in candidates)
        refs = {pack("<Q", value): needles[needle]
                for (needle, value), prefix in zip(candidates, boundaries, strict=True)
                if prefix is None or prefix == b"\0"}
        native = [(a, b) for a, b, p, name in self.memory.regions
                  if a >= 0x10000000000 and p == "rw-p" and name.startswith("[anon:scudo")]
        good = defaultdict(set)
        keys = list(refs)
        for start in range(0, len(keys), 48):
            hits = self.scan(native, keys[start:start + 48])
            for ref, values in hits.items():
                for hit in values:
                    if hit % 8:
                        continue
                    try:
                        name, namespace, _ = self.describe(hit - 0x10)
                    except ValueError:
                        continue
                    if name == refs[ref] and namespace == wanted[name]:
                        good[name].add(hit - 0x10)
        return good

    def controller(self, controller_types, heap, *, bound_address=None):
        """Find the only instantiated Android controller in AutoChess mode."""
        profile = load_offsets('android_arm64')['classes']
        fields = profile["BattleControllerFields"]
        static_fields = profile["BattleControllerStaticFields"]
        native, mode, battle_map, units = (int(str(fields[k]), 0) for k in
                                           ("UNITY_CACHED_PTR", "GAME_MODE", "MAP", "UNIT_MANAGER"))
        frame, clock = (int(str(static_fields[k]), 0) for k in
                        ("FIXED_FRAME_COUNT", "FIXED_PLAY_TIME"))
        refs = {pack("<Q", klass): klass for klass in controller_types}
        matches = []
        candidates = self.scan(heap, list(refs)) if bound_address is None else {
            ref: [bound_address] for ref in refs}
        for ref, values in candidates.items():
            klass = refs[ref]
            addresses = [value for value in values if not value % 8]
            headers = self.read((address, max(native, mode, battle_map, units) + 8) for address in addresses)
            for address, raw in zip(addresses, headers, strict=True):
                if (ptr(raw) != klass or not ptr(raw, native)
                        or (bound_address is None and not ptr(raw, battle_map))):
                    continue
                mode_address = ptr(raw, mode)
                mode_raw, statics = self.read([(mode_address, 8), (klass + 0xB8, 8)])
                if not mode_raw or not statics or not ptr(statics):
                    continue
                try:
                    name, _, _ = self.describe(ptr(mode_raw))
                except ValueError:
                    continue
                if name == "AutoChessGameMode":
                    matches.append(((address, klass, native, mode, mode_address,
                                     klass + 0xB8, ptr(statics), frame, clock),
                                    ptr(raw, battle_map), ptr(raw, units), profile))
        if len(matches) > 1:
            raise ValueError("multiple live garrison battle controllers")
        return matches[0] if matches else None

    def hosted_manager(self, controller: tuple, manager_types: set) -> tuple:
        """Resolve the manager registered by this controller's singleton host."""
        address, klass, native, mode, game_mode, *_ = controller
        try:
            host_off, = self.fields(klass, self.describe(klass)[2], ('m_singletonHost',),
                                    limit=512, maximum=0x2000)
            owner_size = max(native, mode, host_off) + 8
            owner, = self.read([(address, owner_size)])
            if ptr(owner) != klass or not ptr(owner, native) or ptr(owner, mode) != game_mode:
                return ()
            host = ptr(owner, host_off)
            if not self.memory.is_ptr(host):
                return ()
            head, = self.read([(host, 8)])
            host_class = ptr(head)
            name, _, fields = self.describe(host_class)
            if name != 'SingletonHost':
                return ()
            store_off, = self.fields(host_class, fields, ('m_instStore',))
            host_data, = self.read([(host, store_off + 8)])
            if ptr(host_data) != host_class:
                return ()
            candidates = self.hosted_instances(ptr(host_data, store_off), manager_types or None)
            owner_after, host_after = self.read([(address, owner_size), (host, store_off + 8)])
            if (len(candidates) != 1 or host_data != host_after or ptr(owner_after) != klass
                    or ptr(owner_after, native) != ptr(owner, native)
                    or ptr(owner_after, mode) != game_mode or ptr(owner_after, host_off) != host):
                return ()
            manager, manager_class = candidates.pop()
            return manager, manager_class, self.describe(manager_class)[2]
        except ValueError:
            return ()

    def hosted_instances(self, address: int, expected: set | None) -> set:
        if not self.memory.is_ptr(address):
            return set()
        raw, = self.read([(address, 8)])
        klass = ptr(raw)
        name, namespace, fields = self.describe(klass)
        if (name, namespace) != ('Dictionary`2', 'System.Collections.Generic'):
            return set()
        entries, count_off, free_off, version = self.fields(
            klass, fields, ('_entries', '_count', '_freeCount', '_version'), limit=24)
        size = max(entries, count_off, free_off, version) + 8
        header, = self.read([(address, size)])
        if ptr(header) != klass:
            return set()
        count = unpack_from('<i', header, count_off)[0]
        free = unpack_from('<i', header, free_off)[0]
        array = ptr(header, entries)
        if not 0 <= free < count <= 256 or not self.memory.is_ptr(array):
            return set()
        # Dictionary<Type, object>.Entry stores hash and next followed by two references.
        rows, = self.read([(array, 0x20 + count * 24)])
        if not rows or ptr(rows, 0x10) or not count <= ptr(rows, 0x18) <= 4096:
            return set()
        values = [ptr(rows, pos + 16) for pos in range(0x20, len(rows), 24)
                  if unpack_from('<i', rows, pos)[0] >= 0]
        if len(values) != count - free or any(not self.memory.is_ptr(value) for value in values):
            return set()
        objects = self.read((value, 8) for value in values)
        verify, = self.read([(address, size)])
        if header != verify:
            return set()
        instances = {(value, ptr(raw)) for value, raw in zip(values, objects, strict=True) if raw}
        if expected is not None:
            return {(value, klass) for value, klass in instances if klass in expected}
        result = set()
        for value, klass in instances:
            try:
                if self.describe(klass)[:2] == ('AutoChessGameManager', 'Torappu.Battle.AutoChess'):
                    result.add((value, klass))
            except ValueError:
                continue
        return result

    def manager_area(self, manager: tuple) -> tuple:
        address, klass, fields = manager
        try:
            offset, = self.fields(klass, fields, ('mapAreaManager',), limit=36)
            owner, = self.read([(address, offset + 8)])
            area = ptr(owner, offset)
            if ptr(owner) != klass or not self.memory.is_ptr(area):
                return ()
            raw, = self.read([(area, 8)])
            area_class = ptr(raw)
            if self.describe(area_class)[:2] == ('AutoChessMapAreaManager', 'Torappu.Battle.AutoChess'):
                return area, area_class
        except ValueError:
            pass
        return ()

    def battle_layout(self, binding, enemy_class):
        controller, map_pointer, unit_pointer, profile = binding

        def offsets(layout, *keys):
            return tuple(int(str(profile[layout][name]), 0) for name in keys)

        def klass(address, expected, namespace):
            raw, = self.read([(address, 8)])
            pointer = ptr(raw)
            if not self.memory.is_ptr(pointer) or self.describe(pointer)[:2] != (expected, namespace):
                raise ValueError("garrison battle object type changed")
            return pointer

        map_binding, enemy_binding = (), ()
        map_offset, unit_offset = offsets("BattleControllerFields", "MAP", "UNIT_MANAGER")
        try:
            map_class = klass(map_pointer, "Map", "Torappu.Battle")
            data_offset, = offsets("MapFields", "DATA")
            raw, = self.read([(map_pointer + data_offset, 8)])
            data_address = ptr(raw)
            data_class = klass(data_address, "MapData", "Torappu")
            grid_offset, tiles_offset = offsets("MapDataFields", "MAP", "TILES")
            raw, = self.read([(data_address + tiles_offset, 8)])
            array_pointer = ptr(raw)
            if not self.memory.is_ptr(array_pointer):
                raise ValueError("garrison tile definitions not loaded")
            array, = self.read([(array_pointer, 0x28)])
            tile_class = klass(ptr(array, 0x20), "TileData", "Torappu")
            map_binding = (map_offset, map_class, data_offset, data_class, grid_offset, tiles_offset,
                           tile_class, *offsets("TileDataFields", "TILE_KEY", "HEIGHT_TYPE", "BUILDABLE_TYPE",
                                                "PASSABLE_MASK", "PLAYER_SIDE_MASK", "ADVANCED_BUILDABLE_MASK"))
        except ValueError:
            pass
        try:
            if enemy_class is None:
                raise ValueError("garrison Enemy class not loaded")
            unit_class = klass(unit_pointer, "UnitManager", "Torappu.Battle")
            enemies_offset, = offsets("UnitManagerFields", "ENEMIES")
            raw, = self.read([(unit_pointer + enemies_offset, 8)])
            list_class = klass(ptr(raw), "UnorderedArray`1", "Torappu")
            enemy_binding = (
                unit_offset, unit_class, enemies_offset, list_class,
                *offsets("UnorderedArrayFields", "ITEMS", "COUNT"), enemy_class,
                *offsets("EntityFields", "ID", "M_HP", "FINISH_REASON", "M_ATTRIBUTES"),
                *offsets("EnemyFields", "M_POS_IN_LAST_FRAME"),
                *offsets("AttributesFields", "M_CACHED_DATA"),
            )
        except ValueError:
            pass
        return controller, (map_binding, enemy_binding)

    def area_layout(self, area_types, heap, *, bound_address=None):
        """Locate the game's current autochess battle/hand grid sets."""
        accepted = []
        for area_class in area_types:
            needle = pack("<Q", area_class)
            try:
                offsets = self.fields(area_class, self.describe(area_class)[2],
                                      ("m_currentBattleGrids", "m_currentHandGrids"))
            except ValueError:
                continue
            addresses = [bound_address] if bound_address is not None else self.scan(heap, [needle])[needle]
            for address in addresses:
                if address % 8:
                    continue
                raw, = self.read([(address, max(offsets) + 8)])
                if ptr(raw) != area_class:
                    continue
                battle, hand = (ptr(raw, offset) for offset in offsets)
                if not self.memory.is_ptr(battle):
                    continue
                types = self.read((value, 8) for value in (battle, hand) if self.memory.is_ptr(value))
                collection_class = ptr(types[0])
                if not collection_class:
                    continue
                try:
                    name, namespace, fields = self.describe(collection_class)
                    if (name, namespace) != ("HashSet`1", "System.Collections.Generic"):
                        continue
                    slots, count, last = self.fields(collection_class, fields, ("_slots", "_count", "_lastIndex"), limit=24)
                except ValueError:
                    continue
                value, = self.read([(battle + count, 4)])
                if value and 0 < unpack_from("<i", value)[0] <= 4096:
                    accepted.append((address, area_class, *offsets, collection_class, slots, count, last))
        return accepted[0] if len(accepted) == 1 else ()

    def active_managers(self, manager_types, heap, area):
        if not area:
            return
        layouts = {}
        for klass in manager_types:
            try:
                _, _, fields = self.describe(klass)
                area_off, = self.fields(klass, fields, ('mapAreaManager',), limit=36)
            except ValueError:
                continue
            layouts[pack("<Q", klass)] = klass, fields, area_off
        if not layouts:
            return
        # The verified manager can occupy a small standalone allocation.
        # Broaden only this search. Either allocation class can hold a stale
        # candidate, so scope both to the exact active battle area.
        small = [(region[0], region[1]) for region in self.memory.regions
                 if region[1] - region[0] < 0x10000 and self.managed_heap(region, minimum=0x1000)]
        matches = self.scan([*heap, *small], list(layouts))
        for needle, values in matches.items():
            klass, fields, area_off = layouts[needle]
            addresses = sorted({address for address in values if address % 8 == 0})
            for address, raw in zip(addresses, self.read((address, area_off + 8) for address in addresses),
                                    strict=True):
                if ptr(raw) == klass and ptr(raw, area_off) == area[0]:
                    yield address, klass, fields

    def preview_layout(self, managers, area, enemy):
        if not area or not enemy:
            return ()
        choices = []
        for address, klass, fields in managers:
            try:
                preview_off, area_off = self.fields(
                    klass, fields, ("enemyPreviewer", "mapAreaManager"), limit=36)
                raw, = self.read([(address, max(preview_off, area_off) + 8)])
                if ptr(raw) != klass or ptr(raw, area_off) != area[0]:
                    continue
                preview_class, regular, special, list_class = self.preview_lists(ptr(raw, preview_off))
            except ValueError:
                continue
            choices.append((address, klass, preview_off, area_off, area[0],
                            preview_class, regular, special, list_class))
        if len(choices) != 1:
            return ()
        profile = load_offsets('android_arm64')['classes']
        fields = (
            ('EnemyFields', 'M_ALL_SKILLS'),
            ('EnemySkillFields', 'OWNER'),
            ('EnemySkillFields', 'DATA'),
            ('SkillDataFields', 'PREFAB_KEY'),
        )
        return (*choices[0], *enemy[6:11], enemy[12],
                *(int(str(profile[layout][name]), 0) for layout, name in fields))

    def chess_layouts(self, managers, classes, controller):
        empty = [()] * 8
        if len(managers) != 1 or any(len(classes[name]) != 1 for name in (
                'ChessInst', 'ChessSquad', 'CharacterInst', 'AdvancedCharacterInst')):
            return empty

        def layout(klass, name):
            actual, _, fields = self.describe(klass)
            if actual != name:
                raise ValueError('garrison chess class changed')
            return (klass, *self.fields(klass, fields, CHESS_FIELDS[name], limit=55))

        def follow(address, name):
            raw, = self.read([(address, 8)])
            row = layout(ptr(raw), name)
            block, = self.read([(address, max(row[1:]) + 8)])
            if ptr(block) != row[0]:
                raise ValueError('garrison chess model replaced')
            return row, block

        address = managers[0][0]
        try:
            manager, raw = follow(address, 'AutoChessGameManager')
            center, raw = follow(ptr(raw, manager[1]), 'AutoChessDataCenter')
            model, raw = follow(ptr(raw, center[1]), 'AutoChessBattleDataModel')
            board, raw = follow(ptr(raw, model[1]), 'ChessMapInfo')
            row, = self.read([(ptr(raw, board[1]), 8)])
            list_class = ptr(row)
            if self.describe(list_class)[:2] not in {('ListDict`2', 'Torappu'), ('ListDict`2', '')}:
                raise ValueError('garrison chess map collection changed')
            piece = layout(next(iter(classes['ChessInst'])), 'ChessInst')
            squad = layout(next(iter(classes['ChessSquad'])), 'ChessSquad')
            key_off = layout(next(iter(classes['CharacterInst'])), 'CharacterInst')[1]
            roots = (address, list_class, next(iter(classes['AdvancedCharacterInst'])), key_off)
        except ValueError:
            return empty
        try:
            squad_model, = self.fields(center[0], self.describe(center[0])[2], ('m_chessSquadModel',), limit=55)
        except ValueError:
            pass
        else:
            center = (*center, squad_model)
        deployed = self.deployment_layout(classes, controller)
        return [roots, deployed, manager, center, model, board, piece, squad]

    def deployment_layout(self, classes, controller):
        if any(len(classes[name]) != 1 for name in ('Character', 'Unit')):
            return ()
        _, _, unit_pointer, profile = controller
        try:
            unit, = self.read([(unit_pointer, 8)])
            unit_class = ptr(unit)
            if self.describe(unit_class)[:2] != ('UnitManager', 'Torappu.Battle'):
                raise ValueError('garrison unit manager changed')
            char_off = int(str(profile['UnitManagerFields']['CHARACTERS']), 0)
            raw, = self.read([(unit_pointer + char_off, 8)])
            raw, = self.read([(ptr(raw), 8)])
            array_class = ptr(raw)
            if self.describe(array_class)[:2] != ('UnorderedArray`1', 'Torappu'):
                raise ValueError('garrison character registry changed')
            unit_base, = classes['Unit']
            dummy_off, = self.fields(unit_base, self.describe(unit_base)[2], ('<isDummy>k__BackingField',),
                                     limit=96, maximum=0x1000)
            return (unit_class, array_class, next(iter(classes['Character'])),
                    int(str(profile['BattleControllerFields']['UNIT_MANAGER']), 0),
                    char_off, int(str(profile['UnorderedArrayFields']['ITEMS']), 0),
                    int(str(profile['UnorderedArrayFields']['COUNT']), 0),
                    int(str(profile['EntityFields']['FINISH_REASON']), 0), dummy_off)
        except ValueError:
            return ()

    def preview_lists(self, address):
        raw, = self.read([(address, 8)])
        klass = ptr(raw)
        name, namespace, fields = self.describe(klass)
        if (name, namespace) != ("AutoChessEnemyPreviewManager", "Torappu.Battle.AutoChess"):
            raise ValueError("garrison preview owner changed")
        regular, special = self.fields(klass, fields, ("m_spawnedEnemy", "m_spawnedSpEnemy"))
        raw, = self.read([(address, max(regular, special) + 8)])
        if ptr(raw) != klass:
            raise ValueError("garrison preview owner replaced")
        children = [ptr(raw, offset) for offset in (regular, special)]
        pointers = [child for child in children if self.memory.is_ptr(child)]
        classes = {ptr(raw) for raw in self.read((child, 8) for child in pointers)}
        if len(classes) != 1:
            raise ValueError("garrison preview list binding")
        list_class, = classes
        if self.describe(list_class)[:2] != ("List`1", "System.Collections.Generic"):
            raise ValueError("garrison preview list type changed")
        return klass, regular, special, list_class

    def object(self, address, expected):
        if not self.memory.is_ptr(address):
            raise ValueError("garrison object unavailable")
        klass_raw, = self.read([(address, 8)])
        klass = ptr(klass_raw)
        name, namespace, field_table = self.describe(klass)
        if name != expected or (namespace and not namespace.startswith("Torappu.")):
            raise ValueError("garrison object type changed")
        fields = self.fields(klass, field_table, (SCENE_LAYOUT | CONTEXT_LAYOUT)[name])
        size = max(fields) + 8
        raw, = self.read([(address, size)])
        if ptr(raw) != klass:
            raise ValueError("garrison object replaced during discovery")
        return raw, (klass, *fields)

    def first_item(self, address, pair=False):
        listing, = self.read([(address, 0x20)])
        if not listing or unpack_from("<i", listing, 0x18)[0] <= 0:
            return 0
        raw, = self.read([(ptr(listing, 0x10) + (0x28 if pair else 0x20), 8)])
        return ptr(raw)

    def context(self, scene, layout, forecast_enemy=(), lineup_types=None):
        """Bind optional branches against current runtime objects."""
        results = {}

        def follow(address, name):
            raw, fields = self.object(address, name)
            results[name] = fields
            return raw, fields

        def model(index, wrapper, source):
            raw, fields = follow(ptr(scene, layout[index]), wrapper)
            return follow(ptr(raw, fields[1]), source)

        bosses = ()
        try:
            _, game_layout = model(3, "AutoChessSceneGameData", "SceneGameData")
            game_class = game_layout[0]
            game_fields = self.describe(game_class)[2]
            try:
                seed, = self.fields(game_class, game_fields, ("stageSeed",))
                results["SceneGameData"] = (*game_layout, seed)
            except ValueError:
                pass
            try:
                bosses = (game_class, *self.fields(game_class, game_fields, ("bossId", "hiddenBossId")))
            except ValueError:
                pass
        except ValueError:
            pass
        try:
            raw, fields = model(4, "AutoChessScenePlayerStaticData", "ScenePlayerStaticData")
            raw, fields = follow(self.first_item(ptr(raw, fields[1]), pair=True), "StaticScenePlayerData")
            follow(ptr(raw, fields[2]), "PlayerCard")
        except ValueError:
            pass
        try:
            raw, fields = model(5, "AutoChessBattleScenePlayerRunTimeData", "ScenePlayerRunTimeData")
            raw, fields = follow(self.first_item(ptr(raw, fields[1]), pair=True), "RunTimeScenePlayerData")
            follow(ptr(raw, fields[2]), "RunTimeScenePlayerStatus")
            raw, fields = follow(ptr(raw, fields[3]), "PlayerBattleData")
        except ValueError:
            pass
        else:
            for index, name in ((1, "CharChess"), (2, "ChessPositionInfo")):
                try:
                    follow(self.first_item(ptr(raw, fields[index])), name)
                except ValueError:
                    continue
        if lineup_types:
            self.fill_empty_lineup_layouts(results, lineup_types)
        if status := results.get("RunTimeScenePlayerStatus"):
            try:
                finish, = self.fields(status[0], self.describe(status[0])[2], ("gameFinish",))
                results["RunTimeScenePlayerStatus"] = (*status, finish)
            except ValueError:
                pass
        try:
            raw, fields = model(6, "AutoChessBattleSceneRoundEnemyData", "SceneRoundEnemyData")
            follow(self.first_item(ptr(raw, fields[1])), "RoundEnemy")
        except ValueError:
            if forecast_enemy:
                results["RoundEnemy"] = forecast_enemy
        return [*(results.get(name, ()) for name in CONTEXT_LAYOUT), bosses]

    def fill_empty_lineup_layouts(self, results: dict, classes: dict) -> None:
        """Bind DTO classes while the first player's lists are still empty."""
        for name in LINEUP_LAYOUT_TYPES:
            candidates = classes.get(name, ())
            if len(candidates) != 1 or name in results:
                continue
            klass, = candidates
            try:
                concrete, namespace, fields = self.describe(klass)
                if (concrete, namespace) == (name, "Torappu.Battle.AutoChess"):
                    results[name] = (klass, *self.fields(klass, fields, CONTEXT_LAYOUT[name]))
            except ValueError:
                continue

    def forecast_layout(self, managers: list, area: tuple) -> tuple[tuple, tuple]:
        if len(managers) != 1:
            return (), ()
        address, manager_class, manager_fields = managers[0]
        try:
            area_off, level_off = self.fields(manager_class, manager_fields,
                                              ('mapAreaManager', 'levelEnemyManager'), limit=36)
            owner, = self.read([(address, max(area_off, level_off) + 8)])
            if ptr(owner) != manager_class or ptr(owner, area_off) != area[0]:
                return (), ()
            level = ptr(owner, level_off)
            header, = self.read([(level, 8)])
            level_class = ptr(header)
            name, namespace, fields = self.describe(level_class)
            if (name, namespace) != ('AutoChessLevelEnemyManager', 'Torappu.Battle.AutoChess'):
                return (), ()
            plans_off, = self.fields(level_class, fields, ('m_roundEnemyData',))
            raw, = self.read([(level, plans_off + 8)])
            if ptr(raw) != level_class:
                return (), ()
            plans = ptr(raw, plans_off)
            collection, = self.read([(plans, 0x20)])
            collection_class = ptr(collection)
            if self.describe(collection_class)[:2] != ('ListDict`2', 'Torappu'):
                return (), ()
            child_class, enemy_layout = self.forecast_list_layout(collection)
        except ValueError:
            return (), ()
        return ((address, manager_class, area_off, area[0], level_off, level_class,
                 plans_off, collection_class, child_class), enemy_layout)

    def forecast_list_layout(self, collection: bytes) -> tuple[int, tuple]:
        count = unpack_from('<i', collection, 0x18)[0]
        if not 1 <= count <= 32:
            raise ValueError('garrison forecast directory not initialized')
        array, = self.read([(ptr(collection, 0x10), 0x20 + count * 16)])
        if not array or ptr(array, 0x10) or not count <= ptr(array, 0x18) <= 8192:
            raise ValueError('garrison forecast directory array changed')
        children = [ptr(array, 0x28 + index * 16) for index in range(count)]
        children = [address for address in children if self.memory.is_ptr(address)]
        headers = self.read((address, 0x20) for address in children)
        choices = set()
        for header in headers:
            klass = ptr(header)
            if not klass:
                continue
            try:
                name = self.describe(klass)[:2]
            except ValueError:
                continue
            if name == ('List`1', 'System.Collections.Generic'):
                choices.add(klass)
        if len(choices) != 1:
            raise ValueError('garrison forecast round list changed')
        klass = choices.pop()
        for address, header in zip(children, headers, strict=True):
            if ptr(header) != klass:
                continue
            try:
                _, layout = self.object(self.first_item(address), 'RoundEnemy')
            except ValueError:
                continue
            return klass, layout
        return klass, ()

    def describe_shop(self, address, forecast_enemy=(), lineup_types=None):
        """Follow concrete objects for types and derive offsets from runtime metadata."""
        root, root_layout = self.object(address, ROOT_TYPE)
        if root[root_layout[1]] != 1:
            raise ValueError("inactive garrison scene")
        scene_ptr = ptr(root, root_layout[5])
        scene, scene_layout = self.object(scene_ptr, "AutoChessBattleSceneData")
        state_wrap, wrap_layout = self.object(ptr(scene, scene_layout[1]), "AutoChessBattleSceneStateData")
        _, state_layout = self.object(ptr(state_wrap, wrap_layout[1]), "SceneStateData")
        try:
            prep_wrap_layout, prep_layout, shop_layout, goods_layout = self.shop_layouts(scene, scene_layout)
        except ValueError:
            prep_wrap_layout, prep_layout, shop_layout, goods_layout = (), (), (), ()
        return (scene_ptr, [root_layout, scene_layout, wrap_layout, prep_wrap_layout,
                            state_layout, prep_layout, shop_layout, goods_layout,
                            *self.context(scene, scene_layout, forecast_enemy, lineup_types)])

    def shop_layouts(self, scene, scene_layout):
        prep_wrap, prep_wrap_layout = self.object(ptr(scene, scene_layout[2]), "AutoChessBattleScenePrepareStateData")
        prep, prep_layout = self.object(ptr(prep_wrap, prep_wrap_layout[1]), "PrepareStateData")
        shop, shop_layout = self.object(ptr(prep, prep_layout[1]), "ShopData")
        listing, = self.read([(ptr(shop, shop_layout[1]), 0x20)])
        goods_layout = ()
        if listing and 1 <= unpack_from("<i", listing, 0x18)[0] <= 16:
            first, = self.read([(ptr(listing, 0x10) + 0x20, 8)])
            _, goods_layout = self.object(ptr(first), "ChessGoods")
        return prep_wrap_layout, prep_layout, shop_layout, goods_layout

    def report_layouts(self, managers: list, classes: dict, area: tuple) -> list[tuple]:
        """Bind report fields to the uniquely verified manager and data center."""
        empty = [()] * (4 + len(REPORT_FIELDS))
        if len(managers) != 1:
            return empty
        owner, owner_class, fields = managers[0]
        manager_fields = ('mapAreaManager', 'dataCenter', '<serverState>k__BackingField')
        center_fields = ('<currentRound>k__BackingField', '<stageId>k__BackingField',
                         '<modeId>k__BackingField', '<lastBattleResult>k__BackingField',
                         '<helpBattleData>k__BackingField', '<bossBattleData>k__BackingField',
                         'battleStatus')
        try:
            manager = self.fields(owner_class, fields, manager_fields, limit=36)
            raw, = self.read([(owner, max(manager) + 8)])
            if ptr(raw) != owner_class or ptr(raw, manager[0]) != area[0]:
                return empty
            center = ptr(raw, manager[1])
            klass_raw, = self.read([(center, 8)])
            center_class = ptr(klass_raw)
            name, namespace, fields = self.describe(center_class)
            if (name, namespace) != ('AutoChessDataCenter', 'Torappu.Battle.DataCenter'):
                return empty
            offsets = self.fields(center_class, fields, center_fields, limit=48)
            data, = self.read([(center, max(offsets) + 8)])
            if ptr(data) != center_class:
                return empty
        except ValueError:
            return empty

        costs = self.report_cost_layout(ptr(data, offsets[3]))
        optional = [self.report_type_layout(classes[name], name, keys)
                    for name, keys in REPORT_FIELDS.items()]
        return [(owner, area[0], center), (owner_class, *manager), (center_class, *offsets), costs, *optional]

    def report_type_layout(self, classes: set, name: str, keys: tuple[str, ...]) -> tuple:
        if len(classes) != 1:
            return ()
        klass, = classes
        try:
            fields = self.fields(klass, self.describe(klass)[2], keys, limit=35)
            if name == 'EscapedEnemyInfo':
                raw, = self.read([(klass, 0x80)])
                parent = ptr(raw, 0x58)
                name, namespace, parent_fields = self.describe(parent)
                if (name, namespace) != ('EnemyInfo', 'Torappu.Battle.AutoChess'):
                    return ()
                fields = (*self.fields(parent, parent_fields, ('instId',)), *fields)
            return (klass, *fields)
        except ValueError:
            return ()

    def report_cost_layout(self, address: int) -> tuple:
        if not self.memory.is_ptr(address):
            return ()
        try:
            raw, = self.read([(address, 8)])
            klass = ptr(raw)
            name, namespace, fields = self.describe(klass)
            if (name, namespace) == ('Dictionary`2', 'System.Collections.Generic'):
                return (klass, *self.fields(klass, fields, ('_entries', '_count', '_freeCount'), limit=24))
        except ValueError:
            pass
        return ()

    def locate(self, *, force_cold=False):
        self.opening = None
        self.opening_loading = False
        self._opening_pair = self._opening_service_attempt = None
        classes = self.root_classes({ROOT_TYPE: "Torappu.UI.AutoChess.Server",
                                     "AutoChessService": "Torappu.UI.AutoChess.Server",
                                     "BattleController": "Torappu.Battle",
                                     "Enemy": "Torappu.Battle",
                                     "AutoChessMapAreaManager": "Torappu.Battle.AutoChess",
                                     "AutoChessGameManager": "Torappu.Battle.AutoChess",
                                     "ChessInst": "Torappu.Battle.AutoChess",
                                     "ChessSquad": "Torappu.Battle.AutoChess",
                                     "AdvancedCharacterInst": "Torappu",
                                     "CharacterInst": "Torappu",
                                     "Character": "Torappu.Battle",
                                     "Unit": "Torappu.Battle",
                                     **dict.fromkeys(LINEUP_LAYOUT_TYPES, "Torappu.Battle.AutoChess"),
                                     **dict.fromkeys(REPORT_FIELDS, "Torappu.Battle.AutoChess")})
        self._classes = classes
        if len(classes["BattleController"]) == 1:
            try:
                self.opening = OpeningRoots(self, next(iter(classes["BattleController"])))
                self.bind_opening_service(classes["AutoChessService"])
            except ValueError:
                pass
        layout, _ = self.locate_opening(require_forecast=not force_cold)
        if layout or (self.opening_loading and not force_cold):
            return layout
        if not classes[ROOT_TYPE] or not classes["BattleController"]:
            return None
        heap = [(a, b) for a, b, _, _ in filter(self.managed_heap, self.memory.regions)]
        controller = self.controller(classes["BattleController"], heap)
        if controller is None:
            return None
        root_addresses = []
        for values in self.scan(heap, [pack("<Q", klass) for klass in classes[ROOT_TYPE]]).values():
            root_addresses.extend(address for address in values if address % 8 == 0)
        return self._bind_scene(classes, controller, heap, root_addresses)

    def bind_opening_service(self, service_types: set) -> None:
        if self.opening is not None and len(service_types) == 1:
            try:
                self.opening.attach_service(next(iter(service_types)))
            except ValueError:
                pass

    def locate_opening(self, *, require_forecast=True) -> tuple[tuple | None, bool]:
        if self.opening is None:
            return None, False
        battle, root, started, proof, phase = self.opening.sample()
        self.opening_loading = started and phase in (0, 1)
        controller_class = self.opening.battle_class
        if battle and self.opening.service_slot is None and battle != self._opening_service_attempt:
            controller = self.controller({controller_class}, (), bound_address=battle)
            if controller is not None:
                self._opening_service_attempt = battle
                services = self.root_classes({"AutoChessService": "Torappu.UI.AutoChess.Server"})
                self.bind_opening_service(services["AutoChessService"])
                if self.opening.service_slot is not None:
                    return self.locate_opening(require_forecast=require_forecast)
        if not battle or not root:
            return None, started
        pair = battle, root
        if pair != self._opening_pair:
            self.memory.reload_maps()
            self._opening_pair = pair
        controller = self.controller({controller_class}, (), bound_address=battle)
        if controller is None:
            return None, started
        layout = self._bind_scene(self._classes, controller, (), [root],
                                  require_forecast=require_forecast and self.opening_loading)
        return (layout if layout and self.opening.verify(proof) else None), started

    def _bind_scene(self, classes, controller, heap, root_addresses, *, require_forecast=False):
        enemy_class = next(iter(classes["Enemy"])) if len(classes["Enemy"]) == 1 else None
        controller_info, battle_layouts = self.battle_layout(controller, enemy_class)
        hosted = self.hosted_manager(controller_info, classes["AutoChessGameManager"])
        if not hosted and not heap:
            return None
        if hosted:
            managers = [hosted]
            owner_area = self.manager_area(hosted)
            # The controller owns this manager during loading, before a populated grid crop exists.
            area = self.area_layout({owner_area[1]}, (), bound_address=owner_area[0]) if owner_area else ()
        else:
            area = self.area_layout(classes["AutoChessMapAreaManager"], heap)
            managers = list(self.active_managers(classes["AutoChessGameManager"], heap, area))
            owner_area = area
        preview = self.preview_layout(managers, area, battle_layouts[1])
        forecast, forecast_enemy = self.forecast_layout(managers if owner_area else (), owner_area)
        if require_forecast and not (forecast and forecast_enemy):
            return None
        chess = self.chess_layouts(managers, classes, controller)
        report = self.report_layouts(managers if owner_area else (), classes, owner_area)
        accepted = {}
        for address in root_addresses:
            try:
                scene, layouts = self.describe_shop(address, forecast_enemy, classes)
            except ValueError:
                continue
            directory = (*forecast, scene) if forecast else ()
            report_root, *report_layouts = report
            report_binding = (*report_root, scene) if report_root else ()
            accepted[scene] = (address, [*battle_layouts, area, preview, *layouts, directory,
                                         *chess, report_binding, *report_layouts], controller_info)
        if len(accepted) > 1:
            raise ValueError("multiple garrison scenes have live shop bindings")
        return next(iter(accepted.values()), None)
