from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from tools.public_zip import check_name, inventory, package


class PublicReleaseTests(unittest.TestCase):
    def test_media_profiles_logs_and_snapshots_are_excluded(self):
        for entry in ("data/state.json", "logs/private.txt", "sounds/song.WaV",
                      "_internal/test.MP3", "../external", "/root", "C:/home", "cache/prepared.audio",
                      "user.lnk", "library-migration.json", "models/file.txt", ".git/config"):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                check_name(entry)

    def test_hidden_media_rejected_even_after_renaming(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            for head in (b"RIFF0000WAVE", b"ID3", b"OggS", b"0000ftyp"):
                (folder / "LICENSE").write_bytes(head)
                with self.assertRaises(ValueError):
                    inventory(folder)

    def test_build_cannot_include_user_data_even_when_empty(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            (folder / "data").mkdir()
            with self.assertRaises(ValueError):
                inventory(folder)

    def test_unlisted_files_fail_before_zip_creation(self):
        with TemporaryDirectory() as root:
            folder = Path(root) / "app"
            folder.mkdir()
            (folder / "personal.txt").write_text("test")
            out = folder.parent / "release.zip"
            with self.assertRaises(ValueError):
                package(folder, out)
            self.assertFalse(out.exists())
