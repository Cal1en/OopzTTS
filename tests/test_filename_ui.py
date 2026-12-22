import json
from pathlib import Path
import tempfile
import threading
import unittest
import wave
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from oopz_tts.models import AppPaths, Cancelled, PlaybackJob
from oopz_tts.storage import Storage
from oopz_tts.window import MainWindow


APP = QApplication.instance() or QApplication([])


class IdleAudio:
    def warm_online(self):
        pass

    def prepare(self, job, cancel):
        cancel.wait(0.05)
        raise Cancelled()


class FilenameWindowTests(unittest.TestCase):
    def setUp(self):
        self.profile = tempfile.TemporaryDirectory()
        self.root = Path(self.profile.name)
        self.paths = AppPaths(self.root / "profile")
        self.storage = Storage(self.paths)
        self.storage.save_settings({"master_muted": True})
        self.source = self.root / "source.wav"
        with wave.open(str(self.source), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\x01\x00" * 64)
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window.close()
            self.window.controller.pool.waitForDone(2500)
            self.window.deleteLater()
            APP.processEvents()
        self.profile.cleanup()

    def make_window(self):
        self.window = MainWindow(self.storage, IdleAudio(), self.paths)
        return self.window

    def until(self, predicate):
        for _ in range(800):
            APP.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.assertTrue(predicate(), self.window.status_label.text())

    def idle(self):
        return not self.window.library_busy and not self.window.library_jobs

    def cleanup(self):
        self.window._try_library_cleanup()
        self.until(lambda: self.idle() and not self.storage.pending_library_cleanup)

    def legacy_sound(self, name):
        item = self.storage.import_sound(self.source, name=name)
        path = Path(item["path"])
        legacy = path.with_name(item["id"] + path.suffix)
        if path != legacy:
            path.rename(legacy)
        state_path = self.paths.root / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["sounds"][0]["path"] = str(legacy)
        state["sounds"][0].pop("managed_file", None)
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        self.storage = Storage(self.paths)
        return self.storage.sounds[0]

    def test_startup_converts_legacy_filename_without_overwriting_existing_audio_or_draft(self):
        old = self.legacy_sound("测试音效")
        existing = self.storage.library_directory / "测试音效.wav"
        existing.write_bytes(self.source.read_bytes())
        self.make_window().editor.setPlainText("保留草稿")
        self.until(lambda: self.idle() and not self.window._migration_pending
                   and Path(self.storage.sounds[0]["path"]).stem != old["id"])
        self.cleanup()
        renamed = self.storage.sounds[0]
        self.assertEqual(renamed["id"], old["id"])
        self.assertEqual(renamed["name"], "测试音效")
        self.assertEqual(Path(renamed["path"]).name, "测试音效 (2).wav")
        self.assertEqual(existing.read_bytes(), self.source.read_bytes())
        self.assertFalse(Path(old["path"]).exists())
        self.assertEqual(self.window.editor.toPlainText(), "保留草稿")
        self.assertEqual(Storage(self.paths).sounds, self.storage.sounds)

    def test_edit_renames_file_but_holds_queued_source_until_playback_idle(self):
        old = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        self.window.controller.active = PlaybackJob("sound", old["name"], source=old["path"])
        self.assertTrue(self.window._save_sound_edit(old["id"], "改后的名字", "新分组"))
        self.until(self.idle)
        renamed = self.storage.sounds[0]
        self.assertEqual(Path(renamed["path"]).name, "改后的名字.wav")
        self.assertEqual(renamed["group"], "新分组")
        self.assertTrue(Path(old["path"]).exists())
        self.assertTrue(Path(renamed["path"]).exists())
        self.window._try_library_cleanup()
        self.assertTrue(Path(old["path"]).exists())
        self.window.controller.active = None
        self.cleanup()
        self.assertFalse(Path(old["path"]).exists())
        with patch.object(self.window, "play_sound") as play:
            self.window.play_library_sound(old["id"])
            play.assert_called_once_with("改后的名字", renamed["path"])

    def test_edit_executes_on_library_worker_while_fader_settings_save(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        entered, release = threading.Event(), threading.Event()
        threads = []
        update = self.storage.update_sound

        def slow_update(*args, **kwargs):
            threads.append(threading.get_ident())
            entered.set()
            release.wait(2)
            return update(*args, **kwargs)

        with patch.object(self.storage, "update_sound", side_effect=slow_update):
            self.window._save_sound_edit(sound["id"], "后台改名", "游戏")
            self.until(entered.is_set)
            self.window.set_gain("voice", -6)
            release.set()
            self.until(self.idle)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual(self.storage.settings["voice_db"], -6)
        self.assertEqual(Path(self.storage.sounds[0]["path"]).name, "后台改名.wav")
        self.cleanup()

    def test_edit_dialog_saves_display_name_and_file_name_together(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()

        def accept(dialog):
            name, group = dialog.findChildren(QLineEdit)
            name.setText("音效：改名")
            group.setText("游戏")
            return QDialog.DialogCode.Accepted

        with patch("oopz_tts.window.QDialog.exec", new=accept):
            self.window.edit_sound(sound)
            self.until(self.idle)
        item = self.storage.sounds[0]
        self.assertEqual((item["name"], item["group"]), ("音效：改名", "游戏"))
        self.assertEqual(Path(item["path"]).name, "音效：改名.wav")
        self.cleanup()

    def test_close_before_startup_timer_prevents_legacy_normalization(self):
        old = self.legacy_sound("延后改名")
        self.make_window()
        with patch.object(self.storage, "migrate_library") as migrate:
            self.window.close()
            APP.processEvents()
            migrate.assert_not_called()
        self.assertTrue(Path(old["path"]).exists())

    def test_queued_name_edits_complete_after_intermediate_cleanup(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        self.assertTrue(self.window._save_sound_edit(sound["id"], "第一次改名", ""))
        self.assertTrue(self.window._save_sound_edit(sound["id"], "最终名字", "游戏"))
        self.until(self.idle)
        item = self.storage.sounds[0]
        self.assertEqual((item["name"], item["group"]), ("最终名字", "游戏"))
        self.assertEqual(Path(item["path"]).name, "最终名字.wav")
        self.assertEqual(Path(item["path"]).read_bytes(), self.source.read_bytes())
        self.assertFalse(Path(sound["path"]).exists())
        self.assertNotIn("失败", self.window.status_label.text())
        self.cleanup()

    def test_second_name_edit_waits_for_the_old_queued_playback(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        self.window.controller.active = PlaybackJob("sound", sound["name"], source=sound["path"])
        self.window._save_sound_edit(sound["id"], "第一次改名", "")
        self.window._save_sound_edit(sound["id"], "最终名字", "")
        self.until(lambda: not self.window.library_busy and self.storage.sounds[0]["name"] == "第一次改名")
        self.assertEqual(len(self.window.library_jobs), 1)
        self.window._try_library_cleanup()
        APP.processEvents()
        self.assertEqual(self.storage.sounds[0]["name"], "第一次改名")
        self.assertTrue(Path(sound["path"]).exists())
        self.window.controller.active = None
        self.window._try_library_cleanup()
        self.until(self.idle)
        self.assertEqual(self.storage.sounds[0]["name"], "最终名字")
        self.assertTrue(Path(self.storage.sounds[0]["path"]).exists())
        self.assertNotIn("失败", self.window.status_label.text())
        self.cleanup()

    def test_normal_import_keeps_fifo_order_between_queued_renames(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        calls = []
        update = self.storage.update_sound
        import_sound = self.storage.import_sound
        finish = self.storage.finish_library_migration

        def recorded_update(identifier, name, group, **kwargs):
            calls.append(name)
            return update(identifier, name, group, **kwargs)

        def recorded_import(*args, **kwargs):
            calls.append("导入")
            return import_sound(*args, **kwargs)

        def recorded_cleanup():
            calls.append("清理")
            return finish()

        with (
            patch.object(self.storage, "update_sound", side_effect=recorded_update),
            patch.object(self.storage, "import_sound", side_effect=recorded_import),
            patch.object(self.storage, "finish_library_migration", side_effect=recorded_cleanup),
        ):
            self.window._save_sound_edit(sound["id"], "第一次改名", "")
            self.window._import_paths([str(self.source)])
            self.window._save_sound_edit(sound["id"], "最终名字", "")
            self.until(self.idle)
        self.assertEqual(calls[:4], ["第一次改名", "导入", "清理", "最终名字"])
        self.assertEqual(len(self.storage.sounds), 2)
        self.cleanup()

    def test_directory_migration_waits_for_queued_rename_cleanup(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        self.window._save_sound_edit(sound["id"], "迁移前改名", "")
        target = self.root / "新的音效库"
        self.assertTrue(self.window._start_library_migration(target))
        self.until(lambda: self.idle() and not self.window._migration_pending)
        self.assertEqual(self.storage.library_directory, target)
        item = self.storage.sounds[0]
        self.assertEqual(item["name"], "迁移前改名")
        self.assertEqual(Path(item["path"]), target / "迁移前改名.wav")
        self.assertTrue(Path(item["path"]).exists())
        self.cleanup()

    def test_close_cancels_queued_edit_without_late_commit(self):
        sound = self.storage.import_sound(self.source, name="旧名称")
        self.make_window()
        entered = threading.Event()

        def update(_identifier, _name, _group, cancel=None):
            entered.set()
            cancel.wait(2)
            raise Cancelled()

        with patch.object(self.storage, "update_sound", side_effect=update):
            self.window._save_sound_edit(sound["id"], "取消的名字", "")
            self.until(entered.is_set)
            self.window.close()
            self.until(self.idle)
        self.assertEqual(self.storage.sounds[0]["name"], "旧名称")
        self.assertTrue(Path(sound["path"]).exists())


if __name__ == "__main__":
    unittest.main()
