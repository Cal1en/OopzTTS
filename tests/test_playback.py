import array
import math
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

from PySide6.QtCore import QThread, QUrl
from PySide6.QtMultimedia import QAudioFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from oopz_tts.models import PlaybackJob, PreparedAudio
from oopz_tts.playback import PlaybackController, gain_from_db, pcm_levels, shifted_db


APP = QApplication.instance() or QApplication([])


def wait_until(predicate, timeout=4000):
    deadline = time.monotonic() + timeout / 1000
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    return predicate()


class LevelMathTests(unittest.TestCase):
    def test_track_and_master_gains_multiply_and_bottom_is_silent(self):
        combined = gain_from_db(-6) * gain_from_db(-12)
        self.assertAlmostEqual(shifted_db(-3, combined), -21)
        self.assertEqual(gain_from_db(-61), 0)
        self.assertEqual(gain_from_db(-math.inf), 0)
        self.assertEqual(gain_from_db(0, True), 0)

    def test_pcm_formats_measure_known_signal(self):
        for code, data, sample_format in (
            ("f", [.5, -.5], QAudioFormat.SampleFormat.Float),
            ("h", [16384, -16384], QAudioFormat.SampleFormat.Int16),
            ("i", [1073741824, -1073741824], QAudioFormat.SampleFormat.Int32),
            ("B", [192, 64], QAudioFormat.SampleFormat.UInt8),
        ):
            rms, peak = pcm_levels(array.array(code, data).tobytes(), sample_format)
            self.assertAlmostEqual(rms, -6.0206, places=3)
            self.assertAlmostEqual(peak, -6.0206, places=3)


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "tone.wav"
        self.write_tone(4800)
        self.controllers = []

    def write_tone(self, frames):
        with wave.open(str(self.path), "wb") as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(48000)
            output.writeframes(array.array("h", [8192, -8192] * frames).tobytes())

    def tearDown(self):
        for controller in self.controllers:
            controller.shutdown()
            controller.pool.waitForDone(2000)
            controller.deleteLater()
        QTest.qWait(20)
        self.folder.cleanup()

    def controller(self, service):
        result = PlaybackController(service, {"master_muted": True})
        self.controllers.append(result)
        return result

    def test_enqueue_signals_rejection_when_pending_queue_is_full(self):
        controller = self.controller(None)
        controller.active = PlaybackJob("tts", "already playing")
        for index in range(100):
            self.assertTrue(controller.enqueue(PlaybackJob("tts", str(index))))
        self.assertFalse(controller.enqueue(PlaybackJob("tts", "keep this draft")))
        self.assertEqual(len(controller.pending), 100)
        self.assertEqual(controller.pending[-1].name, "99")

    def test_cancelled_late_result_never_reaches_player(self):
        release = threading.Event()
        started = threading.Event()
        path = self.path

        class Service:
            def prepare(self, job, cancel):
                started.set()
                release.wait(1)
                return PreparedAudio(path)

        controller = self.controller(Service())
        results = []
        controller.prepared.connect(results.append)
        controller.enqueue(PlaybackJob("sound", "late", source=str(path)))
        self.assertTrue(wait_until(started.is_set))
        controller.stop_all()
        release.set()
        self.assertTrue(wait_until(lambda: not controller.tasks))
        self.assertEqual(results, [])
        self.assertIsNone(controller.active)
        self.assertEqual(controller.player.source(), QUrl())

    def test_mixed_queue_is_fifo_and_actual_playback_is_muted(self):
        calls = []
        path = self.path

        class Service:
            def prepare(self, job, cancel):
                calls.append(job.name)
                return PreparedAudio(path)

        controller = self.controller(Service())
        callback_threads = []
        buffers = []
        controller.prepared.connect(lambda _: callback_threads.append(QThread.currentThread()))
        controller.buffer_output.audioBufferReceived.connect(lambda b: buffers.append(b.byteCount()) if b.isValid() else None)
        controller.enqueue(PlaybackJob("tts", "first", text="test"))
        controller.enqueue(PlaybackJob("sound", "second", source=str(path)))
        self.assertTrue(wait_until(lambda: len(calls) == 2 and controller.active is None, 6000))
        self.assertEqual(calls, ["first", "second"])
        self.assertTrue(all(thread == APP.thread() for thread in callback_threads))
        self.assertEqual(controller.output.volume(), 0)
        self.assertTrue(buffers, "Qt must decode actual audio buffers even when muted")

    def test_prepares_only_one_ahead_and_adopts_unfinished_work(self):
        self.write_tone(48000 * 3)
        path = self.path
        metadata = path.with_suffix(".json")
        metadata.write_text("{}")
        release_first = threading.Event()
        release_second = threading.Event()
        calls = []

        class Service:
            def prepare(self, job, cancel):
                calls.append(job.name)
                if job.name == "first":
                    release_first.wait(3)
                if job.name == "second":
                    release_second.wait(3)
                return PreparedAudio(path)

        controller = self.controller(Service())
        playing = []
        controller.prepared.connect(lambda _: playing.append(controller.active.name))
        for name in ("first", "second", "third"):
            controller.enqueue(PlaybackJob("tts", name))
        self.assertTrue(wait_until(lambda: calls == ["first"]))
        release_first.set()
        self.assertTrue(wait_until(lambda: len(calls) == 2))
        self.assertEqual(playing, ["first"])
        if os.name == "nt":
            # The LRU cannot remove this sidecar even though Qt only opens WAV.
            with self.assertRaises(PermissionError):
                metadata.unlink()
        controller._finish_current()
        self.assertTrue(wait_until(lambda: controller.active and controller.active.name == "second"))
        self.assertEqual(playing, ["first"])
        release_second.set()
        self.assertTrue(wait_until(lambda: calls == ["first", "second", "third"]))
        self.assertTrue(wait_until(lambda: not controller.tasks))
        self.assertEqual(playing, ["first", "second"])
        controller._finish_current()
        self.assertTrue(wait_until(lambda: playing == ["first", "second", "third"]))
        controller.stop_all()
        metadata.unlink(missing_ok=True)

    def test_stop_discards_lookahead_even_if_old_worker_returns_late(self):
        self.write_tone(48000 * 3)
        path = self.path
        lookahead_started = threading.Event()
        release = threading.Event()
        cancelled = []

        class Service:
            def prepare(self, job, cancel):
                if job.name == "old second":
                    lookahead_started.set()
                    release.wait(3)
                    cancelled.append(cancel.is_set())
                return PreparedAudio(path)

        controller = self.controller(Service())
        playing = []
        controller.prepared.connect(lambda _: playing.append(controller.active.name))
        controller.enqueue(PlaybackJob("tts", "old first"))
        controller.enqueue(PlaybackJob("sound", "old second"))
        self.assertTrue(wait_until(lookahead_started.is_set))
        controller.stop_all()
        controller.enqueue(PlaybackJob("tts", "new first"))
        release.set()
        self.assertTrue(wait_until(lambda: not controller.tasks))
        self.assertEqual(playing, ["old first", "new first"])
        self.assertEqual(cancelled, [True])

    def test_lookahead_failure_is_reported_in_order_and_next_job_plays(self):
        self.write_tone(48000 * 3)
        path = self.path
        failed = threading.Event()

        class Service:
            def prepare(self, job, cancel):
                if job.name == "bad":
                    failed.set()
                    raise RuntimeError("bad file")
                return PreparedAudio(path)

        controller = self.controller(Service())
        playing, messages = [], []
        controller.status.connect(messages.append)
        controller.prepared.connect(lambda _: playing.append(controller.active.name))
        for name in ("first", "bad", "last"):
            controller.enqueue(PlaybackJob("sound", name))
        self.assertTrue(wait_until(lambda: failed.is_set() and not controller.tasks))
        self.assertFalse(any("bad file" in message for message in messages))
        controller._finish_current()
        self.assertTrue(wait_until(lambda: playing == ["first", "last"]))
        self.assertTrue(any("bad file" in message for message in messages))

    def test_master_mute_keeps_track_meter_but_zeros_output(self):
        class Service:
            pass

        controller = self.controller(Service())
        controller.active = PlaybackJob("tts", "voice")
        controller.settings.update({"voice_db": -6, "master_db": -12, "master_muted": False})
        self.assertAlmostEqual(controller.effective_gain(), 10 ** (-18 / 20))
        controller.settings["sfx_db"] = -30
        self.assertAlmostEqual(controller.effective_gain(), 10 ** (-18 / 20))
        controller.settings["voice_muted"] = True
        self.assertEqual(controller.effective_gain(), 0)


if __name__ == "__main__":
    unittest.main()
