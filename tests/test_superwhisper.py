"""Superwhisper inbox/response protocol tests with a simulated app."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support.fake_superwhisper import FakeSuperwhisperApp, NO_RESPONSE
from support.helpers import make_settings

from swms.config import MAX_RESPONSE_BYTES
from swms.errors import ConfigError, SuperwhisperError, SuperwhisperUnavailable
from swms.superwhisper import SuperwhisperClient


class SuperwhisperPromptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = FakeSuperwhisperApp(self.root)
        self.settings = make_settings(self.root, "http://127.0.0.1:8790", app=self.app.app)
        self.client = SuperwhisperClient(self.settings, opener=self.app.opener)

    def prompt(self, **kwargs):
        defaults = {
            "session_id": "ms-test-session",
            "status": "completed",
            "summary": "Summary",
            "message": "Message body",
            "timeout": 1.0,
        }
        defaults.update(kwargs)
        return self.client.prompt(**defaults)

    def test_prompt_payload_wake_unicode_and_cleanup(self) -> None:
        self.settings.agent_tmp_dir.mkdir(parents=True)
        (self.settings.agent_tmp_dir / "unrelated.txt").write_text("keep me", encoding="utf-8")
        self.app.responses = ["Привіт, світ! Привет, мир!\nline two — ok"]
        reply = self.prompt()
        self.assertEqual(reply.kind, "response")
        self.assertEqual(reply.text, "Привіт, світ! Привет, мир!\nline two — ok")

        request = self.app.requests[0]
        self.assertEqual(request["kind"], "update")
        self.assertEqual(request["agent"], "miniskydive")
        self.assertEqual(request["status"], "completed")
        self.assertEqual(request["sessionId"], "ms-test-session")
        self.assertTrue(request["requestId"])
        self.assertEqual(request["summary"], "Summary")
        self.assertEqual(self.app.messages[0], "Message body")
        for forbidden in ("hookPid", "cwd", "project", "branch", "title"):
            self.assertNotIn(forbidden, request)
        self.assertTrue(Path(request["messageFile"]).name.startswith("swms-"))
        self.assertTrue(Path(request["messageFile"]).name.endswith("-message.txt"))
        self.assertTrue(Path(request["responseFile"]).name.endswith("-response.txt"))
        self.assertEqual(
            self.app.wake_argv[0],
            [self.settings.opener, "-g", "superwhisper://agent-wake"],
        )
        self.assertFalse(Path(request["messageFile"]).exists())
        self.assertFalse(Path(request["responseFile"]).exists())
        self.assertEqual((self.settings.agent_tmp_dir / "unrelated.txt").read_text(encoding="utf-8"), "keep me")
        self.assertEqual(list(self.settings.inbox_dir.glob("swms-*.json")), [])

    def test_unique_paths_and_request_ids(self) -> None:
        self.app.responses = ["one", "two"]
        first = self.prompt()
        second = self.prompt()
        self.assertEqual((first.kind, second.kind), ("response", "response"))
        self.assertEqual(len(self.app.requests), 2)
        self.assertNotEqual(self.app.requests[0]["requestId"], self.app.requests[1]["requestId"])
        self.assertNotEqual(self.app.requests[0]["responseFile"], self.app.requests[1]["responseFile"])

    def test_empty_response_is_dismissed(self) -> None:
        self.app.responses = [b""]
        reply = self.prompt(timeout=1.0)
        self.assertEqual((reply.kind, reply.text), ("dismissed", ""))
        request = self.app.requests[0]
        self.assertFalse(Path(request["messageFile"]).exists())
        self.assertFalse(Path(request["responseFile"]).exists())

    def test_whitespace_only_response_is_dismissed(self) -> None:
        self.app.responses = ["   \n\t"]
        reply = self.prompt(timeout=1.0)
        self.assertEqual(reply.kind, "dismissed")

    def test_timeout_dismisses_and_cleans_own_files(self) -> None:
        self.app.responses = [NO_RESPONSE]
        self.settings.agent_tmp_dir.mkdir(parents=True)
        (self.settings.agent_tmp_dir / "unrelated.txt").write_text("keep", encoding="utf-8")
        reply = self.prompt(timeout=0.15)
        self.assertEqual(reply.kind, "timeout")
        request = self.app.requests[0]
        self.assertFalse(Path(request["messageFile"]).exists())
        self.assertFalse(Path(request["responseFile"]).exists())
        dismiss_files = list(self.settings.inbox_dir.glob("swms-dismiss-*.json"))
        self.assertEqual(len(dismiss_files), 1)
        payload = json.loads(dismiss_files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload, {"kind": "dismiss", "sessionId": "ms-test-session"})
        self.assertEqual((self.settings.agent_tmp_dir / "unrelated.txt").read_text(encoding="utf-8"), "keep")

    def test_missing_app_fails_before_any_inbox_write(self) -> None:
        settings = make_settings(self.root, "http://127.0.0.1:8790", app=self.root / "missing.app")
        client = SuperwhisperClient(settings, opener=self.app.opener)
        with self.assertRaises(SuperwhisperUnavailable):
            client.prompt("ms-test", status="completed", summary="S", message="M", timeout=1.0)
        self.assertFalse(settings.inbox_dir.exists())
        self.assertEqual(self.app.wake_argv, [])

    def test_missing_info_plist_is_not_available(self) -> None:
        broken = self.root / "broken.app" / "Contents"
        broken.mkdir(parents=True)
        settings = make_settings(self.root, "http://127.0.0.1:8790", app=broken.parent)
        with self.assertRaises(SuperwhisperUnavailable):
            SuperwhisperClient(settings, opener=self.app.opener).check_available()

    def test_opener_failure_cleans_up_and_does_not_dismiss(self) -> None:
        self.app.opener_error = True
        with self.assertRaises(SuperwhisperError):
            self.prompt()
        self.assertEqual(list(self.settings.inbox_dir.glob("swms-*.json")), [])
        self.assertFalse(self.settings.agent_tmp_dir.exists() and any(self.settings.agent_tmp_dir.iterdir()))
        self.assertEqual(self.app.wake_argv[0][1:], ["-g", "superwhisper://agent-wake"])

    def test_response_symlink_is_rejected_and_cleaned_up(self) -> None:
        target = self.root / "outside.txt"
        target.write_text("outside stays", encoding="utf-8")

        def make_symlink(payload):
            Path(payload["responseFile"]).symlink_to(target)
            return NO_RESPONSE

        self.app.responses = [make_symlink]
        with self.assertRaises(SuperwhisperError):
            self.prompt(timeout=1.0)
        self.assertEqual(target.read_text(encoding="utf-8"), "outside stays")
        request = self.app.requests[0]
        self.assertFalse(Path(request["responseFile"]).exists())
        self.assertFalse(Path(request["messageFile"]).exists())

    def test_oversized_response_is_rejected(self) -> None:
        self.app.responses = [b"x" * (MAX_RESPONSE_BYTES + 1)]
        with self.assertRaises(SuperwhisperError):
            self.prompt(timeout=1.0)
        request = self.app.requests[0]
        self.assertFalse(Path(request["responseFile"]).exists())
        self.assertFalse(Path(request["messageFile"]).exists())

    def test_unrelated_stale_response_file_is_not_read(self) -> None:
        self.settings.agent_tmp_dir.mkdir(parents=True)
        (self.settings.agent_tmp_dir / "swms-stale-response.txt").write_text("stale", encoding="utf-8")
        self.app.responses = ["fresh"]
        reply = self.prompt()
        self.assertEqual(reply.text, "fresh")
        self.assertEqual((self.settings.agent_tmp_dir / "swms-stale-response.txt").read_text(encoding="utf-8"), "stale")

    def test_invalid_session_id_is_rejected_before_delivery(self) -> None:
        with self.assertRaises(ConfigError):
            self.prompt(session_id="bad/id")
        self.assertEqual(self.app.requests, [])

    def test_wake_scheme_is_configurable(self) -> None:
        self.app.responses = ["ok"]
        settings = make_settings(self.root, "http://127.0.0.1:8790", app=self.app.app, scheme="superwhisper-debug")
        client = SuperwhisperClient(settings, opener=self.app.opener)
        reply = client.prompt("ms-test", status="completed", summary="S", message="M", timeout=1.0)
        self.assertEqual(reply.kind, "response")
        self.assertEqual(self.app.wake_argv[0][2], "superwhisper-debug://agent-wake")

    def test_custom_opener_can_report_failure(self) -> None:
        settings = make_settings(self.root, "http://127.0.0.1:8790", app=self.app.app)
        client = SuperwhisperClient(settings, opener=lambda argv: 1)
        with self.assertRaises(SuperwhisperError):
            client.prompt("ms-test", status="completed", summary="S", message="M", timeout=1.0)


class SuperwhisperMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = FakeSuperwhisperApp(self.root)
        self.client = SuperwhisperClient(make_settings(self.root, "http://127.0.0.1:8790", app=self.app.app))

    def test_version_read_from_info_plist(self) -> None:
        self.assertEqual(self.client.app_version(), "9.9.9")
        fake = self.root / "superwhisper.app" / "Contents" / "Info.plist"
        fake.write_text("not a plist", encoding="utf-8")
        self.assertIsNone(self.client.app_version())

    def test_is_running_uses_pgrep_result(self) -> None:
        completed = mock.Mock(returncode=0)
        with mock.patch("swms.superwhisper.shutil.which", return_value="/usr/bin/pgrep"), mock.patch(
            "swms.superwhisper.subprocess.run", return_value=completed
        ) as run:
            self.assertTrue(self.client.is_running())
        self.assertEqual(run.call_args.args[0][:2], ["/usr/bin/pgrep", "-x"])

    def test_is_running_is_false_without_pgrep_or_on_failure(self) -> None:
        with mock.patch("swms.superwhisper.shutil.which", return_value=None), mock.patch(
            "swms.superwhisper.Path.exists", return_value=False
        ):
            self.assertFalse(self.client.is_running())
        failed = mock.Mock(returncode=1)
        with mock.patch("swms.superwhisper.shutil.which", return_value="/usr/bin/pgrep"), mock.patch(
            "swms.superwhisper.subprocess.run", return_value=failed
        ):
            self.assertFalse(self.client.is_running())


if __name__ == "__main__":
    unittest.main()
