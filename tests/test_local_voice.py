import tempfile
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from oopz_tts.audio import AudioService, find_ffmpeg
from oopz_tts.models import AppPaths, Cancelled, PlaybackJob
from oopz_tts.voice_pack import VoicePackError


class LocalVoiceTests(unittest.TestCase):
    def setUp(self):
        profile = self.enterContext(tempfile.TemporaryDirectory(prefix="oopz-local-test-"))
        self.paths = AppPaths(Path(profile))
        self.service = AudioService(self.paths)
        self.addCleanup(self.service.close)
        self.cancel = threading.Event()
        self.female = PlaybackJob("tts", "报点", text="我在 B 点。", voice="kokoro:zf_001")
        self.male = PlaybackJob("tts", "报点", text="我在 B 点。", voice="kokoro:zm_009", rate=25)

    def test_choice_and_speed_use_the_same_preloaded_engine(self):
        engine = Mock(sample_rate=24000)
        engine.generate.return_value = SimpleNamespace(samples=[0.0, 0.5, -0.5])
        directory = self.service.voice_pack.directory
        with (
            patch.object(self.service.voice_pack, "verify", return_value=directory) as verify,
            patch("oopz_tts.local_voice._create_engine", return_value=engine) as create,
        ):
            self.service.warm_local(self.cancel)
            output = self.paths.root / "samples.wav"
            self.service._local_voice.synthesize(self.female, output, self.cancel)
            engine.generate.assert_called_once_with(text=self.female.text, sid=3, speed=1.0)
            self.service._local_voice.synthesize(self.male, output, self.cancel)
            engine.generate.assert_called_with(text=self.male.text, sid=58, speed=1.25)
            verify.assert_called_once_with(self.cancel)
            create.assert_called_once_with(directory)
        with wave.open(str(output), "rb") as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getnframes()), (24000, 1, 3))

    def test_cancel_after_inference_does_not_publish_source_or_enter_fallback(self):
        def generate(**_):
            self.cancel.set()
            return SimpleNamespace(samples=[0.5])

        engine = Mock(sample_rate=24000)
        engine.generate.side_effect = generate
        with (
            patch("oopz_tts.audio.find_ffmpeg", return_value=Path("unused")),
            patch.object(self.service._local_voice, "load", return_value=engine),
            patch.object(self.service, "_offline_source") as sapi,
            patch.object(self.service, "_online_source") as edge,
        ):
            with self.assertRaises(Cancelled):
                self.service.prepare(self.female, self.cancel)
            sapi.assert_not_called()
            edge.assert_not_called()
        self.assertEqual(list(self.paths.cache.iterdir()), [])

    def test_missing_model_does_not_enter_fallback(self):
        with (
            patch("oopz_tts.audio.find_ffmpeg", return_value=Path("unused")),
            patch.object(self.service, "_offline_source") as sapi,
            patch.object(self.service, "_online_source") as edge,
        ):
            with self.assertRaises(VoicePackError):
                self.service.prepare(self.female, self.cancel)
            sapi.assert_not_called()
            edge.assert_not_called()

    def test_prepared_clip_is_cached_by_model_voice_and_speed(self):
        try:
            find_ffmpeg()
        except RuntimeError:
            self.skipTest("ffmpeg is unavailable")
        engine = Mock(sample_rate=24000)
        engine.generate.return_value = SimpleNamespace(samples=[0, 0.2, 0, -0.2] * 3600)
        faster = PlaybackJob("tts", "报点", text=self.female.text, voice=self.female.voice, rate=25)
        with patch.object(self.service._local_voice, "load", return_value=engine):
            initial = self.service.prepare(self.female, self.cancel)
            repeated = self.service.prepare(self.female, self.cancel)
            male = self.service.prepare(self.male, self.cancel)
            changed_speed = self.service.prepare(faster, self.cancel)
            self.assertEqual(engine.generate.call_count, 3)
        self.assertEqual(initial.path, repeated.path)
        self.assertEqual(len({initial.path, male.path, changed_speed.path}), 3)
        with wave.open(str(initial.path), "rb") as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels()), (48000, 2))
