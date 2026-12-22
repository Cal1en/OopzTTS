import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from oopz_tts.models import AppPaths, Cancelled, PlaybackJob, PreparedAudio
from oopz_tts.storage import Storage
from oopz_tts.window import MainWindow

APP = QApplication.instance() or QApplication([])


class IdleAudio:
    def __init__(self):
        self.warm_count = 0

    def warm_online(self):
        self.warm_count += 1

    def prepare(self, job, cancel):
        cancel.wait(.2)
        raise Cancelled()


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.paths = AppPaths(Path(self.temporary.name))
        self.storage = Storage(self.paths)
        self.storage.save_settings({"master_muted": True})
        self.window = MainWindow(self.storage, IdleAudio(), self.paths)

    def tearDown(self):
        self.window.close()
        self.window.controller.pool.waitForDone(1000)
        self.window.deleteLater()
        APP.processEvents()
        self.temporary.cleanup()

    def test_latest_history_first_and_favorite_does_not_send(self):
        self.storage.add_history("old")
        self.storage.add_history("new")
        self.window.refresh_history()
        self.assertEqual(self.window.history_list.item(0).text(), "new")
        self.window.history_list.setCurrentRow(0)
        self.window.favorite_history()
        self.assertIsNone(self.window.controller.active)
        self.assertIn("new", [f["text"] for f in self.storage.favorites])

    def test_timeout_applies_to_new_jobs_and_remembers_fallback_choice(self):
        combo = self.window.timeout_combo
        with patch.object(self.window.controller, "enqueue", return_value=True) as enqueue:
            self.assertEqual(combo.currentData(), 10)
            combo.setCurrentIndex(combo.findData(2))
            self.window.speak("赶快过来")
            first = enqueue.call_args.args[0]
            self.assertEqual(first.online_timeout, 2)
            self.window.fallback_box.setChecked(False)
            self.window.speak("再试一次")
            second = enqueue.call_args.args[0]
            self.assertFalse(second.offline_fallback)
            self.assertEqual(second.online_timeout, 10)
            self.assertFalse(combo.isEnabled())
            self.assertEqual(combo.currentData(), 10)
            self.window.fallback_box.setChecked(True)
            self.assertTrue(combo.isEnabled())
            self.assertEqual(combo.currentData(), 2)
            combo.setCurrentIndex(combo.findData(4))
            self.assertEqual(first.online_timeout, 2)
            self.assertEqual(Storage(self.paths).settings["online_timeout"], 4)

    def test_online_warmup_uses_no_draft_and_skips_offline(self):
        service = self.window.controller.audio_service
        self.assertEqual(service.warm_count, 0)
        self.window.warm_online()
        self.window.editor.setPlainText("正在输入")
        self.window.editor.clear()
        self.assertEqual(service.warm_count, 2)
        voice = self.window.voice_combo
        voice.setCurrentIndex(voice.findData("offline"))
        self.window.editor.setPlainText("离线草稿")
        self.window.warm_online()
        self.assertEqual(service.warm_count, 2)
        voice.setCurrentIndex(0)
        self.assertEqual(service.warm_count, 3)
        self.assertIsNone(self.window.controller.active)
        self.assertFalse(self.storage.history)

    def test_pinyin_preedit_warms_connection_before_candidate_is_committed(self):
        editor = self.window.editor
        audio = self.window.controller.audio_service
        for preedit in ("n", "ni", "nihao"):
            QApplication.sendEvent(editor, QInputMethodEvent(preedit, []))
        self.assertTrue(editor.document().isEmpty())
        self.assertEqual(audio.warm_count, 1)
        self.assertIsNone(self.window.controller.active)
        self.assertFalse(self.storage.history)
        QApplication.sendEvent(editor, QInputMethodEvent("", []))
        voice = self.window.voice_combo
        voice.setCurrentIndex(voice.findData("offline"))
        QApplication.sendEvent(editor, QInputMethodEvent("wanan", []))
        self.assertEqual(audio.warm_count, 1)

    def test_submit_keeps_rejected_draft_and_only_records_accepted_jobs(self):
        editor = self.window.editor
        draft = "字" * 3001
        editor.setPlainText(draft)
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(editor.toPlainText(), draft)
        editor.setPlainText("你好")
        with patch.object(self.window.controller, "enqueue", return_value=False):
            self.window.submit_editor()
        self.assertEqual(editor.toPlainText(), "你好")
        self.assertEqual(self.storage.history, [])
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(editor.toPlainText(), "")
        self.assertEqual(self.storage.history[0]["text"], "你好")

    def test_failed_pagination_keeps_next_page_available_for_retry(self):
        self.window.online_search.setText("sound")
        self.window.online_query = "sound"
        self.window.next_button.setEnabled(True)
        def fail(work, done, failed):
            failed("请等待 12 秒后再试")
        with patch.object(self.window.controller, "background", side_effect=fail):
            self.window.search_online(2)
        self.assertTrue(self.window.next_button.isEnabled())
        self.assertFalse(self.window.previous_button.isEnabled())
        self.assertEqual(self.window.online_page, 1)
        self.assertIn("12 秒", self.window.search_info.text())

    def test_loudness_estimate_uses_active_track_and_master_faders(self):
        self.window.controller.active = PlaybackJob("sound", "test")
        self.window._prepared(PreparedAudio(Path("test.wav"), integrated_lufs=-18, true_peak_db=-3))
        self.assertIn("静音", self.window.audio_info.text())
        self.window.set_mute("master", False)
        self.window.set_gain("sfx", -5)
        self.window.set_gain("master", -2)
        self.window.set_gain("voice", -60)
        self.assertIn("-25.0 LUFS / -10.0 dBTP", self.window.audio_info.text())
        self.window.controller.stop_all()
        self.assertIn("上段估计", self.window.audio_info.text())

    def test_small_window_keeps_stop_visible_and_editor_reachable(self):
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(640, 360)
        self.window.show()
        APP.processEvents()
        self.assertEqual(self.window.size().toTuple(), (640, 360))
        viewport = self.window.body_scroll.viewport()
        self.window.body_scroll.ensureWidgetVisible(self.window.editor, 0, 0)
        APP.processEvents()
        editor = self.window.editor
        cursor = editor.viewport().mapTo(viewport, editor.cursorRect().topLeft())
        self.assertTrue(viewport.rect().contains(cursor))
        bottom = self.window.stop_button.mapTo(self.window, self.window.stop_button.rect().bottomRight())
        self.assertTrue(self.window.rect().contains(bottom))

    def test_failed_calibration_save_keeps_previous_preset(self):
        self.window.set_mute("master", False)
        self.window.save_calibration()
        previous = self.window.settings["calibration"]
        self.window.set_gain("master", -10)
        with self.assertLogs(level="ERROR"):
            with patch.object(self.storage, "save_settings", side_effect=OSError("disk full")):
                self.window.save_calibration()
        self.assertEqual(previous, self.window.settings["calibration"])
        self.assertIn("未能写入", self.window.status_label.text())

    def test_mute_is_effective_even_if_persistence_fails(self):
        self.window.settings["master_muted"] = False
        with patch.object(self.storage, "save_settings", side_effect=OSError("disk full")):
            self.window.set_mute("master", True)
        self.assertTrue(self.window.controller.settings["master_muted"])
        self.assertEqual(self.window.controller.effective_gain(), 0)
        self.assertIn("未能保存", self.window.status_label.text())

    def test_fader_bottom_and_calibration_round_trip(self):
        self.window.set_gain("voice", -float("inf"))
        self.assertEqual(self.storage.settings["voice_db"], -61)
        self.window.set_gain("voice", -6)
        self.window.set_gain("sfx", -12)
        self.window.set_mute("master", False)
        self.window.save_calibration()
        self.window.set_gain("voice", -25)
        self.window.restore_calibration()
        self.assertEqual(self.window.settings["voice_db"], -6)
        self.assertEqual(self.window.settings["sfx_db"], -12)
        self.assertIn("校准已保存", self.window.calibration_label.text())

    def test_dropping_audio_on_text_editor_imports_instead_of_inserting_url(self):
        source = self.paths.root / "effect.wav"
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source))])
        imported = []
        self.window._import_paths = lambda names: imported.extend(names)
        self.window.editor.setPlainText("保留草稿")
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.window.editor.viewport(), enter)
        QApplication.sendEvent(self.window.editor.viewport(), drop)
        self.assertEqual([Path(name) for name in imported], [source])
        self.assertEqual(self.window.editor.toPlainText(), "保留草稿")
        self.assertEqual(self.window.pages.currentIndex(), 1)


if __name__ == "__main__":
    unittest.main()
