import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from oopz_tts.models import AppPaths
from oopz_tts.storage import LibraryMigrationError, Storage


def wav_bytes():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x20" * 480)
    return stream.getvalue()


class SoundFilenamesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = AppPaths(self.root / "profile")
        self.storage = Storage(self.paths)
        self.source = self.root / "原声音.wav"
        self.source.write_bytes(wav_bytes())
        self.cancel = threading.Event()

    def legacy(self, name):
        sound = self.storage.import_sound(self.source, name=name)
        legacy_path = self.paths.library / (sound["id"] + ".wav")
        Path(sound["path"]).rename(legacy_path)
        with self.storage._lock:
            data = self.storage._data.copy()
            data["sounds"] = [dict(item) for item in self.storage.sounds]
            entry = data["sounds"][-1]
            entry["path"] = str(legacy_path)
            entry.pop("managed_file")
            entry.pop("content_sha256")
            self.storage._commit(data)
        return self.storage.sounds[-1]

    def test_import_uses_readable_name_and_deduplicates_foreign_files(self):
        foreign = self.paths.library / "声音.wav"
        foreign.write_bytes(self.source.read_bytes())
        first = self.storage.import_sound(self.source, name="声音")
        second = self.storage.import_sound(self.source, name="声音")
        self.assertEqual([Path(item["path"]).name for item in (first, second)], ["声音 (2).wav", "声音 (3).wav"])
        self.storage.delete_sound(first["id"])
        self.assertTrue(foreign.is_file())
        self.assertEqual(foreign.read_bytes(), self.source.read_bytes())
        self.assertTrue(Path(second["path"]).exists())

    def test_normalizes_existing_legacy_files_and_preserves_ids_metadata(self):
        legacy = self.legacy("中文声音")
        foreign = self.paths.library / "中文声音.wav"
        foreign.write_bytes(self.source.read_bytes())
        self.assertTrue(self.storage.needs_filename_update)
        self.storage.migrate_library(self.storage.library_directory, self.cancel)
        current = self.storage.sounds[0]
        self.assertEqual(current["id"], legacy["id"])
        self.assertEqual(Path(current["path"]).name, "中文声音 (2).wav")
        self.assertTrue(Path(legacy["path"]).is_file())
        self.assertFalse(self.storage.needs_filename_update)
        self.assertTrue(self.storage.finish_library_migration())
        self.assertFalse(Path(legacy["path"]).exists())
        self.assertEqual(foreign.read_bytes(), self.source.read_bytes())
        self.assertEqual(Storage(self.paths).sounds, self.storage.sounds)

    def test_name_edit_updates_disk_path_then_defers_old_cleanup(self):
        first = self.storage.import_sound(self.source, name="旧名称")
        self.storage.update_sound(first["id"], "新/名称", "新分组", cancel=self.cancel)
        current = self.storage.sounds[0]
        self.assertEqual(current["name"], "新/名称")
        self.assertEqual(Path(current["path"]).name, "新／名称.wav")
        self.assertEqual(current["group"], "新分组")
        self.assertTrue(Path(first["path"]).is_file())
        self.assertTrue(self.storage.finish_library_migration())
        self.assertFalse(Path(first["path"]).exists())
        self.storage.delete_sound(first["id"])
        self.assertFalse(Path(current["path"]).exists())

    def test_rename_commit_failure_restores_old_index_and_files(self):
        first = self.storage.import_sound(self.source, name="旧名称")
        with patch.object(self.storage, "_commit", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.storage.update_sound(first["id"], "新名称", "")
        self.assertEqual(self.storage.sounds, [first])
        self.assertTrue(Path(first["path"]).is_file())
        self.assertFalse((self.paths.library / "新名称.wav").exists())
        self.assertFalse(self.storage.pending_library_cleanup)

    def test_moved_friendly_folder_requires_matching_content(self):
        sound = self.storage.import_sound(self.source, name="移动声音")
        moved = self.root / "moved"
        self.paths.library.rename(moved)
        with self.assertRaises(LibraryMigrationError):
            (moved / "移动声音.wav").write_bytes(self.source.read_bytes()[:-2] + b"\x00\x00")
            self.storage.migrate_library(moved, self.cancel)
        (moved / "移动声音.wav").write_bytes(self.source.read_bytes())
        self.storage.migrate_library(moved, self.cancel)
        self.assertTrue(self.storage.finish_library_migration())
        self.assertEqual(self.storage.sounds[0]["id"], sound["id"])
        self.assertEqual(Path(self.storage.sounds[0]["path"]), moved / "移动声音.wav")

    def test_case_only_rename_keeps_current_file_after_cleanup(self):
        sound = self.storage.import_sound(self.source, name="Hello")
        self.storage.update_sound(sound["id"], "hello", "")
        current = self.storage.sounds[0]
        self.assertTrue(self.storage.finish_library_migration())
        self.assertTrue(Path(current["path"]).is_file())
        self.assertEqual(Path(current["path"]).name, "hello.wav")

    def test_long_numbered_case_rename_preserves_sibling_paths(self):
        foreign = self.paths.library / ("X" * 100 + ".wav")
        foreign.write_bytes(self.source.read_bytes())
        first = self.storage.import_sound(self.source, name="X" * 110)
        sibling = self.storage.import_sound(self.source, name="X" * 110)
        self.storage.update_sound(first["id"], "x" * 110, "")
        self.assertTrue(self.storage.finish_library_migration())
        current, retained = self.storage.sounds
        self.assertEqual(Path(current["path"]).name, "x" * 96 + " (2).wav")
        self.assertEqual(retained["path"], sibling["path"])
        self.assertTrue(Path(retained["path"]).is_file())
        self.assertEqual(foreign.read_bytes(), self.source.read_bytes())

    def test_legacy_v1_committed_journal_still_recovers(self):
        sound = self.legacy("旧库声音")
        target = self.root / "target"
        target.mkdir()
        destination = target / Path(sound["path"]).name
        destination.write_bytes(self.source.read_bytes())
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        journal = {"version": 1, "token": "a" * 32, "source_directory": str(self.paths.library),
                   "target_directory": str(target), "entries": [{"id": sound["id"], "source": sound["path"],
                   "target": str(destination), "sha256": digest, "created": True, "published": True, "remove_source": True}]}
        self.storage._write_migration(journal)
        with self.storage._lock:
            self.storage._data["settings"]["sound_library_dir"] = str(target)
            self.storage._data["sounds"][0]["path"] = str(destination)
            self.storage._persist(self.storage._data)
        reopened = Storage(self.paths)
        self.assertFalse(reopened.pending_library_cleanup)
        self.assertFalse(Path(sound["path"]).exists())
        self.assertTrue(destination.exists())


if __name__ == "__main__":
    unittest.main()
