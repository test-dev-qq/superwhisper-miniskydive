"""Configuration, loopback URL validation, and session identifiers."""

from __future__ import annotations

import math
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from .errors import ConfigError

PROJECT_NAME = "superwhisper-miniskydive"
AGENT_ID = "miniskydive"

DEFAULT_MINISKYDIVE_URL = "http://127.0.0.1:8790"
DEFAULT_SUPERWHISPER_APP = "/Applications/superwhisper.app"
DEFAULT_SCHEME = "superwhisper"
DEFAULT_CAPTURE_TIMEOUT = 300.0
DEFAULT_TASK_TIMEOUT = 1800.0
DEFAULT_FOLLOWUP_TIMEOUT = 1800.0
DEFAULT_OPEN_BIN = "/usr/bin/open"
DEFAULT_TMP_DIR = "/tmp/superwhisper-agent"

MAX_TRANSCRIPT_CHARS = 32000
MAX_RESPONSE_BYTES = 1024 * 1024

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_RESERVED_SESSION_IDS = frozenset({"default", "desktop"})
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")


@dataclass(frozen=True)
class LoopbackEndpoint:
    """A validated local MiniSkydive endpoint."""

    host: str
    port: int
    base_url: str

    @property
    def authority(self) -> str:
        if ":" in self.host:
            return f"[{self.host}]:{self.port}"
        return f"{self.host}:{self.port}"


@dataclass(frozen=True)
class Settings:
    miniskydive_url: str
    superwhisper_app: Path
    scheme: str
    capture_timeout: float
    task_timeout: float
    followup_timeout: float
    inbox_dir: Path
    agent_tmp_dir: Path
    state_dir: Path
    opener: str

    def endpoint(self) -> LoopbackEndpoint:
        return parse_loopback_url(self.miniskydive_url)


def parse_loopback_url(raw: str) -> LoopbackEndpoint:
    """Validate and normalize a MiniSkydive base URL.

    Only direct numeric loopback over plain HTTP is accepted. Host names,
    credentials, paths, queries, fragments, HTTPS, and non-loopback addresses
    are rejected so the bridge cannot be pointed at a remote service.
    """
    if not isinstance(raw, str):
        raise ConfigError("MiniSkydive URL must be text")
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value):
        raise ConfigError("MiniSkydive URL must be a single absolute loopback URL")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ConfigError(f"invalid MiniSkydive URL: {exc}") from exc
    if parts.scheme.lower() != "http":
        raise ConfigError("MiniSkydive URL must use http:// to a numeric loopback address")
    if parts.username is not None or parts.password is not None:
        raise ConfigError("MiniSkydive URL must not contain credentials")
    if parts.query or parts.fragment:
        raise ConfigError("MiniSkydive URL must not contain a query or fragment")
    if parts.path not in ("", "/"):
        raise ConfigError("MiniSkydive URL must not contain a path")
    host = (parts.hostname or "").lower()
    if host not in ("127.0.0.1", "::1"):
        raise ConfigError("MiniSkydive URL must use 127.0.0.1 or ::1 as its host")
    effective_port = 80 if port is None else port
    if effective_port < 1 or effective_port > 65535:
        raise ConfigError("MiniSkydive URL port is out of range")
    normalized_host = f"[{host}]" if ":" in host else host
    return LoopbackEndpoint(host=host, port=effective_port, base_url=f"http://{normalized_host}:{effective_port}")


def validate_session_id(value: str) -> str:
    """Validate an API/session identifier before using it in URLs or paths."""
    if not isinstance(value, str) or not _SESSION_ID_RE.fullmatch(value):
        raise ConfigError("session identifier contains unsupported characters")
    if value.lower() in _RESERVED_SESSION_IDS:
        raise ConfigError("session identifier is reserved by MiniSkydive")
    return value


def new_session_id() -> str:
    return "ms-" + secrets.token_hex(8)


def validate_scheme(value: str) -> str:
    if not isinstance(value, str) or not _SCHEME_RE.fullmatch(value):
        raise ConfigError("SUPERWHISPER_SCHEME is not a valid URL scheme")
    return value


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number of seconds") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return value


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = Path(raw).expanduser()
    if not value.is_absolute():
        raise ConfigError(f"{name} must be an absolute path")
    return value


def _override_timeout(value: Optional[float], name: str, fallback: float) -> float:
    if value is None:
        return fallback
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return float(value)


def load_settings(
    *,
    capture_timeout: Optional[float] = None,
    task_timeout: Optional[float] = None,
    followup_timeout: Optional[float] = None,
) -> Settings:
    """Build settings from the environment and optional CLI timeout overrides."""
    endpoint = parse_loopback_url(os.environ.get("SWMS_MINISKYDIVE_URL", DEFAULT_MINISKYDIVE_URL))

    app_raw = os.environ.get("SWMS_SUPERWHISPER_APP", DEFAULT_SUPERWHISPER_APP)
    app_path = Path(app_raw).expanduser()
    if not app_path.is_absolute():
        raise ConfigError("SWMS_SUPERWHISPER_APP must be an absolute path")

    scheme = validate_scheme(os.environ.get("SUPERWHISPER_SCHEME", DEFAULT_SCHEME))

    cap = _override_timeout(
        capture_timeout,
        "--capture-timeout",
        _env_float("SWMS_CAPTURE_TIMEOUT", DEFAULT_CAPTURE_TIMEOUT),
    )
    task = _override_timeout(
        task_timeout,
        "--task-timeout",
        _env_float("SWMS_TASK_TIMEOUT", DEFAULT_TASK_TIMEOUT),
    )
    follow = _override_timeout(
        followup_timeout,
        "--followup-timeout",
        _env_float("SWMS_FOLLOWUP_TIMEOUT", DEFAULT_FOLLOWUP_TIMEOUT),
    )

    home = Path.home()
    inbox_default = home / "Library" / "Application Support" / "superwhisper" / "agent" / "inbox"
    state_default = home / "Library" / "Application Support" / "SuperwhisperMiniSkydive" / "state"
    inbox_dir = _env_path("SWMS_INBOX_DIR", inbox_default)
    tmp_dir = _env_path("SWMS_TMP_DIR", Path(DEFAULT_TMP_DIR))
    state_dir = _env_path("SWMS_STATE_DIR", state_default)

    opener_raw = os.environ.get("SWMS_OPEN_BIN", DEFAULT_OPEN_BIN)
    if not opener_raw.strip():
        raise ConfigError("SWMS_OPEN_BIN must not be empty")
    opener = str(Path(opener_raw).expanduser())
    if not Path(opener).is_absolute():
        raise ConfigError("SWMS_OPEN_BIN must be an absolute path")

    return Settings(
        miniskydive_url=endpoint.base_url,
        superwhisper_app=app_path,
        scheme=scheme,
        capture_timeout=cap,
        task_timeout=task,
        followup_timeout=follow,
        inbox_dir=inbox_dir,
        agent_tmp_dir=tmp_dir,
        state_dir=state_dir,
        opener=opener,
    )
