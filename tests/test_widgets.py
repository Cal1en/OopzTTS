import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from oopz_tts.widgets import LevelMeter, MixerStrip, SoundCard, SpeakEdit


_app = QApplication.instance() or QApplication([])


class ComposerTests(unittest.TestCase):
    def setUp(self):
        self.widget = SpeakEdit()
        self.sent = []
        self.widget.submitted.connect(self.sent.append)

    def tearDown(self):
        self.widget.close()
        self.widget.deleteLater()

    def test_enter_sends_and_shift_enter_keeps_a_multiline_draft(self):
        self.widget.setPlainText("你好")
        QTest.keyClick(self.widget, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual([], self.sent)
        self.assertIn("\n", self.widget.toPlainText())
        QTest.keyClick(self.widget, Qt.Key.Key_Return)
        self.assertEqual(["你好"], self.sent)

    def test_composition_confirmation_does_not_submit(self):
        QApplication.sendEvent(self.widget, QInputMethodEvent("nihao", []))
        QTest.keyClick(self.widget, Qt.Key.Key_Return)
        self.assertEqual([], self.sent)
        committed = QInputMethodEvent("", [])
        committed.setCommitString("你好")
        QApplication.sendEvent(self.widget, committed)
        # Models an IME delivering commit before its confirmation key.
        QTest.keyClick(self.widget, Qt.Key.Key_Return)
        self.assertEqual([], self.sent)
        self.assertEqual("你好", self.widget.toPlainText())
        QTest.keyClick(self.widget, Qt.Key.Key_Return)
        self.assertEqual(["你好"], self.sent)

    def test_autorepeat_enter_does_not_send_a_second_draft(self):
        self.widget.setPlainText("第一句")
        QTest.keyClick(self.widget, Qt.Key.Key_Return)
        self.widget.setPlainText("第二句")
        event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", True)
        QApplication.sendEvent(self.widget, event)
        self.assertEqual(["第一句"], self.sent)
        self.assertEqual("第二句", self.widget.toPlainText())


class MixerTests(unittest.TestCase):
    def test_bottom_stop_and_mute_are_independent(self):
        widget = MixerStrip("语音", "VOICE")
        changes = []
        widget.gainChanged.connect(changes.append)
        widget.set_gain(-12)
        widget.set_muted(True)
        self.assertEqual(-12, widget.db)
        self.assertTrue(widget.muted)
        widget.set_muted(False)
        self.assertEqual(-12, widget.db)
        widget.slider.setValue(-61)
        self.assertEqual(-math.inf, widget.db)
        self.assertFalse(widget.muted)
        self.assertEqual(-math.inf, changes[-1])
        widget.set_gain(0)
        self.assertEqual(0, widget.db)
        widget.deleteLater()

    def test_stopping_clears_peak_hold(self):
        widget = LevelMeter()
        widget.set_levels(-18, -3)
        self.assertEqual(-3, widget._held_peak)
        widget.set_levels(-100, -90)
        self.assertEqual(-3, widget._held_peak)
        widget.set_levels(-math.inf, -math.inf)
        self.assertEqual(-math.inf, widget._held_peak)
        widget.deleteLater()

    def test_online_and_local_cards_emit_the_correct_actions(self):
        for online in (False, True):
            widget = SoundCard("测试音效", "MP3", online)
            actions = []
            widget.playRequested.connect(lambda: actions.append("play"))
            widget.play_button.click()
            if online:
                widget.saveRequested.connect(lambda: actions.append("save"))
                widget.save_button.click()
                self.assertEqual(["play", "save"], actions)
            else:
                widget.editRequested.connect(lambda: actions.append("edit"))
                widget.deleteRequested.connect(lambda: actions.append("delete"))
                widget.edit_button.click()
                widget.delete_button.click()
                self.assertEqual(["play", "edit", "delete"], actions)
            widget.deleteLater()

    def test_long_unbroken_sound_names_do_not_force_a_wide_window(self):
        widget = SoundCard("verylongname" * 100, "https://example.com/" + "x" * 1000)
        widget.ensurePolished()
        self.assertLess(widget.minimumSizeHint().width(), 320)
        widget.deleteLater()


if __name__ == "__main__":
    unittest.main()
