from pathlib import Path
import tempfile
import unittest

from oopz_tts.portable import data_location


class PortableStartupTests(unittest.TestCase):
    def test_marker_selects_profile_next_to_executable_after_move(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            original = base / "original"
            original.mkdir()
            (original / "portable.flag").touch()
            self.assertEqual(data_location(executable=original / "OopzTTS.exe", frozen=True), (original / "data", True))
            moved = base / "另一台电脑 with spaces"
            original.rename(moved)
            self.assertEqual(data_location(executable=moved / "OopzTTS.exe", frozen=True), (moved / "data", True))

    def test_explicit_profile_takes_precedence(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "portable.flag").touch()
            explicit = base / "isolated-test"
            self.assertEqual(data_location(explicit, executable=base / "OopzTTS.exe", frozen=True), (explicit, True))

    def test_regular_and_source_launches_keep_local_appdata(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            expected = (base / "user" / "OopzTTS", False)
            self.assertEqual(data_location(executable=base / "OopzTTS.exe", frozen=True, local_appdata=str(base / "user")), expected)
            (base / "portable.flag").touch()
            self.assertEqual(data_location(executable=base / "python.exe", frozen=False, local_appdata=str(base / "user")), expected)
