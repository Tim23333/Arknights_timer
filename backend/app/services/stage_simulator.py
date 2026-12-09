"""Serve individual members of the pinned, read-only stage simulator pack."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import re

from ..errors import DataError, StorageError
from ..resource_control.budget import BudgetExceeded
from ..resource_control.weighted_cache import json_peak, resource_cache
from .deployment_pack import ArchivePack, DeploymentPack, ROGUE_LEVEL, level_key, open_archive_pack
from .resource_paths import bundled_resources_root


_ASSET = re.compile(r'[A-Za-z0-9_.$\[\]/-]{1,240}')
PACK_PATH = Path('simulator/tomimi.zip')
_SKILL_VALUE = re.compile(r'<v\.([%]?)([A-Za-z0-9_]+)>')
_TERM = re.compile(r'\{([A-Za-z0-9_.-]+)\}')
_CONTENT_TYPES = {'.atlas': 'text/plain; charset=utf-8', '.glb': 'model/gltf-binary',
                  '.skel': 'application/octet-stream', '.webp': 'image/webp', '.png': 'image/png'}
_STATUS_NAMES = {
    'stun': '晕眩', 'silence': '沉默', 'sleep': '沉睡', 'freeze': '冻结', 'levitate': '浮空',
    'tremble': '战栗', 'fear': '恐惧', 'palsy': '麻痹', 'attract': '诱导', 'groundbind': '缚地',
    'sluggish': '停顿', 'root': '束缚', 'bind': '束缚',
}
_DAMAGE_TERMS = {'phys': '物理', 'arts': '法术', 'true': '真实'}
_SP_RECOVERY_NAMES = {
    'INCREASE_WHEN_ATTACK': '攻击回复',
    'INCREASE_WHEN_TAKEN_DAMAGE': '被击回复',
    'INCREASE_WITH_TIME': '自动回复',
}


def stage_key(value: str) -> str:
    return value.strip().lower().replace('\\', '/').rsplit('/', 1)[-1].removesuffix('.json')


def _stage_binding(entry: dict, deployment: DeploymentPack | None, official: dict) -> dict:
    level_id = level_key(entry['levelId'])
    if level_id.startswith('roguelike/'):
        level_id = 'obt/' + level_id
    declared = entry.get('levelPath')
    if declared is not None or '/' in level_id:
        full_path = level_key(declared) if isinstance(declared, str) else level_id
        if ROGUE_LEVEL.fullmatch(full_path) and (full_path == level_id or '/' not in level_id
                                                  and stage_key(full_path) == level_id):
            known = deployment.stages.get(full_path) if deployment else None
            ids = (known['id'], *known['aliases']) if known else ()
            return {'levelPath': full_path, 'stageIds': sorted({entry['id'], *ids})}
        return {}
    if deployment is not None:
        candidates = deployment.roguelike_paths.get((level_id, entry['id']), {})
        if len(candidates) == 1:
            path, ids = next(iter(candidates.items()))
            return {'levelPath': path, 'stageIds': sorted(ids)}
    path = level_key(official.get(entry['id'], {}).get('levelId', ''))
    if ROGUE_LEVEL.fullmatch(path) and stage_key(path) == level_id:
        return {'levelPath': path, 'stageIds': [entry['id']]}
    return {}


def simulator_stage_entry(entry: dict, deployment: DeploymentPack | None, official: dict | None = None,
                          canonical: dict | None = None) -> dict:
    metadata = {key: value for key, value in entry.items() if key not in ('levelPath', 'stageIds', 'canonicalSelector')}
    identity = entry['file'], entry['row']
    if canonical and identity in canonical:
        metadata['canonicalSelector'] = canonical[identity]
    return {**metadata, **_stage_binding(entry, deployment, official or {})}


def abilities(items: list) -> Iterator[dict]:
    for item in items:
        if isinstance(item, list):
            yield from abilities(item)
        elif isinstance(item, str):
            yield {'key': item}
        elif isinstance(item, dict):
            yield item


def skill_timing(skill: dict) -> dict[str, str]:
    if skill.get('type') != 'skill':
        return {}
    recovery = _SP_RECOVERY_NAMES.get(skill.get('skillType'))
    if recovery:
        parts = [f'{label}{value:g}' for label, key in (('初始技力 ', 'initSp'), ('消耗 ', 'spCost'))
                 if isinstance(value := skill.get(key), (int, float))]
        return {'timing': ' / '.join(parts), 'timingLabel': recovery} if parts else {}

    initial = skill.get('initCooldown')
    cooldowns = skill.get('cooldowns') or [skill.get('cooldown')]
    cooldown = '/'.join(f'{value:g}' for value in cooldowns if isinstance(value, (int, float)))
    parts = []
    if isinstance(initial, (int, float)):
        parts.append(f'初{initial:g}s')
    if cooldown:
        parts.append(f'后{cooldown}s')
    return {'timing': '(' + ' / '.join(parts) + ')', 'timingLabel': '冷却/秒'} if parts else {}


class StageSimulatorPack(ArchivePack):
    _invalid_archive = '播放资源包内容无效'
    _unreadable_archive = '播放资源包不可读'
    _raise_missing = True

    @staticmethod
    def _parse_index(raw: bytes) -> dict:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError('播放资源索引应为对象')
        return value

    def _load_json(self, reader, member: str) -> dict:
        try:
            return reader(member, self._parse_index)
        except BudgetExceeded:
            raise
        except (KeyError, ValueError) as error:
            raise DataError('DATA.RESOURCE_INVALID', '播放资源索引无效') from error

    def json(self, member: str) -> dict:
        return self._load_json(self._decoded, member)

    def _member_size(self, member: str) -> int:
        try:
            return super()._member_size(member)
        except KeyError as error:
            raise DataError('DATA.RESOURCE_INVALID', '播放资源索引无效') from error

    @property
    def manifest(self) -> dict:
        return self._load_json(self._member_part, 'manifest.json')

    @property
    def stage_index(self) -> dict:
        return self._part('stage_index', json_peak(self._member_size('manifest.json')), self._build_stage_index)

    def _build_stage_index(self) -> dict:
        index = {}
        for entry in self.manifest['stages']:
            index[f"{entry['file']}:{entry['row']}"] = entry
            for key in (entry['id'], entry['levelId'], entry['file']):
                index.setdefault(stage_key(key), entry)
        return index

    @property
    def enemies(self) -> dict:
        return self._load_json(self._member_part, 'tables/enemy_database.json')

    @property
    def skills(self) -> dict:
        return self._load_json(self._member_part, 'tables/enemy_skills.json')

    @property
    def terms(self) -> dict:
        return self._load_json(self._member_part, 'tables/term_desc.json')

    @property
    def traps(self) -> dict:
        return self._load_json(self._member_part, 'tables/traps.json')

    @property
    def portrait_paths(self) -> tuple[str, ...]:
        return self._part('portrait_paths', self.archive.weight, self._build_portrait_paths)

    def _build_portrait_paths(self) -> tuple[str, ...]:
        return tuple(info.filename.removeprefix('assets/') for info in self.archive.infolist()
                     if info.filename.startswith(('assets/images/enemy_icons/', 'assets/images/chara_icons/',
                                                  'assets/images/is/')) and info.filename.endswith('.webp'))

    @property
    def runtime_tables_payload(self) -> bytes:
        # These lookups are shared across maps and loaded only by the original runtime.
        cached = self._parts.get('runtime_tables_payload')
        if cached is not None:
            return cached
        trap_skills = 'tables/traps_skills.json'
        total = sum(self._member_size('tables/' + name + '.json') for name in
                    ('enemy_database', 'enemy_skills', 'traps', 'traps_skills', 'term_desc'))
        tables = {
            'enemyDatabase': self.enemies,
            'enemySkills': self.skills,
            'trapLookup': self.traps,
            'termDesc': self.terms,
        }
        # Holding all input dicts, JSON encoder chunks and its final UTF-8 buffer
        # overlaps. Only the final buffer remains after the temporary reservation.
        return self._part('runtime_tables_payload', json_peak(self._member_size(trap_skills)) + 16 * total,
                          lambda: self._encode_tables(tables, trap_skills))

    def _encode_tables(self, tables: dict, trap_skills: str) -> bytes:
        info = self._member(trap_skills)
        try:
            combined = {**tables, 'trapSkills': self._parse_index(self._extract(info))}
            # Preserve the established endpoint ordering for raw-response consumers.
            combined['termDesc'] = combined.pop('termDesc')
            return json.dumps(combined, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        except (ValueError, TypeError) as error:
            raise DataError('DATA.RESOURCE_INVALID', '播放资源数据无效') from error

    def entry(self, key: str) -> dict | None:
        return self.stage_index.get(stage_key(key))

    def _config(self, entry: dict) -> dict:
        body = self.json('stages/' + entry['file'])
        return body['data'][entry['row']] if 'data' in body else body

    @property
    def equivalent_choices(self) -> dict:
        return self._part('equivalent_choices', self._equivalent_choices_peak, self._equivalent_choices)

    def _equivalent_choices_peak(self) -> int:
        peak = max((member.file_size for member in self.archive.infolist()
                    if member.filename.startswith('stages/')), default=0)
        return json_peak(peak) + json_peak(self._member_size('manifest.json'))

    def _equivalent_choices(self) -> dict:
        groups = {}
        for entry in self.manifest['stages']:
            groups.setdefault((entry['id'], entry['levelId']), []).append(entry)
        result = {}
        for (_, level), entries in groups.items():
            if len(entries) < 2:
                continue
            direct = [entry for entry in entries if entry['row'] == 0 and stage_key(entry['file']) == stage_key(level)]
            if len(direct) != 1:
                continue
            try:
                configs = ({key: value for key, value in self._config(entry).items() if key != 'suffix'}
                           for entry in entries)
                first = next(configs)
                equal = all(other == first for other in configs)
            except (DataError, StorageError, IndexError, KeyError, TypeError, AttributeError):
                # Broken members are reported by their own detail request.
                continue
            # Grouped and standalone entries can differ in label suffix only.
            if equal:
                canonical = f"{direct[0]['file']}:{direct[0]['row']}"
                result.update({(entry['file'], entry['row']): canonical for entry in entries})
        return result

    def stage(self, key: str) -> dict | None:
        entry = self.entry(key)
        if entry is None:
            return None
        config = self._config(entry)
        references = {enemy['prefabKey'] for enemy in config.get('enemies', ())}
        references.update(v for v in (config.get('elite_runes') or {}).get('enemy_replace', {}).values()
                          if isinstance(v, str))
        trap_keys = {trap['key'] for field in ('traps', 'token_cards') for trap in config.get(field, ())}
        models = self.manifest['models']
        return {'config': config,
                'enemies': {k: self.enemies[k] for k in sorted(references) if k in self.enemies},
                'portraits': self.portrait_paths,
                'models': {k: models[k] for k in sorted(references | trap_keys) if k in models},
                'traps': {k: self.traps[k] for k in sorted(trap_keys) if k in self.traps}}

    def asset(self, name: str) -> tuple[bytes, str] | None:
        if not _ASSET.fullmatch(name) or any(part in ('', '.', '..') for part in name.split('/')):
            return None
        stored = self.manifest['remapped'].get(name, name)
        if not isinstance(stored, str) or not _ASSET.fullmatch(stored) or any(
                part in ('', '.', '..') for part in stored.split('/')):
            return None
        suffix = Path(stored).suffix
        media_type = _CONTENT_TYPES.get(suffix)
        if not suffix and stored.startswith('spine/'):
            media_type = 'application/octet-stream'
        if stored == 'fonts/noto_sans_regular.json':
            media_type = 'application/json; charset=utf-8'
        if media_type is None:
            return None
        try:
            data = self.read('assets/' + stored)
        except KeyError:
            return None
        return data, media_type

    def _intelligence_entries(self, *references) -> list[dict]:
        def replace_term(match: re.Match) -> str:
            key = match[1]
            return self.terms.get(key, {}).get('name_zh') or _DAMAGE_TERMS.get(key, match[0])

        rows = []
        for ability in abilities(list(references)):
            skill = {**self.skills.get(ability.get('key'), {}), **ability}
            if skill.get('remove'):
                continue
            tooltip = skill.get('tooltip')
            lines = tooltip.get('zh') if isinstance(tooltip, dict) else None
            if not lines:
                continue
            lines = [lines] if isinstance(lines, str) else lines

            def replace_value(match: re.Match) -> str:
                value = skill.get(match[2])
                return f'{value * (100 if match[1] else 1):g}' if isinstance(value, (int, float)) else match[0]

            text = '\n'.join(_TERM.sub(replace_term, _SKILL_VALUE.sub(replace_value, line)) for line in lines)
            suffix = skill.get('suffix') or {}
            title = suffix.get('zh', '') if isinstance(suffix, dict) else str(suffix)
            row = {'title': title, 'text': text, **skill_timing(skill)}
            if row not in rows:
                rows.append(row)
        return rows

    def intelligence(self, key: str) -> dict | None:
        enemy = self.enemies.get(key)
        if not enemy:
            return None
        levels = enemy.get('stats') or []
        forms = enemy.get('forms') or [{}]
        form_immunities = [[_STATUS_NAMES.get(status, status) for status in (form.get('status_immune') or [])]
                           for form in forms]
        common_immunities = form_immunities[0] if all(items == form_immunities[0] for items in form_immunities) else []
        sections = []
        for index, level in enumerate(levels):
            level_title = f'等级 {index}' if len(levels) > 1 else ''
            specials = level.get('special') or []
            if len(forms) == 1:
                entries = self._intelligence_entries(level.get('traits'), specials, forms[0].get('special'))
                if entries:
                    sections.append({'title': level_title, 'entries': entries})
                continue

            entries = self._intelligence_entries(level.get('traits'))
            if entries:
                sections.append({'title': level_title, 'entries': entries})
            for form_index, (form, immunities) in enumerate(zip(forms, form_immunities)):
                form_specials = specials[form_index] if form_index < len(specials) else None
                entries = self._intelligence_entries(form_specials, form.get('special'))
                immunities = [] if common_immunities or index > 0 else immunities
                if immunities or entries:
                    title = f'{level_title} · 形态 {form_index + 1}' if level_title else f'形态 {form_index + 1}'
                    sections.append({'title': title, 'immunities': immunities, 'entries': entries})
        if not sections and not common_immunities:
            return None
        source_url = (f"{self.manifest['source']}/blob/{self.manifest['revision']}"
                      '/src/lib/data/enemy/enemy_skills.json')
        return {'sourceUrl': source_url, 'immunities': common_immunities, 'sections': sections}


def _open_pack(path: Path) -> StageSimulatorPack:
    return open_archive_pack('simulator-pack', StageSimulatorPack, path)


_open_pack.cache_clear = lambda: resource_cache.clear(lambda key: key[0] == 'simulator-pack')


def simulator_pack(path: Path | None = None) -> StageSimulatorPack | None:
    path = path if path is not None else bundled_resources_root() / PACK_PATH
    return _open_pack(path) if path.is_file() else None
