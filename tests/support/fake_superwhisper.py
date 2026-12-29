"""Simulated Superwhisper app: consumes inbox updates and writes response files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional


NO_RESPONSE = object()


class FakeSuperwhisperApp:
    """A tiny stand-in for the Superwhisper agent window protocol.

    The opener records the wake argv, reads the newest update payload from the
    inbox, stores the request for assertions, removes that inbox file as the
    real app would, and writes the next scripted response (if any).
    """

    def __init__(self, root: Path, *, responses: Optional[list[Any]] = None, opener_error: bool = False) -> None:
        from .helpers import make_fake_app

        self.root = Path(root)
        self.app = make_fake_app(self.root)
        self.inbox = self.root / "inbox"
        self.tmp = self.root / "tmp"
        self.responses: list[Any] = list(responses or [])
        self.opener_error = opener_error
        self.wake_argv: list[list[str]] = []
        self.requests: list[dict[str, Any]] = []
        self.messages: list[str] = []
        self.missing_responses: list[str] = []
        self.unrelated = self.tmp / "unrelated.txt"

    def _read_newest_update(self) -> Optional[tuple[Path, dict[str, Any]]]:
        if not self.inbox.is_dir():
            return None
        updates = []
        for path in self.inbox.glob("swms-*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict) and payload.get("kind") == "update":
                updates.append((path, payload))
        if not updates:
            return None
        updates.sort(key=lambda item: item[0].name)
        return updates[-1]

    def opener(self, argv) -> int:
        self.wake_argv.append(list(argv))
        if self.opener_error:
            return 1
        found = self._read_newest_update()
        if found is None:
            return 0
        path, payload = found
        self.requests.append(payload)
        try:
            path.unlink()
        except OSError:
            pass
        try:
            self.messages.append(Path(payload["messageFile"]).read_text(encoding="utf-8"))
        except (OSError, KeyError):
            pass
        response = self.responses.pop(0) if self.responses else NO_RESPONSE
        if response is NO_RESPONSE:
            self.missing_responses.append(str(payload.get("responseFile")))
            return 0
        if callable(response):
            response = response(payload)
        if response is NO_RESPONSE:
            self.missing_responses.append(str(payload.get("responseFile")))
            return 0
        response_path = Path(payload["responseFile"])
        if isinstance(response, bytes):
            response_path.write_bytes(response)
        else:
            response_path.write_text(str(response), encoding="utf-8")
        return 0
