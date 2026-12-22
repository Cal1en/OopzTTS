from copy import deepcopy
import io
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from oopz_tts.models import AppPaths, Cancelled
from oopz_tts.storage import Storage


def binding(prefixes=(0x18,), trigger=0x4F):
    return {"prefixes": list(prefixes), "trigger": trigger}


class HotkeyStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = AppPaths(self.temp / "data", portable=True)
        self.storage = Storage(self.paths)
        output = io.BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\x00\x20" * 480)
        self.source = self.temp / "原音效.wav"
        self.source.write_bytes(output.getvalue())
        self.first = self.storage.import_sound(self.source, "第一", "游戏")
        self.second = self.storage.import_sound(self.source, "第二", "游戏")

    def update(self, sound, hotkey, *, name=None):
        self.storage.update_sound(sound["id"], name or sound["name"], sound["group"], hotkey=hotkey)

    def disk(self, root=None):
        return json.loads(((root or self.paths.root) / "state.json").read_text(encoding="utf-8"))

    def state_bytes(self):
        return (self.paths.root / "state.json").read_bytes()

    def test_binding_save_canonicalizes_and_clear_does_not_copy_files(self):
        with patch.object(self.storage, "_relocate_sounds", side_effect=AssertionError("unnecessary copy")):
            self.update(self.first, binding((0x19, 0x18)))
            self.assertEqual(self.storage.sounds[0]["hotkey"], binding((0x18, 0x19)))
            self.assertEqual(self.disk()["sounds"][0]["hotkey"], binding((0x18, 0x19)))
            self.update(self.first, None)
        self.assertIsNone(self.storage.sounds[0]["hotkey"])
        self.assertIsNone(Storage(self.paths).sounds[0]["hotkey"])

    def test_duplicate_prefix_order_rejected_without_partial_rename(self):
        self.update(self.first, binding((0x18, 0x19)))
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.update(self.second, binding((0x19, 0x18)), name="不应改名")
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.storage.sounds[1]["name"], "第二")
        self.assertTrue(Path(self.second["path"]).is_file())
        self.assertFalse((self.paths.library / "不应改名.wav").exists())
        self.assertFalse(self.storage.pending_library_cleanup)

    def test_more_specific_and_different_prefixes_may_share_trigger(self):
        self.update(self.first, binding())
        self.update(self.second, binding((0x18, 0x2A)))
        self.assertEqual(self.storage.sounds[1]["hotkey"], binding((0x18, 0x2A)))
        self.update(self.second, binding((0x19,)))
        self.assertEqual(self.storage.sounds[1]["hotkey"], binding((0x19,)))

    def test_pause_conflict_rejected_in_both_directions(self):
        self.update(self.first, binding())
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"hotkeys_pause": binding(), "hotkeys_enabled": False})
        self.assertEqual(self.state_bytes(), before)
        self.assertTrue(self.storage.settings["hotkeys_enabled"])
        self.update(self.first, None)
        self.storage.save_settings({"hotkeys_pause": binding()})
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.update(self.second, binding())
        self.assertEqual(self.state_bytes(), before)

    def test_stop_default_legacy_clear_and_restart(self):
        self.assertIsNone(self.storage.settings["hotkeys_stop"])
        state = self.disk()
        state["settings"].pop("hotkeys_stop")
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        legacy = Storage(self.paths)
        self.assertIsNone(legacy.settings["hotkeys_stop"])
        legacy.save_settings({"hotkeys_stop": binding((0x19, 0x18))})
        reopened = Storage(self.paths)
        self.assertEqual(reopened.settings["hotkeys_stop"], binding((0x18, 0x19)))
        reopened.save_settings({"hotkeys_stop": None})
        self.assertIsNone(Storage(self.paths).settings["hotkeys_stop"])

    def test_stop_sound_conflict_is_rejected_in_both_directions(self):
        self.update(self.first, binding())
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"hotkeys_stop": binding(), "hotkeys_enabled": False})
        self.assertEqual(self.state_bytes(), before)
        self.update(self.first, None)
        self.storage.save_settings({"hotkeys_stop": binding()})
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.update(self.second, binding(), name="不应改名")
        self.assertEqual(self.state_bytes(), before)
        self.assertFalse((self.paths.library / "不应改名.wav").exists())

    def test_stop_pause_conflict_is_atomic_in_both_directions(self):
        self.storage.save_settings({"hotkeys_pause": binding()})
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"hotkeys_stop": binding(), "master_db": -6})
        self.assertEqual(self.state_bytes(), before)
        self.storage.save_settings({"hotkeys_pause": None, "hotkeys_stop": binding()})
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"hotkeys_pause": binding(), "master_db": -6})
        self.assertEqual(self.state_bytes(), before)

    def test_malformed_stop_keeps_latest_sound_and_history(self):
        self.update(self.first, binding())
        self.storage.add_history("停止快捷键损坏后仍保留的新发言")
        state = self.disk()
        state["settings"]["hotkeys_stop"] = {"prefixes": [], "trigger": 0x4F}
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertEqual(reopened.history[0]["text"], "停止快捷键损坏后仍保留的新发言")
        self.assertEqual(reopened.sounds[0]["hotkey"], binding())
        self.assertIsNone(reopened.settings["hotkeys_stop"])
        self.assertEqual(len(reopened.sounds), 2)
        self.assertEqual(len(reopened.hotkey_issues), 1)
        self.assertFalse(list(self.paths.root.glob("state.json.corrupt-*")))

    def test_loaded_global_conflicts_keep_sound_then_pause_then_stop(self):
        original = self.disk()
        cases = (
            (binding(), binding(), 2, None),
            (binding(trigger=0x50), binding(trigger=0x50), 1, binding(trigger=0x50)),
        )
        for pause, stop, count, expected_pause in cases:
            with self.subTest(pause=pause):
                state = deepcopy(original)
                state["sounds"][0]["hotkey"] = binding()
                state["settings"].update(hotkeys_pause=pause, hotkeys_stop=stop)
                (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
                reopened = Storage(self.paths)
                self.assertEqual(reopened.sounds[0]["hotkey"], binding())
                self.assertEqual(reopened.settings["hotkeys_pause"], expected_pause)
                self.assertIsNone(reopened.settings["hotkeys_stop"])
                self.assertEqual(len(reopened.hotkey_issues), count)

    def test_invalid_stop_mutation_preserves_all_fields(self):
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"hotkeys_stop": "O + 1", "hotkeys_enabled": False})
        self.assertEqual(self.state_bytes(), before)
        self.assertTrue(self.storage.settings["hotkeys_enabled"])

    def test_rename_revalidates_stop_bound_during_copy(self):
        before = deepcopy(self.storage.sounds)
        original_hash = self.storage._hash_file
        assigned = False

        def concurrent_stop(path, cancel=None):
            nonlocal assigned
            value = original_hash(path, cancel)
            if not assigned and Path(path).name.startswith(".oopz-"):
                assigned = True
                self.storage.save_settings({"hotkeys_stop": binding()})
            return value

        with patch.object(self.storage, "_hash_file", side_effect=concurrent_stop), self.assertRaises(ValueError):
            self.update(self.first, binding(), name="并发停止改名")
        self.assertTrue(assigned)
        self.assertEqual(self.storage.sounds, before)
        self.assertEqual(self.storage.settings["hotkeys_stop"], binding())
        self.assertFalse((self.paths.library / "并发停止改名.wav").exists())

    def test_malformed_optional_bindings_do_not_restore_whole_backup(self):
        self.storage.add_history("应当保留的最新发言")
        state = self.disk()
        state["sounds"][0]["hotkey"] = {"prefixes": "O", "trigger": 0x4F}
        state["settings"]["hotkeys_pause"] = [0x18, 0x4F]
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertEqual(len(reopened.sounds), 2)
        self.assertEqual(reopened.history[0]["text"], "应当保留的最新发言")
        self.assertIsNone(reopened.sounds[0]["hotkey"])
        self.assertIsNone(reopened.settings["hotkeys_pause"])
        self.assertEqual(len(reopened.hotkey_issues), 2)
        self.assertFalse(list(self.paths.root.glob("state.json.corrupt-*")))

    def test_duplicate_loaded_bindings_keep_first_and_disable_pause(self):
        state = self.disk()
        state["sounds"][0]["hotkey"] = binding((0x19, 0x18))
        state["sounds"][1]["hotkey"] = binding((0x18, 0x19))
        state["settings"]["hotkeys_pause"] = binding((0x18, 0x19))
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertEqual(reopened.sounds[0]["hotkey"], binding((0x18, 0x19)))
        self.assertIsNone(reopened.sounds[1]["hotkey"])
        self.assertIsNone(reopened.settings["hotkeys_pause"])
        self.assertEqual(len(reopened.hotkey_issues), 2)

    def test_invalid_enable_switch_loads_paused_and_mutation_rejects_bad_values(self):
        before = self.state_bytes()
        with self.assertRaises(ValueError):
            self.storage.save_settings({"master_db": -6, "hotkeys_enabled": 1})
        self.assertEqual(self.state_bytes(), before)
        state = self.disk()
        state["settings"]["hotkeys_enabled"] = "false"
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertFalse(reopened.settings["hotkeys_enabled"])
        self.assertEqual(len(reopened.hotkey_issues), 1)

    def test_legacy_profiles_have_no_bindings_and_keep_other_data(self):
        state = self.disk()
        state["settings"].pop("hotkeys_enabled")
        state["settings"].pop("hotkeys_pause")
        (self.paths.root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        reopened = Storage(self.paths)
        self.assertTrue(reopened.settings["hotkeys_enabled"])
        self.assertIsNone(reopened.settings["hotkeys_pause"])
        self.assertEqual(reopened.sounds, self.storage.sounds)
        self.assertEqual(reopened.favorites, self.storage.favorites)

    def test_binding_and_rename_commit_together_and_legacy_edit_preserves_binding(self):
        self.update(self.first, binding(), name="重命名")
        current = self.storage.sounds[0]
        self.assertEqual(current["hotkey"], binding())
        self.assertEqual(Path(current["path"]).name, "重命名.wav")
        self.assertTrue(self.storage.finish_library_migration())
        self.storage.update_sound(current["id"], "第二次改名", "常用")
        self.assertTrue(self.storage.finish_library_migration())
        reopened = Storage(self.paths)
        self.assertEqual(reopened.sounds[0]["hotkey"], binding())
        self.assertEqual(reopened.sounds[0]["name"], "第二次改名")

    def test_rename_commit_failure_rolls_back_binding_name_group_and_file(self):
        self.update(self.first, binding())
        before = deepcopy(self.storage.sounds)
        before_disk = self.state_bytes()
        with patch.object(self.storage, "_commit", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.storage.update_sound(self.first["id"], "不应存在", "新分组", hotkey=binding(trigger=0x50))
        self.assertEqual(self.storage.sounds, before)
        self.assertEqual(self.state_bytes(), before_disk)
        self.assertTrue(Path(self.first["path"]).is_file())
        self.assertFalse((self.paths.library / "不应存在.wav").exists())
        self.assertFalse(self.storage.pending_library_cleanup)

    def test_binding_only_commit_failure_keeps_live_and_disk_values(self):
        before = deepcopy(self.storage.sounds)
        before_disk = self.state_bytes()
        with patch.object(self.storage, "_persist", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.update(self.first, binding())
        self.assertEqual(self.storage.sounds, before)
        self.assertEqual(self.state_bytes(), before_disk)

    def test_canceled_edit_changes_no_fields(self):
        cancel = threading.Event()
        cancel.set()
        before = self.state_bytes()
        for name in ("第一", "新名称"):
            with self.subTest(name=name), self.assertRaises(Cancelled):
                self.storage.update_sound(self.first["id"], name, "新分组", cancel, hotkey=binding())
        self.assertEqual(self.state_bytes(), before)

    def test_rename_revalidates_against_pause_created_during_copy(self):
        before = deepcopy(self.storage.sounds)
        original_hash = self.storage._hash_file
        assigned = False

        def concurrent_pause(path, cancel=None):
            nonlocal assigned
            value = original_hash(path, cancel)
            if not assigned and Path(path).name.startswith(".oopz-"):
                assigned = True
                self.storage.save_settings({"hotkeys_pause": binding()})
            return value

        with patch.object(self.storage, "_hash_file", side_effect=concurrent_pause), self.assertRaises(ValueError):
            self.update(self.first, binding(), name="并发改名")
        self.assertTrue(assigned)
        self.assertEqual(self.storage.sounds, before)
        self.assertEqual(self.storage.settings["hotkeys_pause"], binding())
        self.assertFalse((self.paths.library / "并发改名.wav").exists())

    def test_reorder_delete_migration_and_portable_backup_preserve_other_bindings(self):
        self.update(self.first, binding())
        self.update(self.second, binding(trigger=0x50))
        self.storage.save_settings({"hotkeys_pause": binding(trigger=0x52), "hotkeys_stop": binding(trigger=0x51), "hotkeys_enabled": False})
        self.storage.reorder_sounds([self.second["id"], self.first["id"]])
        target = self.paths.root / "新音效库"
        self.storage.migrate_library(target, threading.Event())
        self.assertTrue(self.storage.finish_library_migration())
        self.storage.save_settings({"rate": 1})
        moved = self.temp / "迁移 后的位置" / "data"
        shutil.copytree(self.paths.root, moved)
        (moved / "state.json").write_text("broken", encoding="utf-8")
        reopened = Storage(AppPaths(moved, portable=True))
        self.assertEqual([s["id"] for s in reopened.sounds], [self.second["id"], self.first["id"]])
        self.assertEqual(reopened.sounds[0]["hotkey"], binding(trigger=0x50))
        self.assertEqual(reopened.sounds[1]["hotkey"], binding())
        self.assertFalse(reopened.settings["hotkeys_enabled"])
        self.assertEqual(reopened.settings["hotkeys_pause"], binding(trigger=0x52))
        self.assertEqual(reopened.settings["hotkeys_stop"], binding(trigger=0x51))
        self.assertTrue(all(Path(s["path"]).is_relative_to(moved) for s in reopened.sounds))
        reopened.delete_sound(self.second["id"])
        self.assertEqual(reopened.sounds[0]["hotkey"], binding())


if __name__ == "__main__":
    unittest.main()
