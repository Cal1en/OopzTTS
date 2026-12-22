import io
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from oopz_tts.models import AppPaths, Cancelled
from oopz_tts.storage import LibraryMigrationError, LibraryUnavailableError, Storage


def wav_bytes():
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x00\x20" * 2400)
    return output.getvalue()


class LibraryMigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = AppPaths(self.root / "data")
        self.storage = Storage(self.paths)
        self.source = self.root / "原素材.wav"
        self.source.write_bytes(wav_bytes())
        self.sounds = [self.storage.import_sound(self.source, name=str(i), group="梗", source_url="https://example.org/clip") for i in range(2)]
        self.target = self.root / "中文音效库"
        self.cancel = threading.Event()

    def test_migration_persistence_backup_new_import_and_delete(self):
        progress = []
        self.storage.reorder_sounds([s["id"] for s in reversed(self.sounds)])
        self.storage.migrate_library(self.target, self.cancel, lambda *event: progress.append(event))
        self.assertEqual(len(progress), 2)
        self.assertTrue(self.storage.pending_library_cleanup)
        self.assertTrue(all(Path(sound["path"]).is_file() for sound in self.sounds))
        self.assertTrue(self.storage.finish_library_migration())
        self.assertFalse(any(Path(sound["path"]).exists() for sound in self.sounds))
        migrated = self.storage.sounds
        self.assertEqual([s["id"] for s in migrated], [s["id"] for s in reversed(self.sounds)])
        self.assertTrue(all(Path(s["path"]).parent == self.target for s in migrated))
        self.assertTrue(all(s["group"] == "梗" and s["source_url"] for s in migrated))
        original_data = self.source.read_bytes()
        self.source.unlink()
        self.assertTrue(all(Path(s["path"]).read_bytes() == original_data for s in migrated))
        # Recovery from the backup must still point at the new files.
        (self.paths.root / "state.json").write_text("broken", encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertEqual(reopened.library_directory, self.target)
        self.assertEqual(reopened.sounds, migrated)
        self.source.write_bytes(original_data)
        added = reopened.import_sound(self.source)
        self.assertEqual(Path(added["path"]).parent, self.target)
        reopened.delete_sound(added["id"])
        self.assertFalse(Path(added["path"]).exists())

    def test_cancel_and_commit_failure_keep_original_library(self):
        self.target.mkdir()
        unrelated = self.target / "私人文件.txt"
        unrelated.write_text("mine", encoding="utf-8")
        with self.assertRaises(Cancelled):
            self.storage.migrate_library(self.target, self.cancel, lambda *_: self.cancel.set())
        self.assertEqual(list(self.target.iterdir()), [unrelated])
        self.assertTrue(all(Path(s["path"]).exists() for s in self.sounds))
        self.cancel.clear()
        with patch.object(self.storage, "_commit", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(self.storage.library_directory, self.paths.library)
        self.assertEqual(list(self.target.iterdir()), [unrelated])
        self.assertFalse(self.storage.pending_library_cleanup)

    def test_restart_finishes_committed_migration(self):
        self.storage.migrate_library(self.target, self.cancel)
        reopened = Storage(self.paths)
        self.assertEqual(reopened.library_directory, self.target)
        self.assertFalse(reopened.pending_library_cleanup)
        self.assertTrue(all(Path(s["path"]).exists() for s in reopened.sounds))
        self.assertFalse(any(Path(s["path"]).exists() for s in self.sounds))

    def test_precommit_crash_rolls_back_new_files_on_restart(self):
        # A crash leaves the durable journal and files, with old state authoritative.
        with patch.object(self.storage, "_commit", side_effect=OSError("crash")), patch.object(self.storage, "_rollback_library_migration"):
            with self.assertRaises(OSError):
                self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(len(list(self.target.glob("*.wav"))), 2)
        reopened = Storage(self.paths)
        self.assertEqual(reopened.library_directory, self.paths.library)
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertFalse(reopened.pending_library_cleanup)

    def test_conflicts_receive_suffixes_and_preserve_other_files(self):
        self.target.mkdir()
        first = self.sounds[0]
        destination = self.target / Path(first["path"]).name
        destination.write_bytes(b"different")
        self.storage.migrate_library(self.target, self.cancel)
        self.assertTrue(self.storage.finish_library_migration())
        self.assertEqual(destination.read_bytes(), b"different")
        self.assertEqual(Path(self.storage.sounds[0]["path"]).name, "0 (2).wav")
        destination.write_bytes(self.source.read_bytes())
        self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(Path(self.storage.sounds[0]["path"]).name, "0 (2).wav")
        self.assertEqual(destination.read_bytes(), self.source.read_bytes())

    def test_raced_identical_destination_is_not_rollback_owned(self):
        original_write = self.storage._write_migration
        foreign = self.target / Path(self.sounds[0]["path"]).name

        def write_journal(journal):
            original_write(journal)
            # Another owner publishes an identical file after initial planning.
            if not foreign.exists():
                foreign.write_bytes(self.source.read_bytes())

        with patch.object(self.storage, "_write_migration", side_effect=write_journal):
            with self.assertRaises(FileExistsError):
                self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(foreign.read_bytes(), self.source.read_bytes())
        self.assertEqual(self.storage.library_directory, self.paths.library)
        self.assertTrue(all(Path(s["path"]).exists() for s in self.sounds))

    def test_exception_after_state_commit_keeps_active_target_files(self):
        commit = self.storage._commit

        def fail_after_commit(data):
            commit(data)
            raise OSError("after replacement")

        with patch.object(self.storage, "_commit", side_effect=fail_after_commit), self.assertRaises(OSError):
            self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(self.storage.library_directory, self.target)
        self.assertTrue(self.storage.pending_library_cleanup)
        self.assertTrue(all(Path(s["path"]).exists() for s in self.storage.sounds))
        self.assertTrue(Storage(self.paths).finish_library_migration())

    def test_backup_failure_defers_all_old_file_deletion(self):
        self.storage.migrate_library(self.target, self.cancel)
        with patch.object(self.storage, "_persist", side_effect=OSError("cannot advance backup")):
            self.assertFalse(self.storage.finish_library_migration())
        self.assertTrue(self.storage.pending_library_cleanup)
        self.assertTrue(all(Path(s["path"]).exists() for s in self.sounds))
        self.assertTrue(self.storage.finish_library_migration())

    def test_unavailable_target_prevents_cleanup_and_import_fallback(self):
        self.storage.migrate_library(self.target, self.cancel)
        aside = self.root / "disconnected"
        self.target.rename(aside)
        self.assertFalse(self.storage.finish_library_migration())
        with self.assertRaises(LibraryUnavailableError):
            self.storage.import_sound(self.source)
        self.assertTrue(all(Path(s["path"]).is_file() for s in self.sounds))
        aside.rename(self.target)
        self.assertTrue(self.storage.finish_library_migration())

    def test_invalid_locations_and_space_fail_before_copying(self):
        with self.assertRaises(LibraryMigrationError):
            self.storage.migrate_library(self.paths.cache / "sounds", self.cancel)
        with patch("oopz_tts.storage.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaises(LibraryMigrationError):
                self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(list(self.target.iterdir()), [])
        with patch("oopz_tts.storage.tempfile.NamedTemporaryFile", side_effect=PermissionError("read only")):
            with self.assertRaises(LibraryUnavailableError):
                self.storage.migrate_library(self.target, self.cancel)
        self.assertEqual(self.storage.library_directory, self.paths.library)

    def test_library_parent_can_contain_the_cache_directory(self):
        self.storage.migrate_library(self.paths.root, self.cancel)
        self.assertTrue(self.storage.finish_library_migration())
        self.assertEqual(self.storage.library_directory, self.paths.root)
        self.assertTrue(all(Path(item["path"]).is_file() for item in self.storage.sounds))

    def test_relocating_an_externally_moved_custom_folder_finishes(self):
        self.storage.migrate_library(self.target, self.cancel)
        self.assertTrue(self.storage.finish_library_migration())
        moved = self.root / "用户手动移动"
        self.target.rename(moved)
        reopened = Storage(self.paths)
        with self.assertRaises(LibraryUnavailableError):
            reopened.ensure_library_available()
        reopened.migrate_library(moved, self.cancel)
        self.assertTrue(reopened.finish_library_migration())
        self.assertFalse(reopened.pending_library_cleanup)
        self.assertTrue(all(Path(s["path"]).is_file() for s in reopened.sounds))

    def test_concurrent_metadata_and_import_are_preserved(self):
        entered = threading.Event()
        release = threading.Event()
        errors = []
        added = []

        def progress(*_):
            entered.set()
            release.wait(2)

        def migrate():
            try:
                self.storage.migrate_library(self.target, self.cancel, progress)
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=migrate)
        worker.start()
        self.assertTrue(entered.wait(1))
        self.storage.add_history("复制时仍可发言")
        self.storage.update_sound(self.sounds[0]["id"], "0", "新分组")
        importer = threading.Thread(target=lambda: added.append(self.storage.import_sound(self.source)))
        importer.start()
        release.set()
        worker.join(3)
        importer.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(importer.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.storage.sounds[0]["group"], "新分组")
        self.assertEqual(self.storage.history[0]["text"], "复制时仍可发言")
        self.assertEqual(Path(added[0]["path"]).parent, self.target)


if __name__ == "__main__":
    unittest.main()
