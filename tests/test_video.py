import array
import hashlib
import math
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from oopz_tts.audio import AudioService, find_ffmpeg
from oopz_tts.models import Cancelled
from oopz_tts.online import validate_audio_file
from oopz_tts.video import extract_mp3


class VideoImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ffmpeg = find_ffmpeg()
        except RuntimeError as error:
            raise unittest.SkipTest(str(error))
        cls.fixture_directory = tempfile.TemporaryDirectory(prefix="oopz-video-fixture-")
        cls.addClassCleanup(cls.fixture_directory.cleanup)
        folder = Path(cls.fixture_directory.name)
        cls.video = folder / "source.mp4"
        cls.silent_video = folder / "video-only.mp4"
        metadata = folder / "source-metadata.txt"
        metadata.write_text(
            ";FFMETADATA1\ntitle=source_title_marker\nartist=source_artist_marker\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=500\ntitle=source_chapter_marker\n",
            encoding="utf-8",
        )
        AudioService._run(
            cls.ffmpeg,
            [
                "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64:r=10:d=0.8",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=0.8",
                "-f", "lavfi", "-i", "sine=frequency=880:duration=0.8",
                "-f", "ffmetadata", "-i", str(metadata),
                "-map", "0:v", "-map", "1:a", "-map", "2:a",
                "-map_metadata", "3", "-map_chapters", "3",
                "-metadata:s:a:0", "title=source_track_marker",
                "-c:v", "mpeg4", "-c:a", "aac", "-b:a", "96k",
                "-disposition:a:0", "0", "-disposition:a:1", "default", "-ac:a:1", "2",
                "-t", "0.8", str(cls.video),
            ],
            threading.Event(),
        )
        AudioService._run(
            cls.ffmpeg,
            ["-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10:d=0.8", "-an", "-c:v", "mpeg4", str(cls.silent_video)],
            threading.Event(),
        )

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="oopz-video-test-")))
        self.source = self.folder / "中文 视频.MP4"
        shutil.copyfile(self.video, self.source)
        self.original_digest = hashlib.sha256(self.source.read_bytes()).digest()
        self.target = self.folder / "音频" / "声音.mp3"
        self.cancel = threading.Event()

    def assert_clean(self):
        self.assertFalse(self.target.exists())
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), self.original_digest)
        self.assertEqual(list(self.folder.rglob(".mp4-*")), [])

    def test_first_audio_track_is_real_stereo_mp3_without_video_or_source_tags(self):
        self.assertEqual(extract_mp3(self.source, self.target, self.cancel), self.target.resolve())
        self.assertEqual(validate_audio_file(self.target), ".mp3")
        data = self.target.read_bytes()
        for marker in (b"source_title_marker", b"source_artist_marker", b"source_chapter_marker", b"source_track_marker"):
            self.assertNotIn(marker, data)
        inspection = AudioService._run(self.ffmpeg, ["-i", str(self.target), "-f", "null", "-"], self.cancel)
        self.assertIn("Audio: mp3", inspection)
        self.assertIn("stereo", inspection)
        self.assertIn("192 kb/s", inspection)
        self.assertNotIn("Video:", inspection)
        self.assertNotIn("Chapter #", inspection)
        decoded = self.folder / "decoded.wav"
        AudioService._run(self.ffmpeg, ["-v", "error", "-i", str(self.target), "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(decoded)], self.cancel)
        with wave.open(str(decoded), "rb") as audio:
            samples = array.array("h", audio.readframes(audio.getnframes()))
        def energy(frequency):
            cosine = sum(value * math.cos(2 * math.pi * frequency * index / 44100) for index, value in enumerate(samples))
            sine = sum(value * math.sin(2 * math.pi * frequency * index / 44100) for index, value in enumerate(samples))
            return cosine * cosine + sine * sine
        self.assertGreater(energy(440), energy(880) * 100)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), self.original_digest)
        self.assertEqual(list(self.folder.rglob(".mp4-*")), [])

    def test_no_audio_and_corrupted_video_report_friendly_errors(self):
        with self.assertRaisesRegex(ValueError, "没有音轨"):
            extract_mp3(self.silent_video, self.target, self.cancel)
        self.assert_clean()
        corrupt = self.folder / "corrupt.mp4"
        corrupt.write_bytes(b"this is not an mp4")
        with self.assertRaisesRegex(RuntimeError, "损坏"):
            extract_mp3(corrupt, self.target, self.cancel)
        self.assert_clean()

    def test_existing_target_and_source_cannot_be_overwritten(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b"existing sound")
        with self.assertRaises(FileExistsError):
            extract_mp3(self.source, self.target, self.cancel)
        self.assertEqual(self.target.read_bytes(), b"existing sound")
        with self.assertRaises(FileExistsError):
            extract_mp3(self.source, self.source, self.cancel)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), self.original_digest)

    def test_actual_ffmpeg_cancellation_discards_partial_output(self):
        run = AudioService._run
        def realtime(ffmpeg, arguments, cancel):
            return run(ffmpeg, ["-re", *arguments], cancel)
        timer = threading.Timer(0.2, self.cancel.set)
        timer.start()
        try:
            with patch("oopz_tts.video.AudioService._run", side_effect=realtime), self.assertRaises(Cancelled):
                extract_mp3(self.source, self.target, self.cancel)
        finally:
            timer.cancel()
            timer.join()
        self.assert_clean()

    def test_cancel_before_start_or_after_validation_never_publishes(self):
        self.cancel.set()
        with patch("oopz_tts.video.find_ffmpeg") as ffmpeg, self.assertRaises(Cancelled):
            extract_mp3(self.source, self.target, self.cancel)
        ffmpeg.assert_not_called()
        self.cancel.clear()
        def validate(path):
            result = validate_audio_file(path)
            self.cancel.set()
            return result
        with patch("oopz_tts.video.validate_audio_file", side_effect=validate), self.assertRaises(Cancelled):
            extract_mp3(self.source, self.target, self.cancel)
        self.assert_clean()

    def test_oversized_output_and_publish_failure_clean_private_work(self):
        with patch("oopz_tts.video.MAX_AUDIO_BYTES", 1024), self.assertRaisesRegex(ValueError, "50 MiB"):
            extract_mp3(self.source, self.target, self.cancel)
        self.assert_clean()
        with patch("oopz_tts.video.os.rename", side_effect=OSError("write denied")), self.assertRaises(OSError):
            extract_mp3(self.source, self.target, self.cancel)
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
