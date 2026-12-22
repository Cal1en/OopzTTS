from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
import wave

from oopz_tts.models import AppPaths, Cancelled
from oopz_tts.online import (
    API_URL,
    DownloadError,
    MyinstantsClient,
    RateLimitError,
    download_audio,
    validate_audio_file,
)
from oopz_tts.storage import Storage


def wav_bytes() -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\x01\x00" * 64)
    return stream.getvalue()


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, *, url=API_URL, headers=None):
        super().__init__(body)
        self.url = url
        self.headers = headers or {}

    def geturl(self):
        return self.url


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.paths = AppPaths(self.root / "data")
        self.storage = Storage(self.paths)

    def tearDown(self):
        self.temporary.cleanup()

    def test_persistence_favorite_order_and_settings_patch(self):
        first = self.storage.add_favorite("测试第一句")
        second = self.storage.add_favorite("测试第二句")
        self.storage.move_favorite(second["id"], -1)
        self.storage.update_favorite(first["id"], "修改过的第一句")
        self.storage.save_settings({"voice_db": -6.0})
        loaded = Storage(self.paths)
        self.assertEqual(loaded.settings["voice_db"], -6.0)
        self.assertEqual(loaded.settings["master_db"], 0.0)
        self.assertEqual(loaded.favorites[-2]["id"], second["id"])
        self.assertEqual(loaded.favorites[-1]["text"], "修改过的第一句")
        loaded.delete_favorite(first["id"])
        self.assertNotIn(first["id"], [entry["id"] for entry in Storage(self.paths).favorites])

    def test_existing_profiles_keep_default_online_timeout(self):
        path = self.paths.root / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        del state["settings"]["online_timeout"]
        state["settings"]["rate"] = 20
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = Storage(self.paths)
        self.assertEqual(loaded.settings["online_timeout"], 10)
        self.assertEqual(loaded.settings["rate"], 20)
        for value in (0, True, 3, 4.0, "4"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loaded.save_settings({"online_timeout": value})

    def test_history_is_newest_first_and_limited_to_100(self):
        for index in range(105):
            self.storage.add_history(f"第 {index} 句")
        loaded = Storage(self.paths)
        self.assertEqual(len(loaded.history), 100)
        self.assertEqual(loaded.history[0]["text"], "第 104 句")
        self.assertEqual(loaded.history[-1]["text"], "第 5 句")
        loaded.clear_history()
        self.assertEqual(Storage(self.paths).history, [])

    def test_sound_import_copies_and_delete_keeps_original(self):
        source = self.root / "我的音效.wav"
        source.write_bytes(wav_bytes())
        first = self.storage.import_sound(source, "测试音效", "游戏")
        second = self.storage.import_sound(source)
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(Path(first["path"]).read_bytes(), source.read_bytes())
        self.storage.move_sound(second["id"], -1)
        self.storage.update_sound(first["id"], "改名", "常用")
        loaded = Storage(self.paths)
        self.assertEqual(loaded.sounds[0]["id"], second["id"])
        self.assertEqual(loaded.sounds[1]["name"], "改名")
        loaded.delete_sound(first["id"])
        self.assertTrue(source.exists())
        self.assertFalse(Path(first["path"]).exists())
        self.assertTrue(Path(second["path"]).exists())

    def test_sound_drag_order_persists_without_changing_sound_metadata(self):
        source = self.root / "original.wav"
        source.write_bytes(wav_bytes())
        sounds = [
            self.storage.import_sound(source, name=f"音效 {index}", group="游戏")
            for index in range(3)
        ]
        self.storage.reorder_sounds([sounds[2]["id"], sounds[0]["id"], sounds[1]["id"]])
        self.assertEqual(Storage(self.paths).sounds, [sounds[2], sounds[0], sounds[1]])
        self.assertTrue(all(Path(sound["path"]).read_bytes() == source.read_bytes() for sound in sounds))

    def test_filtered_drag_keeps_hidden_sound_slots(self):
        source = self.root / "original.wav"
        source.write_bytes(wav_bytes())
        sounds = [self.storage.import_sound(source, name=str(index)) for index in range(5)]
        self.storage.reorder_sounds([sounds[3]["id"], sounds[1]["id"]])
        self.assertEqual(
            Storage(self.paths).sounds,
            [sounds[0], sounds[3], sounds[2], sounds[1], sounds[4]],
        )

    def test_reorder_rejects_invalid_identifiers_without_writing(self):
        source = self.root / "original.wav"
        source.write_bytes(wav_bytes())
        sound = self.storage.import_sound(source)
        original = (self.paths.root / "state.json").read_bytes()
        invalid = [
            ((sound["id"],), TypeError),
            ([sound["id"], sound["id"]], ValueError),
            (["unknown"], KeyError),
            ([None], ValueError),
            ([""], ValueError),
        ]
        for identifiers, expected in invalid:
            with self.subTest(identifiers=identifiers), self.assertRaises(expected):
                self.storage.reorder_sounds(identifiers)
            self.assertEqual(self.storage.sounds, [sound])
            self.assertEqual((self.paths.root / "state.json").read_bytes(), original)
        with patch.object(self.storage, "_persist", side_effect=AssertionError("Unexpected write")):
            self.storage.reorder_sounds([])
            self.storage.reorder_sounds([sound["id"]])

    def test_failed_reorder_leaves_memory_and_disk_order_unchanged(self):
        source = self.root / "original.wav"
        source.write_bytes(wav_bytes())
        first = self.storage.import_sound(source)
        second = self.storage.import_sound(source)
        original = (self.paths.root / "state.json").read_bytes()
        with patch.object(self.storage, "_persist", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.storage.reorder_sounds([second["id"], first["id"]])
        self.assertEqual(self.storage.sounds, [first, second])
        self.assertEqual((self.paths.root / "state.json").read_bytes(), original)

    def test_reorder_and_background_import_keep_both_changes(self):
        source = self.root / "original.wav"
        source.write_bytes(wav_bytes())
        first = self.storage.import_sound(source, name="first")
        second = self.storage.import_sound(source, name="second")
        saving = threading.Event()
        resume = threading.Event()
        imported = []
        failures = []
        original_persist = self.storage._persist

        def pause_reorder(data, **kwargs):
            if threading.current_thread().name == "reorder":
                saving.set()
                if not resume.wait(2):
                    raise RuntimeError("Reorder test did not resume")
            original_persist(data, **kwargs)

        def reorder():
            try:
                self.storage.reorder_sounds([second["id"], first["id"]])
            except Exception as error:
                failures.append(error)

        def import_sound():
            try:
                imported.append(self.storage.import_sound(source, name="new"))
            except Exception as error:
                failures.append(error)

        with patch.object(self.storage, "_persist", side_effect=pause_reorder):
            order_thread = threading.Thread(target=reorder, name="reorder")
            import_thread = threading.Thread(target=import_sound)
            order_thread.start()
            try:
                self.assertTrue(saving.wait(1))
                import_thread.start()
            finally:
                resume.set()
                order_thread.join(3)
                if import_thread.ident is not None:
                    import_thread.join(3)
        self.assertFalse(order_thread.is_alive())
        self.assertFalse(import_thread.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(len(imported), 1)
        self.assertEqual(Storage(self.paths).sounds, [second, first, imported[0]])

    def test_invalid_sound_does_not_enter_library(self):
        source = self.root / "webpage.mp3"
        source.write_bytes(b"<!doctype html><title>not an audio file</title>")
        with self.assertRaises(ValueError):
            self.storage.import_sound(source)
        self.assertEqual(self.storage.sounds, [])
        self.assertEqual(list(self.paths.library.iterdir()), [])
        self.assertTrue(source.exists())

    def test_locked_sound_stays_available_after_failed_delete_and_can_be_retried(self):
        original = self.root / "original.wav"
        original.write_bytes(wav_bytes())
        sound = self.storage.import_sound(original)
        with patch.object(Path, "unlink", side_effect=PermissionError("sharing violation")):
            with self.assertRaises(PermissionError):
                self.storage.delete_sound(sound["id"])
        self.assertEqual(self.storage.sounds, [sound])
        reopened = Storage(self.paths)
        self.assertEqual(reopened.sounds, [sound])
        self.assertEqual(Path(sound["path"]).read_bytes(), original.read_bytes())
        reopened.delete_sound(sound["id"])
        self.assertEqual(reopened.sounds, [])
        self.assertFalse(Path(sound["path"]).exists())
        self.assertTrue(original.exists())

    def test_corrupt_main_recovers_backup_and_preserves_bad_bytes(self):
        self.storage.add_favorite("备份内的内容")
        self.storage.save_settings({"rate": 5})
        corrupt = b"{broken configuration"
        (self.paths.root / "state.json").write_bytes(corrupt)
        loaded = Storage(self.paths)
        self.assertIn("备份内的内容", [entry["text"] for entry in loaded.favorites])
        backups = list(self.paths.root.glob("state.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), corrupt)
        self.assertIsInstance(json.loads((self.paths.root / "state.json").read_text(encoding="utf-8")), dict)

    def test_corrupt_both_copies_restore_defaults(self):
        self.storage.save_settings({"rate": 3})
        (self.paths.root / "state.json").write_text("[]", encoding="utf-8")
        (self.paths.root / "state.json.bak").write_text("bad", encoding="utf-8")
        loaded = Storage(self.paths)
        self.assertEqual(loaded.settings["rate"], 0)
        self.assertGreater(len(loaded.favorites), 0)
        self.assertEqual(len(list(self.paths.root.glob("*.corrupt-*"))), 2)

    def test_failed_write_does_not_change_memory_or_existing_state(self):
        original = (self.paths.root / "state.json").read_bytes()
        with patch.object(self.storage, "_persist", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.storage.save_settings({"master_db": -20.0})
        self.assertEqual(self.storage.settings["master_db"], 0.0)
        self.assertEqual((self.paths.root / "state.json").read_bytes(), original)

    def test_invalid_setting_type_recovers_instead_of_breaking_ui(self):
        self.storage.save_settings({"rate": 5})
        path = self.paths.root / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["settings"]["master_db"] = "broken"
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = Storage(self.paths)
        self.assertEqual(loaded.settings["master_db"], 0.0)
        self.assertEqual(len(list(self.paths.root.glob("state.json.corrupt-*"))), 1)

    def test_fader_bottom_sentinel_round_trips_without_json_infinity(self):
        self.storage.save_settings({"master_db": -61.0, "voice_db": -61.0, "sfx_db": -61.0})
        loaded = Storage(self.paths)
        self.assertEqual(loaded.settings["master_db"], -61.0)
        self.assertEqual(loaded.settings["voice_db"], -61.0)
        self.assertEqual(loaded.settings["sfx_db"], -61.0)
        self.assertFalse(loaded.settings["master_muted"])
        text = (self.paths.root / "state.json").read_text(encoding="utf-8")
        self.assertNotIn("Infinity", text)
        for value in (-61.1, -60.5, 0.1, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loaded.save_settings({"master_db": value})

    def test_state_views_do_not_allow_accidental_unpersisted_changes(self):
        settings = self.storage.settings
        settings["voice"] = "changed without saving"
        favorites = self.storage.favorites
        favorites.clear()
        self.assertNotEqual(self.storage.settings["voice"], settings["voice"])
        self.assertTrue(self.storage.favorites)


class OnlineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_search_encodes_parameters_and_filters_unsafe_pagination(self):
        payload = {
            "count": 2,
            "next": "https://unrelated.invalid/api/v1/instants/?page=3",
            "previous": "/api/v1/instants/?name=hello&page=1",
            "results": [
                {"name": "你好", "slug": "hello", "sound": "/media/sounds/hello.mp3"},
                {"name": "bad", "sound": "file:///C:/secret.wav"},
            ],
        }
        with patch("oopz_tts.online._open_url", return_value=FakeResponse(json.dumps(payload).encode())) as opener:
            result = MyinstantsClient().search("你好 & gg", page=2)
        requested = opener.call_args.args[0].full_url
        self.assertEqual(parse_qs(urlsplit(requested).query), {"name": ["你好 & gg"], "page": ["2"]})
        self.assertIsNone(result["next"])
        self.assertEqual(result["previous"], "https://www.myinstants.com/api/v1/instants/?name=hello&page=1")
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["sound"], "https://www.myinstants.com/media/sounds/hello.mp3")

    def test_failures_count_toward_rolling_ten_per_minute_budget(self):
        now = [100.0]
        client = MyinstantsClient(clock=lambda: now[0])
        with patch("oopz_tts.online._open_url", side_effect=URLError("offline")) as opener:
            for _ in range(10):
                with self.assertRaises(URLError):
                    client.search("hello")
            with self.assertRaises(RateLimitError) as error:
                client.search("hello")
            self.assertEqual(error.exception.retry_after, 60)
            self.assertEqual(opener.call_count, 10)
            now[0] += 60
            with self.assertRaises(URLError):
                client.search("hello")
            self.assertEqual(opener.call_count, 11)

    def test_server_429_exposes_retry_and_blocks_early_retry(self):
        now = [100.0]
        client = MyinstantsClient(clock=lambda: now[0])
        failure = HTTPError(API_URL, 429, "Too Many Requests", {"Retry-After": "7"}, None)
        with patch("oopz_tts.online._open_url", side_effect=failure) as opener:
            with self.assertRaises(RateLimitError) as error:
                client.search("hello")
            self.assertEqual(error.exception.retry_after, 7)
            now[0] += 2
            with self.assertRaises(RateLimitError) as error:
                client.search("hello")
            self.assertEqual(error.exception.retry_after, 5)
            self.assertEqual(opener.call_count, 1)

    def test_cancelled_search_makes_no_request(self):
        cancel = threading.Event()
        cancel.set()
        with patch("oopz_tts.online._open_url") as opener:
            with self.assertRaises(Cancelled):
                MyinstantsClient().search("hello", cancel=cancel)
        opener.assert_not_called()

    def test_download_validates_audio_and_atomically_replaces_destination(self):
        destination = self.root / "sound.wav"
        destination.write_bytes(b"old")
        body = wav_bytes()
        response = FakeResponse(body, url="https://example.invalid/test.wav", headers={"Content-Type": "audio/wav", "Content-Length": str(len(body))})
        with patch("oopz_tts.online._open_url", return_value=response):
            result = download_audio(response.url, destination, threading.Event())
        self.assertEqual(result, destination)
        self.assertEqual(destination.read_bytes(), body)
        self.assertEqual(validate_audio_file(destination), ".wav")
        self.assertEqual(list(self.root.glob(".audio-*")), [])

    def test_download_rejects_html_and_keeps_existing_destination(self):
        destination = self.root / "sound.mp3"
        destination.write_bytes(b"old")
        response = FakeResponse(b"<html>not audio</html>", url="https://example.invalid/sound", headers={"Content-Type": "application/octet-stream"})
        with patch("oopz_tts.online._open_url", return_value=response):
            with self.assertRaises(ValueError):
                download_audio(response.url, destination, threading.Event())
        self.assertEqual(destination.read_bytes(), b"old")
        self.assertEqual(list(self.root.glob(".audio-*")), [])

    def test_download_checks_mp3_frames_and_variable_bitrate_after_id3_tag(self):
        # 44.1 kHz MPEG-1 Layer III, first 128 kb/s then 160 kb/s.
        frame = b"\xff\xfb\x90\x00" + bytes(413)
        second = b"\xff\xfb\xa0\x00" + bytes(518)
        tag = b"ID3\x03\x00\x00\x00\x00\x00\x02ab"
        url = "https://example.invalid/clip.mp3"
        destination = self.root / "clip"
        audio = tag + frame + second
        with patch("oopz_tts.online._open_url", return_value=FakeResponse(audio, url=url)):
            download_audio(url, destination)
        self.assertEqual(validate_audio_file(destination), ".mp3")
        for corrupt in (bytes(20) + frame[:4] + bytes(4), audio[:-1], frame[:16], tag + bytes(100)):
            with self.subTest(size=len(corrupt)):
                with patch("oopz_tts.online._open_url", return_value=FakeResponse(corrupt, url=url)):
                    with self.assertRaises(ValueError):
                        download_audio(url, destination)
                self.assertEqual(destination.read_bytes(), audio)

    def test_download_cancellation_cleans_partial_file(self):
        cancel = threading.Event()

        class CancellingResponse(FakeResponse):
            def read(self, size=-1):
                chunk = super().read(size)
                cancel.set()
                return chunk

        response = CancellingResponse(wav_bytes(), url="https://example.invalid/sound.wav")
        destination = self.root / "sound.wav"
        with patch("oopz_tts.online._open_url", return_value=response):
            with self.assertRaises(Cancelled):
                download_audio(response.url, destination, cancel)
        self.assertFalse(destination.exists())
        self.assertEqual(list(self.root.glob(".audio-*")), [])

    def test_download_size_limit_and_incomplete_body(self):
        destination = self.root / "sound.wav"
        response = FakeResponse(b"", url="https://example.invalid/sound.wav", headers={"Content-Length": str(51 * 1024 * 1024)})
        with patch("oopz_tts.online._open_url", return_value=response):
            with self.assertRaises(DownloadError):
                download_audio(response.url, destination, threading.Event())
        response = FakeResponse(wav_bytes(), url="https://example.invalid/sound.wav", headers={"Content-Length": "999"})
        with patch("oopz_tts.online._open_url", return_value=response):
            with self.assertRaises(DownloadError):
                download_audio(response.url, destination, threading.Event())
        self.assertFalse(destination.exists())
        self.assertEqual(list(self.root.glob(".audio-*")), [])

    def test_download_rejects_non_http_without_network_access(self):
        with patch("oopz_tts.online._open_url") as opener:
            with self.assertRaises(ValueError):
                download_audio("file:///C:/secret.wav", self.root / "sound.wav", threading.Event())
        opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
