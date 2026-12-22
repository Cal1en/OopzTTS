import threading
import unittest

from PySide6.QtCore import QCoreApplication, QThread
from PySide6.QtWidgets import QApplication

from oopz_tts.hotkey_service import HotkeyService


APP = QApplication.instance() or QApplication([])
O, ONE, TWO = 0x18, 0x4F, 0x50


def bind(trigger=ONE):
    return {'prefixes': [O], 'trigger': trigger}


class FakeBackend:
    def __init__(self, on_event, on_reset, on_status):
        self.on_event, self.on_reset, self.on_status = on_event, on_reset, on_status
        self.running = False
        self.last_error = None

    def start(self):
        self.running = True
        self.on_status('ready')
        return True

    def close(self):
        self.running = False
        return True


class HotkeyServiceTests(unittest.TestCase):
    def setUp(self):
        self.allowed = True
        self.service = HotkeyService(guard=lambda: self.allowed, backend_factory=FakeBackend)
        self.sounds = [{'id': 'first', 'name': 'first', 'hotkey': bind()},
                       {'id': 'second', 'name': 'second', 'hotkey': bind(TWO)}]
        self.service.configure(self.sounds)
        self.fired, self.paused, self.records, self.status = [], [], [], []
        self.service.soundRequested.connect(self.fired.append)
        self.service.pauseRequested.connect(self.paused.append)
        self.service.recorded.connect(self.records.append)
        self.service.statusChanged.connect(self.status.append)

    def tearDown(self):
        self.service.close()
        APP.processEvents()

    def drain(self):
        APP.processEvents()

    def chord(self, trigger=ONE):
        self.service.feed_event(O, True)
        self.service.feed_event(trigger, True)

    def release(self, trigger=ONE):
        self.service.feed_event(trigger, False)
        self.service.feed_event(O, False)

    def test_constructing_does_not_start_system_listener_and_start_reports_state(self):
        self.assertFalse(self.service.listening)
        self.assertTrue(self.service.start())
        self.assertTrue(self.service.listening)
        self.service.close()
        self.assertFalse(self.service.listening)

    def test_delivery_is_queued_on_ui_thread(self):
        threads = []
        self.service.soundRequested.connect(lambda _: threads.append(QThread.currentThread()))
        worker = threading.Thread(target=self.chord)
        worker.start()
        worker.join()
        self.assertEqual(self.fired, [])
        self.drain()
        self.assertEqual(self.fired, ['first'])
        self.assertEqual(threads, [APP.thread()])

    def test_invalidate_discards_queued_action_and_waits_for_release(self):
        self.chord()
        self.service.invalidate()
        self.drain()
        self.assertEqual(self.fired, [])
        self.service.feed_event(TWO, True)
        self.drain()
        self.assertEqual(self.fired, [])
        self.release()
        self.service.feed_event(TWO, False)
        self.chord(TWO)
        self.drain()
        self.assertEqual(self.fired, ['second'])

    def test_changed_or_deleted_binding_discards_old_request(self):
        self.chord()
        self.service.configure([])
        self.drain()
        self.assertEqual(self.fired, [])

    def test_identical_configuration_and_card_reorder_do_not_disarm(self):
        self.service.feed_event(O, True)
        self.service.configure(list(reversed(self.sounds)))
        self.service.feed_event(ONE, True)
        self.drain()
        self.assertEqual(self.fired, ['first'])

    def test_ui_guard_suppresses_typing_without_leaking_last_focus_to_game(self):
        self.allowed = False
        self.chord()
        self.drain()
        self.assertEqual(self.fired, [])
        self.release()
        self.allowed = True
        self.chord()
        self.drain()
        self.assertEqual(self.fired, ['first'])

    def test_pause_and_resume_action_is_available_while_disabled(self):
        self.service.configure(self.sounds, enabled=False, pause_binding=bind(0x52))
        self.chord()
        self.release()
        self.chord(0x52)
        self.drain()
        self.assertEqual(self.fired, [])
        self.assertEqual(self.paused, [True])

    def test_stop_works_when_paused_and_own_text_guard_blocks_playback(self):
        stopped = []
        self.service.stopRequested.connect(lambda: stopped.append(True))
        self.service.configure(self.sounds, enabled=False, stop_binding=bind(0x51))
        self.allowed = False
        self.chord(0x51)
        self.drain()
        self.assertEqual(stopped, [True])
        self.assertEqual(self.fired, [])
        self.assertFalse(self.service.enabled)

    def test_hold_prefix_pause_then_stop_without_releasing_prefix(self):
        stopped = []
        self.service.stopRequested.connect(lambda: stopped.append(True))
        def configure(enabled):
            self.service.configure(self.sounds, enabled=enabled, pause_binding=bind(0x52), stop_binding=bind(0x51))
        configure(True)
        self.service.pauseRequested.connect(configure)
        self.service.feed_event(O, True)
        self.service.feed_event(0x52, True)
        self.service.feed_event(0x52, False)
        self.drain()
        self.assertFalse(self.service.enabled)
        self.service.feed_event(0x51, True)
        self.drain()
        self.assertEqual(stopped, [True])
        self.assertEqual(self.fired, [])

    def test_disabling_does_not_clear_existing_system_recovery_barrier(self):
        self.service.configure(self.sounds, stop_binding=bind(0x51))
        self.service.feed_event(O, True)
        self.service._backend.on_reset('resume', None)
        self.service.configure(self.sounds, enabled=False, stop_binding=bind(0x51))
        stopped = []
        self.service.stopRequested.connect(lambda: stopped.append(True))
        self.service.feed_event(O, True)
        self.service.feed_event(0x51, True)
        self.drain()
        self.assertEqual(stopped, [])

    def test_rapid_pause_or_resume_cannot_discard_already_queued_stop(self):
        stopped = []
        self.service.stopRequested.connect(lambda: stopped.append(True))
        def configure(enabled):
            self.service.configure(self.sounds, enabled=enabled, pause_binding=bind(0x52), stop_binding=bind(0x51))
        self.service.pauseRequested.connect(configure)
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                configure(enabled)
                stopped.clear()
                self.service.feed_event(O, True)
                for key in (0x52, 0x51):
                    self.service.feed_event(key, True)
                    self.service.feed_event(key, False)
                self.service.feed_event(O, False)
                # Both commands have already arrived before UI delivery.
                self.drain()
                self.assertEqual(stopped, [True])
                self.assertEqual(self.service.enabled, not enabled)
                self.assertEqual(self.fired, [])

    def test_queued_stop_is_invalidated_and_recording_never_stops_audio(self):
        stopped = []
        self.service.stopRequested.connect(lambda: stopped.append(True))
        self.service.configure(self.sounds, stop_binding=bind(0x51))
        self.chord(0x51)
        self.service.invalidate()
        self.drain()
        self.assertEqual(stopped, [])
        self.release(0x51)
        self.service.begin_recording()
        self.chord(0x51)
        self.release(0x51)
        self.drain()
        self.assertEqual(stopped, [])
        self.assertEqual(self.records, [bind(0x51)])

    def test_bad_stop_does_not_disable_other_bindings(self):
        issues = self.service.configure(self.sounds, stop_binding={'bad': True})
        self.assertTrue(issues)
        self.chord()
        self.drain()
        self.assertEqual(self.fired, ['first'])

    def test_recording_emits_candidate_but_no_audio_or_pause(self):
        self.assertTrue(self.service.begin_recording())
        self.chord()
        self.release()
        self.drain()
        self.assertEqual(self.records, [bind()])
        self.assertEqual(self.fired, [])
        self.assertEqual(self.paused, [])

    def test_cancelling_recording_discards_late_candidate(self):
        self.service.begin_recording()
        self.chord()
        self.release()
        self.service.cancel_recording()
        self.drain()
        self.assertEqual(self.records, [])

    def test_corrupted_and_duplicate_bindings_disable_only_affected_entries(self):
        malformed = {'id': 'bad', 'name': 'bad', 'hotkey': {'bad': True}}
        self.assertTrue(self.service.configure(self.sounds + [malformed]))
        self.chord()
        self.drain()
        self.assertEqual(self.fired, ['first'])
        self.release()
        self.fired.clear()
        self.assertTrue(self.service.configure(self.sounds + [{'id': 'duplicate', 'name': 'dup', 'hotkey': bind()}]))
        self.chord()
        self.drain()
        self.assertEqual(self.fired, [])

    def test_closed_service_drops_all_pending_events(self):
        self.chord()
        self.service.close()
        self.drain()
        self.assertEqual(self.fired, [])

    def test_failure_is_not_lost_by_record_cancellation_or_configuration(self):
        def fail():
            self.service._backend.last_error = 'listener failed'
            self.service._backend.on_status('listener failed')
            return False
        self.service._backend.start = fail
        self.assertFalse(self.service.begin_recording())
        self.drain()
        self.assertEqual(self.status[-1], 'listener failed')
        self.service.configure(self.sounds)
        self.assertEqual(self.status[-1], 'listener failed')

    def test_resume_drops_old_action_and_repeated_keys_until_release(self):
        self.chord()
        self.service._backend.on_reset('resumed', None)
        self.chord()
        self.drain()
        self.assertEqual(self.fired, [])
        self.release()
        self.chord()
        self.drain()
        self.assertEqual(self.fired, ['first'])
