"""Simulated integration tests for the full voice-loop orchestration."""

from __future__ import annotations

import io
import tempfile
import threading
import unittest
from pathlib import Path

from support.fake_miniskydive import (
    FakeMiniSkydiveServer,
    completed_script,
    done_only_script,
    error_script,
    max_steps_script,
    paused_script,
)
from support.fake_superwhisper import FakeSuperwhisperApp, NO_RESPONSE
from support.helpers import make_settings, unused_loopback_url, wait_until

from swms.bridge import Bridge, health_warnings, summarize_text
from swms.errors import BridgeError, ConsentRequired, MiniSkydiveUnavailable, SuperwhisperUnavailable, SwmsError
from swms.miniskydive import MiniSkydiveClient
from swms.superwhisper import SuperwhisperClient


class BridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = FakeMiniSkydiveServer()
        self.addCleanup(self.server.close)
        self.app = FakeSuperwhisperApp(self.root)

    def build(
        self,
        responses,
        *,
        scripts=None,
        allow_flag: bool = False,
        initial_text=None,
        **settings_kwargs,
    ):
        if scripts is not None:
            self.server.task_scripts = list(scripts)
        self.app.responses = list(responses)
        self.app.requests.clear()
        self.app.messages.clear()
        self.app.wake_argv.clear()
        self.app.missing_responses.clear()
        settings = make_settings(self.root, self.server.url, app=self.app.app, **settings_kwargs)
        out = io.StringIO()
        err = io.StringIO()
        bridge = Bridge(
            settings,
            superwhisper=SuperwhisperClient(settings, opener=self.app.opener),
            miniskydive=MiniSkydiveClient(settings),
            out=out,
            err=err,
        )
        return bridge, settings, out, err

    def input_requests(self):
        result = []
        for request in self.server.requests_to("/v1/input/text"):
            import json

            result.append(json.loads(request["body"].decode("utf-8")))
        return result

    def delete_requests(self):
        return [request for request in self.server.requests if request["method"] == "DELETE"]

    # -- happy paths -------------------------------------------------------

    def test_full_loop_uses_same_session_and_cleans_up(self) -> None:
        command = "OPEN_SAFARI_UNIQUE_Міні Привет ; $(echo not-a-shell) | echo two"
        first_reply = "FIRST_REPLY_UNIQUE. The latest release is available."
        follow_up = "NOW_OPEN_RELEASE_NOTES_UNIQUE"
        second_reply = "SECOND_REPLY_UNIQUE — done."
        bridge, settings, out, err = self.build(
            [command, follow_up, b""],
            scripts=[completed_script(first_reply), completed_script(second_reply)],
        )
        rc = bridge.run(allow_desktop_actions=False)
        self.assertEqual(rc, 0)

        inputs = self.input_requests()
        self.assertEqual([item["text"] for item in inputs], [command, follow_up])
        self.assertTrue(all(item["wait"] is False for item in inputs))
        session_ids = {item["session_id"] for item in inputs}
        self.assertEqual(len(session_ids), 1)
        session_id = inputs[0]["session_id"]
        self.assertTrue(session_id.startswith("ms-"))

        self.assertEqual(len(self.app.requests), 3)
        self.assertEqual({request["sessionId"] for request in self.app.requests}, {session_id})
        initial, result_one, result_two = self.app.requests
        self.assertEqual(initial["status"], "completed")
        self.assertEqual(initial["summary"], "MiniSkydive: what should I do?")
        self.assertIn("dictation shortcut", self.app.messages[0])
        self.assertEqual(result_one["status"], "completed")
        self.assertTrue(result_one["summary"].startswith("FIRST_REPLY_UNIQUE."))
        self.assertIn(first_reply, self.app.messages[1])
        self.assertIn("Reply by voice or text to continue.", self.app.messages[1])
        self.assertEqual(result_two["status"], "completed")
        self.assertTrue(result_two["summary"].startswith("SECOND_REPLY_UNIQUE"))
        self.assertIn(second_reply, self.app.messages[2])

        deletes = self.delete_requests()
        self.assertEqual(len(deletes), 1)
        self.assertTrue(deletes[0]["path"].endswith("/" + session_id))
        self.assertNotIn(session_id, self.server.known_sessions)
        self.assertEqual(list(settings.state_dir.glob("active-*.json")) if settings.state_dir.exists() else [], [])
        self.assertEqual(list(settings.inbox_dir.glob("swms-*.json")), [])
        self.assertFalse(settings.agent_tmp_dir.exists() and any(settings.agent_tmp_dir.glob("swms-*")))
        combined = out.getvalue() + err.getvalue()
        self.assertNotIn(command, combined)
        self.assertNotIn(first_reply, combined)
        self.assertNotIn(follow_up, combined)
        self.assertNotIn(second_reply, combined)
        self.assertIn(session_id, out.getvalue())

    def test_initial_dismissal_starts_no_task(self) -> None:
        bridge, settings, out, _err = self.build([b""])
        self.assertEqual(bridge.run(), 0)
        self.assertEqual(self.input_requests(), [])
        self.assertEqual(len(self.app.requests), 1)
        self.assertEqual(self.delete_requests(), [])
        self.assertIn("dismissed", out.getvalue())
        self.assertFalse(settings.state_dir.exists())

    def test_text_fallback_skips_initial_prompt(self) -> None:
        bridge, _settings, out, _err = self.build([b""])
        self.assertEqual(bridge.run(initial_text="TEXT_FALLBACK_COMMAND"), 0)
        inputs = self.input_requests()
        self.assertEqual([item["text"] for item in inputs], ["TEXT_FALLBACK_COMMAND"])
        self.assertEqual(len(self.app.requests), 1)
        self.assertEqual(self.app.requests[0]["status"], "completed")
        self.assertIn("--text", out.getvalue())

    def test_followup_timeout_ends_session(self) -> None:
        bridge, settings, out, _err = self.build(["first command", NO_RESPONSE], followup_timeout=0.15)
        self.assertEqual(bridge.run(), 0)
        self.assertEqual(len(self.input_requests()), 1)
        self.assertEqual(len(self.app.requests), 2)
        self.assertIn("timed out", out.getvalue().lower())
        self.assertTrue(list(settings.inbox_dir.glob("swms-dismiss-*.json")))
        self.assertEqual(len(self.delete_requests()), 1)

    def test_real_action_consent_is_required(self) -> None:
        self.server.health["dry_run"] = False
        bridge, _settings, out, err = self.build(["command"])
        with self.assertRaises(ConsentRequired) as caught:
            bridge.run(allow_desktop_actions=False)
        self.assertIn("--allow-desktop-actions", str(caught.exception))
        self.assertEqual(self.app.wake_argv, [])
        self.assertEqual(self.input_requests(), [])
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn("command", err.getvalue())

    def test_real_action_with_flag_proceeds(self) -> None:
        self.server.health["dry_run"] = False
        bridge, _settings, out, _err = self.build(["command", b""])
        self.assertEqual(bridge.run(allow_desktop_actions=True), 0)
        self.assertEqual(len(self.input_requests()), 1)
        self.assertEqual(out.getvalue().count("Starting a MiniSkydive voice session"), 1)

    def test_dry_run_is_announced(self) -> None:
        self.server.health["dry_run"] = True
        bridge, _settings, _out, err = self.build(["command", b""])
        self.assertEqual(bridge.run(), 0)
        self.assertIn("dry-run", err.getvalue())
        self.assertNotIn("Warning: MiniSkydive is in dry-run mode", _out.getvalue())

    # -- results and failures ---------------------------------------------

    def test_done_only_completion_uses_done_summary(self) -> None:
        bridge, _settings, _out, _err = self.build(
            ["command", b""],
            scripts=[done_only_script("DONE_SUMMARY_UNIQUE")],
        )
        self.assertEqual(bridge.run(), 0)
        result = self.app.requests[1]
        self.assertEqual(result["status"], "completed")
        self.assertIn("DONE_SUMMARY_UNIQUE", result["summary"])
        self.assertIn("DONE_SUMMARY_UNIQUE", self.app.messages[1])

    def test_paused_result_invites_followup(self) -> None:
        bridge, _settings, _out, _err = self.build(
            ["command", b""],
            scripts=[paused_script("I need more information?")],
        )
        self.assertEqual(bridge.run(), 0)
        result = self.app.requests[1]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"], "MiniSkydive paused - reply to continue")
        self.assertIn("I need more information?", self.app.messages[1])
        self.assertIn("paused", self.app.messages[1])
        self.assertIn("Reply by voice or text to continue.", self.app.messages[1])

    def test_max_steps_result_invites_followup(self) -> None:
        bridge, _settings, _out, _err = self.build(
            ["command", b""],
            scripts=[max_steps_script()],
        )
        self.assertEqual(bridge.run(), 0)
        result = self.app.requests[1]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"], "MiniSkydive reached its step limit")
        self.assertIn("step limit", self.app.messages[1])

    def test_error_result_is_filtered_and_keeps_session_open(self) -> None:
        bridge, _settings, _out, _err = self.build(
            ["command", b""],
            scripts=[error_script("provider failed at https://secret.example/path")],
        )
        self.assertEqual(bridge.run(), 0)
        result = self.app.requests[1]
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["summary"], "MiniSkydive error")
        self.assertIn("could not complete", self.app.messages[1])
        self.assertNotIn("secret.example", self.app.messages[1])
        self.assertNotIn("provider failed", self.app.messages[1])
        self.assertIn("Reply by voice or text to continue.", self.app.messages[1])

    def test_initial_voice_timeout_is_an_error_and_dismisses(self) -> None:
        bridge, settings, _out, _err = self.build([NO_RESPONSE], capture_timeout=0.15)
        with self.assertRaises(BridgeError):
            bridge.run()
        self.assertEqual(self.input_requests(), [])
        self.assertTrue(list(settings.inbox_dir.glob("swms-dismiss-*.json")))
        self.assertFalse(settings.state_dir.exists())

    def test_missing_superwhisper_fails_before_miniskydive(self) -> None:
        settings = make_settings(self.root, self.server.url, app=self.root / "missing.app")
        bridge = Bridge(settings, out=io.StringIO(), err=io.StringIO())
        with self.assertRaises(SuperwhisperUnavailable):
            bridge.run()
        self.assertEqual(self.server.requests, [])

    def test_unavailable_miniskydive_fails_before_voice_prompt(self) -> None:
        settings = make_settings(self.root, unused_loopback_url(), app=self.app.app)
        bridge = Bridge(settings, superwhisper=SuperwhisperClient(settings, opener=self.app.opener), out=io.StringIO(), err=io.StringIO())
        with self.assertRaises(MiniSkydiveUnavailable):
            bridge.run()
        self.assertEqual(self.app.wake_argv, [])
        self.assertEqual(self.server.requests, [])

    def test_task_timeout_stops_task_and_cleans_up(self) -> None:
        bridge, settings, _out, _err = self.build(["zzslowzz command"], scripts=["slow"], task_timeout=0.2)
        with self.assertRaises(BridgeError):
            bridge.run()
        self.assertEqual(len(self.server.requests_to("/v1/control/stop")), 1)
        self.assertEqual(len(self.input_requests()), 1)
        self.assertEqual(len(self.app.requests), 1)
        self.assertEqual(len(self.delete_requests()), 1)
        self.assertEqual(list(settings.state_dir.glob("active-*.json")) if settings.state_dir.exists() else [], [])

    def test_external_stop_ends_loop_without_result_prompt(self) -> None:
        bridge, settings, out, _err = self.build(["zzslowzz command"], scripts=["slow"])
        result = {}

        def run_bridge() -> None:
            try:
                result["rc"] = bridge.run()
            except BaseException as exc:  # pragma: no cover - reported by assertion
                result["error"] = repr(exc)

        thread = threading.Thread(target=run_bridge, daemon=True)
        thread.start()
        self.assertTrue(wait_until(lambda: bool(list(settings.state_dir.glob("active-*.json"))) if settings.state_dir.exists() else False, timeout=3.0))
        session_id = self.app.requests[0]["sessionId"]
        MiniSkydiveClient(settings).stop(session_id)
        thread.join(timeout=5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, {"rc": 0})
        self.assertEqual(len(self.app.requests), 1)
        self.assertEqual(len(self.input_requests()), 1)
        self.assertEqual(len(self.delete_requests()), 1)
        self.assertIn("stopped", out.getvalue().lower())

    def test_ambiguous_submit_is_not_retried(self) -> None:
        self.server.submit_mode = "abort"
        bridge, settings, _out, _err = self.build(["do this"])
        with self.assertRaises(SwmsError):
            bridge.run()
        self.assertEqual(len(self.server.requests_to("/v1/input/text")), 1)
        self.assertEqual(len(self.app.requests), 1)
        self.assertEqual(len(self.delete_requests()), 1)
        self.assertEqual(list(settings.state_dir.glob("active-*.json")) if settings.state_dir.exists() else [], [])

    def test_task_events_error_event_without_terminal_times_out(self) -> None:
        bridge, _settings, _out, _err = self.build(["command"], scripts=["slow"], task_timeout=0.15)
        with self.assertRaises(BridgeError):
            bridge.run()
        self.assertEqual(len(self.server.requests_to("/v1/control/stop")), 1)

    def test_separate_bridges_use_distinct_sessions(self) -> None:
        bridge, _settings, _out, _err = self.build(["first command", b""], scripts=[completed_script("ONE")])
        self.assertEqual(bridge.run(), 0)
        first_session = self.app.requests[0]["sessionId"]
        bridge2, _settings2, _out2, _err2 = self.build(["second command", b""], scripts=[completed_script("TWO")])
        self.assertEqual(bridge2.run(), 0)
        second_session = self.app.requests[0]["sessionId"]
        self.assertNotEqual(first_session, second_session)
        self.assertEqual(len(self.delete_requests()), 2)
        self.assertEqual({request["sessionId"] for request in self.app.requests}, {second_session})

    # -- diagnostics helpers ----------------------------------------------

    def test_health_warnings(self) -> None:
        self.assertEqual(health_warnings({"dry_run": True}), ["MiniSkydive is in dry-run mode; desktop actions will be simulated."])
        health = {
            "dry_run": False,
            "auto_capture_screen": False,
            "device_target": "linux",
            "permissions": {"platform": "darwin", "quartz_available": False, "screen_recording": False, "accessibility": False},
        }
        warnings = health_warnings(health)
        self.assertEqual(len(warnings), 5)
        self.assertTrue(any("auto_capture_screen" in warning for warning in warnings))
        self.assertTrue(any("Accessibility" in warning for warning in warnings))

    def test_summary_compression(self) -> None:
        self.assertEqual(summarize_text("short"), "short")
        words = "word " * 80
        compressed = summarize_text(words.strip(), limit=50)
        self.assertLessEqual(len(compressed), 53)
        self.assertTrue(compressed.endswith("..."))
        self.assertEqual(summarize_text("Привіт, світ!"), "Привіт, світ!")


if __name__ == "__main__":
    unittest.main()
