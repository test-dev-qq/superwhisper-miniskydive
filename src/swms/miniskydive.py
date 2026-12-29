"""Local MiniSkydive HTTP and WebSocket protocol client."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import time
from dataclasses import dataclass
from typing import Optional, Sequence
from urllib.parse import quote, urlencode

from .config import (
    MAX_TRANSCRIPT_CHARS,
    Settings,
    LoopbackEndpoint,
    parse_loopback_url,
    validate_session_id,
)
from .errors import MiniSkydiveError, MiniSkydiveUnavailable

_HTTP_MAX_BODY = 8 * 1024 * 1024
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_WS_MAX_FRAME = 4 * 1024 * 1024
_WS_MAX_MESSAGE = 4 * 1024 * 1024
_WS_MAX_BUFFER = 8 * 1024 * 1024

DEFAULT_HEALTH_TIMEOUT = 3.0
DEFAULT_SUBMIT_TIMEOUT = 15.0
DEFAULT_STOP_TIMEOUT = 10.0
DEFAULT_DELETE_TIMEOUT = 5.0
DEFAULT_STREAM_TIMEOUT = 5.0


def _clean_message(text: str, limit: int = 300) -> str:
    compact = " ".join(str(text).split())
    if len(compact) > limit:
        compact = compact[: max(1, limit - 3)].rstrip() + "..."
    return compact


@dataclass(frozen=True)
class TaskOutcome:
    """Terminal state and user-facing text extracted from a MiniSkydive task."""

    status: str
    reply: str
    done_summary: str
    error_message: str
    stop_reason: str


class TaskCollector:
    """Collect only the user-facing pieces of MiniSkydive task events."""

    def __init__(self) -> None:
        self._reply = ""
        self._said = ""
        self._done = ""
        self._error = ""
        self._status: Optional[str] = None
        self._stop_reason = ""

    @property
    def terminal(self) -> bool:
        return self._status is not None

    def feed(self, event: dict) -> bool:
        if self._status is not None:
            return True
        etype = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            data = {}
        if etype == "assistant.reply":
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                self._reply = text
        elif etype in ("action.emit", "action.result"):
            verb = data.get("verb")
            args = data.get("args")
            if isinstance(args, dict):
                text = args.get("text")
                if isinstance(text, str) and text.strip():
                    if verb == "done":
                        self._done = text
                    elif verb == "say":
                        self._said = text
        elif etype == "error":
            message = data.get("message")
            if isinstance(message, str) and message.strip():
                self._error = message.strip()[:4000]
        elif etype == "task.completed":
            status = data.get("status")
            if not isinstance(status, str) or not status:
                raise MiniSkydiveError("MiniSkydive task.completed event is missing a status.")
            self._status = status
        elif etype == "task.stopped":
            reason = data.get("reason")
            self._status = "stopped"
            self._stop_reason = reason if isinstance(reason, str) and reason else "stopped"
        return self._status is not None

    def outcome(self) -> TaskOutcome:
        if self._status is None:
            raise MiniSkydiveError("MiniSkydive task did not reach a terminal state.")
        return TaskOutcome(
            status=self._status,
            reply=self._reply or self._said,
            done_summary=self._done,
            error_message=self._error,
            stop_reason=self._stop_reason,
        )


class EventStream:
    """Minimal RFC 6455 client for the local MiniSkydive event stream."""

    def __init__(self, sock: socket.socket, initial: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(initial)
        self._fragment: Optional[bytearray] = None
        self._closed = False

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        path: str,
        *,
        headers: Optional[Sequence[tuple[str, str]]] = None,
        timeout: float = DEFAULT_STREAM_TIMEOUT,
    ) -> "EventStream":
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise MiniSkydiveUnavailable(
                "MiniSkydive local API is not reachable at "
                + (f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
                + f": {exc}"
            ) from exc
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_header = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_header}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
            ]
            for name, value in headers or ():
                if any(ch in name + value for ch in "\r\n"):
                    raise MiniSkydiveError("Invalid WebSocket handshake header.")
                lines.append(f"{name}: {value}")
            request = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
            sock.sendall(request)
            response = bytearray()
            deadline = time.monotonic() + timeout
            while b"\r\n\r\n" not in response:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MiniSkydiveError("Timed out during the MiniSkydive WebSocket handshake.")
                sock.settimeout(remaining)
                chunk = sock.recv(4096)
                if not chunk:
                    raise MiniSkydiveError("MiniSkydive closed the connection during the WebSocket handshake.")
                response.extend(chunk)
                if len(response) > 64 * 1024:
                    raise MiniSkydiveError("MiniSkydive WebSocket handshake response is too large.")
            header_blob, _, leftover = bytes(response).partition(b"\r\n\r\n")
            header_lines = header_blob.decode("latin-1").split("\r\n")
            status_line = header_lines[0] if header_lines else ""
            if not status_line.startswith(("HTTP/1.1 101", "HTTP/1.0 101")):
                raise MiniSkydiveError("MiniSkydive rejected the WebSocket handshake.")
            response_headers: dict[str, str] = {}
            for line in header_lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    response_headers[name.strip().lower()] = value.strip()
            expected_accept = base64.b64encode(
                hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            if (
                response_headers.get("upgrade", "").lower() != "websocket"
                or "upgrade" not in response_headers.get("connection", "").lower()
                or response_headers.get("sec-websocket-accept") != expected_accept
            ):
                raise MiniSkydiveError("MiniSkydive returned an invalid WebSocket handshake.")
            sock.settimeout(None)
            return cls(sock, leftover)
        except BaseException as exc:
            try:
                sock.close()
            except OSError:
                pass
            if isinstance(exc, (MiniSkydiveError, MiniSkydiveUnavailable)):
                raise
            if isinstance(exc, OSError):
                raise MiniSkydiveError(f"MiniSkydive WebSocket handshake failed: {exc}") from exc
            raise

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        if self._closed:
            return
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length <= 0xFFFF:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        try:
            self._sock.settimeout(5.0)
            self._sock.sendall(bytes(header) + masked)
        except OSError as exc:
            self._closed = True
            raise MiniSkydiveError(f"could not write to the MiniSkydive event stream: {exc}") from exc

    def _recv_more(self, timeout: float) -> bool:
        try:
            self._sock.settimeout(timeout)
            chunk = self._sock.recv(65536)
        except socket.timeout:
            return False
        except OSError as exc:
            self._closed = True
            raise MiniSkydiveError(f"MiniSkydive event stream read failed: {exc}") from exc
        if not chunk:
            self._closed = True
            raise MiniSkydiveError("MiniSkydive closed the event stream.")
        self._buf.extend(chunk)
        if len(self._buf) > _WS_MAX_BUFFER:
            self._closed = True
            raise MiniSkydiveError("MiniSkydive event stream buffer exceeded its limit.")
        return True

    def _parse_frame(self) -> Optional[tuple[bool, int, bytes]]:
        if len(self._buf) < 2:
            return None
        first = self._buf[0]
        second = self._buf[1]
        fin = bool(first & 0x80)
        if first & 0x70:
            raise MiniSkydiveError("MiniSkydive event stream used reserved WebSocket bits.")
        opcode = first & 0x0F
        if second & 0x80:
            raise MiniSkydiveError("MiniSkydive event stream sent a masked server frame.")
        length = second & 0x7F
        offset = 2
        if length == 126:
            if len(self._buf) < 4:
                return None
            length = struct.unpack("!H", bytes(self._buf[2:4]))[0]
            offset = 4
        elif length == 127:
            if len(self._buf) < 10:
                return None
            length = struct.unpack("!Q", bytes(self._buf[2:10]))[0]
            offset = 10
        if opcode >= 0x8:
            if not fin or length > 125:
                raise MiniSkydiveError("MiniSkydive event stream sent an invalid control frame.")
        if length > _WS_MAX_MESSAGE:
            raise MiniSkydiveError("MiniSkydive event frame is too large.")
        total = offset + length
        if len(self._buf) < total:
            return None
        payload = bytes(self._buf[offset:total])
        del self._buf[:total]
        return fin, opcode, payload

    def recv_event(self, timeout: float) -> Optional[dict]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            while True:
                frame = self._parse_frame()
                if frame is None:
                    break
                fin, opcode, payload = frame
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:
                    continue
                if opcode == 0x8:
                    self._closed = True
                    try:
                        self._sock.close()
                    except OSError:
                        pass
                    raise MiniSkydiveError("MiniSkydive closed the event stream.")
                if opcode == 0x2:
                    raise MiniSkydiveError("MiniSkydive event stream sent a binary message.")
                if opcode == 0x1:
                    if self._fragment is not None:
                        raise MiniSkydiveError("MiniSkydive event stream started a nested text message.")
                    if not fin:
                        self._fragment = bytearray(payload)
                        continue
                    message = payload
                elif opcode == 0x0:
                    if self._fragment is None:
                        raise MiniSkydiveError("MiniSkydive event stream sent an unexpected continuation.")
                    self._fragment.extend(payload)
                    if len(self._fragment) > _WS_MAX_MESSAGE:
                        raise MiniSkydiveError("MiniSkydive event message is too large.")
                    if not fin:
                        continue
                    message = bytes(self._fragment)
                    self._fragment = None
                else:
                    raise MiniSkydiveError("MiniSkydive event stream used an unsupported WebSocket opcode.")
                try:
                    event = json.loads(message.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise MiniSkydiveError("MiniSkydive event stream returned invalid JSON.") from exc
                if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                    raise MiniSkydiveError("MiniSkydive event stream returned an invalid event.")
                return event

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not self._recv_more(remaining):
                return None

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass


class MiniSkydiveClient:
    """Talk only to the local MiniSkydive HTTP and WebSocket API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.endpoint: LoopbackEndpoint = parse_loopback_url(settings.miniskydive_url)

    def _error_detail(self, decoded: object, reason: str) -> str:
        if isinstance(decoded, dict):
            for key in ("error", "detail", "message"):
                value = decoded.get(key)
                if isinstance(value, str) and value.strip():
                    return _clean_message(value)
        if reason:
            return _clean_message(reason)
        return "request failed"

    def _request(
        self,
        method: str,
        path: str,
        *,
        session_id: Optional[str] = None,
        body: Optional[dict] = None,
        timeout: float = 10.0,
    ) -> dict:
        headers = {"Accept": "application/json"}
        if session_id is not None:
            headers["X-SkyDive-Session-Id"] = session_id
        data: Optional[bytes] = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        connection = http.client.HTTPConnection(
            self.endpoint.host,
            self.endpoint.port,
            timeout=timeout,
        )
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read(_HTTP_MAX_BODY + 1)
            status = response.status
            reason = response.reason or ""
        except (OSError, http.client.HTTPException) as exc:
            raise MiniSkydiveUnavailable(
                f"MiniSkydive local API is not reachable at {self.endpoint.base_url}: {exc}"
            ) from exc
        finally:
            connection.close()
        if len(raw) > _HTTP_MAX_BODY:
            raise MiniSkydiveError("MiniSkydive API response is too large.")
        decoded: object = None
        if raw:
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                decoded = None
        if status < 200 or status >= 300:
            raise MiniSkydiveError(
                f"MiniSkydive API returned HTTP {status}: {self._error_detail(decoded, reason)}"
            )
        if not raw:
            return {}
        if not isinstance(decoded, dict):
            raise MiniSkydiveError("MiniSkydive API returned an invalid JSON response.")
        return decoded

    def health(self, timeout: float = DEFAULT_HEALTH_TIMEOUT) -> dict:
        data = self._request("GET", "/health", timeout=timeout)
        if not isinstance(data.get("state"), str):
            raise MiniSkydiveError("MiniSkydive /health returned an unexpected response.")
        return data

    def submit_text(
        self,
        session_id: str,
        text: str,
        timeout: float = DEFAULT_SUBMIT_TIMEOUT,
    ) -> dict:
        validate_session_id(session_id)
        if not isinstance(text, str) or not text.strip():
            raise MiniSkydiveError("MiniSkydive task text is empty.")
        if len(text) > MAX_TRANSCRIPT_CHARS:
            raise MiniSkydiveError("MiniSkydive task text is too long.")
        data = self._request(
            "POST",
            "/v1/input/text",
            session_id=session_id,
            body={"text": text, "wait": False, "session_id": session_id},
            timeout=timeout,
        )
        if data.get("status") != "started":
            raise MiniSkydiveError("MiniSkydive did not acknowledge the task submission.")
        return data

    def stop(self, session_id: str, timeout: float = DEFAULT_STOP_TIMEOUT) -> None:
        validate_session_id(session_id)
        data = self._request(
            "POST",
            "/v1/control/stop",
            session_id=session_id,
            body={"session_id": session_id},
            timeout=timeout,
        )
        if data.get("ok") is not True:
            raise MiniSkydiveError("MiniSkydive did not acknowledge the stop request.")

    def delete_session(self, session_id: str, timeout: float = DEFAULT_DELETE_TIMEOUT) -> bool:
        validate_session_id(session_id)
        data = self._request(
            "DELETE",
            "/v1/sessions/" + quote(session_id, safe=""),
            timeout=timeout,
        )
        return bool(data.get("deleted"))

    def open_stream(self, session_id: str, timeout: float = DEFAULT_STREAM_TIMEOUT) -> EventStream:
        validate_session_id(session_id)
        path = "/v1/stream?" + urlencode({"session_id": session_id})
        return EventStream.connect(
            self.endpoint.host,
            self.endpoint.port,
            path,
            headers=[("X-SkyDive-Session-Id", session_id)],
            timeout=timeout,
        )
