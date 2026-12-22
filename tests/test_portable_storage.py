import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import wave

from oopz_tts.models import AppPaths
from oopz_tts.storage import Storage


def wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x00\x20" * 2400)
    return buffer.getvalue()


class PortableStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = AppPaths(self.temp / "原位置 A" / "data", portable=True)
        self.storage = Storage(self.paths)
        self.source = self.temp / "原音效.wav"
        self.source.write_bytes(wav_bytes())
        self.sound = self.storage.import_sound(self.source, "你好", "游戏")
        self.storage.save_settings({"sound_library_dir": str(self.paths.library), "sfx_db": -3})

    def read_state(self, root=None, name="state.json"):
        return json.loads(((root or self.paths.root) / name).read_text(encoding="utf-8"))

    def copy_profile(self):
        destination = self.temp / "迁移位置 B 空格" / "data"
        shutil.copytree(self.paths.root, destination)
        return AppPaths(destination, portable=True)

    def test_disk_is_relative_and_live_state_is_absolute(self):
        disk = self.read_state()
        self.assertEqual(disk["sounds"][0]["path"], "sounds/你好.wav")
        self.assertEqual(disk["settings"]["sound_library_dir"], "sounds")
        self.assertEqual(self.storage.sounds[0]["path"], str(self.paths.library / "你好.wav"))
        self.assertEqual(self.storage.settings["sound_library_dir"], str(self.paths.library))
        self.storage.save_settings({"sound_library_dir": "sounds"})
        self.assertEqual(self.storage.settings["sound_library_dir"], str(self.paths.library))

    def test_moved_profile_uses_new_files_even_while_old_directory_exists(self):
        moved = self.copy_profile()
        unrelated_cwd = self.temp / "不相关的工作目录"
        unrelated_cwd.mkdir()
        previous_cwd = Path.cwd()
        try:
            os.chdir(unrelated_cwd)
            reopened = Storage(moved)
        finally:
            os.chdir(previous_cwd)
        self.assertTrue(self.paths.library.is_dir())
        self.assertEqual(reopened.library_directory, moved.library)
        self.assertEqual(reopened.sounds[0]["path"], str(moved.library / "你好.wav"))
        self.assertEqual(Path(reopened.sounds[0]["path"]).read_bytes(), self.source.read_bytes())
        self.assertEqual(reopened.settings["sfx_db"], -3)

    def test_backup_recovery_after_move_hydrates_new_directory(self):
        self.storage.save_settings({"master_db": -2})
        moved = self.copy_profile()
        (moved.root / "state.json").write_text("broken", encoding="utf-8")
        reopened = Storage(moved)
        self.assertEqual(reopened.library_directory, moved.library)
        self.assertEqual(reopened.sounds[0]["path"], str(moved.library / "你好.wav"))
        self.assertEqual(self.read_state(moved.root)["sounds"][0]["path"], "sounds/你好.wav")
        self.assertTrue(list(moved.root.glob("state.json.corrupt-*")))

    def test_rename_and_import_survive_restart_and_another_move(self):
        self.storage.update_sound(self.sound["id"], "晚上好", "常用")
        self.assertTrue(self.storage.finish_library_migration())
        restarted = Storage(self.paths)
        added = restarted.import_sound(self.source, "新音效", "游戏")
        self.assertEqual(Path(added["path"]).parent, self.paths.library)
        moved = self.copy_profile()
        reopened = Storage(moved)
        self.assertEqual([sound["name"] for sound in reopened.sounds], ["晚上好", "新音效"])
        self.assertTrue(all(Path(sound["path"]).parent == moved.library for sound in reopened.sounds))
        self.assertTrue(all(Path(sound["path"]).read_bytes() == self.source.read_bytes() for sound in reopened.sounds))
        self.assertFalse((moved.library / "你好.wav").exists())

    def test_restart_recovers_rename_journal_with_relative_state(self):
        self.storage.update_sound(self.sound["id"], "改名后", "常用")
        self.assertTrue(self.storage.pending_library_cleanup)
        self.assertEqual(self.read_state()["sounds"][0]["path"], "sounds/改名后.wav")
        reopened = Storage(self.paths)
        self.assertFalse(reopened.pending_library_cleanup)
        self.assertEqual(reopened.sounds[0]["path"], str(self.paths.library / "改名后.wav"))
        self.assertFalse((self.paths.library / "你好.wav").exists())
        self.assertTrue((self.paths.library / "改名后.wav").is_file())

    def test_external_library_and_sound_paths_remain_absolute(self):
        external = self.temp / "外部音效库"
        external.mkdir()
        self.storage.save_settings({"sound_library_dir": str(external)})
        added = self.storage.import_sound(self.source, "外部音效")
        disk = self.read_state()
        self.assertEqual(disk["settings"]["sound_library_dir"], str(external))
        self.assertEqual(disk["sounds"][1]["path"], added["path"])
        moved = self.copy_profile()
        reopened = Storage(moved)
        self.assertEqual(reopened.library_directory, external)
        self.assertEqual(reopened.sounds[1]["path"], added["path"])
        self.assertEqual(reopened.sounds[0]["path"], str(moved.library / "你好.wav"))

    def test_escaping_relative_sound_and_library_paths_are_rejected(self):
        original = self.read_state()
        cases = [
            ("sound", "../outside.wav"),
            ("sound", "sounds/../../outside.wav"),
            ("library", "../outside"),
        ]
        if os.name == "nt":
            cases.extend((("sound", "C:outside.wav"), ("library", "\\outside")))
        invalid = self.temp / "invalid.json"
        for target, value in cases:
            with self.subTest(target=target, path=value):
                data = json.loads(json.dumps(original))
                if target == "sound":
                    data["sounds"][0]["path"] = value
                else:
                    data["settings"]["sound_library_dir"] = value
                invalid.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.storage._read(invalid)

    def test_regular_profile_keeps_absolute_storage_behavior(self):
        paths = AppPaths(self.temp / "普通配置")
        self.assertFalse(paths.portable)
        regular = Storage(paths)
        sound = regular.import_sound(self.source, "普通音效")
        regular.save_settings({"sound_library_dir": str(paths.library)})
        disk = self.read_state(paths.root)
        self.assertEqual(disk["sounds"][0]["path"], sound["path"])
        self.assertTrue(Path(disk["sounds"][0]["path"]).is_absolute())
        self.assertEqual(disk["settings"]["sound_library_dir"], str(paths.library))


if __name__ == "__main__":
    unittest.main()
