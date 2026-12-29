"""Install and uninstall script behaviour tests (safe temp HOME only)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
import subprocess

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL = REPO_ROOT / "install.sh"
UNINSTALL = REPO_ROOT / "uninstall.sh"


class InstallScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        # Quiet app-missing warnings while still running against a temp HOME.
        (self.home / "Applications" / "superwhisper.app").mkdir(parents=True)
        (self.home / "Applications" / "MiniSkydive.app").mkdir(parents=True)
        self.tmp_dir = self.home / "agent-tmp"
        self.tmp_dir.mkdir()
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "SWMS_ALLOW_NON_MACOS": "1",
            "SWMS_TMP_DIR": str(self.tmp_dir),
        }
        self.app_dir = self.home / "Library" / "Application Support" / "SuperwhisperMiniSkydive"
        self.bin_dir = self.home / ".local" / "bin"
        self.launcher = self.bin_dir / "swms"

    def run_script(self, path: Path):
        return subprocess.run(
            [str(path)],
            cwd=str(REPO_ROOT),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_install_is_idempotent_runnable_and_preserves_unrelated_files(self) -> None:
        first = self.run_script(INSTALL)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertTrue(self.launcher.is_file())
        self.assertTrue(os.access(self.launcher, os.X_OK))
        self.assertTrue((self.app_dir / "src" / "swms" / "__main__.py").is_file())
        self.assertTrue((self.app_dir / "LICENSE").is_file())
        self.assertTrue((self.app_dir / ".swms-install").is_file())

        # Simulate local state and unrelated files that must survive an upgrade.
        state = self.app_dir / "state" / "active-1.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("state", encoding="utf-8")
        unrelated_bin = self.bin_dir / "other-tool"
        unrelated_bin.write_text("keep binary", encoding="utf-8")
        unrelated_tmp = self.tmp_dir / "unrelated.txt"
        unrelated_tmp.write_text("keep tmp", encoding="utf-8")
        owned_message = self.tmp_dir / "swms-0123456789abcdef0123456789abcdef-message.txt"
        owned_response = self.tmp_dir / "swms-0123456789abcdef0123456789abcdef-response.txt"
        owned_hidden_tmp = self.tmp_dir / ".swms-tmp-0123456789abcdef01234567"
        unrelated_swms = self.tmp_dir / "swms-keep-other.txt"
        for path in (owned_message, owned_response, owned_hidden_tmp, unrelated_swms):
            path.write_text("tmp artifact", encoding="utf-8")

        second = self.run_script(INSTALL)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(state.read_text(encoding="utf-8"), "state")
        self.assertEqual(unrelated_bin.read_text(encoding="utf-8"), "keep binary")

        version_env = {"HOME": str(self.home), "PATH": self.env["PATH"]}
        version = subprocess.run(
            [str(self.launcher), "--version"],
            env=version_env,
            cwd=str(self.home),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(version.returncode, 0, version.stdout + version.stderr)
        self.assertEqual(version.stdout.strip(), "swms 0.1.0")

        uninstall = self.run_script(UNINSTALL)
        self.assertEqual(uninstall.returncode, 0, uninstall.stdout + uninstall.stderr)
        self.assertFalse(self.launcher.exists())
        self.assertFalse(self.app_dir.exists())
        self.assertEqual(unrelated_bin.read_text(encoding="utf-8"), "keep binary")
        self.assertEqual(unrelated_tmp.read_text(encoding="utf-8"), "keep tmp")
        self.assertFalse(owned_message.exists())
        self.assertFalse(owned_response.exists())
        self.assertFalse(owned_hidden_tmp.exists())
        self.assertEqual(unrelated_swms.read_text(encoding="utf-8"), "tmp artifact")

        again = self.run_script(UNINSTALL)
        self.assertEqual(again.returncode, 0)
        self.assertIn("Nothing to uninstall", again.stdout)

    def test_install_refuses_unrelated_launcher_and_target_directory(self) -> None:
        self.bin_dir.mkdir(parents=True)
        self.launcher.write_text("echo unrelated\n", encoding="utf-8")
        conflict = self.run_script(INSTALL)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("Refusing to overwrite", conflict.stderr)
        self.assertEqual(self.launcher.read_text(encoding="utf-8"), "echo unrelated\n")

        # A second, clean HOME with a foreign non-empty target directory.
        other_home = Path(self.temp.name) / "other-home"
        (other_home / "Applications" / "superwhisper.app").mkdir(parents=True)
        (other_home / "Applications" / "MiniSkydive.app").mkdir(parents=True)
        foreign_dir = other_home / "Library" / "Application Support" / "SuperwhisperMiniSkydive"
        foreign_dir.mkdir(parents=True)
        foreign_file = foreign_dir / "foreign.txt"
        foreign_file.write_text("do not delete", encoding="utf-8")
        env = dict(self.env)
        env["HOME"] = str(other_home)
        env["SWMS_TMP_DIR"] = str(other_home / "tmp")
        second = subprocess.run(
            [str(INSTALL)],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Refusing to overwrite", second.stderr)
        self.assertEqual(foreign_file.read_text(encoding="utf-8"), "do not delete")
        self.assertFalse((other_home / ".local" / "bin" / "swms").exists())

    def test_uninstall_leaves_foreign_directory_alone(self) -> None:
        self.app_dir.mkdir(parents=True)
        foreign = self.app_dir / "foreign.txt"
        foreign.write_text("do not delete", encoding="utf-8")
        result = self.run_script(UNINSTALL)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(foreign.is_file())
        self.assertIn("Leaving", result.stderr)
        self.assertIn("Nothing to uninstall", result.stdout)


if __name__ == "__main__":
    unittest.main()
