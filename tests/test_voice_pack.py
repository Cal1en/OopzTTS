import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

from oopz_tts.models import Cancelled
from oopz_tts import voice_pack
from oopz_tts.voice_pack import PACK_NAME, VoicePack, VoicePackError


class Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


class VoicePackTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pack = VoicePack(self.work / "user-data")
        self.cancel = threading.Event()
        self.files = {
            "model.int8.onnx": b"weights", "voices.bin": b"voices", "tokens.txt": b"tokens",
            "lexicon-zh.txt": b"zh", "lexicon-us-en.txt": b"en", "espeak-ng-data/phondata": b"phondata"
        }
        self.archive = self.work / "pack.tar.bz2"
        self.make_archive()

    def make_archive(self):
        with tarfile.open(self.archive, "w:bz2") as archive:
            for name, data in self.files.items():
                info = tarfile.TarInfo(f"{PACK_NAME}/{name}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.enterContext(patch.object(voice_pack, "PACK_SHA256", digest))

    def test_download_progress_publish_persistence_and_no_duplicate(self):
        progress = []
        data = self.archive.read_bytes()
        with patch.object(voice_pack, "urlopen", return_value=Response(data)) as download:
            directory = self.pack.install(self.cancel, lambda done, total: progress.append((done, total)))
            self.assertEqual(directory, self.pack.install(self.cancel, self.fail))
        download.assert_called_once()
        self.assertEqual(progress[0], (0, len(data)))
        self.assertEqual(progress[-1], (len(data), len(data)))
        reopened = VoicePack(self.work / "user-data")
        self.assertTrue(reopened.installed())
        self.assertEqual(reopened.directory, reopened.verify())
        self.assertFalse(reopened.directory.is_relative_to(self.work / "user-data" / "cache"))

    def test_same_size_corruption_and_missing_dictionary_can_be_repaired(self):
        first = self.pack.install_archive(self.archive, self.cancel)
        (first / "model.int8.onnx").write_bytes(b"changed")
        with self.assertRaises(VoicePackError):
            self.pack.verify()
        with patch.object(voice_pack, "urlopen", return_value=Response(self.archive.read_bytes())):
            repaired = self.pack.install(self.cancel, lambda *_: None)
        self.assertNotEqual(first, repaired)
        self.assertEqual(repaired, self.pack.verify())
        (repaired / "espeak-ng-data/phondata").unlink()
        with self.assertRaises(VoicePackError):
            self.pack.verify()

    def test_failed_cancelled_repair_keeps_published_generation(self):
        first = self.pack.install_archive(self.archive, self.cancel)
        # A running engine may have this generation open. Break a resource to request a repair.
        (first / "tokens.txt").unlink()
        data = self.archive.read_bytes()
        for response in (Response(data[:30]), Response(data, length=len(data) + 1)):
            with patch.object(voice_pack, "urlopen", return_value=response), self.assertRaises(VoicePackError):
                self.pack.install(self.cancel, lambda *_: None)
        with patch.object(voice_pack, "urlopen", return_value=Response(data)), self.assertRaises(Cancelled):
            self.pack.install(self.cancel, lambda done, total: self.cancel.set() if done else None)
        self.assertEqual(first, self.pack.directory)
        self.assertEqual({first.name, "active.json"}, {p.name for p in self.pack.root.iterdir()})
        self.cancel.clear()
        with patch.object(voice_pack, "urlopen", return_value=Response(data)):
            self.assertEqual(self.pack.install(self.cancel, lambda *_: None), self.pack.verify())

    def test_receipt_or_manifest_damage_is_detected_before_loading_native_model(self):
        self.assertFalse(self.pack.has_receipt())
        first = self.pack.install_archive(self.archive, self.cancel)
        (first / "oopz-pack.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(VoicePackError):
            self.pack.verify()
        (self.pack.root / "active.json").write_text("bad", encoding="utf-8")
        self.assertTrue(self.pack.has_receipt())
        self.assertFalse(self.pack.installed())
        with self.assertRaises(VoicePackError):
            self.pack.verify()

    def test_interrupted_publish_keeps_previous_generation_and_cleans_stage(self):
        first = self.pack.install_archive(self.archive, self.cancel)
        with patch.object(os, "replace", side_effect=OSError("publish failed")), self.assertRaises(OSError):
            self.pack.install_archive(self.archive, self.cancel)
        self.assertEqual(first, self.pack.verify())
        self.assertEqual({first.name, "active.json"}, {p.name for p in self.pack.root.iterdir()})

    def test_rejects_traversal_before_publish(self):
        self.files["../escape"] = b"no"
        self.make_archive()
        with self.assertRaises(VoicePackError):
            self.pack.install_archive(self.archive, self.cancel)
        self.assertFalse(self.pack.installed())
        self.assertEqual([], list(self.pack.root.iterdir()))


if __name__ == "__main__":
    unittest.main()
