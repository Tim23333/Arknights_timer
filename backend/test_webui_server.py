"""Real loopback HTTP regression tests; no Qt or simulator dependency."""

import concurrent.futures
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.app.services.webui_server import WebUiServer
from backend.app.services.webui_stream import LatestStream


class WebUiServerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='http-data-')
        self.addCleanup(directory.cleanup)
        isolation = patch.dict(os.environ, {'BREEZE_DATA_ROOT': str(Path(directory.name) / 'data')})
        isolation.start()
        self.addCleanup(isolation.stop)
        self.generation = 0
        self.commands = []

        def commit(fields, generation):
            self.generation += 1
            return {'generation': self.generation, 'fields': fields}

        def command(action, params):
            if action == 'invalid':
                raise ValueError('未知命令')
            if action == 'timeout':
                raise TimeoutError('主线程未响应')
            self.commands.append((action, params))
            return {'ok': True, 'message': action}

        self.stream = LatestStream()
        self.stream.publish('clock', {'gameTime': 0, 'fixedFrame': 0})
        self.server = WebUiServer(lambda: {'clock': {'gameTime': 0}},
                                  lambda: {'generation': self.generation, 'fields': {}},
                                  commit, command, lambda name: '# ' + name,
                                  streams={'clock': self.stream})
        self.url = self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_access_log_omits_local_query_and_resource_names(self):
        with self.assertLogs('backend.app.services.webui_server', level='DEBUG') as logs:
            self.request('api/health?client=private-window-name')
            self.request('private-media-name.png')
        text = '\n'.join(logs.output)
        self.assertNotIn('private-window-name', text)
        self.assertNotIn('private-media-name', text)
        self.assertIn('404', text)

    def test_versioned_resource_http_errors_identify_missing_invalid_and_incompatible_data(self):
        from io import BytesIO
        from zipfile import ZipFile
        missing = '0' * 64
        for path in ('api/deployment/stages', 'api/stage-simulator/tables',
                     'api/resources/map-visuals', 'api/resources/roguelike-catalog'):
            status, body, _ = self.request(f'{path}?snapshot={missing}')
            self.assertEqual((status, json.loads(body)['code']), (404, 'DATA.RESOURCE_MISSING'), path)
        status, body, _ = self.request('api/resources/map-visuals?snapshot=bad_id')
        self.assertEqual((status, json.loads(body)['code']), (400, 'UI.REQUEST_REJECTED'))
        zipped = BytesIO()
        with ZipFile(zipped, 'w') as archive:
            archive.writestr('snapshot.json', '{"version":99}')
        for content, expected in ((b'not a zip', (400, 'DATA.RESOURCE_INVALID')),
                                  (zipped.getvalue(), (409, 'DATA.RESOURCE_INCOMPATIBLE'))):
            status, body, _ = self.request('api/resources/install', raw=content,
                                           headers={'Content-Type': 'application/octet-stream'})
            self.assertEqual((status, json.loads(body)['code']), expected)

    def test_unsupported_api_method_returns_the_json_error_contract(self):
        request = Request(self.url + 'api/policy', method='DELETE')
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=3)
        with caught.exception as response:
            self.assertEqual(response.code, 501)
            self.assertEqual(json.load(response)['code'], 'UI.REQUEST_REJECTED')

    def test_running_command_timeout_carries_its_own_code(self):
        from backend.app.errors import UiError

        def already_running(action, params):
            raise UiError('UI.COMMAND_OUTCOME_UNKNOWN')

        self.server._command = already_running
        status, body, _ = self.request('api/command', {'action': 'export'})
        self.assertEqual((status, json.loads(body)['code']), (504, 'UI.COMMAND_OUTCOME_UNKNOWN'))

    def test_roguelike_workspace_accepts_only_the_verified_current_run_and_node(self):
        from backend.app.storage import WorkspaceStorage

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server._workspaces = WorkspaceStorage(Path(directory.name) / 'workspaces.sqlite3')
        run_id = 'a' * 32
        level = 'Obt/Roguelike/RO6/level_rogue6_2-5'
        meta = {'captureSource': 'pc', 'policyGeneration': 0, 'collectionState': 'current'}
        parts = {'roguelike': {'meta': meta, 'topicId': 'rogue_6', 'settingsRunId': run_id, 'runId': 'live-a',
                              'floor': 2, 'currentNode': {'x': 1, 'y': 2}},
                 'stage': {'meta': {**meta, 'sessionId': 'battle-a'}, 'stage': {'levelId': level}}}
        self.server._workspace_sources = lambda: ('pc', 0, parts)
        scope = {'topic': 'rogue_6', 'storageId': run_id, 'runId': 'live-a', 'generation': 0, 'sessionId': 'battle-a'}
        path = 'api/workspaces/roguelike'
        node_key = json.dumps([level, 2, '1', '2'], separators=(',', ':'))

        status, body, _ = self.request(path, {'op': 'write', 'scope': scope, 'revision': 0,
                                             'data': {'run': {'difficulty': 5}, 'node': {'variant': 'elite'},
                                                      'nodeKey': node_key}})
        self.assertEqual(status, 200, body)
        status, body, _ = self.request(path, {'op': 'read', 'scope': scope})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['data']['nodes'][node_key], {'variant': 'elite'})
        wrong_run = {**scope, 'storageId': 'b' * 32}
        with self.assertLogs('backend.app.services.webui_server', level='WARNING') as logs:
            status, body, _ = self.request(path, {'op': 'read', 'scope': wrong_run})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)['scope'], 'roguelike')
        self.assertEqual(logs.records[0].evt, 'webui.workspaces.post')
        self.assertEqual(logs.records[0].scope, 'roguelike')
        self.assertEqual(self.request(path, {'op': 'read', 'scope': {**scope, 'runId': 'old-live-instance'}})[0], 409)
        parts['roguelike']['currentNode'] = {'x': 4, 'y': 2}
        self.assertEqual(self.request(path, {'op': 'write', 'scope': scope,
                                             'data': {'run': {}, 'node': {}, 'nodeKey': node_key}})[0], 409)
        parts['roguelike']['currentNode'] = {'x': 1, 'y': 2, 'zoneId': 'zone_2', 'nodeId': 'instance_1',
                                              'battle': {'stageId': 'ro6_n_2_5', 'levelId': level}}
        parts['stage']['stage']['stageId'] = 'ro6_n_2_5'
        exact_node_key = json.dumps([level.lower(), 'ro6_n_2_5', 'zone_2', 'instance_1'], separators=(',', ':'))
        status, body, _ = self.request(path, {'op': 'write', 'scope': scope,
                                             'data': {'run': {'difficulty': 5}, 'node': {'floor': 4},
                                                      'nodeKey': exact_node_key}})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['data']['nodes'], {node_key: {'variant': 'elite'}, exact_node_key: {'floor': 4}})
        parts['roguelike']['currentNode']['nodeId'] = 'instance_2'
        self.assertEqual(self.request(path, {'op': 'write', 'scope': scope,
                                             'data': {'run': {}, 'node': {}, 'nodeKey': exact_node_key}})[0], 409)
        parts['roguelike']['currentNode'].update(nodeId='instance_1',
                                                 battle={'stageId': 'ro6_n_1_1', 'levelId': level})
        self.assertEqual(self.request(path, {'op': 'write', 'scope': scope,
                                             'data': {'run': {}, 'node': {}, 'nodeKey': exact_node_key}})[0], 409)
        self.assertEqual(self.request(path, {'op': 'read', 'scope': scope},
                                      headers={'Origin': 'https://other.invalid'})[0], 403)

    def test_roguelike_conditions_save_before_combat_and_reject_a_previous_node(self):
        from backend.app.storage import WorkspaceStorage

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server._workspaces = WorkspaceStorage(Path(directory.name) / 'workspaces.sqlite3')
        meta = {'captureSource': 'pc', 'policyGeneration': 0, 'collectionState': 'current'}
        run = {'meta': meta, 'topicId': 'rogue_6', 'settingsRunId': 'stable-run', 'runId': 'live-a'}
        parts = {'roguelike': run, 'stage': {'meta': {**meta, 'collectionState': 'unavailable'}}}
        self.server._workspace_sources = lambda: ('pc', 0, parts)
        base = {'topic': 'rogue_6', 'storageId': 'stable-run', 'runId': 'live-a', 'generation': 0}
        path = 'api/workspaces/roguelike'

        def save(scope, data, revision=None):
            return self.request(path, {'op': 'write', 'scope': {**base, **scope}, 'revision': revision, 'data': data})

        status, body, _ = save({'editMode': 'run'}, {'run': {'difficulty': 8}}, 0)
        self.assertEqual(status, 200, body)
        revision = json.loads(body)['revision']
        stage = {'stageId': 'ro6_n_3_4', 'levelId': 'Obt/Roguelike/RO6/level_rogue6_3-4', 'variant': 'elite'}
        node = {'nodeId': 'node_a', 'zoneId': 'zone_3', 'battle': stage}
        run['selectedNode'] = node
        key = json.dumps([stage['levelId'].lower(), stage['stageId'], 'zone_3', 'node_a'], separators=(',', ':'))
        scope = {'editMode': 'node', 'nodeVariant': 'elite'}
        patch = {'run': {'difficulty': 9}, 'nodeKey': key, 'node': {'floor': 4}}
        self.assertEqual(save({'editMode': 'run'}, patch, revision)[0], 409)
        status, body, _ = save(scope, patch, revision)
        self.assertEqual(status, 200, body)
        revision = json.loads(body)['revision']
        self.assertEqual(json.loads(body)['data']['nodes'], {key: {'floor': 4}})
        legacy = {'version': 1, 'run': {'difficulty': 5}}
        older = {**parts, 'roguelike': {**run, 'runId': 'previous-run'}}
        for op in ('read', 'verify', 'migrate'):
            snapshots = iter([parts, older])
            self.server._workspace_sources = lambda: ('pc', 0, next(snapshots))
            self.assertEqual(self.request(path, {'op': op, 'scope': base, 'data': legacy})[0], 409)
        self.server._workspace_sources = lambda: ('pc', 0, parts)
        status, body, _ = self.request(path, {'op': 'read', 'scope': base})
        self.assertEqual(status, 200, body)
        self.assertFalse(json.loads(body)['migrationComplete'])
        for stale in ({**node, 'nodeId': 'node_b'}, None):
            run['selectedNode'] = stale
            self.assertEqual(save(scope, {**patch, 'run': {'difficulty': 1}}, revision)[0], 409)
        run['event'] = {'stepId': 'pending'}
        run['pendingBattle'] = {**stage, 'nodeId': 'node_a', 'zoneId': 'zone_3'}
        self.assertEqual(save({**scope, 'nodeVariant': 'normal'}, patch, revision)[0], 409)
        status, body, _ = save(scope, patch, revision)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['data']['run'], {'difficulty': 9})
        revision = json.loads(body)['revision']
        moved = {**parts, 'roguelike': {**run, 'pendingBattle': {**run['pendingBattle'], 'nodeId': 'node_b'}}}
        snapshots = iter([parts, moved])
        self.server._workspace_sources = lambda: ('pc', 0, next(snapshots))
        self.assertEqual(save(scope, {**patch, 'run': {'difficulty': 1}}, revision)[0], 409)
        self.server._workspace_sources = lambda: ('pc', 0, parts)
        parts['stage'] = {'meta': {**meta, 'sessionId': 'new-battle'}, 'stage': stage}
        self.assertEqual(save(scope, patch, revision)[0], 409)
        run['runId'] = 'reattached-reader'
        status, body, _ = self.request(path, {'op': 'read', 'scope': {**base, 'runId': run['runId']}})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['data']['run'], {'difficulty': 9})
        self.assertEqual(json.loads(body)['data']['nodes'], {key: {'floor': 4}})

    def test_deployment_draft_uses_resource_errors_without_committing(self):
        from backend.app.storage import WorkspaceStorage

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server._workspaces = WorkspaceStorage(Path(directory.name) / 'workspaces.sqlite3')
        data = {'key': 'level:normal', 'plan': {}, 'snapshotId': 'b' * 64,
                'squad': {}, 'squadSnapshotId': None, 'updateLegacySquad': True}
        path = 'api/workspaces/deployment'
        with patch.object(self.server._resources, 'retain', side_effect=ValueError('checksum mismatch')):
            status, body, _ = self.request(path, {'op': 'write', 'revision': 0, 'data': data},
                                           headers={'X-Breeze-Event-Scope': 'roguelike'})
        self.assertEqual(status, 400, body)
        self.assertEqual(json.loads(body)['code'], 'DATA.RESOURCE_INVALID')
        self.assertEqual(json.loads(body)['scope'], 'roguelike')
        status, body, _ = self.request(path, {'op': 'read'})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['data']['plans'], {})
        self.assertEqual(json.loads(body)['revision'], 0)

    def test_callback_trace_preserves_location_without_the_request_value(self):
        def failed_callback(action, params):
            raise RuntimeError(params['note'])
        self.server._command = failed_callback
        with self.assertLogs('backend.app.services.webui_server', level='ERROR') as logs:
            status, body, _ = self.request('api/command', {'action': 'preview', 'params': {'note': 'private-reference-42'}})
        self.assertEqual((status, json.loads(body)['code']), (503, 'UI.ACTION_FAILED'))
        trace = '\n'.join(logs.output)
        self.assertIn('failed_callback', trace)
        self.assertIn('RuntimeError', trace)
        self.assertNotIn('private-reference-42', trace)

    def request(self, path, body=None, headers=None, raw=None):
        request_headers = headers or {}
        data = None
        if body is not None or raw is not None:
            data = raw if raw is not None else json.dumps(body).encode()
            request_headers = {'Content-Type': 'application/json', **request_headers}
        request = Request(self.url + path.lstrip('/'), data=data, headers=request_headers)
        # 全量并发跑测试时，Windows 偶发把本地回环连接判为中止（10053）；
        # 同一请求重试一次即可区分"真失败"与"本机 socket 抖动"。
        for attempt in range(2):
            try:
                with urlopen(request, timeout=5) as response:
                    return response.status, response.read(), response.headers
            except HTTPError as error:
                return error.code, error.read(), error.headers
            except (ConnectionError, TimeoutError):
                if attempt:
                    raise
                time.sleep(0.05)

    def test_editor_loads_bundled_scripts_from_its_own_directory(self):
        from html.parser import HTMLParser
        from urllib.parse import urljoin, urlsplit

        class Resources(HTMLParser):
            references = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'script' and attrs.get('src'):
                    self.references.append(attrs['src'])
                if tag == 'link' and attrs.get('rel') == 'stylesheet':
                    self.references.append(attrs['href'])

        status, markup, _ = self.request('/timeline-tool/')
        self.assertEqual(status, 200)
        resources = Resources()
        resources.feed(markup.decode())
        self.assertTrue(resources.references)
        for ref in resources.references:
            path = urlsplit(urljoin(self.url + 'timeline-tool/', ref)).path
            self.assertTrue(path.startswith(('/timeline-tool/', '/assets/')))
            self.assertEqual(self.request(path)[0], 200)
        self.assertEqual(self.request('/timeline-tool/%2e%2e/webui/index.html')[0], 404)

    def test_assets_and_state_have_same_origin_and_no_mock_clock(self):
        status, body, headers = self.request('/api/state')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['clock']['gameTime'], 0)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        status, body, headers = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn('<title>微风的工具包</title>', body.decode())
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        status, body, _ = self.request('/app/workbench.mjs')
        self.assertEqual(status, 200)
        self.assertIn(b'/api/state', body)
        status, body, headers = self.request('/shared/components/tableLayout.mjs')
        self.assertEqual(status, 200)
        self.assertIn(b'createTableLayout', body)
        self.assertIn('text/javascript', headers['Content-Type'])

    def test_policy_generation_serializes_two_competing_commits(self):
        payload = {'generation': 0, 'fields': {'enemy.hp': {'collect': False}}}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.request('/api/policy', payload)[0], range(2)))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(self.generation, 1)

    def test_origin_host_and_path_traversal_rejected(self):
        self.assertEqual(self.request('/api/state', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/command', {'action': 'enemy-scan'}, {'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/state', headers={'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.request('/%2e%2e/backend/desktop_app.py')[0], 404)
        self.assertEqual(self.request('/..%5cbackend%5cdesktop_app.py')[0], 404)
        self.assertEqual(self.request('/.git/config')[0], 404)
        self.assertEqual(self.request('/api/docs/../state')[0], 404)

    def test_json_validation_and_command_failures_are_real(self):
        self.assertEqual(self.request('/api/command', raw=b'null')[0], 400)
        self.assertEqual(self.request('/api/command', raw=b'{broken')[0], 400)
        self.assertEqual(self.request('/api/command', {'action': 'enemy-scan'}, {'Content-Type': 'text/plain'})[0], 400)
        self.assertEqual(self.request('/api/command', {'action': 'invalid'})[0], 400)
        self.assertEqual(self.request('/api/command', {'action': 'timeout'})[0], 503)
        self.assertEqual(self.request('/api/command', {'action': 'enemy-scan', 'params': []})[0], 400)
        self.assertEqual(self.request('/api/command', {'action': 'enemy-scan', 'params': {'force': True}})[0], 200)
        self.assertEqual(self.commands, [('enemy-scan', {'force': True})])
        self.assertEqual(self.request('/api/command', raw=b'x' * 262145)[0], 413)
        self.assertEqual(self.request('/api/policy', {'generation': True, 'fields': {}})[0], 400)

    def test_docs_are_returned_as_text_for_safe_markdown_rendering(self):
        status, data, _ = self.request('/api/docs/guide')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {'markdown': '# guide'})

    def test_stream_admission_preserves_command_slots_and_reconnect_gets_latest(self):
        connections = []
        try:
            for _ in range(4):
                response = urlopen(self.url + 'api/stream/clock', timeout=2)
                connections.append(response)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                packet = json.loads(response.readline()[6:])
                self.assertEqual(packet['data']['fixedFrame'], 0)
            self.assertEqual(self.request('/api/stream/clock')[0], 503)
            self.assertEqual(self.request('/api/command', {'action': 'still-responsive'})[0], 200)
            self.assertEqual(self.request('/api/stream/unknown')[0], 404)
            self.assertEqual(self.request('/api/stream/clock', headers={'Origin': 'https://evil.example'})[0], 403)
            self.stream.publish('clock', {'fixedFrame': 200})
            while line := connections[0].readline():
                if line.startswith(b'data: '):
                    packet = json.loads(line[6:])
                    break
            self.assertEqual(packet['data']['fixedFrame'], 200)
        finally:
            for response in connections:
                response.close()


if __name__ == '__main__':
    unittest.main()
