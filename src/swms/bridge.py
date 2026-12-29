"""Voice-loop orchestration for the Superwhisper/MiniSkydive bridge."""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional, TextIO

from .config import (
    MAX_TRANSCRIPT_CHARS,
    Settings,
    new_session_id,
    validate_session_id,
)
from .errors import BridgeError, ConsentRequired, MiniSkydiveError, SwmsError
from .miniskydive import MiniSkydiveClient, TaskCollector, TaskOutcome
from .state import register_active, remove_active
from .superwhisper import SuperwhisperClient

FOOTER = "\n\nReply by voice or text to continue."
INITIAL_SUMMARY = "MiniSkydive: what should I do?"
HELLO_TIMEOUT = 5.0
TASK_POLL_SLICE = 0.5


def summarize_text(text: str, limit: int = 200) -> str:
    """Compress user-facing text for a Superwhisper summary line."""
    compact = " ".join(str(text).split())
    if len(compact) <= limit:
        return compact
    head = compact[:limit]
    best = -1
    for marker in (". ", "! ", "? "):
        best = max(best, head.rfind(marker))
    if best >= limit // 2:
        return compact[: best + 1].rstrip()
    space = head.rfind(" ")
    if space >= limit // 2:
        return head[:space].rstrip() + "..."
    return head.rstrip() + "..."


def _clean_error_text(message: str, limit: int = 300) -> str:
    """Return a short error string only if it looks safe for display."""
    text = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in str(message)).strip()
    if not text:
        return ""
    lowered = text.lower()
    forbidden = (
        "traceback",
        "bearer ",
        "authorization:",
        "api_key",
        "api key",
        "http://",
        "https://",
        "/users/",
        "/private/",
        "file \"",
        "token=",
        "sk-",
    )
    if any(marker in lowered for marker in forbidden):
        return ""
    compact = " ".join(text.split())
    if len(compact) > limit:
        compact = compact[: max(1, limit - 3)].rstrip() + "..."
    return compact


def health_warnings(health: dict) -> list[str]:
    """Return actionable warnings from a MiniSkydive /health response."""
    warnings: list[str] = []
    if health.get("dry_run") is True:
        warnings.append("MiniSkydive is in dry-run mode; desktop actions will be simulated.")
    if health.get("auto_capture_screen") is False:
        warnings.append("MiniSkydive reports auto_capture_screen=false; API tasks may not see the screen.")
    target = health.get("device_target")
    if isinstance(target, str) and target and target != "macos":
        warnings.append(
            "MiniSkydive API target is " + repr(target) + ", not macOS; desktop actions will target that device."
        )
    permissions = health.get("permissions")
    if isinstance(permissions, dict) and permissions.get("platform") == "darwin":
        if permissions.get("quartz_available") is False:
            warnings.append(
                "MiniSkydive's local backend reports that PyObjC/Quartz is unavailable; macOS actions may fail."
            )
        if permissions.get("screen_recording") is False:
            warnings.append(
                "MiniSkydive's local backend reports Screen Recording permission is missing; API tasks may not see the screen."
            )
        if permissions.get("accessibility") is False:
            warnings.append(
                "MiniSkydive's local backend reports Accessibility permission is missing; API tasks may not control the desktop."
            )
    return warnings


def format_outcome(outcome: TaskOutcome) -> tuple[str, str, str]:
    """Return (Superwhisper status, summary, message) for a task outcome."""
    reply = (outcome.reply or "").strip()
    done = (outcome.done_summary or "").strip()
    status = outcome.status
    if status == "completed":
        text = reply or done or "MiniSkydive finished the task."
        return "completed", summarize_text(text), text + FOOTER
    if status == "paused":
        note = "MiniSkydive paused before finishing. Reply with what to do next."
        text = (reply + "\n\n" + note) if reply else note
        return "completed", "MiniSkydive paused - reply to continue", text + FOOTER
    if status == "max_steps":
        note = "MiniSkydive reached its step limit before finishing. Reply with what to do next."
        text = (reply + "\n\n" + note) if reply else note
        return "completed", "MiniSkydive reached its step limit", text + FOOTER
    if status == "error":
        detail = _clean_error_text(outcome.error_message)
        text = "MiniSkydive could not complete the task."
        if detail:
            text += "\n\n" + detail
        return "error", "MiniSkydive error", text + FOOTER
    return "error", "MiniSkydive error", "MiniSkydive ended without a recognized result." + FOOTER


def initial_message(simulated: bool) -> str:
    lines = [
        "MiniSkydive voice command",
        "",
        "Focus this window, then press your Superwhisper dictation shortcut and speak what MiniSkydive should do. You can also type the command. Send it when ready.",
    ]
    if simulated:
        lines.extend(["", "MiniSkydive is in dry-run mode; desktop actions will be simulated."])
    lines.extend(
        [
            "",
            "Your words go to the local MiniSkydive app. Its configured vision model may use a cloud provider.",
        ]
    )
    return "\n".join(lines)


class Bridge:
    """Run one voice conversation session, optionally with injected clients for tests."""

    def __init__(
        self,
        settings: Settings,
        *,
        superwhisper: Optional[SuperwhisperClient] = None,
        miniskydive: Optional[MiniSkydiveClient] = None,
        session_id_factory: Optional[Callable[[], str]] = None,
        pid: Optional[int] = None,
        out: Optional[TextIO] = None,
        err: Optional[TextIO] = None,
    ) -> None:
        self.settings = settings
        self._superwhisper = superwhisper or SuperwhisperClient(settings)
        self._miniskydive = miniskydive or MiniSkydiveClient(settings)
        self._session_id_factory = session_id_factory or new_session_id
        self._pid = os.getpid() if pid is None else int(pid)
        self._out = out
        self._err = err

    def _stdout(self) -> TextIO:
        return self._out if self._out is not None else sys.stdout

    def _stderr(self) -> TextIO:
        return self._err if self._err is not None else sys.stderr

    def _say(self, message: str) -> None:
        print(message, file=self._stdout(), flush=True)

    def _warn(self, message: str) -> None:
        print(message, file=self._stderr(), flush=True)

    @staticmethod
    def _validate_transcript(text: str) -> None:
        if "\x00" in text:
            raise BridgeError("The voice command contains an unsupported control character.")
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise BridgeError("The voice command is not valid Unicode text.") from exc
        if len(text) > MAX_TRANSCRIPT_CHARS:
            raise BridgeError(
                "The voice command is too long (maximum " + str(MAX_TRANSCRIPT_CHARS) + " characters)."
            )

    def _report_health(self, health: dict) -> None:
        for warning in health_warnings(health):
            self._warn("Warning: " + warning)

    def _stop_best_effort(self, session_id: str) -> None:
        try:
            self._miniskydive.stop(session_id)
        except Exception:
            self._warn(
                "Warning: could not stop the MiniSkydive task automatically. Run swms cancel or check MiniSkydive."
            )

    def _delete_session_best_effort(self, session_id: str) -> None:
        try:
            self._miniskydive.delete_session(session_id)
        except Exception:
            pass

    def _wait_for_hello(self, session_id: str, stream) -> dict:
        deadline = time.monotonic() + HELLO_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BridgeError("Timed out waiting for MiniSkydive's event stream.")
            event = stream.recv_event(remaining)
            if event is None:
                continue
            if event.get("type") != "hello":
                continue
            data = event.get("data")
            if not isinstance(data, dict) or data.get("session_id") != session_id:
                raise BridgeError("MiniSkydive opened a different session than requested.")
            if data.get("state") != "idle":
                raise BridgeError(
                    "MiniSkydive's session is not idle. Wait for its task to finish or cancel it before continuing."
                )
            return event

    def _run_task(self, session_id: str, text: str) -> TaskOutcome:
        stream = self._miniskydive.open_stream(session_id)
        submitted = False
        acknowledged = False
        try:
            self._wait_for_hello(session_id, stream)
            submitted = True
            self._miniskydive.submit_text(session_id, text)
            acknowledged = True
            try:
                register_active(
                    self.settings.state_dir,
                    session_id=session_id,
                    url=self.settings.miniskydive_url,
                    pid=self._pid,
                )
            except SwmsError as exc:
                raise BridgeError("Could not record the active-task state: " + str(exc)) from exc

            collector = TaskCollector()
            deadline = time.monotonic() + self.settings.task_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeError(
                        "MiniSkydive did not finish within the task timeout ("
                        + format(self.settings.task_timeout, "g")
                        + "s); stopping it."
                    )
                event = stream.recv_event(min(remaining, TASK_POLL_SLICE))
                if event is None:
                    continue
                if collector.feed(event):
                    return collector.outcome()
        except BaseException:
            if submitted:
                if not acknowledged:
                    # The request may have reached MiniSkydive just before an
                    # interrupt. Give the server a moment before stopping so a
                    # late-starting task is also cancelled.
                    time.sleep(0.25)
                self._stop_best_effort(session_id)
            raise
        finally:
            try:
                remove_active(self.settings.state_dir, pid=self._pid)
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def run(
        self,
        *,
        allow_desktop_actions: bool = False,
        initial_text: Optional[str] = None,
    ) -> int:
        self._superwhisper.check_available()
        health = self._miniskydive.health()
        if not isinstance(health, dict):
            raise MiniSkydiveError("MiniSkydive /health returned an unexpected response.")
        simulated = health.get("dry_run") is True
        if not simulated and not allow_desktop_actions:
            raise ConsentRequired(
                "MiniSkydive is configured for real desktop actions (dry_run is false). "
                "Re-run with --allow-desktop-actions to confirm that voice commands may control "
                "your desktop. Read the README privacy section first."
            )
        self._report_health(health)

        session_id = self._session_id_factory()
        validate_session_id(session_id)
        self._say("Starting a MiniSkydive voice session (session " + session_id + ").")

        if initial_text is not None:
            command = initial_text.strip()
            if not command:
                raise BridgeError("--text must contain a non-empty command.")
            self._validate_transcript(command)
            self._say("Using the command supplied with --text (skipping the initial voice prompt).")
        else:
            self._say("Waiting for a voice command from Superwhisper...")
            reply = self._superwhisper.prompt(
                session_id,
                status="completed",
                summary=INITIAL_SUMMARY,
                message=initial_message(simulated),
                timeout=self.settings.capture_timeout,
            )
            if reply.kind == "dismissed":
                self._say("Initial prompt dismissed; no task was started.")
                return 0
            if reply.kind == "timeout":
                raise BridgeError(
                    "Timed out waiting for the initial voice command. "
                    "Check Superwhisper or increase --capture-timeout."
                )
            command = reply.text.strip()
            if not command:
                self._say("Initial prompt was empty; no task was started.")
                return 0
            self._validate_transcript(command)

        try:
            while True:
                outcome = self._run_task(session_id, command)
                if outcome.status == "stopped":
                    self._say("MiniSkydive stopped the active task; ending the voice session.")
                    return 0
                if outcome.status == "completed":
                    self._say("MiniSkydive completed the task; showing the result in Superwhisper.")
                elif outcome.status in ("paused", "max_steps"):
                    self._say("MiniSkydive paused before finishing; showing the result in Superwhisper.")
                else:
                    self._say("MiniSkydive reported an error; showing the result in Superwhisper.")
                status, summary, message = format_outcome(outcome)
                reply = self._superwhisper.prompt(
                    session_id,
                    status=status,
                    summary=summary,
                    message=message,
                    timeout=self.settings.followup_timeout,
                )
                if reply.kind == "dismissed":
                    self._say("Interaction window dismissed; ending the voice session.")
                    return 0
                if reply.kind == "timeout":
                    self._say("Follow-up window timed out; ending the voice session.")
                    return 0
                command = reply.text.strip()
                if not command:
                    self._say("Follow-up was empty; ending the voice session.")
                    return 0
                self._validate_transcript(command)
                self._say("Sending follow-up to MiniSkydive...")
        finally:
            self._delete_session_best_effort(session_id)
