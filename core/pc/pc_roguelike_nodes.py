"""Project the node information bound to the active PC exploration map."""

import re

from .pc_domains import PcMemoryView, PcReadError


NORMAL_FORESIGHT = 0
HIDDEN_NODE = 1
HIDDEN_BATTLE = 2
BATTLE_NODE_TYPES = frozenset((1, 2, 4, 134217728))
ELITE_NODE = 2
UNKNOWN_NODE = 256
GRID_PLUGIN = 'RL06DungeonGridZoneNodePlugin'
SKY_PLUGIN = 'RL05SpecialZoneNodePlugin'


def zone_fields(catalog: dict, zone_id: str) -> dict:
    result = {'zoneId': zone_id}
    if area := catalog['zones'].get(zone_id, {}).get('name'):
        result['areaName'] = area
    if floor := re.fullmatch(r'zone_([1-9][0-9]*)', zone_id):
        result['floor'] = int(floor[1])
    return result


def current_map_node(memory: PcMemoryView, component: int, topic: str, position: dict,
                     zone_index: int | None, zone_id: str | None) -> tuple[int, int]:
    """Validate the active zone even before the exploration cursor has a node."""
    prop = memory.pointer(component + 0x78)
    if not prop or zone_index is None or not zone_id:
        return 0, 0
    memory.expect(prop, 'RoguelikeDungeonZoneViewProperty')
    model = memory.pointer(prop + 0x20)
    memory.expect(model, 'RoguelikeDungeonZoneViewModel')
    binding = memory.unpack(model + 0x10, '<Q2i8xQ')
    zone, depth, index, topic_ptr = binding
    # GetCurrentDepth/GetCurrentIndex both return -1 for a null cursor.position.
    # The zone and its revealed focus remain valid in this pre-entry state.
    coordinates = (position['x'], position['y']) if position else (-1, -1)
    if (depth, index) != coordinates or memory.read_ustring(topic_ptr) != topic:
        return 0, 0
    memory.expect(zone, 'RoguelikeDungeonZone')
    zone_binding = memory.unpack(zone + 0x10, '<Qi')
    zone_ptr, view_index = zone_binding
    if (memory.read_ustring(zone_ptr) != zone_id or view_index != zone_index
            or position and position.get('zoneId') != zone_id):
        return 0, 0
    node = _zone_node(memory, zone, depth, index) if position else 0
    if (memory.pointer(component + 0x78) != prop or memory.pointer(prop + 0x20) != model
            or memory.unpack(model + 0x10, '<Q2i8xQ') != binding
            or memory.unpack(zone + 0x10, '<Qi') != zone_binding):
        raise PcReadError('roguelike_zone_changed')
    return zone, node


def _zone_node(memory: PcMemoryView, zone: int, depth: int, index: int) -> int:
    layers = memory.list_records(memory.pointer(zone + 0x20), '<Q', 128)
    if not 0 <= depth < len(layers):
        return 0
    layer = layers[depth][0]
    memory.expect(layer, 'RoguelikeDungeonLayer')
    # GetNode indexes the layer by depth, then searches its sparse nodes by index.
    for node, in memory.list_records(memory.pointer(layer + 0x10), '<Q', 128):
        memory.expect(node, 'RoguelikeDungeonNode')
        if memory.unpack(node + 0x14, '<2i') == (depth, index):
            return node
    return 0


def _plugin(memory: PcMemoryView, node: int, topic: str) -> tuple[int, str]:
    plugin = memory.pointer(node + 0xA8)
    if not plugin:
        return 0, ''
    name = memory.read_klass_name(plugin)
    if (topic, name) == ('rogue_6', GRID_PLUGIN):
        if memory.pointer(plugin + 0x88) == node:
            return plugin, name
    if (topic, name) == ('rogue_5', SKY_PLUGIN):
        if memory.read_ustring(memory.pointer(plugin + 0x10)) == topic:
            return plugin, name
    return 0, name


def _battle(catalog: dict, stage_id: str, render_type: int) -> dict:
    stage = catalog.get('stages', {}).get(stage_id, {})
    if not stage.get('levelId') or not stage.get('name'):
        return {}
    variant = 'elite' if render_type == ELITE_NODE or stage['variant'] == 'elite' else 'normal'
    return {'stageId': stage_id, 'levelId': stage['levelId'], 'stageName': stage['name'], 'variant': variant}


def _description(catalog: dict, render_type: int, foresight: int) -> dict:
    if foresight != NORMAL_FORESIGHT:
        field = {HIDDEN_NODE: 'hideNonBattleNode', HIDDEN_BATTLE: 'hideBattleNode'}.get(foresight)
        if not field:
            return {}
        return {key: value for key, suffix in (('name', 'Name'), ('description', 'Description'))
                if (value := catalog.get('gameConst', {}).get(field + suffix))}
    node_type = catalog.get('nodeTypes', {}).get(render_type, {})
    if label := node_type.get('name'):
        return {'typeLabel': label}
    return {}


def _node_metadata(catalog: dict, stage_id: str, render_type: int, subtype: int,
                   scene_id: str, detail: dict) -> dict:
    fields = {}
    stage = catalog.get('stages', {}).get(stage_id, {})
    scene = catalog['scenes'].get(scene_id, {})
    node_type = catalog.get('nodeTypes', {}).get(render_type, {})
    sub = catalog.get('nodeSubTypes', {}).get(render_type, {}).get(subtype, {})
    for key in ('name', 'description', 'iconId'):
        scene_key = {'name': 'title', 'iconId': 'titleIcon'}.get(key, key)
        battle_text = stage.get(key) if render_type in BATTLE_NODE_TYPES else None
        value = battle_text or detail.get(key) or scene.get(scene_key) or sub.get(key) or node_type.get(key)
        if value:
            fields[key] = value
    if battle := _battle(catalog, stage_id, render_type):
        fields['battle'] = battle
        if battle['variant'] == 'elite' and (elite := stage.get('eliteDesc')):
            fields['effects'] = [{'name': node_type.get('name') or '紧急作战', 'description': elite}]
    return fields


def _grid_effects(memory: PcMemoryView, plugin: int, catalog: dict) -> list[dict]:
    in_weather, weather_eye = memory.unpack(plugin + 0x5D, '<2B')
    if not (in_weather or weather_eye):
        return []
    effects = []
    for address in memory.unpack(plugin + 0x60, '<2Q'):
        if not (weather_id := memory.read_ustring(address)):
            continue
        weather = catalog.get('weather', {}).get(weather_id, {})
        if name := weather.get('name'):
            effect = {'id': weather_id, 'name': name}
            if description := weather.get('functionDesc') or weather.get('desc'):
                effect['description'] = description
            if icon := weather.get('iconId'):
                effect['iconId'] = icon
            effects.append(effect)
    return effects


def _grid_entry(memory: PcMemoryView, plugin: int, run: int) -> dict:
    reach, tip = memory.unpack(plugin + 0x3C, '<iQ')
    if reach not in (0, 1, 2):
        return {}
    entry = {}
    cost, = memory.unpack(plugin + 0x50, '<i')
    if reach and cost >= 0:
        entry['costs'] = [{'label': '行动力', 'amount': cost}]
    if reach != 2 and (blocked := memory.read_ustring(tip)):
        entry['blockedReason'] = blocked
    if not entry:
        return entry
    # CheckIsCurrentWalkMode uses walking for an empty active vehicle selection.
    entry['mode'] = '步行'
    module = memory.pointer(run + 0x40)
    if module:
        memory.expect(module, 'Module')
        scrap = memory.pointer(module + 0x70)
        if scrap:
            memory.expect(scrap, 'GridZoneScrapInfo')
            vehicle = memory.pointer(scrap + 0x10)
            if vehicle:
                memory.expect(vehicle, 'GridZoneCurrMoveTypeInfo')
                inst_id, walk = memory.unpack(vehicle + 0x10, '<QB')
                if walk == 0 and memory.read_ustring(inst_id):
                    entry['mode'] = '载具'
                elif walk not in (0, 1):
                    entry.pop('mode')
    return entry


def _route_entry(memory: PcMemoryView, node: int, dungeon: int, catalog: dict) -> dict:
    # isNextLocked is the trigger for the standard vertical route unlock confirmation.
    if not dungeon or memory.unpack(node + 0x32, '<B')[0] != 1:
        return {}
    constants = catalog.get('gameConst', {})
    item_id = constants.get('unlockRouteItemId')
    item = catalog['items'].get(item_id, {})
    if not (name := item.get('name')):
        return {}
    delta, = memory.unpack(dungeon + 0x18, '<i')
    amount = constants['unlockRouteItemCount'] + delta
    if amount < 0:
        return {}
    cost = {'label': name, 'amount': amount}
    if icon := item.get('iconId'):
        cost['iconId'] = icon
    return {'costs': [cost]}


def _node_id(memory: PcMemoryView, node: int) -> str:
    return memory.read_ustring(memory.pointer(node + 0xA0)) or str(memory.unpack(node + 0x10, '<i')[0])


def _sky_metadata(memory: PcMemoryView, plugin: int) -> dict:
    state, subtype, config = memory.unpack(plugin + 0x1C, '<i8x2Q')
    if state != 0 or not config:
        return {}
    memory.expect(config, 'RoguelikeSkyNodeData')
    name, icon, description = memory.unpack(config + 0x18, '<2Q8xQ')
    if subtype:
        memory.expect(subtype, 'RoguelikeSkyNodeSubTypeData')
        description = memory.pointer(subtype + 0x18) or description
    return {key: value for key, address in (('typeLabel', name), ('iconId', icon), ('description', description))
            if (value := memory.read_ustring(address))}


def describe_current_node(memory: PcMemoryView, node: int, topic: str, catalog: dict) -> dict:
    if not node or memory.read_ustring(memory.pointer(node + 0x78)) != topic:
        return {}
    # The current map node may outlive its focus. Keep its identity independent.
    origin_type, subtype = memory.unpack(node + 0x1C, '<2i')
    foresight, = memory.unpack(node + 0x90, '<i')
    plugin, kind = _plugin(memory, node, topic)
    result = {'nodeId': _node_id(memory, node)}
    if kind and not plugin:
        return result
    if kind == GRID_PLUGIN and not memory.unpack(plugin + 0x5C, '<B')[0]:
        foresight = HIDDEN_NODE
    if kind == SKY_PLUGIN and memory.unpack(plugin + 0x1C, '<i')[0] != 0:
        foresight = HIDDEN_NODE
    result.update(_description(catalog, origin_type, foresight))
    if foresight != NORMAL_FORESIGHT:
        return result
    stage_id = memory.read_ustring(memory.pointer(plugin + 0x70)) if kind == GRID_PLUGIN else ''
    if not stage_id and origin_type in BATTLE_NODE_TYPES:
        stage_id = memory.read_ustring(memory.pointer(node + 0x70))
    content = memory.pointer(node + 0x88)
    scene_id = ''
    if content:
        memory.expect(content, 'PlayerNodeDetailContent')
        scene_id = memory.read_ustring(memory.pointer(content + 0x10))
    result.update(_node_metadata(catalog, stage_id, origin_type, subtype, scene_id, {}))
    if kind == GRID_PLUGIN and (effects := _grid_effects(memory, plugin, catalog)):
        result.setdefault('effects', []).extend(effects)
    if kind == SKY_PLUGIN:
        result.update(_sky_metadata(memory, plugin))
    return result


def selected_map_node(memory: PcMemoryView, component: int, topic: str, catalog: dict,
                      zone: int, current: int, run: int, dungeon: int, *, choosing_node: bool,
                      pending_battle: bool) -> dict:
    if not (choosing_node or pending_battle):
        return {'selectedNode': None}
    prop = memory.pointer(component + 0x80)
    memory.expect(prop, 'RoguelikeFocusViewProperty')
    model = memory.pointer(prop + 0x20)
    memory.expect(model, 'RoguelikeFocusViewModel')
    focus = memory.unpack(model + 0x10, '<Q2i5Q')
    result = _describe_focus(memory, focus, topic, catalog, zone, current, run, dungeon,
                             choosing_node=choosing_node, pending_battle=pending_battle)
    if (memory.pointer(component + 0x80) != prop or memory.pointer(prop + 0x20) != model
            or focus != memory.unpack(model + 0x10, '<Q2i5Q')):
        raise PcReadError('roguelike_focus_changed')
    return result


def _describe_focus(memory: PcMemoryView, focus: tuple[int, ...], topic: str, catalog: dict,
                    zone: int, current: int, run: int, dungeon: int, *, choosing_node: bool,
                    pending_battle: bool) -> dict:
    node, foresight, render_type, details, model_topic, zone_ptr, focus_stage, capsule = focus
    if not node:
        return {'selectedNode': None}
    if memory.read_ustring(model_topic) != topic:
        return {}
    if pending_battle and (node != current or not focus_stage):
        return {'selectedNode': None}
    memory.expect(node, 'RoguelikeDungeonNode')
    depth, index = memory.unpack(node + 0x14, '<2i')
    selection = {'name': f'坐标 ({depth}, {index})', 'depth': depth, 'index': index}
    if not zone:
        return {}
    zone_id = memory.read_ustring(zone_ptr)
    if zone_id != memory.read_ustring(memory.pointer(zone + 0x10)) or _zone_node(memory, zone, depth, index) != node:
        return {}
    if memory.read_ustring(memory.pointer(node + 0x78)) != topic:
        return {}
    plugin, kind = _plugin(memory, node, topic)
    if kind == GRID_PLUGIN and (not plugin or not memory.unpack(plugin + 0x5C, '<B')[0]):
        foresight = HIDDEN_NODE
    if kind == SKY_PLUGIN and (not plugin or memory.unpack(plugin + 0x1C, '<i')[0] != 0):
        foresight = HIDDEN_NODE
    selection.update(zone_fields(catalog, zone_id))
    selection.update({'nodeId': _node_id(memory, node), **_description(catalog, render_type, foresight)})
    if foresight != NORMAL_FORESIGHT:
        selection['renderType'] = UNKNOWN_NODE
        return {'selectedNode': selection}
    selection['renderType'] = render_type
    stage_id = memory.read_ustring(focus_stage) if choosing_node or (pending_battle and node == current) else ''
    if not stage_id and choosing_node and render_type in BATTLE_NODE_TYPES:
        if plugin and kind == GRID_PLUGIN:
            stage_id = memory.read_ustring(memory.pointer(plugin + 0x70))
        if not stage_id and (not kind or plugin and kind in (GRID_PLUGIN, SKY_PLUGIN)):
            stage_id = memory.read_ustring(memory.pointer(node + 0x70))
    description = {}
    scene_id = ''
    subtype, = memory.unpack(node + 0x20, '<i')
    if details:
        memory.expect(details, 'DetailInfo')
        scene, subtype, name, desc, icon = memory.unpack(details + 0x10, '<Q24xi4x3Q')
        scene_id = memory.read_ustring(scene)
        description = {key: value for key, address in (('name', name), ('description', desc), ('iconId', icon))
                       if (value := memory.read_ustring(address))}
    selection.update(_node_metadata(catalog, stage_id, render_type, subtype, scene_id, description))
    if choosing_node:
        entry = _grid_entry(memory, plugin, run) if plugin and kind == GRID_PLUGIN else {}
        if not kind and topic in ('rogue_2', 'rogue_3', 'rogue_4'):
            entry = _route_entry(memory, node, dungeon, catalog)
        if entry:
            selection['entry'] = entry
    if plugin and kind == GRID_PLUGIN and (effects := _grid_effects(memory, plugin, catalog)):
        selection.setdefault('effects', []).extend(effects)
    if plugin and kind == SKY_PLUGIN:
        selection.update({key: value for key, value in _sky_metadata(memory, plugin).items() if key not in selection})
    if capsule and (capsule_id := memory.read_ustring(capsule)):
        item = catalog['items'].get(capsule_id, {})
    else:
        item = {}
    if item.get('type') == 'CAPSULE':
        if name := item.get('name'):
            effect = {'id': capsule_id, 'name': name}
            if description := item.get('usage') or item.get('description'):
                effect['description'] = description
            if icon := item.get('iconId'):
                effect['iconId'] = icon
            selection.setdefault('effects', []).append(effect)
    result = {'selectedNode': selection}
    if pending_battle and node == current and focus_stage and (battle := selection.get('battle')):
        result['pendingBattle'] = {**battle, 'zoneId': zone_id, 'nodeId': selection['nodeId']}
    return result
