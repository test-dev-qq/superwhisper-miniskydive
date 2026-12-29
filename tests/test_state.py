"""Active-task registry and cancellation bookkeeping tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from swms.errors import ConfigError
from swms.state import load_active, pid_alive, register_active, remove_active


class ActiveStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state_dir = Path(self.temp.name) / "state"

    def test_register_load_and_remove(self) -> None:
        path = register_active(self.state_dir, session_id="ms-state", url="http://127.0.0.1:8790", started_at=123.5)
        self.assertEqual(path.name, "active-" + str(os.getpid()) + ".json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            set(payload),
            {"session_id", "pid", "url", "started_at"},
        )
        self.assertEqual(payload["session_id"], "ms-state")
        self.assertEqual(payload["url"], "http://127.0.0.1:8790")
        self.assertEqual(payload["started_at"], 123.5)
        loaded = load_active(self.state_dir)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].session_id, "ms-state")
        self.assertTrue(remove_active(self.state_dir))
        self.assertFalse(remove_active(self.state_dir))
        self.assertEqual(load_active(self.state_dir), [])

    def test_custom_pid_and_validation(self) -> None:
        path = register_active(self.state_dir, session_id="ms-other", url="http://[::1]:8790", pid=424242, started_at=1.0)
        self.assertEqual(path.name, "active-424242.json")
        self.assertEqual(load_active(self.state_dir)[0].pid, 424242)
        for kwargs in (
            {"session_id": "bad/id", "url": "http://127.0.0.1:8790"},
            {"session_id": "ms-ok", "url": "http://example.com:8790"},
            {"session_id": "ms-ok", "url": "http://127.0.0.1:8790", "pid": 0},
            {"session_id": "ms-ok", "url": "http://127.0.0.1:8790", "started_at": float("nan")},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises((ConfigError, ValueError)):
                    register_active(self.state_dir, **kwargs)

    def test_invalid_and_unsafe_entries_are_skipped(self) -> None:
        self.state_dir.mkdir(parents=True)
        (self.state_dir / "active-1.json").write_text("{not json", encoding="utf-8")
        (self.state_dir / "active-2.json").write_text(json.dumps({"session_id": "bad/id"}), encoding="utf-8")
        (self.state_dir / "unrelated.txt").write_text("ignore", encoding="utf-8")
        target = Path(self.temp.name) / "outside.json"
        target.write_text(json.dumps({"session_id": "ms-outside"}), encoding="utf-8")
        (self.state_dir / "active-3.json").symlink_to(target)
        self.assertEqual(load_active(self.state_dir), [])
        self.assertEqual(target.read_text(encoding="utf-8").count("ms-outside"), 1)

    def test_pid_liveness(self) -> None:
        self.assertTrue(pid_alive(os.getpid()))
        self.assertFalse(pid_alive(2_000_000_000))
        self.assertFalse(pid_alive(0))


if __name__ == "__main__":
    unittest.main()
