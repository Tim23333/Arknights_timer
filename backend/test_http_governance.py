"""Combined real HTTP contracts for storage, bounded responses and exports."""
from contextlib import contextmanager
import http.client
from io import BytesIO
import json
from unittest.mock import Mock, patch
import unittest
from urllib.parse import urlsplit

import backend.test_webui_server as _fixture
from backend.app.resource_control.budget import BudgetExceeded, StorageCapacityExceeded


class HttpGovernanceTests(unittest.TestCase):
    setUp = _fixture.WebUiServerTests.setUp
    tearDown = _fixture.WebUiServerTests.tearDown
    request = _fixture.WebUiServerTests.request

    def test_storage_status_and_safe_maintenance_are_real_endpoints(self):
        status, raw, _ = self.request('api/storage/status')
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertEqual(result['schema'], 1)
        self.assertTrue(any(row['id'] == 'storage' for row in result['categories']))
        self.assertIn('freeBytes', result)
        self.assertEqual(self.request('api/storage/maintain', {'path': '../'})[0], 400)
        status, raw, _ = self.request('api/storage/maintain', {})
        self.assertEqual(status, 200)
        self.assertIn('reclaimedBytes', json.loads(raw))

    def test_budget_failure_is_retryable_not_corrupt_resource(self):
        with patch.object(self.server._resources, 'get', side_effect=BudgetExceeded('busy')):
            status, raw, _ = self.request('api/deployment/stages')
        self.assertEqual((status, json.loads(raw)['code']), (503, 'UI.CAPACITY_EXCEEDED'))
        with patch.object(self.server._resources, 'get', side_effect=StorageCapacityExceeded('full')):
            status, raw, _ = self.request('api/deployment/stages')
        self.assertEqual((status, json.loads(raw)['code']), (503, 'STORAGE.CAPACITY_EXCEEDED'))
        with patch('backend.app.services.webui_server.roguelike_catalog', side_effect=BudgetExceeded('busy')):
            from backend.app.services.webui_server import _official_simulator_stages
            with self.assertRaises(BudgetExceeded):
                _official_simulator_stages(None)

    def test_workspace_save_holds_gc_guard_until_transaction_finishes(self):
        active = []

        @contextmanager
        def guard():
            active.append(True)
            try:
                yield
            finally:
                active.pop()

        def handle(*args, **kwargs):
            self.assertTrue(active)
            return {'revision': 1, 'data': None}
        with (patch.object(self.server._resources, 'workspace_guard', guard),
              patch.object(self.server._workspaces, 'handle', handle)):
            self.assertEqual(self.request('api/workspaces/deployment', {'op': 'read'})[0], 200)
        self.assertFalse(active)

    def test_archive_routes_preserve_queries_and_validate_errors(self):
        store = Mock()
        store.operations_page.return_value = {'schema': 1, 'total': 1, 'rows': [{'sourceFrame': 7}]}
        store.shop_identities.return_value = {'schema': 1, 'rows': []}
        self.server._report_store = store
        session = 'a' * 32
        status, raw, _ = self.request(f'api/garrison/operations/{session}?offset=2&limit=3&round=4&version=old')
        self.assertEqual(status, 200)
        store.operations_page.assert_called_once_with(session, 2, 3, 4, 'old')
        self.assertEqual(json.loads(raw)['rows'][0]['sourceFrame'], 7)
        self.assertEqual(self.request(f'api/garrison/operations/{session}?offset=oops')[0], 400)
        self.assertEqual(self.request('api/garrison/shop-identities/invalid')[0], 400)

    def test_chunked_export_uses_http11_and_interrupted_stream_fails(self):
        store = Mock()
        store.export_chunks.return_value = iter((b'{"all":', b'[]}'))
        self.server._report_store = store
        target = urlsplit(self.url)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=4)
        self.addCleanup(connection.close)
        connection.request('GET', '/api/garrison/export/' + 'a' * 32)
        response = connection.getresponse()
        self.assertEqual(response.version, 11)
        self.assertEqual(json.loads(response.read()), {'all': []})
        self.assertIn('attachment;', response.getheader('Content-Disposition'))

        def interrupted():
            yield b'{"all":['
            raise RuntimeError('source vanished')
        store.export_chunks.return_value = interrupted()
        broken = http.client.HTTPConnection(target.hostname, target.port, timeout=4)
        self.addCleanup(broken.close)
        broken.request('GET', '/api/garrison/export/' + 'a' * 32)
        response = broken.getresponse()
        with self.assertRaises(http.client.IncompleteRead):
            response.read()

    def test_legacy_report_queries_preserve_capacity_code(self):
        store = self.server._report_store = Mock()
        store.shop_page.side_effect = store.read.side_effect = BudgetExceeded('busy')
        for endpoint in ('shop-history', 'reports'):
            status, raw, _ = self.request('api/garrison/' + endpoint + '/' + 'a' * 32)
            self.assertEqual((status, json.loads(raw)['code']), (503, 'UI.CAPACITY_EXCEEDED'))

    def test_diagnostic_download_uses_bounded_transport(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as folder:
            artifact = Path(folder) / '会话.zip'
            artifact.write_bytes(b'x' * 71000)
            self.server._download = lambda _: artifact
            status, raw, headers = self.request('api/logs/download?id=a')
            self.assertEqual((status, len(raw)), (200, 71000))
            self.assertIn('filename="diagnostics.zip"', headers['Content-Disposition'])
            self.assertIn("filename*=UTF-8''", headers['Content-Disposition'])
            with self.server._transport.budget.reserve(self.server._transport.budget.limit):
                self.assertEqual(self.request('api/logs/download?id=a')[0], 503)

    def test_oversize_error_keeps_code_and_scope(self):
        from backend.app.services.http_resources import error_json
        data = {'error': '界' * 9000}
        result = json.loads(error_json(data, 'STORAGE.READ_FAILED', 'garrison'))
        self.assertEqual((result['code'], result['scope']), ('STORAGE.READ_FAILED', 'garrison'))
        self.assertLess(len(result['error']), 100)

    def test_request_memory_accounts_structure_and_keeps_sparse_imports_valid(self):
        from backend.app.services.http_resources import RequestMemory
        memory = RequestMemory(300000)
        stream = BytesIO(b'body')
        with self.assertRaises(ValueError):
            memory.read(stream, -1)
        self.assertEqual(stream.tell(), 0)
        sparse = b'{"data":"' + b'x' * 10000 + b'"}'
        raw, hold = memory.read(BytesIO(sparse), len(sparse))
        self.assertEqual(json.loads(raw)['data'], 'x' * 10000)
        self.assertGreater(memory.budget.stats()['reserved'], len(sparse))
        hold.release()
        dense = b'[' + b'0,' * 2000 + b'0]'
        with self.assertRaises(BudgetExceeded):
            memory.read(BytesIO(dense), len(dense))
        self.assertEqual(memory.budget.stats()['reserved'], 0)

    def test_body_budget_released_after_invalid_json(self):
        before = self.server._request_memory.budget.stats()['reserved']
        self.assertEqual(self.request('api/command', raw=b'{broken')[0], 400)
        # Request context may finish just after the error bytes reach the client.
        import time
        until = time.monotonic() + 2
        while self.server._request_memory.budget.stats()['reserved'] != before and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(self.server._request_memory.budget.stats()['reserved'], before)


if __name__ == '__main__':
    unittest.main()
