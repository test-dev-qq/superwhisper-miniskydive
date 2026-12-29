"""Superwhisper local agent inbox and response-file protocol."""

from __future__ import annotations

import json
import plistlib
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from .config import (
    AGENT_ID,
    DEFAULT_SUPERWHISPER_APP,
    MAX_RESPONSE_BYTES,
    Settings,
    validate_session_id,
)
from .errors import SuperwhisperError, SuperwhisperUnavailable, SwmsError
from .fsutil import atomic_write_file, ensure_private_dir, read_private_file

PROMPT_POLL_INTERVAL = 0.02
EMPTY_RESPONSE_GRACE = 0.05
INVALID_UTF8_GRACE = 0.5
OPEN_TIMEOUT = 5.0


@dataclass(frozen=True)
class VoiceReply:
    """Result of waiting for a Superwhisper interaction window."""

    kind: str
    text: str = ""


class SuperwhisperClient:
    """Deliver agent-inbox notifications and collect the user's response file.

    Only files belonging to the current request are written or read. The
    client never scans Superwhisper history, recordings, or the clipboard.
    """

    def __init__(
        self,
        settings: Settings,
        opener: Optional[Callable[[Sequence[str]], int]] = None,
    ) -> None:
        self.settings = settings
        self._opener = opener

    @property
    def app_path(self) -> Path:
        configured = self.settings.superwhisper_app
        if configured.is_dir():
            return configured
        if configured == Path(DEFAULT_SUPERWHISPER_APP):
            fallback = Path.home() / "Applications" / "superwhisper.app"
            if fallback.is_dir():
                return fallback
        return configured

    def check_available(self) -> Path:
        app = self.app_path
        if not app.is_dir() or not (app / "Contents" / "Info.plist").is_file():
            raise SuperwhisperUnavailable(
                "Superwhisper.app was not found at "
                + str(app)
                + ". Install it or set SWMS_SUPERWHISPER_APP to the app bundle path."
            )
        return app

    def app_version(self) -> Optional[str]:
        try:
            plist_path = self.app_path / "Contents" / "Info.plist"
            with plist_path.open("rb") as handle:
                info = plistlib.load(handle)
            version = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion")
            return str(version) if version else None
        except Exception:
            return None

    def is_running(self) -> bool:
        pgrep = shutil.which("pgrep")
        if pgrep is None and Path("/usr/bin/pgrep").exists():
            pgrep = "/usr/bin/pgrep"
        if pgrep is None:
            return False
        try:
            result = subprocess.run(
                [pgrep, "-x", "superwhisper"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0

    def _run_open(self, argv: Sequence[str]) -> int:
        try:
            result = subprocess.run(
                list(argv),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=OPEN_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return 1
        return int(result.returncode)

    def _invoke_opener(self, argv: Sequence[str]) -> int:
        opener = self._opener or self._run_open
        try:
            return int(opener(list(argv)))
        except Exception:
            return 1

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def dismiss(self, session_id: str) -> bool:
        """Best-effort inbox dismissal for a session (used on timeout/failure)."""
        try:
            validate_session_id(session_id)
            ensure_private_dir(self.settings.inbox_dir)
            filename = "swms-dismiss-" + secrets.token_hex(12) + ".json"
            payload = {"kind": "dismiss", "sessionId": session_id}
            atomic_write_file(
                self.settings.inbox_dir,
                filename,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
            return True
        except (SwmsError, OSError):
            return False

    def prompt(
        self,
        session_id: str,
        *,
        status: str,
        summary: str,
        message: str,
        timeout: float,
    ) -> VoiceReply:
        """Show an interaction window and wait for its spoken/typed response."""
        validate_session_id(session_id)
        if status not in ("completed", "error"):
            raise ValueError("unsupported interaction status")
        if not isinstance(summary, str) or not isinstance(message, str):
            raise ValueError("summary and message must be text")
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        self.check_available()
        try:
            ensure_private_dir(self.settings.agent_tmp_dir)
            ensure_private_dir(self.settings.inbox_dir)
        except SwmsError as exc:
            raise SuperwhisperError(str(exc)) from exc

        request_id = secrets.token_hex(16)
        message_name = f"swms-{request_id}-message.txt"
        response_name = f"swms-{request_id}-response.txt"
        inbox_name = f"swms-{request_id}.json"
        message_path = self.settings.agent_tmp_dir / message_name
        response_path = self.settings.agent_tmp_dir / response_name
        inbox_path: Optional[Path] = None
        delivered = False
        try:
            atomic_write_file(
                self.settings.agent_tmp_dir,
                message_name,
                message.encode("utf-8"),
            )
            payload = {
                "kind": "update",
                "agent": AGENT_ID,
                "status": status,
                "sessionId": session_id,
                "requestId": request_id,
                "summary": summary,
                "messageFile": str(message_path),
                "responseFile": str(response_path),
            }
            self._remove(response_path)
            inbox_path = atomic_write_file(
                self.settings.inbox_dir,
                inbox_name,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
            direct_url = f"{self.settings.scheme}://agent-wake"
            code = self._invoke_opener([self.settings.opener, "-g", direct_url])
            if code != 0:
                raise SuperwhisperError(
                    "Could not wake Superwhisper. Confirm that the app is installed and its URL scheme is registered."
                )
            delivered = True
            result = self._wait_for_response(response_path, timeout)
            if result.kind == "timeout":
                self.dismiss(session_id)
            return result
        except BaseException:
            if inbox_path is not None:
                self._remove(inbox_path)
            if delivered:
                self.dismiss(session_id)
            raise
        finally:
            if inbox_path is not None:
                self._remove(inbox_path)
            self._remove(message_path)
            self._remove(response_path)

    def _wait_for_response(self, response_path: Path, timeout: float) -> VoiceReply:
        deadline = time.monotonic() + timeout
        empty_since: Optional[float] = None
        invalid_since: Optional[float] = None

        while True:
            now = time.monotonic()
            try:
                data = read_private_file(response_path, max_bytes=MAX_RESPONSE_BYTES)
            except SwmsError as exc:
                raise SuperwhisperError(str(exc)) from exc

            if data is not None:
                if not data.strip():
                    invalid_since = None
                    if empty_since is None:
                        empty_since = now
                    elif now - empty_since >= EMPTY_RESPONSE_GRACE:
                        return VoiceReply("dismissed")
                else:
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        empty_since = None
                        if invalid_since is None:
                            invalid_since = now
                        elif now - invalid_since >= INVALID_UTF8_GRACE:
                            raise SuperwhisperError(
                                "Superwhisper wrote a response that is not valid UTF-8."
                            )
                    else:
                        invalid_since = None
                        if text.strip():
                            return VoiceReply("response", text)
                        if empty_since is None:
                            empty_since = now
                        elif now - empty_since >= EMPTY_RESPONSE_GRACE:
                            return VoiceReply("dismissed")
            else:
                empty_since = None
                invalid_since = None

            now = time.monotonic()
            if now >= deadline:
                return VoiceReply("timeout")
            time.sleep(min(PROMPT_POLL_INTERVAL, deadline - now))
