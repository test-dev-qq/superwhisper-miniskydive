"""Shared test helpers: fake app bundles, settings, and small waits."""

from __future__ import annotations

import plistlib
import shutil
import socket
import time
from pathlib import Path
from typing import Callable, Optional

from swms.config import Settings


def make_fake_app(root: Path, *, version: str = "9.9.9") -> Path:
    app = Path(root) / "superwhisper.app"
    contents = app / "Contents"
    contents.mkdir(parents=True, exist_ok=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump(
            {
                "CFBundleShortVersionString": version,
                "CFBundleVersion": version,
            },
            handle,
        )
    return app


def make_settings(
    root: Path,
    url: str,
    *,
    app: Optional[Path] = None,
    capture_timeout: float = 4.0,
    task_timeout: float = 4.0,
    followup_timeout: float = 4.0,
    scheme: str = "superwhisper",
    opener: str = shutil.which("true") or "/usr/bin/true",
) -> Settings:
    base = Path(root)
    app_path = app if app is not None else base / "superwhisper.app"
    return Settings(
        miniskydive_url=url,
        superwhisper_app=app_path,
        scheme=scheme,
        capture_timeout=capture_timeout,
        task_timeout=task_timeout,
        followup_timeout=followup_timeout,
        inbox_dir=base / "inbox",
        agent_tmp_dir=base / "tmp",
        state_dir=base / "state",
        opener=opener,
    )


def unused_loopback_url() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    finally:
        sock.close()
    return "http://127.0.0.1:" + str(port)


def wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())
