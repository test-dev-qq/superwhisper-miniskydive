"""MiniSkydive HTTP, WebSocket, and task-event tests."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from support.fake_miniskydive import (
    FakeMiniSkydiveServer,
)
from support.fake_ws import RawWSServer
from support.helpers import make_settings, unused_loopback_url, wait_until

from swms.config import MAX_TRANSCRIPT_CHARS
from swms.errors import ConfigError, MiniSkydiveError, MiniSkydiveUnavailable, SwmsError
from swms.miniskydive import EventStream, MiniSkydiveClient, TaskCollector


class HTTPClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = FakeMiniSkydiveServer()
        self.addCleanup(self.server.close)
        self.settings = make_settings(self.root, self.server.url)
        self.client = MiniSkydiveClient(self.settings)

    def test_health_request_is_clean_loopback(self) -> None:
        health = self.client.health()
        self.assertEqual(health["state"], "idle")
        self.assertTrue(health["dry_run"])
        request = self.server.requests_to("/health")[0]
        self.assertEqual(request["method"], "GET")
        self.assertIn("host", request["headers"])
        self.assertNotIn("origin", request["headers"])
        self.assertNotIn("sec-fetch-site", request["headers"])

    def test_submit_sends_wait_false_json_and_session_headers(self) -> None:
        ack = self.client.submit_text("ms-http-test", "Привіт ; $(echo x)\nline")
        self.assertEqual(ack["status"], "started")
        request = self.server.requests_to("/v1/input/text")[0]
        self.assertEqual(request["method"], "POST")
        payload = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(payload["text"], "Привіт ; $(echo x)\nline")
        self.assertIs(payload["wait"], False)
        self.assertEqual(payload["session_id"], "ms-http-test")
        self.assertEqual(request["headers"]["x-skydive-session-id"], "ms-http-test")
        self.assertNotIn("origin", request["headers"])
        self.assertNotIn("sec-fetch-site", request["headers"])

    def test_local_validation_prevents_requests(self) -> None:
        with self.assertRaises(MiniSkydiveError):
            self.client.submit_text("ms-http-test", "   ")
        with self.assertRaises(MiniSkydiveError):
            self.client.submit_text("ms-http-test", "x" * (MAX_TRANSCRIPT_CHARS + 1))
        with self.assertRaises(ConfigError):
            self.client.submit_text("bad/id", "hello")
        self.assertEqual(self.server.requests, [])

    def test_submit_error_modes_are_single_attempt(self) -> None:
        cases = [
            ("http_error", MiniSkydiveError),
            ("invalid_json", MiniSkydiveError),
            ("not_started", MiniSkydiveError),
            ("abort", SwmsError),
        ]
        for index, (mode, expected) in enumerate(cases):
            with self.subTest(mode=mode):
                self.server.submit_mode = mode
                before = len(self.server.requests_to("/v1/input/text"))
                with self.assertRaises(expected):
                    self.client.submit_text("ms-error-" + str(index), "hello")
                after = len(self.server.requests_to("/v1/input/text"))
                self.assertEqual(after - before, 1)
        self.server.submit_mode = "ok"

    def test_stop_and_session_delete(self) -> None:
        self.client.submit_text("ms-delete-test", "hello")
        self.client.stop("ms-delete-test")
        stop_request = self.server.requests_to("/v1/control/stop")[0]
        self.assertEqual(json.loads(stop_request["body"].decode("utf-8"))["session_id"], "ms-delete-test")
        self.assertEqual(stop_request["headers"]["x-skydive-session-id"], "ms-delete-test")
        self.assertTrue(self.client.delete_session("ms-delete-test"))
        self.assertFalse(self.client.delete_session("ms-delete-test"))
        delete_requests = self.server.requests_to("/v1/sessions/ms-delete-test")
        self.assertEqual([request["method"] for request in delete_requests], ["DELETE", "DELETE"])

    def test_health_and_transport_failures(self) -> None:
        self.server.health_mode = "http_error"
        with self.assertRaises(MiniSkydiveError):
            self.client.health()
        self.server.health_mode = "invalid_json"
        with self.assertRaises(MiniSkydiveError):
            self.client.health()
        self.server.health_mode = "ok"
        offline = MiniSkydiveClient(make_settings(self.root, unused_loopback_url()))
        with self.assertRaises(MiniSkydiveUnavailable):
            offline.health(timeout=1.0)

    def test_non_loopback_settings_are_rejected_by_client(self) -> None:
        bad = make_settings(self.root, "http://example.com:8790")
        with self.assertRaises(ConfigError):
            MiniSkydiveClient(bad)

    def test_stop_failure_is_reported(self) -> None:
        self.server.stop_mode = "http_error"
        with self.assertRaises(MiniSkydiveError):
            self.client.stop("ms-stop-fail")
        self.server.stop_mode = "ok"


class EventStreamTests(unittest.TestCase):
    def connect(self, server: RawWSServer, *, path: str = "/v1/stream?session_id=ms-ws") -> EventStream:
        return EventStream.connect(
            "127.0.0.1",
            server.port,
            path,
            headers=[("X-SkyDive-Session-Id", "ms-ws")],
            timeout=2.0,
        )

    def test_handshake_request_and_event(self) -> None:
        def on_connect(conn):
            conn.send_json({"type": "hello", "data": {"state": "idle"}})

        server = RawWSServer(on_connect)
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        event = stream.recv_event(2.0)
        self.assertEqual(event, {"type": "hello", "data": {"state": "idle"}})
        request = server.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertIn("/v1/stream?session_id=ms-ws", request["target"])
        self.assertEqual(request["headers"]["upgrade"], "websocket")
        self.assertEqual(request["headers"]["sec-websocket-version"], "13")
        self.assertEqual(request["headers"]["x-skydive-session-id"], "ms-ws")
        self.assertNotIn("origin", request["headers"])

    def test_handshake_rejections(self) -> None:
        for mode in ("http_error", "bad_accept"):
            with self.subTest(mode=mode):
                server = RawWSServer(lambda conn: None, handshake_mode=mode)
                self.addCleanup(server.stop)
                with self.assertRaises(MiniSkydiveError):
                    self.connect(server)

    def test_ping_pong_and_fragmented_text(self) -> None:
        observed = []

        def on_connect(conn):
            conn.send_ping(b"ping-payload")
            conn.send_frame(0x1, b'{"type":"assistant.reply",', fin=False)
            conn.send_frame(0x0, b'"data":{"text":"fragmented"}}', fin=True)
            frame = conn.read_frame(timeout=2.0)
            if frame is not None:
                observed.append(frame)

        server = RawWSServer(on_connect)
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        event = stream.recv_event(2.0)
        self.assertEqual(event["type"], "assistant.reply")
        self.assertEqual(event["data"]["text"], "fragmented")
        self.assertTrue(wait_until(lambda: len(observed) == 1))
        pong = observed[0]
        self.assertEqual(pong.opcode, 0xA)
        self.assertEqual(pong.payload, b"ping-payload")
        self.assertTrue(pong.masked)

    def test_masked_server_frame_is_rejected(self) -> None:
        server = RawWSServer(lambda conn: conn.send_frame(0x1, b'{"type":"hello","data":{}}', mask=True))
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        with self.assertRaises(MiniSkydiveError):
            stream.recv_event(2.0)

    def test_invalid_json_and_missing_type_are_rejected(self) -> None:
        for payload in (b"not json", b'{"data":{}}', b'["hello"]'):
            with self.subTest(payload=payload):
                def on_connect(conn, payload=payload):
                    conn.send_frame(0x1, payload)

                server = RawWSServer(on_connect)
                self.addCleanup(server.stop)
                stream = self.connect(server)
                self.addCleanup(stream.close)
                with self.assertRaises(MiniSkydiveError):
                    stream.recv_event(2.0)

    def test_oversized_frame_header_is_rejected(self) -> None:
        def on_connect(conn):
            conn.send_raw(bytes([0x81, 127]) + struct.pack("!Q", 5 * 1024 * 1024))

        server = RawWSServer(on_connect)
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        with self.assertRaises(MiniSkydiveError):
            stream.recv_event(2.0)

    def test_timeout_returns_none_and_close_frame_raises(self) -> None:
        server = RawWSServer(lambda conn: None)
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        self.assertIsNone(stream.recv_event(0.1))
        close_server = RawWSServer(lambda conn: conn.send_frame(0x8, b""))
        self.addCleanup(close_server.stop)
        close_stream = self.connect(close_server)
        self.addCleanup(close_stream.close)
        with self.assertRaises(MiniSkydiveError):
            close_stream.recv_event(2.0)

    def test_fragment_sequence_validation(self) -> None:
        def on_connect(conn):
            conn.send_frame(0x0, b"orphan continuation")

        server = RawWSServer(on_connect)
        self.addCleanup(server.stop)
        stream = self.connect(server)
        self.addCleanup(stream.close)
        with self.assertRaises(MiniSkydiveError):
            stream.recv_event(2.0)


class TaskCollectorTests(unittest.TestCase):
    @staticmethod
    def feed(events):
        collector = TaskCollector()
        for event in events:
            terminal = collector.feed(event)
        return collector, terminal

    def test_last_assistant_reply_wins_and_done_is_separate(self) -> None:
        collector, terminal = self.feed(
            [
                {"type": "input.accepted", "data": {}},
                {"type": "task.started", "data": {}},
                {"type": "assistant.reply", "data": {"text": "first"}},
                {"type": "assistant.reply", "data": {"text": "second"}},
                {"type": "action.emit", "data": {"verb": "done", "args": {"text": "summary"}}},
                {"type": "task.completed", "data": {"status": "completed"}},
            ]
        )
        outcome = collector.outcome()
        self.assertTrue(terminal)
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.reply, "second")
        self.assertEqual(outcome.done_summary, "summary")

    def test_done_and_say_action_fallbacks(self) -> None:
        collector, _ = self.feed(
            [
                {"type": "action.emit", "data": {"verb": "say", "args": {"text": "said"}}},
                {"type": "action.emit", "data": {"verb": "done", "args": {"text": "finished"}}},
                {"type": "task.completed", "data": {"status": "completed"}},
            ]
        )
        self.assertEqual(collector.outcome().reply, "said")
        self.assertEqual(collector.outcome().done_summary, "finished")

        done_only, _ = self.feed(
            [
                {"type": "action.result", "data": {"verb": "done", "args": {"text": "only done"}}},
                {"type": "task.completed", "data": {"status": "completed"}},
            ]
        )
        self.assertEqual(done_only.outcome().reply, "")
        self.assertEqual(done_only.outcome().done_summary, "only done")

    def test_status_variants(self) -> None:
        for status in ("paused", "max_steps", "error", "completed"):
            with self.subTest(status=status):
                collector, terminal = self.feed(
                    [
                        {"type": "error", "data": {"message": "  provider detail  "}},
                        {"type": "task.completed", "data": {"status": status}},
                    ]
                )
                outcome = collector.outcome()
                self.assertTrue(terminal)
                self.assertEqual(outcome.status, status)
                self.assertEqual(outcome.error_message, "provider detail")

    def test_stopped_is_terminal(self) -> None:
        collector, terminal = self.feed(
            [
                {"type": "task.started", "data": {}},
                {"type": "task.stopped", "data": {"reason": "api_stop"}},
            ]
        )
        self.assertTrue(terminal)
        self.assertEqual(collector.outcome().status, "stopped")
        self.assertEqual(collector.outcome().stop_reason, "api_stop")

    def test_reflection_plan_is_not_a_reply(self) -> None:
        collector, terminal = self.feed(
            [
                {"type": "reflection.json", "data": {"decision": {"next_action_plan": 'say "not a reply"'}}},
                {"type": "task.completed", "data": {"status": "completed"}},
            ]
        )
        self.assertTrue(terminal)
        self.assertEqual(collector.outcome().reply, "")

    def test_unknown_and_malformed_events(self) -> None:
        collector = TaskCollector()
        self.assertFalse(collector.feed({"type": "unknown", "data": "not a dict"}))
        self.assertFalse(collector.feed({"type": "assistant.reply", "data": []}))
        self.assertFalse(collector.terminal)
        with self.assertRaises(MiniSkydiveError):
            collector.feed({"type": "task.completed", "data": {}})
        with self.assertRaises(MiniSkydiveError):
            collector.outcome()

    def test_events_after_terminal_are_ignored(self) -> None:
        collector = TaskCollector()
        self.assertTrue(collector.feed({"type": "task.completed", "data": {"status": "completed"}}))
        self.assertTrue(collector.feed({"type": "assistant.reply", "data": {"text": "late"}}))
        self.assertEqual(collector.outcome().reply, "")


if __name__ == "__main__":
    unittest.main()
