from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QLineEdit

from oopz_tts.hotkey_widgets import HotkeyRecorderField
from oopz_tts.models import AppPaths, Cancelled
from oopz_tts.storage import Storage
from oopz_tts.widgets import SoundCard
from oopz_tts.window import MainWindow


APP = QApplication.instance() or QApplication([])
BINDING = {"prefixes": [0x18], "trigger": 0x4F}
OTHER = {"prefixes": [0x18], "trigger": 0x50}
THIRD = {"prefixes": [0x18], "trigger": 0x51}


class FakeHotkeyService(QObject):
    soundRequested = Signal(str)
    pauseRequested = Signal(bool)
    stopRequested = Signal()
    statusChanged = Signal(str)
    recorded = Signal(object)

    def __init__(self, parent=None, guard=None):
        super().__init__(parent)
        self.guard = guard
        self.start_count = 0
        self.close_count = 0
        self.invalidate_count = 0
        self.configurations = []
        self.is_recording = False

    def configure(self, sounds, *, enabled=True, pause_binding=None, stop_binding=None):
        self.configurations.append((deepcopy(sounds), enabled, deepcopy(pause_binding), deepcopy(stop_binding)))
        return []

    def start(self):
        self.start_count += 1

    def close(self):
        self.close_count += 1
        self.is_recording = False

    def invalidate(self):
        self.invalidate_count += 1

    def begin_recording(self):
        self.is_recording = True

    def cancel_recording(self):
        self.is_recording = False


class IdleAudio:
    def prepare(self, job, cancel):
        cancel.wait(.05)
        raise Cancelled()

    def warm_online(self):
        pass


class HotkeyWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = AppPaths(self.root / "profile")
        self.storage = Storage(self.paths)
        self.storage.save_settings({"master_muted": True})
        self.source = self.root / "source.wav"
        with wave.open(str(self.source), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * 256)
        self.sound = self.storage.import_sound(self.source, "原名", "游戏")
        self.storage.update_sound(self.sound["id"], "原名", "游戏", hotkey=BINDING)
        self.service_patch = patch("oopz_tts.window.HotkeyService", FakeHotkeyService)
        self.service_patch.start()
        self.window = MainWindow(self.storage, IdleAudio(), self.paths)
        self.service = self.window.hotkey_service

    def tearDown(self):
        self.window.close()
        self.window.controller.pool.waitForDone(2500)
        self.window.deleteLater()
        APP.processEvents()
        self.service_patch.stop()
        self.temp.cleanup()

    def until(self, predicate):
        for _ in range(500):
            APP.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.fail("Library task did not complete")

    def idle(self):
        return not self.window.library_busy and not self.window.library_jobs

    def test_constructing_window_does_not_start_global_listener(self):
        self.assertEqual(self.service.start_count, 0)
        self.window.start_hotkeys()
        self.assertEqual(self.service.start_count, 1)
        self.assertEqual(self.service.configurations[-1][0][0]["hotkey"], BINDING)
        self.assertIn("启用", self.window.hotkeys_badge.text())

    def test_hotkey_uses_latest_library_id_and_existing_play_entry(self):
        with patch.object(self.window, "_hotkeys_allowed", return_value=True), patch.object(self.window, "play_sound") as play:
            self.service.soundRequested.emit(self.sound["id"])
            sound = self.storage.sounds[0]
            play.assert_called_once_with(sound["name"], sound["path"])
            self.service.soundRequested.emit("already-deleted-id")
            self.assertEqual(play.call_count, 1)

    def test_pausing_saves_state_without_stopping_current_audio(self):
        with patch.object(self.window, "_hotkeys_allowed", return_value=True), patch.object(self.window.controller, "stop_all") as stop, patch.object(self.window, "play_sound") as play:
            self.service.pauseRequested.emit(False)
            self.assertFalse(self.storage.settings["hotkeys_enabled"])
            self.assertFalse(self.window.hotkeys_enabled_box.isChecked())
            self.service.soundRequested.emit(self.sound["id"])
            play.assert_not_called()
            stop.assert_not_called()
            self.service.pauseRequested.emit(True)
            self.assertTrue(self.storage.settings["hotkeys_enabled"])

    def test_settings_failure_keeps_old_live_binding_and_checkbox(self):
        before = len(self.service.configurations)
        with patch.object(self.storage, "save_settings", side_effect=OSError("simulated disk failure")):
            self.window.hotkeys_enabled_box.setChecked(False)
        self.assertTrue(self.window.settings["hotkeys_enabled"])
        self.assertTrue(self.storage.settings["hotkeys_enabled"])
        self.assertTrue(self.window.hotkeys_enabled_box.isChecked())
        self.assertEqual(len(self.service.configurations), before)
        self.assertIn("未保存", self.window.status_label.text())

    def test_pause_conflict_is_not_activated(self):
        before = len(self.service.configurations)
        self.window.hotkeys_pause_field.set_value(BINDING)
        self.window._save_pause_hotkey()
        self.assertIsNone(self.window.settings["hotkeys_pause"])
        self.assertIsNone(self.storage.settings["hotkeys_pause"])
        self.assertEqual(len(self.service.configurations), before)
        self.assertIn("未保存", self.window.status_label.text())

    def test_stop_binding_saves_and_clears_without_preassigned_keys(self):
        self.assertIsNone(self.window.hotkeys_stop_field.value())
        self.window.hotkeys_stop_field.set_value(OTHER)
        self.window._save_stop_hotkey()
        self.assertEqual(self.storage.settings["hotkeys_stop"], OTHER)
        self.assertEqual(self.window.settings["hotkeys_stop"], OTHER)
        self.assertEqual(self.service.configurations[-1][3], OTHER)
        self.window.hotkeys_stop_field.clear_binding()
        self.window._save_stop_hotkey()
        self.assertIsNone(self.storage.settings["hotkeys_stop"])
        self.assertIsNone(self.service.configurations[-1][3])

    def test_stop_save_failure_preserves_previous_binding_and_draft(self):
        self.window.hotkeys_stop_field.set_value(OTHER)
        self.window._save_stop_hotkey()
        self.window.hotkeys_stop_field.set_value(THIRD)
        count = len(self.service.configurations)
        with patch.object(self.storage, "save_settings", side_effect=OSError("simulated disk failure")):
            self.window._save_stop_hotkey()
        self.assertEqual(self.storage.settings["hotkeys_stop"], OTHER)
        self.assertEqual(self.window.settings["hotkeys_stop"], OTHER)
        self.assertEqual(self.window.hotkeys_stop_field.value(), THIRD)
        self.assertEqual(len(self.service.configurations), count)
        self.assertIn("未保存", self.window.status_label.text())

    def test_stop_conflicts_with_sound_and_pause_are_rejected(self):
        self.window.hotkeys_stop_field.set_value(BINDING)
        count = len(self.service.configurations)
        self.window._save_stop_hotkey()
        self.assertIsNone(self.storage.settings["hotkeys_stop"])
        self.assertEqual(len(self.service.configurations), count)
        self.window.hotkeys_pause_field.set_value(OTHER)
        self.window._save_pause_hotkey()
        self.window.hotkeys_stop_field.set_value(OTHER)
        count = len(self.service.configurations)
        self.window._save_stop_hotkey()
        self.assertIsNone(self.storage.settings["hotkeys_stop"])
        self.assertEqual(self.window.hotkeys_stop_field.value(), OTHER)
        self.assertEqual(len(self.service.configurations), count)

    def test_stop_binding_prevents_pause_and_sound_from_taking_same_combination(self):
        self.window.hotkeys_stop_field.set_value(OTHER)
        self.window._save_stop_hotkey()
        self.window.hotkeys_pause_field.set_value(OTHER)
        self.window._save_pause_hotkey()
        self.assertIsNone(self.storage.settings["hotkeys_pause"])
        with self.assertRaisesRegex(ValueError, "停止全部"):
            self.window._validate_hotkey_edit(self.sound["id"], OTHER)

    def test_stop_command_remains_available_while_paused_and_editing(self):
        self.window._set_hotkeys_enabled(False)
        with patch.object(self.window, "_hotkeys_allowed", return_value=False), patch.object(self.window.controller, "stop_all") as stop:
            self.service.stopRequested.emit()
            stop.assert_called_once_with()
        self.assertFalse(self.storage.settings["hotkeys_enabled"])
        self.assertFalse(self.window.settings["hotkeys_enabled"])

    def test_stop_is_ignored_during_recording_or_after_close(self):
        with patch.object(self.window.controller, "stop_all") as stop:
            self.service.is_recording = True
            self.service.stopRequested.emit()
            self.service.is_recording = False
            self.window._closing = True
            self.service.stopRequested.emit()
            self.window._closing = False
            stop.assert_not_called()

    def test_stop_recording_disables_save_until_keys_are_released(self):
        field = self.window.hotkeys_stop_field
        field.start_recording()
        self.assertFalse(self.window.hotkeys_stop_save.isEnabled())
        self.service.recorded.emit(OTHER)
        self.assertTrue(self.window.hotkeys_stop_save.isEnabled())
        self.assertEqual(field.value(), OTHER)

    def test_stop_only_configuration_is_not_shown_as_unconfigured(self):
        self.storage.update_sound(self.sound["id"], "原名", "游戏", hotkey=None)
        self.window.refresh_library()
        self.window.hotkeys_stop_field.set_value(OTHER)
        self.window._save_stop_hotkey()
        self.assertNotIn("未设置", self.window.hotkeys_badge.text())

    def test_edit_saves_recorded_binding_and_name_together(self):
        def accept(dialog):
            name, group = dialog.findChildren(QLineEdit)
            name.setText("新名称")
            group.setText("常用")
            field = dialog.findChild(HotkeyRecorderField)
            field.start_recording()
            self.service.recorded.emit(OTHER)
            self.assertTrue(field.dirty)
            return QDialog.DialogCode.Accepted

        with patch("oopz_tts.window.QDialog.exec", new=accept):
            self.window.edit_sound(self.storage.sounds[0])
        self.until(self.idle)
        sound = self.storage.sounds[0]
        self.assertEqual((sound["name"], sound["group"], sound["hotkey"]), ("新名称", "常用", OTHER))
        self.assertEqual(self.service.configurations[-1][0][0]["hotkey"], OTHER)
        self.assertFalse(self.service.is_recording)

    def test_cancelled_edit_never_changes_live_binding(self):
        def reject(dialog):
            field = dialog.findChild(HotkeyRecorderField)
            field.clear_binding()
            return QDialog.DialogCode.Rejected

        before = len(self.service.configurations)
        with patch("oopz_tts.window.QDialog.exec", new=reject):
            self.window.edit_sound(self.storage.sounds[0])
        self.assertEqual(self.storage.sounds[0]["hotkey"], BINDING)
        self.assertEqual(len(self.service.configurations), before)

    def test_conflicting_save_keeps_edit_dialog_and_draft_open(self):
        other = self.storage.import_sound(self.source, "另一个音效", "游戏")
        self.window.refresh_library()

        def inspect(dialog):
            field = dialog.findChild(HotkeyRecorderField)
            field.start_recording()
            self.service.recorded.emit(BINDING)
            with patch.object(dialog, "accept") as accept:
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
                accept.assert_not_called()
            self.assertEqual(field.value(), BINDING)
            error = dialog.findChild(QLabel, "hotkeyEditError")
            self.assertIn("原名", error.text())
            self.assertFalse(error.isHidden())
            return QDialog.DialogCode.Rejected

        with patch("oopz_tts.window.QDialog.exec", new=inspect):
            self.window.edit_sound(other)
        self.assertIsNone(self.storage.sounds[1].get("hotkey"))

    def test_own_text_editing_is_blocked_but_background_editor_does_not_block_game(self):
        with patch.object(QApplication, "activeWindow", return_value=self.window), patch.object(QApplication, "activeModalWidget", return_value=None), patch.object(QApplication, "focusWidget", return_value=self.window.editor):
            with patch.object(QApplication, "applicationState", return_value=Qt.ApplicationState.ApplicationActive):
                self.assertFalse(self.window._hotkeys_allowed())
            with patch.object(QApplication, "applicationState", return_value=Qt.ApplicationState.ApplicationInactive):
                self.assertTrue(self.window._hotkeys_allowed())

    def test_modal_form_and_recording_suppress_playback(self):
        with patch.object(QApplication, "applicationState", return_value=Qt.ApplicationState.ApplicationActive), patch.object(QApplication, "activeModalWidget", return_value=QDialog(self.window)):
            self.assertFalse(self.window._hotkeys_allowed())
        with patch.object(self.window, "_hotkeys_allowed", return_value=True), patch.object(self.window, "play_sound") as play:
            self.service.is_recording = True
            self.service.soundRequested.emit(self.sound["id"])
            play.assert_not_called()

    def test_stop_invalidates_pending_hotkey_requests_and_close_unregisters(self):
        before = self.service.invalidate_count
        self.window.controller.stop_all()
        self.assertGreater(self.service.invalidate_count, before)
        self.window.close()
        self.assertGreater(self.service.close_count, 0)

    def test_compact_card_keeps_height_and_shows_binding(self):
        card = self.window.sound_grid.cards[0][1]
        self.assertEqual(card.height(), 76)
        self.assertIn("小键盘1", card.hotkey_label.toolTip())
        self.assertIsInstance(card, SoundCard)


class HotkeyRecorderTests(unittest.TestCase):
    def setUp(self):
        self.service = FakeHotkeyService()
        self.dialog = QDialog()
        self.field = HotkeyRecorderField(BINDING, self.service, self.dialog)

    def tearDown(self):
        self.field.cancel_recording()
        self.dialog.close()
        self.dialog.deleteLater()
        APP.processEvents()

    def test_recorder_uses_raw_candidate_and_swallows_escape_enter_tab(self):
        self.field.start_recording()
        for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Tab):
            QTest.keyClick(self.field, key)
            self.assertTrue(self.field.recording)
        self.service.recorded.emit(OTHER)
        self.assertFalse(self.field.recording)
        self.assertEqual(self.field.value(), OTHER)
        self.assertTrue(self.field.dirty)
        self.assertIn("小键盘2", self.field.preview.text())

    def test_losing_focus_or_foreground_cancels_without_overwriting_binding(self):
        self.field.start_recording()
        other = QLineEdit(self.dialog)
        self.field._focus_changed(self.field, other)
        self.assertFalse(self.field.recording)
        self.assertEqual(self.field.value(), BINDING)
        self.field.start_recording()
        self.field._application_state_changed(Qt.ApplicationState.ApplicationInactive)
        self.assertFalse(self.field.recording)
        self.assertFalse(self.service.is_recording)

    def test_only_the_current_recorder_accepts_a_candidate(self):
        second = HotkeyRecorderField(None, self.service, self.dialog)
        self.field.start_recording()
        second.start_recording()
        self.assertFalse(self.field.recording)
        self.service.recorded.emit(OTHER)
        self.assertEqual(self.field.value(), BINDING)
        self.assertEqual(second.value(), OTHER)

    def test_failed_listener_does_not_leave_recorder_waiting(self):
        with patch.object(self.service, "begin_recording", return_value=False):
            self.field.start_recording()
        self.assertFalse(self.field.recording)
        self.assertFalse(self.service.is_recording)
        self.assertTrue(self.field.record_button.isEnabled())
        self.assertIn("未能启动", self.field.hint.text())


if __name__ == '__main__':
    unittest.main()
