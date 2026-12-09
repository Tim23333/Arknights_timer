"""Exercise exact local board bindings and HTTP resource snapshot pinning."""

from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile

from backend.app.services.deployment_pack import DEPLOYMENT_PACK_PATH, DeploymentPack
from backend.app.services.resource_versions import ResourceVersions
from backend.app.services.stage_simulator import PACK_PATH, StageSimulatorPack
from backend.app.services.webui_server import WebUiServer


STAGE = 'ro6_n_3_4'
ELITE = 'ro6_e_3_4'
LEAF = 'level_rogue6_3-4'
BASE = f'obt/roguelike/ro6/{LEAF}'
REPLACEMENT = f'obt/roguelike/ro6/levelreplacers/{LEAF}_r1'
KEY = f'{LEAF}.json:0'


def archive(members):
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as handle:
        for name, content in members.items():
            handle.writestr(name, json.dumps(content))
    return buffer.getvalue()


def playback(revision):
    return archive({
        'manifest.json': {'version': 1, 'revision': revision, 'models': {}, 'remapped': {}, 'stages': [
            {'id': STAGE, 'levelId': LEAF, 'file': f'{LEAF}.json', 'row': 0},
        ]},
        f'stages/{LEAF}.json': {'id': STAGE, 'levelId': LEAF, 'testRevision': revision},
        'tables/enemy_database.json': {'testRevision': revision},
        'tables/enemy_skills.json': {},
        'tables/term_desc.json': {},
        'tables/traps.json': {},
        'tables/traps_skills.json': {},
        'assets/fonts/noto_sans_regular.json': {'testRevision': revision},
    })


def deployment():
    return archive({
        'stages.json': {'version': 1, 'stages': [
            {'id': STAGE, 'path': BASE, 'aliases': [ELITE]},
            {'id': STAGE, 'path': REPLACEMENT, 'aliases': [ELITE]},
        ]},
        'operators.json': {'units': {}, 'skills': {}},
        f'levels/{BASE}.json': {'map': [[0, 0]]},
        f'levels/{REPLACEMENT}.json': {'map': [[1, 1]], 'stage': {'id': 'obsolete', 'path': BASE}},
    })


def descriptor(payload):
    return {'sha256': sha256(payload).hexdigest(), 'bytes': len(payload)}


def manifest(simulation, levels, revision):
    return json.dumps({'version': 1, 'revision': revision,
                       'game': {'region': 'CN', 'clientVersion': '2.8', 'resVersion': 'fixture'},
                       'packs': {
                           'simulation': {'files': {f'resources/{PACK_PATH.as_posix()}': descriptor(simulation)}},
                           'levels': {'files': {f'resources/{DEPLOYMENT_PACK_PATH.as_posix()}': descriptor(levels)}},
                       }})


class StageSimulatorResourceTests(unittest.TestCase):
    def test_bundled_summon_actions_resolve_their_stage_resources(self):
        path = Path(__file__).resolve().parents[1] / 'resources' / PACK_PATH
        with ZipFile(path) as pack:
            manifest = json.loads(pack.read('manifest.json'))
            templates = json.loads(pack.read('tables/enemy_database.json'))
            traps = json.loads(pack.read('tables/traps.json'))
            parsed = {}
            scene = None
            missing_placements = set()
            for entry in manifest['stages']:
                file = entry['file']
                if file not in parsed:
                    group = json.loads(pack.read(f'stages/{file}'))
                    parsed[file] = group.get('data', [group])
                config = parsed[file][entry['row']]
                if config.get('previewOnly') or not config.get('branches'):
                    continue
                level = config['levelId']
                if level == 'level_rogue6_b-5-b':
                    scene = config
                enemies = {enemy['id']: enemy['prefabKey'] for enemy in config.get('enemies', [])}
                placed = {alias: trap['key'] for trap in config.get('traps', []) for alias in (trap['alias'], trap['key'])}
                routes = config.get('extra_routes') or []
                for branch, definition in config['branches'].items():
                    for phase in definition['phases']:
                        for action in phase['actions']:
                            key = action['key']
                            if not key:
                                continue
                            label = (level, branch, key)
                            if action['actionType'] == 'SPAWN':
                                self.assertIn(enemies.get(key), templates, label)
                                self.assertLess(action['routeIndex'], len(routes), label)
                                self.assertGreaterEqual(action['routeIndex'], 0, label)
                            elif action['actionType'] == 'ACTIVATE_PREDEFINED':
                                if key not in placed:
                                    missing_placements.add(label)
                                else:
                                    self.assertIn(placed[key], traps, label)
            # The pinned upstream declares this action without a predefined placement.
            self.assertLessEqual(missing_placements, {('level_rogue2_b-10', 'frosts', 'trap_010_frosts#1')})
            self.assertIsNotNone(scene)
            self.assertEqual(len(scene['branches']['boss_summon']['phases']), 6)
            self.assertEqual(len(scene['branches']['boss_trap']['phases']), 3)

    def test_invalid_duplicate_stays_out_of_the_equivalent_choices(self):
        entries = [
            {'id': STAGE, 'levelId': LEAF, 'file': f'{LEAF}.json', 'row': 0},
            {'id': STAGE, 'levelId': LEAF, 'file': 'group.json', 'row': 1},
        ]
        config = {'id': STAGE, 'levelId': LEAF}
        root = {'manifest.json': {'stages': entries, 'models': {}},
                f'stages/{LEAF}.json': config, 'stages/group.json': {'data': [config]}}
        with TemporaryDirectory(prefix='breeze-stage-binding-') as scratch:
            path = Path(scratch) / 'stages.zip'
            path.write_bytes(archive(root))
            pack = StageSimulatorPack(path)
            with pack.archive:
                self.assertEqual(pack.equivalent_choices, {})
                self.assertEqual(pack.entry(KEY), entries[0])

    def test_node_identity_and_versioned_detail_tables_and_assets(self):
        with TemporaryDirectory(prefix='breeze-stage-fixture-') as scratch:
            root = Path(scratch)
            art = root / 'resources'
            runtime = root / 'data'
            (art / 'simulator').mkdir(parents=True)
            (art / 'snapshots').mkdir()
            levels, first, second = deployment(), playback(1), playback(2)
            (art / PACK_PATH).write_bytes(first)
            (art / DEPLOYMENT_PACK_PATH).write_bytes(levels)
            (art / 'snapshots/bundled.json').write_text(manifest(first, levels, 1), encoding='utf-8')
            imported = root / 'import.zip'
            with ZipFile(imported, 'w') as handle:
                handle.writestr('snapshot.json', manifest(second, levels, 2))
                handle.writestr(f'objects/sha256/{descriptor(second)["sha256"]}', second)

            with ExitStack() as fixtures:
                fixtures.enter_context(patch.dict('os.environ', {'BREEZE_ART_ROOT': str(art),
                                                                'BREEZE_DATA_ROOT': str(runtime)}))

                def with_closed_archive(pack_type):
                    def open_pack(path):
                        pack = pack_type(path)
                        fixtures.callback(pack.archive.close)
                        return pack
                    return open_pack

                fixtures.enter_context(patch('backend.app.services.stage_simulator._open_pack',
                                             new=with_closed_archive(StageSimulatorPack)))
                fixtures.enter_context(patch('backend.app.services.deployment_pack._open',
                                             new=with_closed_archive(DeploymentPack)))
                server = WebUiServer(dict, dict, None, None, None)
                url = server.start()
                fixtures.callback(server.stop)

                def load(route, **params):
                    query = '?' + urlencode(params) if params else ''
                    with urlopen(f'{url}api/{route}{query}', timeout=5) as response:
                        return json.load(response)

                listing = load('stage-simulator/stages')
                first_id = listing['snapshotId']
                row = listing['stages'][0]
                self.assertEqual(row['levelPath'], BASE)
                self.assertEqual(set(row['stageIds']), {STAGE, ELITE})
                second_id = server._resources.install(imported).id
                server._resources.stage(second_id)
                server._resources = ResourceVersions(art, None, server._resources.root)
                self.assertEqual(load('stage-simulator/stages')['snapshotId'], second_id)
                selected = load('stage-simulator/stage', id=KEY, snapshot=first_id)
                self.assertEqual(selected['snapshotId'], first_id)
                self.assertEqual(selected['selection']['levelPath'], BASE)
                self.assertEqual(selected['config']['testRevision'], 1)
                self.assertEqual(load('stage-simulator/tables', snapshot=first_id)['enemyDatabase']['testRevision'], 1)
                asset = load(f'stage-simulator/asset/snapshot/{first_id}/fonts/noto_sans_regular.json')
                self.assertEqual(asset['testRevision'], 1)
                self.assertEqual(load('deployment/stages', snapshot=first_id)['snapshotId'], first_id)
                replacement = load('deployment/stage', id=REPLACEMENT, snapshot=first_id)
                self.assertEqual(replacement['stage']['path'], REPLACEMENT)
                self.assertEqual(replacement['stage']['id'], STAGE)
                self.assertEqual(replacement['map'], [[1, 1]])
