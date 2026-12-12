"""Battle and preparation enemies from the PC 2.8.01 AutoChess scene."""
from __future__ import annotations

import math
import struct
from collections import Counter

from .pc_domains import PcDomainReader, PcReadError
from .pc_garrison_data import ScenePending, child, identifier, record_issue
from core.emulator.stage_global_state.memory import ReadFailure


_STATS = ('maxHp', 'attack', 'defense', 'resistance')
_OPTIONAL_FAILURE = (OSError, PcReadError, ReadFailure, UnicodeError)


def _attributes(domain, owners):
    mem = domain.memory
    cache_offset = domain._offset('AttributesFields', 'M_CACHED_DATA')
    dirty_offset = domain._offset('AttributesFields', 'M_DIRTY_MASK')
    size = max(cache_offset, dirty_offset) + 8
    before = domain._typed_blocks((p for p in owners if mem.is_ptr(p)), 'Attributes', size)
    caches = {owner: struct.unpack_from('<Q', raw, cache_offset)[0] for owner, raw in before.items()}
    # The legacy domain needs the first four entries of the attribute cache.
    arrays = domain._typed_blocks(caches.values(), 'ObscuredFP[]', 0x20 + len(_STATS) * 0x28)
    values = {}
    for address, raw in arrays.items():
        bounds, count = struct.unpack_from('<QQ', raw, 0x10)
        if not bounds and len(_STATS) <= count <= 256:
            values[address] = domain._decode_attributes(raw[0x20:], len(_STATS), range(len(_STATS)))
    after = domain._typed_blocks(before, 'Attributes', size)
    result = {}
    for owner, cache in caches.items():
        if (owner not in after or cache not in values
                or cache != struct.unpack_from('<Q', after[owner], cache_offset)[0]):
            continue
        # Omit each entry whose cache was dirty at either end of the observation.
        dirty = (struct.unpack_from('<Q', before[owner], dirty_offset)[0]
                 | struct.unpack_from('<Q', after[owner], dirty_offset)[0])
        result[owner] = {key: values[cache][i] for i, key in enumerate(_STATS)
                         if i in values[cache] and not dirty & (1 << i)}
    return result


def _skills(domain, unit):
    mem = domain.memory
    slot = unit + domain._offset('EnemyFields', 'M_ALL_SKILLS')
    array = mem.pointer(slot)
    if not array:
        raise ScenePending('scene_pending')
    if not mem.is_ptr(array) or mem.pointer(array + 0x10):
        raise PcReadError('garrison_enemy_skill_array_unavailable')
    skills = mem.reference_array(array, 'EnemySkill[]', 32)
    for skill in skills:
        domain._typed_memory.derived_identity(mem.pointer(skill), 'EnemySkill', 'Torappu.Battle')
    layout = domain._field_layout('EnemySkillFields', dict(DATA='u64', OWNER='u64'))
    links = layout.read_many(mem, skills)
    keys = []
    for link in links:
        if link['OWNER'] != unit:
            raise PcReadError('garrison_enemy_skill_owner_changed')
        data = link['DATA']
        mem.expect(data, 'ESkillData')
        key = mem.pointer(data + domain._offset('ESkillDataFields', 'PREFAB_KEY'))
        if not mem.is_ptr(key):
            raise PcReadError('garrison_enemy_skill_key_unavailable')
        keys.append(key)
    mem.read_ustrings(keys)
    names = [mem.read_ustring(key) for key in keys]
    if (layout.read_many(mem, skills) != links or mem.pointer(slot) != array
            or mem.reference_array(array, 'EnemySkill[]', 32) != skills):
        raise PcReadError('garrison_enemy_skills_changed')
    return names


def _unit_headers(mem, members):
    # BattleObject's instanceUid and inited/borned flags in the verified PC build.
    rows = mem.batch_read([(p, 0x26) for p, _ in members])
    return [struct.unpack('<Q16xI8xBB', raw) if raw is not None else None for raw in rows]


def _self_area_units(domain, candidates, owners):
    """Resolve the simulation tile before fetching names, HP or attribute caches."""
    mem = domain.memory
    tile_slot = domain._offset('EnemyFields', 'M_CURRENT_TILE')
    tile_links = mem.batch_read([(p + tile_slot, 8) for p, _ in candidates])
    selected, unresolved = [], []
    for member, raw in zip(candidates, tile_links):
        local = owners.get(struct.unpack('<Q', raw)[0]) if raw is not None else None
        if local is None:
            unresolved.append(member[0])
        elif local:
            selected.append(member)
    # Finished units can already have detached from their tile. A live unit with
    # unknown ownership invalidates the sample; it must never become an empty row.
    if unresolved:
        finish = domain._offset('EntityFields', 'FINISH_REASON')
        reasons = mem.batch_read([(p + finish, 4) for p in unresolved])
        if any(raw is None or raw == bytes(4) for raw in reasons):
            raise PcReadError('garrison_enemy_area_unavailable')
    # Preserve the full roster's active UID uniqueness check even across seats.
    counts = Counter(uid for _, uid in candidates)
    if len(counts) != len(candidates) or 0 in counts:
        suspects = [(p, uid) for p, uid in candidates if counts[uid] > 1 or not uid]
        finish = domain._offset('EntityFields', 'FINISH_REASON')
        reasons = mem.batch_read([(p + finish, 4) for p, _ in suspects])
        if any(raw is None for raw in reasons):
            raise PcReadError('garrison_enemy_header_unavailable')
        active = [uid for (_, uid), raw in zip(suspects, reasons) if raw == bytes(4)]
        if 0 in active or len(set(active)) != len(active):
            raise PcReadError('garrison_enemy_identity_invalid')
    return selected


def _sample(domain, members, *, preview, issues=None, tiles=None):
    mem = domain.memory
    headers = _unit_headers(mem, members)
    candidates = []
    for (unit, uid), header in zip(members, headers):
        if header is None:
            raise PcReadError('garrison_enemy_header_unavailable')
        klass, observed_uid, initialized, born = header
        if uid != observed_uid:
            if preview:  # ObjectPtr can retain a recycled target.
                continue
            raise PcReadError('garrison_enemy_identity_changed')
        if initialized == born == 1:
            if preview:
                domain._typed_memory.derived_identity(klass, 'Enemy', 'Torappu.Battle')
            candidates.append((unit, uid))
    checked_members = candidates
    if tiles is not None:
        candidates = _self_area_units(domain, checked_members, tiles)
    layout = domain._field_layout('EntityFields', dict(ID='u64', M_HP='i64', M_ATTRIBUTES='u64', FINISH_REASON='i32'))
    addresses = [unit for unit, _ in candidates]
    bodies = layout.read_many(mem, addresses)
    active = [(unit, uid, data) for (unit, uid), data in zip(candidates, bodies) if not data['FINISH_REASON']]
    uids = {uid for _, uid, _ in active}
    if 0 in uids or len(uids) != len(active):
        raise PcReadError('garrison_enemy_identity_invalid')
    mem.read_ustrings(data['ID'] for _, _, data in active)
    stats = _attributes(domain, (data['M_ATTRIBUTES'] for _, _, data in active))
    positions = {}
    if not preview:
        pos = domain._offset('EnemyFields', 'M_POS_IN_LAST_FRAME')
        blocks = mem.batch_read([(unit + pos, 8) for unit, _, _ in active])
        for (unit, _, _), block in zip(active, blocks):
            if block is not None:
                x, y = struct.unpack('<ff', block)
                if all(math.isfinite(v) and abs(v) < 1000 for v in (x, y)):
                    positions[unit] = {'x': x, 'y': y}
    rows = []
    for unit, uid, data in active:
        row = dict(enemyId=identifier(mem, data['ID']), hp=data['M_HP'] / 2**32)
        row.update(stats.get(data['M_ATTRIBUTES'], {}))
        if preview:
            row['instanceUid'] = uid
            try:
                row['skills'] = _skills(domain, unit)
            except _OPTIONAL_FAILURE as error:
                record_issue(issues,'previewSkills',error)
        else:
            row.update(id=str(uid), position=positions.get(unit))
        rows.append(row)
    if tiles is not None and _self_area_units(domain, checked_members, tiles) != candidates:
        raise PcReadError('garrison_enemy_sample_changed')
    if layout.read_many(mem, addresses) != bodies or _unit_headers(mem, members) != headers:
        raise PcReadError('garrison_enemy_sample_changed')
    return rows


def live_enemies(domain: PcDomainReader, controller: int, *, tiles=None) -> list[dict]:
    members, verify = domain._unit_roster(controller, 'enemy')
    if len(members) > 384:
        raise PcReadError('garrison_enemy_roster_overflow')
    rows = _sample(domain, members, preview=False, tiles=tiles)
    verify()
    return rows


def _preview_refs(mem, manager):
    mem.expect(manager, 'AutoChessGameManager')
    area = child(mem, manager, 0x70, 'AutoChessMapAreaManager')
    preview = child(mem, manager, 0x88, 'AutoChessEnemyPreviewManager')
    lists = mem.unpack(preview + 0x38, '<QQ')
    if not any(lists):
        raise ScenePending('scene_pending')
    return area, preview, lists, tuple(mem.list_records(p, '<QI4x', limit=96) for p in lists)


def preview_units(domain: PcDomainReader, manager: int, issues=None) -> list[dict]:
    mem = domain.memory
    sources = _preview_refs(mem, manager)
    members = sorted({(p, uid) for entries in sources[3] for p, uid in entries if mem.is_ptr(p) and uid})
    rows = _sample(domain, members, preview=True, issues=issues)
    if sources != _preview_refs(mem, manager):
        raise PcReadError('garrison_preview_members_changed')
    return rows
