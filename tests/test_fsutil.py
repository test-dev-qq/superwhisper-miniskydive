"""Private-directory and protocol-file safety tests."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from swms.errors import UnsafePathError
from swms.fsutil import atomic_write_file, ensure_private_dir, read_private_file


class PrivateFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_ensure_private_dir_creates_owner_only_directory(self) -> None:
        target = self.root / "nested" / "private"
        ensure_private_dir(target)
        info = target.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        if hasattr(os, "getuid"):
            self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(info.st_mode & 0o700, 0o700)

    def test_ensure_private_dir_rejects_symlink(self) -> None:
        real = self.root / "real"
        real.mkdir()
        link = self.root / "link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(UnsafePathError):
            ensure_private_dir(link)

    def test_atomic_write_is_private_and_replaces(self) -> None:
        folder = self.root / "state"
        first = atomic_write_file(folder, "active-1.json", b'{"one": 1}')
        self.assertEqual(first.read_bytes(), b'{"one": 1}')
        self.assertEqual(first.stat().st_mode & 0o777, 0o600)
        second = atomic_write_file(folder, "active-1.json", b'{"two": 2}')
        self.assertEqual(second.read_bytes(), b'{"two": 2}')
        self.assertEqual(list(folder.glob(".swms-tmp-*")), [])

    def test_atomic_write_rejects_path_separators(self) -> None:
        for name in ("../evil", "a/b", "", "."):
            with self.subTest(name=name):
                with self.assertRaises(UnsafePathError):
                    atomic_write_file(self.root, name, b"x")

    def test_read_private_file_returns_none_for_missing(self) -> None:
        self.assertIsNone(read_private_file(self.root / "missing", max_bytes=10))

    def test_read_private_file_rejects_symlink(self) -> None:
        target = self.root / "target"
        target.write_text("secret", encoding="utf-8")
        link = self.root / "link"
        link.symlink_to(target)
        with self.assertRaises(UnsafePathError):
            read_private_file(link, max_bytes=100)
        self.assertEqual(target.read_text(encoding="utf-8"), "secret")

    def test_read_private_file_rejects_oversize_and_non_regular(self) -> None:
        target = self.root / "large"
        target.write_bytes(b"12345")
        with self.assertRaises(UnsafePathError):
            read_private_file(target, max_bytes=4)
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(UnsafePathError):
            read_private_file(fifo, max_bytes=100)


if __name__ == "__main__":
    unittest.main()
