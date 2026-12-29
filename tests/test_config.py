"""Configuration, loopback validation, and session-id tests."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from swms.config import (
    DEFAULT_CAPTURE_TIMEOUT,
    DEFAULT_FOLLOWUP_TIMEOUT,
    DEFAULT_OPEN_BIN,
    DEFAULT_TASK_TIMEOUT,
    load_settings,
    new_session_id,
    parse_loopback_url,
    validate_scheme,
    validate_session_id,
)
from swms.errors import ConfigError


class LoopbackURLTests(unittest.TestCase):
    def test_accepts_numeric_loopback_http(self) -> None:
        self.assertEqual(parse_loopback_url("http://127.0.0.1:8790").base_url, "http://127.0.0.1:8790")
        self.assertEqual(parse_loopback_url("http://127.0.0.1:8790/").base_url, "http://127.0.0.1:8790")
        endpoint = parse_loopback_url("http://[::1]:8790")
        self.assertEqual((endpoint.host, endpoint.port), ("::1", 8790))
        self.assertEqual(endpoint.authority, "[::1]:8790")
        self.assertEqual(parse_loopback_url("http://127.0.0.1").port, 80)

    def test_rejects_non_loopback_and_unsafe_urls(self) -> None:
        bad = [
            "https://127.0.0.1:8790",
            "ws://127.0.0.1:8790",
            "http://localhost:8790",
            "http://example.com:8790",
            "http://0.0.0.0:8790",
            "http://203.0.113.10:8790",
            "http://[::ffff:127.0.0.1]:8790",
            "http://" + "user" + ":" + "pass" + "@127.0.0.1:8790",
            "http://127.0.0.1:8790/path",
            "http://127.0.0.1:8790?x=1",
            "http://127.0.0.1:8790#frag",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:notaport",
            "http://127.0.0.1:8790 extra",
            "",
            "127.0.0.1:8790",
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    parse_loopback_url(value)


class SessionIdTests(unittest.TestCase):
    def test_generated_ids_are_safe_and_unique(self) -> None:
        first = new_session_id()
        second = new_session_id()
        self.assertTrue(first.startswith("ms-"))
        self.assertEqual(first, validate_session_id(first))
        self.assertEqual(second, validate_session_id(second))
        self.assertNotEqual(first, second)

    def test_reserved_and_malformed_ids_are_rejected(self) -> None:
        for value in ("", "default", "desktop", "DESKTOP", ".", "..", "a/b", "a b", "-leading", "x" * 97, "a\nb"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    validate_session_id(value)
        self.assertEqual(validate_session_id("ms-good_1.2"), "ms-good_1.2")


class SchemeTests(unittest.TestCase):
    def test_valid_and_invalid_schemes(self) -> None:
        self.assertEqual(validate_scheme("superwhisper"), "superwhisper")
        self.assertEqual(validate_scheme("superwhisper-debug"), "superwhisper-debug")
        for value in ("", "1bad", "bad/scheme", "super whisper", "javascript:"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    validate_scheme(value)


class SettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}

    def test_defaults(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=True):
            settings = load_settings()
        self.assertEqual(settings.miniskydive_url, "http://127.0.0.1:8790")
        self.assertEqual(settings.superwhisper_app, Path("/Applications/superwhisper.app"))
        self.assertEqual(settings.scheme, "superwhisper")
        self.assertEqual(settings.capture_timeout, DEFAULT_CAPTURE_TIMEOUT)
        self.assertEqual(settings.task_timeout, DEFAULT_TASK_TIMEOUT)
        self.assertEqual(settings.followup_timeout, DEFAULT_FOLLOWUP_TIMEOUT)
        self.assertEqual(settings.inbox_dir, self.home / "Library" / "Application Support" / "superwhisper" / "agent" / "inbox")
        self.assertEqual(settings.agent_tmp_dir, Path("/tmp/superwhisper-agent"))
        self.assertEqual(settings.state_dir, self.home / "Library" / "Application Support" / "SuperwhisperMiniSkydive" / "state")
        self.assertEqual(settings.opener, DEFAULT_OPEN_BIN)
        self.assertEqual(settings.endpoint().port, 8790)

    def test_environment_overrides_and_cli_timeouts(self) -> None:
        env = dict(self.env)
        env.update(
            {
                "SWMS_MINISKYDIVE_URL": "http://[::1]:19000/",
                "SWMS_SUPERWHISPER_APP": str(self.home / "Custom.app"),
                "SUPERWHISPER_SCHEME": "superwhisper-debug",
                "SWMS_CAPTURE_TIMEOUT": "12.5",
                "SWMS_TASK_TIMEOUT": "34",
                "SWMS_FOLLOWUP_TIMEOUT": "56",
                "SWMS_INBOX_DIR": str(self.home / "inbox"),
                "SWMS_TMP_DIR": str(self.home / "tmp"),
                "SWMS_STATE_DIR": str(self.home / "state"),
                "SWMS_OPEN_BIN": shutil.which("true") or "/usr/bin/true",
            }
        )
        with mock.patch.dict(os.environ, env, clear=True):
            settings = load_settings(capture_timeout=1.5, task_timeout=2.5, followup_timeout=3.5)
        self.assertEqual(settings.miniskydive_url, "http://[::1]:19000")
        self.assertEqual(settings.superwhisper_app, self.home / "Custom.app")
        self.assertEqual(settings.scheme, "superwhisper-debug")
        self.assertEqual(settings.capture_timeout, 1.5)
        self.assertEqual(settings.task_timeout, 2.5)
        self.assertEqual(settings.followup_timeout, 3.5)
        self.assertEqual(settings.inbox_dir, self.home / "inbox")
        self.assertEqual(settings.agent_tmp_dir, self.home / "tmp")
        self.assertEqual(settings.state_dir, self.home / "state")
        self.assertEqual(settings.opener, shutil.which("true") or "/usr/bin/true")

    def test_environment_timeouts_are_used_without_cli_overrides(self) -> None:
        env = dict(self.env)
        env.update({"SWMS_CAPTURE_TIMEOUT": "11", "SWMS_TASK_TIMEOUT": "22", "SWMS_FOLLOWUP_TIMEOUT": "33"})
        with mock.patch.dict(os.environ, env, clear=True):
            settings = load_settings()
        self.assertEqual((settings.capture_timeout, settings.task_timeout, settings.followup_timeout), (11.0, 22.0, 33.0))

    def test_invalid_values_raise(self) -> None:
        cases = [
            {"SWMS_MINISKYDIVE_URL": "http://example.com:8790"},
            {"SWMS_SUPERWHISPER_APP": "relative.app"},
            {"SUPERWHISPER_SCHEME": "bad scheme"},
            {"SWMS_CAPTURE_TIMEOUT": "0"},
            {"SWMS_CAPTURE_TIMEOUT": "-1"},
            {"SWMS_TASK_TIMEOUT": "nan"},
            {"SWMS_FOLLOWUP_TIMEOUT": "soon"},
            {"SWMS_INBOX_DIR": "relative/inbox"},
            {"SWMS_TMP_DIR": "relative/tmp"},
            {"SWMS_STATE_DIR": "relative/state"},
            {"SWMS_OPEN_BIN": "relative-open"},
        ]
        for extra in cases:
            env = dict(self.env)
            env.update(extra)
            with self.subTest(env=extra):
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ConfigError):
                        load_settings()
        with mock.patch.dict(os.environ, self.env, clear=True):
            for kwargs in ({"capture_timeout": 0}, {"task_timeout": float("inf")}, {"followup_timeout": -1}):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(ConfigError):
                        load_settings(**kwargs)


if __name__ == "__main__":
    unittest.main()
