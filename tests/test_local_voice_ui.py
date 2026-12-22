import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from oopz_tts.models import AppPaths
from oopz_tts.storage import Storage
from oopz_tts.voice_pack import VoicePackError
from oopz_tts.window import MainWindow


APP = QApplication.instance() or QApplication([])
FEMALE = "kokoro:zf_001"
MALE = "kokoro:zm_009"


class LocalVoiceWindowTests(unittest.TestCase):
    def setUp(self):
        self.profile = tempfile.TemporaryDirectory()
        self.addCleanup(self.profile.cleanup)
        self.paths = AppPaths(Path(self.profile.name))
        self.storage = Storage(self.paths)
        self.storage.save_settings({"master_muted": True})
        self.service = Mock()
        self.service.voice_pack.installed.return_value = False
        self.service.voice_pack.has_receipt.return_value = False
        self.window = MainWindow(self.storage, self.service, self.paths)

    def tearDown(self):
        self.window.close()
        self.window.controller.pool.waitForDone(1000)
        self.window.deleteLater()
        APP.processEvents()

    def select(self, voice):
        combo = self.window.voice_combo
        index = combo.findData(voice)
        self.assertGreaterEqual(index, 0)
        combo.setCurrentIndex(index)

    def until(self, predicate):
        for _ in range(300):
            if predicate():
                return
            QTest.qWait(10)
        self.assertTrue(predicate(), self.window.pack_info.text())

    def test_missing_pack_keeps_draft_and_prompts_before_any_download(self):
        self.select(FEMALE)
        self.assertIn("140 MB", self.window.pack_info.text())
        self.assertEqual(self.window.pack_action.text(), "下载语音包")
        self.window.editor.setPlainText("等我一下")
        with patch.object(self.window.controller, "enqueue") as enqueue:
            QTest.keyClick(self.window.editor, Qt.Key.Key_Return)
            enqueue.assert_not_called()
        self.assertEqual(self.window.editor.toPlainText(), "等我一下")
        self.assertEqual(self.storage.history, [])
        self.service.voice_pack.install.assert_not_called()
        self.service.warm_online.assert_not_called()
        self.assertEqual(Storage(self.paths).settings["voice"], FEMALE)

    def test_download_progress_cancel_retry_then_enable_both_local_voices(self):
        self.select(FEMALE)
        installs = []

        def install(cancel, progress):
            installs.append(cancel)
            if len(installs) == 1:
                progress(4, 8)
                cancel.wait(2)
                progress(8, 8)
            else:
                self.service.voice_pack.installed.return_value = True

        self.service.voice_pack.install.side_effect = install
        self.window.pack_action.click()
        self.until(lambda: "50%" in self.window.pack_info.text())
        self.select(MALE)
        self.assertEqual(self.service.voice_pack.install.call_count, 1)
        self.window.pack_action.click()
        self.assertTrue(installs[0].is_set())
        self.assertIn("取消", self.window.pack_info.text())
        self.window.pack_action.click()
        self.until(lambda: self.window._pack_state == "ready")
        self.assertTrue(self.window.pack_panel.isHidden())
        self.assertEqual(self.service.warm_local.call_count, 1)
        self.window.rate_slider.setValue(-5)
        with patch.object(self.window.controller, "enqueue", return_value=True) as enqueue:
            self.assertTrue(self.window.speak("B 点"))
            job = enqueue.call_args.args[0]
            self.assertEqual((job.voice, job.rate, job.offline_fallback), (MALE, -5, False))
        self.service.warm_online.assert_not_called()

    def test_incomplete_previous_install_offers_repair_without_autodownloading(self):
        self.service.voice_pack.has_receipt.return_value = True
        self.select(MALE)
        self.assertEqual(self.window.pack_action.text(), "修复语音包")
        self.assertIn("不完整", self.window.pack_info.text())
        self.window.editor.setPlainText("还有人吗？")
        QTest.keyClick(self.window.editor, Qt.Key.Key_Return)
        self.assertEqual(self.window.editor.toPlainText(), "还有人吗？")
        self.service.voice_pack.install.assert_not_called()
        self.service.warm_local.assert_not_called()

    def test_persisted_voice_preloads_off_ui_thread_and_can_repair_corruption(self):
        self.service.voice_pack.installed.return_value = True
        self.storage.save_settings({"voice": FEMALE})
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()
        self.window = MainWindow(self.storage, self.service, self.paths)
        load_threads = []

        def load(cancel):
            load_threads.append(threading.get_ident())
            if len(load_threads) == 1:
                raise RuntimeError("模型校验失败")

        self.service.warm_local.side_effect = load
        self.window.warm_selected_voice()
        self.until(lambda: self.window._pack_state == "error")
        self.assertIn("模型校验失败", self.window.pack_info.text())
        self.assertEqual(self.window.pack_action.text(), "修复语音包")
        self.window.pack_action.click()
        self.until(lambda: self.window._pack_state == "ready")
        self.assertEqual(self.service.voice_pack.install.call_count, 1)
        self.assertEqual(len(load_threads), 2)
        self.assertNotIn(threading.get_ident(), load_threads)
        self.service.warm_online.assert_not_called()

    def test_switching_away_during_install_discards_late_error(self):
        self.select(FEMALE)
        started = threading.Event()

        def install(cancel, progress):
            started.set()
            cancel.wait(2)
            progress(1, 1)
            raise OSError("晚到的错误")

        self.service.voice_pack.install.side_effect = install
        self.window.pack_action.click()
        self.until(started.is_set)
        self.select("zh-CN-XiaoxiaoNeural")
        self.until(lambda: not self.window.controller.tasks)
        self.assertEqual(self.window._pack_state, "idle")
        self.assertTrue(self.window.pack_panel.isHidden())
        self.service.warm_online.assert_called_once_with()
        self.service.warm_local.assert_not_called()

    def test_enter_while_model_loads_enqueues_offline_without_losing_text(self):
        self.service.voice_pack.installed.return_value = True
        release = threading.Event()
        self.addCleanup(release.set)
        self.service.warm_local.side_effect = lambda cancel: release.wait(2)
        self.select(FEMALE)
        self.assertEqual(self.window._pack_state, "loading")
        self.window.editor.setPlainText("等我一下")
        with patch.object(self.window.controller, "enqueue", return_value=True) as enqueue:
            QTest.keyClick(self.window.editor, Qt.Key.Key_Return)
        job = enqueue.call_args.args[0]
        self.assertEqual(job.text, "等我一下")
        self.assertEqual(job.voice, FEMALE)
        self.assertFalse(job.offline_fallback)
        self.assertEqual(self.storage.history[0]["text"], job.text)
        self.assertEqual(self.window.editor.toPlainText(), "")
        release.set()
        self.until(lambda: self.window._pack_state == "ready")
        self.service.warm_online.assert_not_called()
        self.service.voice_pack.install.assert_not_called()

    def test_preparation_failure_for_broken_pack_reopens_repair_after_ready(self):
        self.service.voice_pack.installed.return_value = True
        self.select(MALE)
        self.until(lambda: self.window._pack_state == "ready")
        self.service.prepare.side_effect = VoicePackError("发音词典校验失败")
        self.assertTrue(self.window.speak("好"))
        self.until(lambda: self.window._pack_state == "error")
        self.assertEqual(self.window.pack_action.text(), "修复语音包")
        self.assertIn("发音词典校验失败", self.window.pack_info.text())
        self.assertIn("无法播放", self.window.status_label.text())
        self.service.voice_pack.install.assert_not_called()

    def test_unsupported_text_keeps_installed_voice_available(self):
        self.service.voice_pack.installed.return_value = True
        self.select(FEMALE)
        self.until(lambda: self.window._pack_state == "ready")
        self.service.prepare.side_effect = RuntimeError("没有可朗读的文字")
        self.assertTrue(self.window.speak("。。。"))
        self.until(lambda: self.window.controller.active is None)
        self.assertEqual(self.window._pack_state, "ready")
        self.assertTrue(self.window.pack_panel.isHidden())
        self.assertIn("没有可朗读的文字", self.window.status_label.text())
