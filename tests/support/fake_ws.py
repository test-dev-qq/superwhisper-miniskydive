"""Small independent WebSocket framing helpers for tests."""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def encode_frame(opcode: int, payload: bytes = b"", *, fin: bool = True, mask: bool = False) -> bytes:
    first = (0x80 if fin else 0) | opcode
    length = len(payload)
    header = bytearray([first])
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header.append(mask_bit | length)
    elif length <= 0xFFFF:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    body = payload
    if mask:
        key = os.urandom(4)
        header.extend(key)
        body = bytes(byte ^ key[index % 4] for index, byte in enumerate(payload))
    return bytes(header) + body


@dataclass(frozen=True)
class Frame:
    fin: bool
    opcode: int
    payload: bytes
    masked: bool


class FrameReader:
    """Read masked or unmasked frames from one socket, preserving partial data."""

    def __init__(self, sock: socket.socket, initial: bytes = b"") -> None:
        self.sock = sock
        self.buffer = bytearray(initial)

    def _parse(self) -> Optional[Frame]:
        buf = self.buffer
        if len(buf) < 2:
            return None
        first, second = buf[0], buf[1]
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        offset = 2
        if length == 126:
            if len(buf) < 4:
                return None
            length = struct.unpack("!H", bytes(buf[2:4]))[0]
            offset = 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length = struct.unpack("!Q", bytes(buf[2:10]))[0]
            offset = 10
        mask_key = b""
        if masked:
            if len(buf) < offset + 4:
                return None
            mask_key = bytes(buf[offset:offset + 4])
            offset += 4
        if len(buf) < offset + length:
            return None
        payload = bytes(buf[offset:offset + length])
        del buf[:offset + length]
        if masked:
            payload = bytes(byte ^ mask_key[index % 4] for index, byte in enumerate(payload))
        return Frame(fin=fin, opcode=opcode, payload=payload, masked=masked)

    def read_frame(self, timeout: float = 2.0) -> Optional[Frame]:
        deadline = time.monotonic() + timeout
        while True:
            frame = self._parse()
            if frame is not None:
                return frame
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(remaining)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            except OSError as exc:
                raise EOFError(str(exc)) from exc
            if not chunk:
                raise EOFError("socket closed")
            self.buffer.extend(chunk)


def read_http_request(sock: socket.socket, timeout: float = 3.0, initial: bytes = b"") -> tuple[str, str, dict[str, str], bytes]:
    buffer = bytearray(initial)
    deadline = time.monotonic() + timeout
    while b"\r\n\r\n" not in buffer:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("HTTP request headers timed out")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(4096)
        except OSError as exc:
            raise EOFError(str(exc)) from exc
        if not chunk:
            raise EOFError("connection closed before HTTP headers")
        buffer.extend(chunk)
        if len(buffer) > 64 * 1024:
            raise ValueError("HTTP request headers too large")
    head, _, leftover = bytes(buffer).partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3:
        raise ValueError("invalid HTTP request line")
    method, target, _version = parts
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return method, target, headers, leftover


class ServerConnection:
    """Server side of one accepted WebSocket connection."""

    def __init__(self, sock: socket.socket, request: dict, initial: bytes = b"") -> None:
        self.sock = sock
        self.request = request
        self.reader = FrameReader(sock, initial)
        self._lock = threading.Lock()
        self.closed = False

    def send_raw(self, data: bytes) -> None:
        with self._lock:
            if self.closed:
                raise OSError("connection is closed")
            self.sock.sendall(data)

    def send_frame(self, opcode: int, payload: bytes = b"", *, fin: bool = True, mask: bool = False) -> None:
        self.send_raw(encode_frame(opcode, payload, fin=fin, mask=mask))

    def send_json(self, obj, opcode: int = 0x1) -> None:
        import json

        self.send_frame(opcode, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def send_ping(self, payload: bytes = b"test") -> None:
        self.send_frame(0x9, payload)

    def read_frame(self, timeout: float = 2.0) -> Optional[Frame]:
        return self.reader.read_frame(timeout)

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


class RawWSServer:
    """Tiny one-purpose WebSocket server for handshake and framing tests."""

    def __init__(
        self,
        on_connect: Callable[[ServerConnection], None],
        *,
        handshake_mode: str = "valid",
        keep_open: bool = True,
    ) -> None:
        self.on_connect = on_connect
        self.handshake_mode = handshake_mode
        self.keep_open = keep_open
        self.requests: list[dict] = []
        self.connections: list[ServerConnection] = []
        self.errors: list[BaseException] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        self._accept_thread = threading.Thread(target=self._accept_loop, name="fake-ws-accept", daemon=True)
        self._handlers: list[threading.Thread] = []
        self._accept_thread.start()

    @property
    def url(self) -> str:
        return "ws://127.0.0.1:" + str(self.port)

    def _accept_loop(self) -> None:
        self._listener.settimeout(0.05)
        while not self._stop.is_set():
            try:
                sock, _addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            thread = threading.Thread(target=self._handle, args=(sock,), name="fake-ws-handler", daemon=True)
            with self._lock:
                self._handlers.append(thread)
            thread.start()

    def _handle(self, sock: socket.socket) -> None:
        try:
            method, target, headers, leftover = read_http_request(sock)
            request = {"method": method, "target": target, "headers": headers}
            with self._lock:
                self.requests.append(request)
            if method != "GET":
                sock.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if self.handshake_mode == "http_error":
                body = b"forbidden"
                sock.sendall(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nContent-Length: "
                    + str(len(body)).encode("ascii")
                    + b"\r\nConnection: close\r\n\r\n"
                    + body
                )
                return
            key = headers.get("sec-websocket-key", "")
            accept = accept_key(key)
            if self.handshake_mode == "bad_accept":
                accept = "not-the-right-accept"
            response = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: " + accept + "\r\n\r\n"
            ).encode("ascii")
            sock.sendall(response)
            connection = ServerConnection(sock, request)
            with self._lock:
                self.connections.append(connection)
            self.on_connect(connection)
            if self.keep_open:
                self._stop.wait()
        except BaseException as exc:
            with self._lock:
                self.errors.append(exc)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        with self._lock:
            for connection in self.connections:
                connection.close()
        self._accept_thread.join(timeout=1.0)

    def __enter__(self) -> "RawWSServer":
        return self

    def __exit__(self, *args) -> None:
        self.stop()
