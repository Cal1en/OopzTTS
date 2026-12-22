import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from oopz_tts.models import AppPaths, Cancelled, PlaybackJob
from oopz_tts.storage import LibraryMigrationError, Storage
from oopz_tts.window import MainWindow


APP = QApplication.instance() or QApplication([])
MP3 = b"\xff\xfb\x90\x00" + bytes(413)


class IdleAudio:
    def warm_online(self):
        pass

    def prepare(self, job, cancel):
        cancel.wait(0.05)
        raise Cancelled()


class ImportWindowTests(unittest.TestCase):
    def setUp(self):
        self.profile = tempfile.TemporaryDirectory()
        self.root = Path(self.profile.name)
        self.paths = AppPaths(self.root / "profile")
        self.storage = Storage(self.paths)
        self.storage.save_settings({"master_muted": True})
        self.window = MainWindow(self.storage, IdleAudio(), self.paths)

    def tearDown(self):
        self.window.close()
        self.window.controller.pool.waitForDone(2500)
        self.window.deleteLater()
        APP.processEvents()
        self.profile.cleanup()

    def until(self, predicate):
        for _ in range(400):
            APP.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.assertTrue(predicate(), self.window.status_label.text())

    def idle(self):
        return not self.window.library_busy and not self.window.library_jobs

    def wav(self, name="sound.wav"):
        path = self.root / name
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\x01\x00" * 64)
        return path

    def test_mp4_file_selection_and_editor_drop_route_to_import_without_altering_draft(self):
        video = self.root / "视频.MP4"
        with patch("oopz_tts.window.QFileDialog.getOpenFileNames", return_value=([str(video)], "")) as picker:
            with patch.object(self.window, "_import_paths") as imported:
                self.window.import_files()
                imported.assert_called_once_with([str(video)])
        self.assertIn("*.mp4", picker.call_args.args[3])
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(video))])
        self.window.editor.setPlainText("保留这里的草稿")
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        with patch.object(self.window, "_import_paths") as imported:
            QApplication.sendEvent(self.window.editor, enter)
            QApplication.sendEvent(self.window.editor, drop)
            imported.assert_called_once()
            self.assertEqual([Path(path) for path in imported.call_args.args[0]], [video])
        self.assertTrue(drop.isAccepted())
        self.assertEqual(self.window.editor.toPlainText(), "保留这里的草稿")

    def test_mixed_batch_imports_mp3_from_video_and_continues_after_failure(self):
        video = self.root / "笑声.MP4"
        video.write_bytes(b"original video")
        broken = self.root / "损坏.mp4"
        broken.write_bytes(b"broken video")
        audio = self.wav()

        def convert(source, target, cancel):
            if source == broken:
                raise RuntimeError("视频损坏")
            self.assertFalse(cancel.is_set())
            target.write_bytes(MP3)
            return target

        with patch("oopz_tts.window.extract_mp3", side_effect=convert):
            self.assertTrue(self.window._import_paths([str(video), str(broken), str(audio)]))
            self.until(self.idle)
        self.assertEqual([sound["name"] for sound in self.storage.sounds], ["笑声", "sound"])
        self.assertEqual(Path(self.storage.sounds[0]["path"]).suffix, ".mp3")
        self.assertEqual(video.read_bytes(), b"original video")
        self.assertIn("2 个音效", self.window.status_label.text())
        self.assertIn("损坏.mp4", self.window.status_label.toolTip())
        self.assertEqual(list(self.paths.cache.glob("video-import-*")), [])
        self.assertIsNone(self.window.controller.active)

    def test_migration_waits_for_prior_import_and_preserves_intervening_settings(self):
        first = self.storage.import_sound(self.wav(), name="已有音效")
        video = self.root / "新增.mp4"
        video.write_bytes(b"video")
        entered, release = threading.Event(), threading.Event()

        def convert(source, target, cancel):
            entered.set()
            release.wait(2)
            target.write_bytes(MP3)
            return target

        target = self.root / "自定义音效库"
        with patch("oopz_tts.window.extract_mp3", side_effect=convert):
            self.window._import_paths([str(video)])
            self.until(entered.is_set)
            self.assertTrue(self.window._start_library_migration(target))
            self.assertFalse(self.window.import_button.isEnabled())
            self.assertFalse(self.window.library_select_button.isEnabled())
            self.assertEqual(self.storage.library_directory, self.paths.library)
            self.window.set_gain("voice", -6)
            release.set()
            self.until(lambda: self.idle() and not self.window._migration_pending)
        self.assertEqual(self.storage.library_directory, target.resolve())
        self.assertEqual([sound["name"] for sound in self.storage.sounds], ["已有音效", "新增"])
        self.assertEqual(self.storage.sounds[0]["id"], first["id"])
        self.assertEqual(self.storage.settings["voice_db"], -6)
        self.assertEqual(Storage(self.paths).library_directory, target.resolve())
        self.assertTrue(all(Path(sound["path"]).parent == target.resolve() for sound in self.storage.sounds))

    def test_old_files_wait_for_queued_playback_before_cleanup(self):
        sound = self.storage.import_sound(self.wav())
        old_file = Path(sound["path"])
        self.window.controller.active = PlaybackJob("sound", sound["name"], source=str(old_file))
        target = self.root / "library"
        self.window._start_library_migration(target)
        self.until(lambda: self.idle() and not self.window._migration_pending)
        self.window._try_library_cleanup()
        self.assertTrue(old_file.exists())
        self.assertTrue(self.storage.pending_library_cleanup)
        self.assertFalse(self.window.library_select_button.isEnabled())
        self.window.controller.active = None
        self.window._try_library_cleanup()
        self.until(lambda: self.idle() and not self.storage.pending_library_cleanup)
        self.assertFalse(old_file.exists())
        self.assertTrue(Path(self.storage.sounds[0]["path"]).exists())
        self.assertTrue(self.window.library_select_button.isEnabled())

    def test_failed_migration_restores_controls_and_existing_library(self):
        sound = self.storage.import_sound(self.wav())
        directory = self.storage.library_directory
        target = self.root / "conflict"
        target.mkdir()
        conflicting = target / Path(sound["path"]).name
        conflicting.write_bytes(b"unrelated content")
        with patch.object(self.storage, "migrate_library", side_effect=LibraryMigrationError("迁移校验失败")):
            self.window._start_library_migration(target)
            self.until(lambda: self.idle() and not self.window._migration_pending)
        self.assertEqual(self.storage.library_directory, directory)
        self.assertEqual(conflicting.read_bytes(), b"unrelated content")
        self.assertTrue(Path(sound["path"]).exists())
        self.assertTrue(self.window.import_button.isEnabled())
        self.assertIn("迁移失败", self.window.status_label.text())

    def test_close_cancels_active_conversion_and_clears_queued_imports(self):
        video = self.root / "video.mp4"
        video.write_bytes(b"video")
        entered = threading.Event()

        def convert(source, target, cancel):
            entered.set()
            cancel.wait(2)
            raise Cancelled()

        with patch("oopz_tts.window.extract_mp3", side_effect=convert):
            self.window._import_paths([str(video)])
            self.until(entered.is_set)
            self.window._import_paths([str(self.wav())])
            self.window.close()
            self.until(self.idle)
        self.assertEqual(self.storage.sounds, [])
        self.assertFalse(list(self.paths.cache.glob("video-import-*")))

    def test_unavailable_directory_shows_reselection_message(self):
        missing = self.root / "disconnected"
        self.storage.save_settings({"sound_library_dir": str(missing)})
        self.window.refresh_library_location()
        self.assertIn("不可用", self.window.library_location_info.text())
        self.window._import_paths([str(self.wav())])
        self.until(self.idle)
        self.assertIn("重新选择", self.window.status_label.text())
        self.assertEqual(self.storage.sounds, [])

    def test_delete_runs_on_library_worker_while_settings_remain_responsive(self):
        sound = self.storage.import_sound(self.wav())
        entered, release = threading.Event(), threading.Event()
        threads = []
        delete = self.storage.delete_sound

        def slow_delete(identifier):
            threads.append(threading.get_ident())
            entered.set()
            release.wait(2)
            delete(identifier)

        with patch.object(self.storage, "delete_sound", side_effect=slow_delete):
            self.window.delete_sound(sound)
            self.until(entered.is_set)
            self.assertNotIn(threading.get_ident(), threads)
            self.window.set_gain("voice", -12)
            self.assertEqual(self.storage.settings["voice_db"], -12)
            release.set()
            self.until(self.idle)
        self.assertEqual(self.storage.sounds, [])
        self.assertFalse(Path(sound["path"]).exists())


if __name__ == "__main__":
    unittest.main()
