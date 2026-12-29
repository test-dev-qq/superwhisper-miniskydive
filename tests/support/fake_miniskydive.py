"""Independent loopback HTTP + WebSocket fixture that imitates MiniSkydive's API."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from .fake_ws import ServerConnection, accept_key


def completed_script(
    reply: Optional[str] = "MiniSkydive finished the task.",
    *,
    done_summary: Optional[str] = "done",
) -> list[dict]:
    events: list[dict] = [
        {"type": "input.accepted", "data": {"source": "text"}},
        {"type": "task.started", "data": {"goal": "test"}},
    ]
    if reply is not None:
        events.append({"type": "assistant.reply", "data": {"step": 1, "text": reply}})
    if done_summary is not None:
        raw = 'done "' + done_summary + '"'
        events.extend(
            [
                {"type": "action.emit", "data": {"step": 1, "raw": raw, "verb": "done", "args": {"text": done_summary}}},
                {"type": "action.result", "data": {"step": 1, "raw": raw, "verb": "done", "args": {"text": done_summary}}},
            ]
        )
    events.append({"type": "task.completed", "data": {"status": "completed", "goal": "test", "total_steps": 1}})
    return events


def done_only_script(summary: str = "Done summary") -> list[dict]:
    return completed_script(None, done_summary=summary)


def error_script(message: str = "synthetic task failure") -> list[dict]:
    return [
        {"type": "input.accepted", "data": {}},
        {"type": "task.started", "data": {"goal": "test"}},
        {"type": "error", "data": {"message": message}},
        {"type": "task.completed", "data": {"status": "error", "goal": "test", "total_steps": 1}},
    ]


def paused_script(reply: Optional[str] = "I need more information.") -> list[dict]:
    events: list[dict] = [
        {"type": "input.accepted", "data": {}},
        {"type": "task.started", "data": {"goal": "test"}},
    ]
    if reply:
        events.append({"type": "assistant.reply", "data": {"step": 1, "text": reply}})
    events.append({"type": "task.completed", "data": {"status": "paused", "goal": "test", "total_steps": 1}})
    return events


def max_steps_script(reply: Optional[str] = None) -> list[dict]:
    events: list[dict] = [
        {"type": "input.accepted", "data": {}},
        {"type": "task.started", "data": {"goal": "test"}},
    ]
    if reply:
        events.append({"type": "assistant.reply", "data": {"step": 1, "text": reply}})
    events.append({"type": "task.completed", "data": {"status": "max_steps", "goal": "test", "total_steps": 2}})
    return events


class FakeMiniSkydiveServer:
    """A small, thread-safe fake of the MiniSkydive endpoints used by swms."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.subscribers: dict[str, list[ServerConnection]] = {}
        self.known_sessions: set[str] = set()
        self.task_scripts: list[Any] = []
        self.default_script: Any = completed_script()
        self.health: dict[str, Any] = {
            "state": "idle",
            "dry_run": True,
            "auto_capture_screen": True,
            "device_target": "macos",
            "model": "test-vision-model",
            "dialect": "deepseek",
            "session_id": "desktop",
            "permissions": {
                "platform": "darwin",
                "quartz_available": True,
                "screen_recording": True,
                "accessibility": True,
            },
        }
        self.health_mode = "ok"
        self.submit_mode = "ok"
        self.stop_mode = "ok"
        self.delete_mode = "ok"
        self.send_hello = True
        self.hello_state = "idle"
        self.hello_session_override: Optional[str] = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._task_stops: dict[str, threading.Event] = {}
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.owner = self  # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        self.url = "http://127.0.0.1:" + str(self.port)
        self._thread = threading.Thread(
            target=lambda: self._httpd.serve_forever(poll_interval=0.02),
            name="fake-miniskydive",
            daemon=True,
        )
        self._thread.start()

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            stops = list(self._task_stops.values())
            subscribers = [conn for group in self.subscribers.values() for conn in group]
        for event in stops:
            event.set()
        for conn in subscribers:
            conn.close()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)

    def __enter__(self) -> "FakeMiniSkydiveServer":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    # -- recording / sessions ---------------------------------------------

    def record(self, method: str, target: str, headers: dict[str, str], body: bytes) -> None:
        parts = urlsplit(target)
        entry = {
            "method": method,
            "path": parts.path,
            "query": parse_qs(parts.query),
            "headers": headers,
            "body": body,
        }
        with self._lock:
            self.requests.append(entry)

    def requests_to(self, path: str) -> list[dict[str, Any]]:
        with self._lock:
            return [request for request in self.requests if request["path"] == path]

    def _next_script(self) -> Any:
        with self._lock:
            if not self.task_scripts:
                return self.default_script
            if len(self.task_scripts) == 1:
                return self.task_scripts[0]
            return self.task_scripts.pop(0)

    def _session_id(self, headers: dict[str, str], query: dict[str, list[str]], body: dict[str, Any]) -> str:
        header = headers.get("x-skydive-session-id")
        if header:
            return header
        values = query.get("session_id")
        if values:
            return values[0]
        return str(body.get("session_id") or "desktop")

    def _subscribe(self, session_id: str, connection: ServerConnection) -> None:
        with self._lock:
            self.subscribers.setdefault(session_id, []).append(connection)
            self.known_sessions.add(session_id)

    def _unsubscribe(self, session_id: str, connection: ServerConnection) -> None:
        with self._lock:
            group = self.subscribers.get(session_id, [])
            if connection in group:
                group.remove(connection)
            if not group and session_id in self.subscribers:
                self.subscribers.pop(session_id, None)

    def emit(self, session_id: str, event: dict) -> None:
        with self._lock:
            connections = list(self.subscribers.get(session_id, []))
        for connection in connections:
            try:
                connection.send_json(event)
            except OSError:
                self._unsubscribe(session_id, connection)

    def _emit_hello(self, session_id: str, connection: ServerConnection) -> None:
        if not self.send_hello:
            return
        hello_session = self.hello_session_override if self.hello_session_override is not None else session_id
        connection.send_json(
            {
                "type": "hello",
                "data": {
                    "state": self.hello_state,
                    "session_id": hello_session,
                    "dry_run": self.health.get("dry_run"),
                },
            }
        )

    def _run_script(self, session_id: str, script: Any, stop_event: threading.Event) -> None:
        try:
            if script == "slow":
                self.emit(session_id, {"type": "input.accepted", "data": {}})
                self.emit(session_id, {"type": "task.started", "data": {"goal": "test"}})
                stop_event.wait(timeout=30.0)
                return
            if script == "disconnect":
                self.emit(session_id, {"type": "input.accepted", "data": {}})
                self.emit(session_id, {"type": "task.started", "data": {"goal": "test"}})
                with self._lock:
                    connections = list(self.subscribers.get(session_id, []))
                for connection in connections:
                    connection.close()
                return
            if callable(script):
                script(self, session_id, stop_event)
                return
            for event in script:
                if self._stop.is_set() or stop_event.is_set():
                    return
                self.emit(session_id, event)
        except Exception:
            # A test failure here usually means the connection closed mid-script.
            pass

    def _start_script(self, session_id: str, text: str) -> None:
        script = self._next_script()
        stop_event = threading.Event()
        with self._lock:
            old = self._task_stops.get(session_id)
            if old is not None:
                old.set()
            self._task_stops[session_id] = stop_event
        thread = threading.Thread(
            target=self._run_script,
            args=(session_id, script, stop_event),
            name="fake-miniskydive-task",
            daemon=True,
        )
        thread.start()

    # -- endpoint implementations -----------------------------------------

    def health_response(self) -> tuple[int, bytes, str]:
        if self.health_mode == "http_error":
            return 500, json.dumps({"error": "synthetic health failure"}).encode("utf-8"), "application/json"
        if self.health_mode == "invalid_json":
            return 200, b"this is not json", "text/plain"
        return 200, json.dumps(self.health).encode("utf-8"), "application/json"

    def handle_submit(self, target: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes, str]:
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError):
            return 400, json.dumps({"error": "invalid JSON"}).encode("utf-8"), "application/json"
        session_id = self._session_id(headers, {}, payload if isinstance(payload, dict) else {})
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip():
            return 400, json.dumps({"error": "missing non-empty text"}).encode("utf-8"), "application/json"
        with self._lock:
            self.known_sessions.add(session_id)
        if self.submit_mode == "http_error":
            return 500, json.dumps({"error": "synthetic submit failure"}).encode("utf-8"), "application/json"
        if self.submit_mode == "invalid_json":
            return 200, b"not json at all", "text/plain"
        if self.submit_mode == "not_started":
            return 200, json.dumps({"status": "queued"}).encode("utf-8"), "application/json"
        if self.submit_mode == "abort":
            return 200, b'{"status":"started"', "application/json"
        self._start_script(session_id, text)
        return 200, json.dumps({"status": "started", "goal": text, "source": "text", "session_id": session_id}).encode("utf-8"), "application/json"

    def handle_stop(self, headers: dict[str, str], query: dict[str, list[str]], body: bytes) -> tuple[int, bytes, str]:
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError):
            payload = {}
        session_id = self._session_id(headers, query, payload if isinstance(payload, dict) else {})
        with self._lock:
            self.known_sessions.add(session_id)
        if self.stop_mode == "http_error":
            return 500, json.dumps({"error": "synthetic stop failure"}).encode("utf-8"), "application/json"
        with self._lock:
            event = self._task_stops.get(session_id)
        if event is not None:
            event.set()
        self.emit(session_id, {"type": "task.stopped", "data": {"reason": "api_stop"}})
        return 200, json.dumps({"ok": True, "session_id": session_id}).encode("utf-8"), "application/json"

    def handle_delete(self, session_id: str) -> tuple[int, bytes, str]:
        if self.delete_mode == "http_error":
            return 500, json.dumps({"error": "synthetic delete failure"}).encode("utf-8"), "application/json"
        with self._lock:
            existed = session_id in self.known_sessions
            self.known_sessions.discard(session_id)
        return 200, json.dumps({"ok": True, "session_id": session_id, "deleted": existed}).encode("utf-8"), "application/json"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "FakeMiniSkydive/1.0"

    def log_message(self, *args) -> None:
        pass

    @property
    def owner(self) -> FakeMiniSkydiveServer:
        return self.server.owner  # type: ignore[attr-defined]

    def _headers_lower(self) -> dict[str, str]:
        return {key.lower(): value for key, value in self.headers.items()}

    def _read_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def _write(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        target = urlsplit(self.path)
        headers = self._headers_lower()
        if target.path == "/health":
            self.owner.record("GET", self.path, headers, b"")
            status, body, content_type = self.owner.health_response()
            self._write(status, body, content_type)
            return
        if target.path == "/v1/stream":
            self.owner.record("GET", self.path, headers, b"")
            self._handle_ws(target, headers)
            return
        self.owner.record("GET", self.path, headers, b"")
        self._write(404, b'{"error":"not found"}')

    def do_POST(self) -> None:  # noqa: N802
        target = urlsplit(self.path)
        headers = self._headers_lower()
        body = self._read_body()
        self.owner.record("POST", self.path, headers, body)
        if target.path == "/v1/input/text":
            status, response_body, content_type = self.owner.handle_submit(self.path, headers, body)
            if self.owner.submit_mode == "abort":
                self.close_connection = True
                self.connection.sendall(b'HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"status":"started"')
                self.connection.close()
                return
            self._write(status, response_body, content_type)
            return
        if target.path == "/v1/control/stop":
            query = parse_qs(target.query)
            status, response_body, content_type = self.owner.handle_stop(headers, query, body)
            self._write(status, response_body, content_type)
            return
        self._write(404, b'{"error":"not found"}')

    def do_DELETE(self) -> None:  # noqa: N802
        target = urlsplit(self.path)
        headers = self._headers_lower()
        body = self._read_body()
        self.owner.record("DELETE", self.path, headers, body)
        prefix = "/v1/sessions/"
        if target.path.startswith(prefix):
            session_id = unquote(target.path[len(prefix):])
            status, response_body, content_type = self.owner.handle_delete(session_id)
            self._write(status, response_body, content_type)
            return
        self._write(404, b'{"error":"not found"}')

    def _handle_ws(self, target, headers: dict[str, str]) -> None:
        owner = self.owner
        if headers.get("upgrade", "").lower() != "websocket":
            self._write(400, b'{"error":"websocket upgrade required"}')
            return
        query = parse_qs(target.query)
        values = query.get("session_id")
        session_id = values[0] if values else (headers.get("x-skydive-session-id") or "desktop")
        key = headers.get("sec-websocket-key")
        if not key:
            self._write(400, b'{"error":"missing websocket key"}')
            return
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: " + accept_key(key) + "\r\n\r\n"
        ).encode("ascii")
        self.connection.sendall(response)
        self.close_connection = True
        connection = ServerConnection(self.connection, {"method": "GET", "path": self.path, "headers": headers})
        owner._subscribe(session_id, connection)
        try:
            owner._emit_hello(session_id, connection)
            while not owner._stop.is_set():
                frame = connection.read_frame(timeout=0.2)
                if frame is None:
                    continue
                if frame.opcode == 0x8:
                    break
                if frame.opcode == 0x9:
                    connection.send_frame(0xA, frame.payload)
        except (EOFError, OSError):
            pass
        finally:
            connection.close()
            owner._unsubscribe(session_id, connection)
