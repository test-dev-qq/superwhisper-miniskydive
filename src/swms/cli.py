"""Command-line interface for the Superwhisper/MiniSkydive voice bridge."""

from __future__ import annotations

import argparse
import math
import platform
import signal
import sys
from dataclasses import replace
from typing import Optional, Sequence

from . import __version__
from .bridge import Bridge, health_warnings
from .config import Settings, load_settings
from .errors import (
    ConfigError,
    MiniSkydiveError,
    MiniSkydiveUnavailable,
    SuperwhisperError,
    SuperwhisperUnavailable,
    SwmsError,
)
from .miniskydive import MiniSkydiveClient
from .state import load_active, pid_alive, remove_active
from .superwhisper import SuperwhisperClient


def _positive_seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number of seconds") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swms",
        description="Voice bridge between Superwhisper and MiniSkydive for macOS.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + __version__,
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="{ask,cancel,doctor}")

    ask = sub.add_parser("ask", help="start one voice conversation loop")
    ask.add_argument(
        "--allow-desktop-actions",
        action="store_true",
        help="consent to real desktop actions when MiniSkydive is not in dry-run mode",
    )
    ask.add_argument(
        "--text",
        metavar="COMMAND",
        help="diagnostic fallback: skip the initial voice prompt and use COMMAND",
    )
    ask.add_argument(
        "--capture-timeout",
        type=_positive_seconds,
        metavar="SECONDS",
        help="seconds to wait for the initial voice command",
    )
    ask.add_argument(
        "--task-timeout",
        type=_positive_seconds,
        metavar="SECONDS",
        help="seconds to wait for MiniSkydive to finish one task",
    )
    ask.add_argument(
        "--followup-timeout",
        type=_positive_seconds,
        metavar="SECONDS",
        help="seconds to wait for a spoken/typed follow-up",
    )

    sub.add_parser("cancel", help="stop active tasks started by this bridge")
    sub.add_parser("doctor", help="check Superwhisper and MiniSkydive readiness")
    return parser


def _sigterm_handler(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _install_sigterm_handler() -> Optional[object]:
    try:
        return signal.signal(signal.SIGTERM, _sigterm_handler)
    except (ValueError, OSError):
        return None


def _restore_sigterm_handler(previous: Optional[object]) -> None:
    if previous is None:
        return
    try:
        signal.signal(signal.SIGTERM, previous)  # type: ignore[arg-type]
    except (ValueError, OSError):
        pass


def _exit_code_for(exc: BaseException) -> int:
    if isinstance(exc, ConfigError):
        return 2
    if isinstance(exc, (SuperwhisperUnavailable, SuperwhisperError)):
        return 3
    if isinstance(exc, MiniSkydiveUnavailable):
        return 4
    return 5


def _cancel(settings: Settings) -> int:
    tasks = load_active(settings.state_dir)
    if not tasks:
        print("No active MiniSkydive tasks.")
        return 1
    stopped = 0
    failed = 0
    for task in tasks:
        alive = pid_alive(task.pid)
        label = "session " + task.session_id + (" (pid " + str(task.pid) + ")" if alive else " (orphaned)")
        try:
            client_settings = replace(settings, miniskydive_url=task.url)
            MiniSkydiveClient(client_settings).stop(task.session_id)
        except SwmsError as exc:
            failed += 1
            print("Could not stop " + label + ": " + str(exc), file=sys.stderr)
            if not alive:
                remove_active(settings.state_dir, pid=task.pid)
            continue
        stopped += 1
        print("Stopped " + label + ".")
        if not alive:
            remove_active(settings.state_dir, pid=task.pid)
    if stopped:
        print("Requested stop for " + str(stopped) + " active task(s).")
    if failed:
        print("Failed to stop " + str(failed) + " task(s).", file=sys.stderr)
    return 0 if stopped else 1


def _doctor(settings: Settings) -> int:
    print("superwhisper-miniskydive " + __version__)
    print("Python: " + platform.python_version())
    print("Platform: " + sys.platform)
    ready = True

    superwhisper = SuperwhisperClient(settings)
    try:
        app = superwhisper.check_available()
        version = superwhisper.app_version()
        running = "running" if superwhisper.is_running() else "not running (it will be launched on demand)"
        print(
            "Superwhisper: installed at "
            + str(app)
            + " ("
            + (version or "version unknown")
            + "); "
            + running
        )
    except SuperwhisperUnavailable as exc:
        print("Superwhisper: ERROR - " + str(exc))
        ready = False

    health: Optional[dict] = None
    try:
        miniskydive = MiniSkydiveClient(settings)
        health = miniskydive.health()
        print("MiniSkydive API: " + settings.miniskydive_url + " (reachable)")
        print("  state: " + str(health.get("state")))
        model = health.get("model")
        dialect = health.get("dialect")
        if model is not None:
            print("  model: " + str(model) + (" (" + str(dialect) + ")" if dialect else ""))
        print("  dry_run: " + str(health.get("dry_run")))
        print("  auto_capture_screen: " + str(health.get("auto_capture_screen")))
        print("  device_target: " + str(health.get("device_target")))
        permissions = health.get("permissions")
        if isinstance(permissions, dict):
            pieces = []
            for key in ("platform", "quartz_available", "screen_recording", "accessibility"):
                if key in permissions:
                    pieces.append(key + "=" + str(permissions[key]))
            if pieces:
                print("  permissions: " + ", ".join(pieces))
        for warning in health_warnings(health):
            print("  warning: " + warning)
        if health.get("dry_run") is True:
            print("Real-action consent: not required (MiniSkydive reports dry_run=true).")
        else:
            print("Real-action consent: pass --allow-desktop-actions to swms ask.")
    except (MiniSkydiveUnavailable, MiniSkydiveError) as exc:
        print("MiniSkydive API: ERROR - " + str(exc))
        ready = False

    print("Result: " + ("READY" if ready else "NOT READY"))
    return 0 if ready else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    previous = None
    try:
        if args.command == "ask":
            settings = load_settings(
                capture_timeout=args.capture_timeout,
                task_timeout=args.task_timeout,
                followup_timeout=args.followup_timeout,
            )
            previous = _install_sigterm_handler()
            bridge = Bridge(settings)
            return bridge.run(
                allow_desktop_actions=bool(args.allow_desktop_actions),
                initial_text=args.text,
            )
        if args.command == "cancel":
            settings = load_settings()
            return _cancel(settings)
        if args.command == "doctor":
            settings = load_settings()
            return _doctor(settings)
    except KeyboardInterrupt:
        print("swms: interrupted", file=sys.stderr)
        return 130
    except SwmsError as exc:
        print("swms: error: " + str(exc), file=sys.stderr)
        return _exit_code_for(exc)
    finally:
        _restore_sigterm_handler(previous)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
