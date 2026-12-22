import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PySide6.QtCore import QLockFile


class StartupTests(unittest.TestCase):
    def run_snapshot(self, folder, *extra):
        entry = Path(__file__).resolve().parents[1] / "main.py"
        return subprocess.run(
            [sys.executable, str(entry), "--screenshot", str(folder / "image.png"), *map(str, extra)],
            env=dict(os.environ, LOCALAPPDATA=str(folder), QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1.5"),
            capture_output=True, timeout=30,
        )

    def test_duplicate_launch_cannot_write_to_a_busy_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            lock = QLockFile(str(folder / "instance.lock"))
            self.assertTrue(lock.tryLock(0))
            try:
                result = self.run_snapshot(folder, "--data-dir", folder)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((folder / "state.json").exists())
                self.assertFalse((folder / "image.png").exists())
            finally:
                lock.unlock()

    def test_diagnostic_default_profile_is_isolated(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            result = self.run_snapshot(folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((folder / "image.png").read_bytes().startswith(b"\x89PNG"))
            self.assertFalse((folder / "OopzTTS").exists())
