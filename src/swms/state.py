"""Active-task registry used by swms cancel."""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import parse_loopback_url, validate_session_id
from .errors import ConfigError, UnsafePathError
from .fsutil import atomic_write_file, ensure_private_dir, read_private_file

_MAX_STATE_BYTES = 8 * 1024


@dataclass(frozen=True)
class ActiveTask:
    session_id: str
    pid: int
    url: str
    started_at: float


def _active_path(state_dir: Path, pid: int) -> Path:
    return Path(state_dir) / f"active-{pid}.json"


def register_active(
    state_dir: Path,
    *,
    session_id: str,
    url: str,
    pid: Optional[int] = None,
    started_at: Optional[float] = None,
) -> Path:
    """Record that this process has an active MiniSkydive task."""
    validate_session_id(session_id)
    normalized = parse_loopback_url(url).base_url
    effective_pid = os.getpid() if pid is None else int(pid)
    if effective_pid <= 0:
        raise ValueError("pid must be positive")
    timestamp = time.time() if started_at is None else float(started_at)
    if not math.isfinite(timestamp):
        raise ValueError("started_at must be finite")
    payload = {
        "session_id": session_id,
        "pid": effective_pid,
        "url": normalized,
        "started_at": timestamp,
    }
    return atomic_write_file(
        state_dir,
        f"active-{effective_pid}.json",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def remove_active(state_dir: Path, *, pid: Optional[int] = None) -> bool:
    """Remove this process's active marker, if present."""
    target = _active_path(state_dir, os.getpid() if pid is None else int(pid))
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def load_active(state_dir: Path) -> list[ActiveTask]:
    """Read valid active markers. Stale/invalid entries are left for cancel to handle."""
    folder = Path(state_dir)
    if not os.path.lexists(folder):
        return []
    ensure_private_dir(folder)
    tasks: list[ActiveTask] = []
    for path in sorted(folder.glob("active-*.json")):
        try:
            raw = read_private_file(path, max_bytes=_MAX_STATE_BYTES)
        except UnsafePathError:
            continue
        if raw is None:
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        try:
            session_id = validate_session_id(data.get("session_id", ""))
            pid = data.get("pid")
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                continue
            if path.name != f"active-{pid}.json":
                continue
            url = parse_loopback_url(data.get("url", "")).base_url
            started_at = data.get("started_at", 0.0)
            if isinstance(started_at, bool) or not isinstance(started_at, (int, float)):
                continue
            started = float(started_at)
            if not math.isfinite(started):
                continue
        except (ConfigError, TypeError, ValueError):
            continue
        tasks.append(ActiveTask(session_id=session_id, pid=pid, url=url, started_at=started))
    return tasks
