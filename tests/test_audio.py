from __future__ import annotations

import array
import asyncio
import math
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from oopz_tts.audio import AudioService, _is_chinese_voice, find_ffmpeg, sapi_rate
from oopz_tts.transport import _edge_proxy
from oopz_tts.models import AppPaths, Cancelled, PlaybackJob


def write_tone(path: Path, seconds: float, amplitude: float, channels: int = 1) -> None:
    samples = array.array("h", (round(amplitude * 32767 * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(round(seconds * 48000))))
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, 2, 48000, 0, "NONE", "not compressed"))
        if channels == 2:
            samples = array.array("h", (sample for sample in samples for _ in range(2)))
        stream.writeframes(samples.tobytes())


def rms(path: Path) -> float:
    with wave.open(str(path), "rb") as stream:
        samples = array.array("h", stream.readframes(stream.getnframes()))
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


class AudioUnitTests(unittest.TestCase):
    def test_windows_https_proxy_is_used_for_edge_websocket(self):
        with patch("urllib.request.getproxies", return_value={"https": "http://localhost:8888"}):
            self.assertEqual(_edge_proxy(), "http://localhost:8888")
        with patch("urllib.request.getproxies", return_value={"http": "localhost:8888"}):
            self.assertEqual(_edge_proxy(), "http://localhost:8888")
        with patch("urllib.request.getproxies", return_value={"https": "socks5://localhost:8888"}):
            self.assertIsNone(_edge_proxy())

    def test_sapi_rate_and_actual_language(self):
        self.assertEqual(sapi_rate(0), 0)
        self.assertEqual(sapi_rate(100), 10)
        self.assertEqual(sapi_rate(-50), -10)
        with self.assertRaises(ValueError):
            sapi_rate(-100)
        token = types.SimpleNamespace(GetAttribute=lambda _: "409;804", GetDescription=lambda: "Voice")
        self.assertTrue(_is_chinese_voice(token))
        token.GetAttribute = lambda _: "409"
        self.assertFalse(_is_chinese_voice(token))

    def test_precancelled_task_never_starts(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = AudioService(AppPaths(Path(temporary)))
            cancel = threading.Event()
            cancel.set()
            with patch.object(service, "_online_source") as online:
                with self.assertRaises(Cancelled):
                    service.prepare(PlaybackJob("tts", "test", text="你好"), cancel)
                online.assert_not_called()

    def test_cancelled_lock_wait_does_not_wait_for_the_previous_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = AudioService(AppPaths(Path(temporary)))
            service._prepare_lock.acquire()
            cancel = threading.Event()
            started = threading.Event()
            outcome = []

            def wait_for_prepare():
                started.set()
                try:
                    service.prepare(PlaybackJob("tts", "queued", text="你好"), cancel)
                except BaseException as error:
                    outcome.append(error)

            with patch.object(service, "_prepare_unlocked") as prepare:
                worker = threading.Thread(target=wait_for_prepare)
                worker.start()
                self.assertTrue(started.wait(1))
                time.sleep(0.08)
                cancel.set()
                worker.join(0.5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(outcome), 1)
                self.assertIsInstance(outcome[0], Cancelled)
                prepare.assert_not_called()
            service._prepare_lock.release()

    def test_online_cancellation_is_fast(self):
        async def slow_stream():
            await asyncio.sleep(60)
            yield {"type": "audio", "data": b"unused"}

        fake_edge = types.SimpleNamespace(Communicate=lambda *args, **kwargs: types.SimpleNamespace(stream=slow_stream))
        with tempfile.TemporaryDirectory() as temporary, patch.dict(sys.modules, {"edge_tts": fake_edge}):
            service = AudioService(AppPaths(Path(temporary)))
            cancel = threading.Event()
            timer = threading.Timer(0.12, cancel.set)
            timer.start()
            started = time.monotonic()
            try:
                with self.assertRaises(Cancelled):
                    service._online_source(PlaybackJob("tts", "t", text="测试"), cancel, Path(temporary))
            finally:
                timer.cancel()
                service.close()
            self.assertLess(time.monotonic() - started, 1.0)

    def test_html_is_not_treated_as_audio(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.mp3"
            path.write_bytes(b"<!DOCTYPE html><html>not audio</html>")
            with self.assertRaises(RuntimeError):
                AudioService._validate_source(path)

    def test_cancellation_during_online_failure_does_not_start_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = AudioService(AppPaths(Path(temporary)))
            cancel = threading.Event()

            def fail(*args):
                cancel.set()
                raise RuntimeError("network failed")

            with patch("oopz_tts.audio.find_ffmpeg", return_value=Path("unused")), patch.object(service, "_online_source", side_effect=fail), patch.object(service, "_offline_source") as offline:
                with self.assertRaises(Cancelled):
                    service.prepare(PlaybackJob("tts", "test", text="你好"), cancel)
                offline.assert_not_called()

    def test_disabled_fallback_reports_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = AudioService(AppPaths(Path(temporary)))
            with patch("oopz_tts.audio.find_ffmpeg", return_value=Path("unused")), patch.object(service, "_online_source", side_effect=RuntimeError("network failed")), patch.object(service, "_offline_source") as offline:
                with self.assertRaisesRegex(RuntimeError, "在线语音生成失败"):
                    service.prepare(PlaybackJob("tts", "test", text="你好", offline_fallback=False), threading.Event())
                offline.assert_not_called()

    def test_sapi_speaks_into_a_file_only_and_initializes_worker_com(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = AudioService(AppPaths(Path(temporary)))
            work = Path(temporary) / "work"
            work.mkdir()
            token = types.SimpleNamespace(Id="installed-chinese-voice", GetAttribute=lambda _: "804", GetDescription=lambda: "Chinese voice")
            stream = Mock()
            voice = Mock()
            voice.AudioOutputStream = None
            voice.GetVoices.return_value = types.SimpleNamespace(Count=1, Item=lambda _: token)
            voice.WaitUntilDone.return_value = True
            opened = {}
            stream.Open.side_effect = lambda path, *args: opened.update(path=Path(path))

            def speak(text, flags):
                self.assertIs(voice.AudioOutputStream, stream)
                self.assertTrue(flags & 16, "text must not be interpreted as SAPI XML")
                write_tone(opened["path"], 0.1, 0.01)

            voice.Speak.side_effect = speak
            client = types.ModuleType("win32com.client")
            client.Dispatch = lambda name: voice if name == "SAPI.SpVoice" else stream
            package = types.ModuleType("win32com")
            package.client = client
            com = types.SimpleNamespace(CoInitialize=Mock(), CoUninitialize=Mock())
            with patch.dict(sys.modules, {"pythoncom": com, "win32com": package, "win32com.client": client}):
                source, identity = service._offline_source(PlaybackJob("tts", "test", text="测试", voice="offline"), threading.Event(), work)
            self.assertTrue(source.is_file())
            self.assertEqual(identity["voice"], token.Id)
            com.CoInitialize.assert_called_once()
            com.CoUninitialize.assert_called_once()

    def test_lru_keeps_library_and_current_prepared_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            paths = AppPaths(Path(temporary))
            service = AudioService(paths, cache_limit=15)
            library = paths.library / "original.wav"
            library.write_bytes(b"do not delete")
            old = paths.cache / "source_old.audio"
            old.write_bytes(b"x" * 10)
            os.utime(old, (1, 1))
            current = paths.cache / "prepared_current.wav"
            current.write_bytes(b"y" * 10)
            service._prune_cache({current})
            self.assertFalse(old.exists())
            self.assertTrue(current.exists())
            self.assertTrue(library.exists())


class AudioFFmpegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            find_ffmpeg()
        except RuntimeError as error:
            raise unittest.SkipTest(str(error))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = AppPaths(Path(self.temporary.name))
        self.service = AudioService(self.paths)
        self.cancel = threading.Event()

    def test_normalization_cache_and_source_preservation(self):
        source = self.paths.library / "tone.wav"
        write_tone(source, 2.0, 0.12)
        original = source.read_bytes()
        job = PlaybackJob("sound", "tone", source=str(source))
        prepared = self.service.prepare(job, self.cancel)
        self.assertNotEqual(prepared.path, source)
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue(list(self.paths.cache.glob("source_*")))
        self.assertAlmostEqual(prepared.integrated_lufs, -18, delta=0.6)
        self.assertLessEqual(prepared.true_peak_db, -2.9)
        with wave.open(str(prepared.path), "rb") as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (48000, 2, 2))
        with patch.object(self.service, "_normalize", side_effect=AssertionError("cache miss")):
            again = self.service.prepare(job, self.cancel)
        self.assertEqual(prepared.path, again.path)

    def test_quiet_sound_boost_is_capped(self):
        source = self.paths.library / "quiet.wav"
        write_tone(source, 2.0, 0.002, channels=2)
        prepared = self.service.prepare(PlaybackJob("sound", "quiet", source=str(source)), self.cancel)
        boost = 20 * math.log10(rms(prepared.path) / rms(source))
        self.assertLessEqual(boost, 12.2)
        self.assertGreater(boost, 10.5)
        self.assertIn("12", prepared.notice)

    def test_short_sound_and_silence_are_not_amplified(self):
        for name, seconds, amplitude in (("short", 0.1, 0.03), ("silence", 1.0, 0.0)):
            with self.subTest(name=name):
                source = self.paths.library / f"{name}.wav"
                write_tone(source, seconds, amplitude)
                prepared = self.service.prepare(PlaybackJob("sound", name, source=str(source)), self.cancel)
                self.assertLessEqual(rms(prepared.path), rms(source) + 1)
                self.assertIn("未提升", prepared.notice)

    def test_large_loudness_range_never_gets_dynamic_gain_above_twelve_db(self):
        source = self.paths.library / "dynamic.wav"
        amplitudes = [0.0002, 0.0002, 0.005, 0.005, 0.0002, 0.001]
        samples = array.array("h")
        for amplitude in amplitudes:
            for index in range(4 * 48000):
                sample = round(amplitude * 32767 * math.sin(2 * math.pi * 440 * index / 48000))
                samples.extend((sample, sample))
        with wave.open(str(source), "wb") as stream:
            stream.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(samples.tobytes())
        prepared = self.service.prepare(PlaybackJob("sound", "dynamic", source=str(source)), self.cancel)
        with wave.open(str(prepared.path), "rb") as stream:
            output = array.array("h", stream.readframes(stream.getnframes()))
        for index in range(len(amplitudes)):
            # Compare the middle two seconds, away from segment boundaries.
            start = (index * 4 + 1) * 48000 * 2
            end = (index * 4 + 3) * 48000 * 2
            input_rms = math.sqrt(sum(v * v for v in samples[start:end]) / (end - start))
            output_rms = math.sqrt(sum(v * v for v in output[start:end]) / (end - start))
            gain = 20 * math.log10(output_rms / input_rms)
            # PCM16 rounding is material at this deliberately tiny input level.
            self.assertLessEqual(gain, 12.2, f"segment {index} amplified by {gain} dB")
        self.assertIn("保留原动态", prepared.notice)
        self.assertLessEqual(prepared.true_peak_db, -2.9)

    def test_changed_source_invalidates_processed_cache(self):
        source = self.paths.library / "mutable.wav"
        write_tone(source, 1.0, 0.1)
        job = PlaybackJob("sound", "mutable", source=str(source))
        first = self.service.prepare(job, self.cancel)
        write_tone(source, 1.0, 0.3)
        second = self.service.prepare(job, self.cancel)
        self.assertNotEqual(first.path, second.path)

    def test_failed_processing_never_returns_the_original(self):
        source = self.paths.library / "broken.wav"
        source.write_bytes(b"RIFF" + b"\x00" * 4 + b"WAVE" + b"broken")
        with self.assertRaises(RuntimeError):
            self.service.prepare(PlaybackJob("sound", "broken", source=str(source)), self.cancel)
        self.assertFalse(list(self.paths.cache.glob("prepared_*.wav")))
        self.assertFalse(list(self.paths.cache.glob("source_*")))
        self.assertTrue(source.is_file())

    def test_truncated_wav_is_rejected_instead_of_playing_a_partial_clip(self):
        source = self.paths.library / "truncated.wav"
        write_tone(source, 1, 0.1)
        with source.open("r+b") as stream:
            stream.truncate(source.stat().st_size // 2)
        with self.assertRaisesRegex(RuntimeError, "不完整"):
            self.service.prepare(PlaybackJob("sound", "truncated", source=str(source)), self.cancel)
        self.assertFalse(list(self.paths.cache.glob("prepared_*.wav")))

    def test_truncated_prepared_cache_is_regenerated(self):
        source = self.paths.library / "intact.wav"
        write_tone(source, 1, 0.1)
        job = PlaybackJob("sound", "intact", source=str(source))
        prepared = self.service.prepare(job, self.cancel)
        expected = prepared.path.read_bytes()
        with prepared.path.open("r+b") as stream:
            stream.truncate(len(expected) // 2)
        again = self.service.prepare(job, self.cancel)
        self.assertEqual(again.path.read_bytes(), expected)

    def test_running_ffmpeg_is_cancelled_without_waiting_for_clip_end(self):
        timer = threading.Timer(0.15, self.cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(Cancelled):
                self.service._run(
                    find_ffmpeg(),
                    ["-re", "-f", "lavfi", "-i", "sine=duration=30", "-f", "null", "-"],
                    self.cancel,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 1.5)


if __name__ == "__main__":
    unittest.main()
