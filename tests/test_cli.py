"""Command-line interface, diagnostics, cancellation, and signal tests."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support.fake_miniskydive import FakeMiniSkydiveServer, completed_script
from support.helpers import make_fake_app, unused_loopback_url, wait_until

from swms import cli
from swms.state import register_active, remove_active
from swms.superwhisper import SuperwhisperClient

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"


class CLITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = FakeMiniSkydiveServer()
        self.addCleanup(self.server.close)
        self.app = make_fake_app(self.root)
        self.base_env = {
            "HOME": str(self.root),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(SRC_ROOT),
            "SWMS_MINISKYDIVE_URL": self.server.url,
            "SWMS_SUPERWHISPER_APP": str(self.app),
            "SWMS_INBOX_DIR": str(self.root / "inbox"),
            "SWMS_TMP_DIR": str(self.root / "tmp"),
            "SWMS_STATE_DIR": str(self.root / "state"),
            "SWMS_OPEN_BIN": shutil.which("true") or "/usr/bin/true",
        }

    def env(self, **overrides) -> dict:
        env = dict(self.base_env)
        env.update(overrides)
        return env

    def run_cli(self, argv, *, env=None):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.dict(os.environ, env or self.base_env, clear=True):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main(argv)
                except SystemExit as exc:
                    code = int(exc.code)
        return code, out.getvalue(), err.getvalue()

    # -- parser and preflight ---------------------------------------------

    def test_help_and_version(self) -> None:
        expected = [
            (["--version"], "swms 0.1.0"),
            (["--help"], "ask,cancel,doctor"),
            (["ask", "--help"], "--allow-desktop-actions"),
            (["ask", "--help"], "--text COMMAND"),
            (["cancel", "--help"], "usage: swms cancel"),
            (["doctor", "--help"], "usage: swms doctor"),
        ]
        for argv, needle in expected:
            with self.subTest(argv=argv):
                out = io.StringIO()
                err = io.StringIO()
                with mock.patch.dict(os.environ, self.base_env, clear=True):
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as caught:
                            cli.main(list(argv))
                self.assertEqual(caught.exception.code, 0)
                self.assertIn(needle, out.getvalue() + err.getvalue())

    def test_ask_missing_superwhisper_exits_3(self) -> None:
        env = self.env(SWMS_SUPERWHISPER_APP=str(self.root / "missing.app"))
        code, _out, err = self.run_cli(["ask"], env=env)
        self.assertEqual(code, 3)
        self.assertIn("Superwhisper.app was not found", err)
        self.assertEqual(self.server.requests, [])

    def test_ask_unavailable_miniskydive_exits_4(self) -> None:
        env = self.env(SWMS_MINISKYDIVE_URL=unused_loopback_url())
        code, _out, err = self.run_cli(["ask"], env=env)
        self.assertEqual(code, 4)
        self.assertIn("not reachable", err)
        self.assertEqual(self.server.requests, [])

    def test_ask_invalid_config_exits_2(self) -> None:
        code, _out, err = self.run_cli(["doctor"], env=self.env(SWMS_MINISKYDIVE_URL="http://example.com:8790"))
        self.assertEqual(code, 2)
        self.assertIn("127.0.0.1", err)
        self.assertEqual(self.server.requests, [])

    def test_ask_invalid_timeout_argument_raises_usage(self) -> None:
        code, _out, err = self.run_cli(["ask", "--task-timeout", "0"])
        self.assertEqual(code, 2)
        self.assertIn("greater than zero", err)

    def test_consent_exit_blocks_prompt_and_task(self) -> None:
        self.server.health["dry_run"] = False
        code, out, err = self.run_cli(["ask"])
        self.assertEqual(code, 5)
        self.assertIn("--allow-desktop-actions", err)
        self.assertNotIn("Starting a MiniSkydive voice session", out)
        self.assertEqual(self.server.requests_to("/v1/input/text"), [])
        self.assertFalse((self.root / "inbox").exists())

    # -- ask ---------------------------------------------------------------

    def test_ask_text_path_completes_and_deletes_session(self) -> None:
        self.server.task_scripts = [completed_script("CLI_REPLY_UNIQUE")]
        code, out, err = self.run_cli(
            ["ask", "--text", "CLI_TEXT_COMMAND_UNIQUE", "--followup-timeout", "0.15"]
        )
        self.assertEqual(code, 0)
        inputs = self.server.requests_to("/v1/input/text")
        self.assertEqual(len(inputs), 1)
        payload = json.loads(inputs[0]["body"].decode("utf-8"))
        self.assertEqual(payload["text"], "CLI_TEXT_COMMAND_UNIQUE")
        self.assertFalse(payload["wait"])
        self.assertEqual(len([r for r in self.server.requests if r["method"] == "DELETE"]), 1)
        self.assertIn("--text", out)
        self.assertIn("dry-run", err)
        combined = out + err
        self.assertNotIn("CLI_TEXT_COMMAND_UNIQUE", combined)
        self.assertNotIn("CLI_REPLY_UNIQUE", combined)
        self.assertIn("follow-up window timed out", out.lower())

    # -- doctor ------------------------------------------------------------

    def test_doctor_ready_does_not_create_sessions(self) -> None:
        with mock.patch.object(SuperwhisperClient, "is_running", return_value=False):
            code, out, err = self.run_cli(["doctor"])
        self.assertEqual(code, 0, err)
        self.assertIn("READY", out)
        self.assertIn("superwhisper-miniskydive 0.1.0", out)
        self.assertIn("MiniSkydive API:", out)
        self.assertIn("permissions:", out)
        self.assertIn("Real-action consent: not required", out)
        health_requests = self.server.requests_to("/health")
        self.assertEqual(len(health_requests), 1)
        self.assertEqual(self.server.known_sessions, set())

    def test_doctor_missing_app_and_unreachable_api(self) -> None:
        env = self.env(SWMS_SUPERWHISPER_APP=str(self.root / "missing.app"))
        code, out, _err = self.run_cli(["doctor"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", out)
        self.assertIn("Superwhisper: ERROR", out)
        self.assertIn("MiniSkydive API:", out)

        env = self.env(SWMS_MINISKYDIVE_URL=unused_loopback_url())
        code, out, _err = self.run_cli(["doctor"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", out)
        self.assertIn("MiniSkydive API: ERROR", out)

    def test_doctor_reports_real_action_consent_requirement(self) -> None:
        self.server.health["dry_run"] = False
        with mock.patch.object(SuperwhisperClient, "is_running", return_value=False):
            code, out, _err = self.run_cli(["doctor"])
        self.assertEqual(code, 0)
        self.assertIn("pass --allow-desktop-actions", out)

    # -- cancel ------------------------------------------------------------

    def test_cancel_stops_orphaned_session_and_removes_stale_state(self) -> None:
        state_dir = self.root / "state"
        register_active(state_dir, session_id="ms-cancel-dead", url=self.server.url, pid=2_000_000_000, started_at=time.time())
        path = state_dir / "active-2000000000.json"
        self.assertTrue(path.exists())
        code, out, _err = self.run_cli(["cancel"])
        self.assertEqual(code, 0)
        self.assertIn("orphaned", out)
        self.assertEqual(len(self.server.requests_to("/v1/control/stop")), 1)
        self.assertFalse(path.exists())

    def test_cancel_stops_live_session_and_keeps_marker_for_bridge(self) -> None:
        state_dir = self.root / "state"
        register_active(state_dir, session_id="ms-cancel-live", url=self.server.url, pid=os.getpid(), started_at=time.time())
        path = state_dir / ("active-" + str(os.getpid()) + ".json")
        code, out, _err = self.run_cli(["cancel"])
        self.assertEqual(code, 0)
        self.assertIn("Stopped session ms-cancel-live", out)
        self.assertEqual(len(self.server.requests_to("/v1/control/stop")), 1)
        self.assertTrue(path.exists())
        remove_active(state_dir, pid=os.getpid())

    def test_cancel_without_active_tasks_returns_failure(self) -> None:
        code, out, _err = self.run_cli(["cancel"])
        self.assertEqual(code, 1)
        self.assertIn("No active MiniSkydive tasks", out)
        self.assertEqual(self.server.requests, [])

    # -- process-level interrupt ------------------------------------------

    def test_sigint_subprocess_cleans_up_active_task(self) -> None:
        self.server.task_scripts = ["slow"]
        env = self.env()
        proc = subprocess.Popen(
            [sys.executable, "-m", "swms", "ask", "--text", "SIGINT_UNIQUE_TASK"],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertTrue(
                wait_until(lambda: len(self.server.requests_to("/v1/input/text")) == 1, timeout=6.0)
            )
            self.assertTrue(
                wait_until(
                    lambda: bool(list((self.root / "state").glob("active-*.json"))),
                    timeout=4.0,
                )
            )
            proc.send_signal(signal.SIGINT)
            out, err = proc.communicate(timeout=10.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
        self.assertEqual(proc.returncode, 130, out + err)
        self.assertIn("interrupted", err)
        self.assertEqual(len(self.server.requests_to("/v1/control/stop")), 1)
        self.assertEqual(len([request for request in self.server.requests if request["method"] == "DELETE"]), 1)
        self.assertEqual(list((self.root / "state").glob("active-*.json")), [])
        self.assertNotIn("SIGINT_UNIQUE_TASK", out + err)


if __name__ == "__main__":
    unittest.main()
