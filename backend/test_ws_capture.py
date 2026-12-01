"""WebSocket 测试前端的纯逻辑回归测试。"""
from __future__ import annotations

import asyncio
import unittest

from backend.ws_capture import (
    DEFAULT_OUTPUT_DIR,
    MonitorState,
    _connect_with_cancellation,
    _contains_internal_address,
    capture,
)


class MonitorStateTests(unittest.TestCase):
    def test_output_failure_still_closes_both_monitor_connections(self):
        from unittest.mock import AsyncMock, patch
        game, ops = AsyncMock(), AsyncMock()
        game.recv.return_value = ops.recv.return_value = '{}'
        with patch('backend.ws_capture.NdjsonWriter') as writer, patch(
                'backend.ws_capture._connect_with_cancellation', side_effect=[game, ops]):
            writer.return_value.write.return_value = 2
            writer.return_value.close.side_effect = OSError('flush failed')
            with self.assertRaises(OSError):
                asyncio.run(capture(1, DEFAULT_OUTPUT_DIR, stop_requested=lambda: True))
        game.close.assert_awaited_once()
        ops.close.assert_awaited_once()

    def test_default_runtime_storage_is_under_user_data_root(self):
        self.assertEqual(DEFAULT_OUTPUT_DIR.name, "websocket-monitor")
        self.assertTrue(DEFAULT_OUTPUT_DIR.is_absolute())

    def test_rng_address_is_exposed_as_a_monitor_warning(self):
        state = MonitorState()
        state.observe({
            "type": "rng.updated",
            "data": {"by_role": {"imp": {"obj": "0x1234"}}},
        }, 128)

        self.assertEqual(state.messages, 1)
        self.assertEqual(state.topic_counts["rng.updated"], 1)
        self.assertTrue(state.warnings)
        self.assertTrue(_contains_internal_address({"value": "0x1234"}))
        self.assertTrue(_contains_internal_address({
            "status": "BattleController=0x7994bd87d5e8",
        }))
        self.assertTrue(_contains_internal_address({"time_address": "hidden"}))
        self.assertFalse(_contains_internal_address({"value": "safe"}))

    def test_connection_handshake_stops_when_the_window_requests_close(self):
        async def scenario():
            connected = asyncio.Event()
            writers = []

            async def hold_handshake(_reader, writer):
                writers.append(writer)
                connected.set()
                await asyncio.Future()

            server = await asyncio.start_server(hold_handshake, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            stopped = False
            try:
                connection = asyncio.create_task(_connect_with_cancellation(
                    f"ws://127.0.0.1:{port}", lambda: stopped))
                await connected.wait()
                stopped = True
                self.assertIsNone(await asyncio.wait_for(connection, timeout=0.5))
            finally:
                for writer in writers:
                    writer.close()
                    await writer.wait_closed()
                server.close()
                await server.wait_closed()

        asyncio.run(scenario())
