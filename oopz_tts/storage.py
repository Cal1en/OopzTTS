from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from uuid import uuid4

from .models import AppPaths, Cancelled, DEFAULT_SETTINGS, ONLINE_TIMEOUTS
from .filenames import allocate_filename, match_filename
from .online import validate_audio_file
from .hotkeys import normalize_hotkey, hotkey_identity


DEFAULT_FAVORITES = ("你好", "晚安", "谢谢", "等我一下", "我这边不方便开麦", "我先撤了", "拜拜")
KEEP_HOTKEY = object()
GLOBAL_HOTKEYS = (("hotkeys_pause", "暂停／恢复"), ("hotkeys_stop", "停止全部"))


class LibraryUnavailableError(RuntimeError):
    pass


class LibraryMigrationError(RuntimeError):
    pass


class Storage:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        paths.create()
        self._path = paths.root / "state.json"
        self._backup = paths.root / "state.json.bak"
        self._lock = threading.RLock()
        self._library_lock = threading.RLock()
        self._migration_path = paths.root / "library-migration.json"
        self.library_notice = ""
        self._hotkey_issues: list[str] = []
        self._data = self._load()
        self._recover_library_migration()

    @staticmethod
    def _default_state() -> dict:
        return {
            "version": 1,
            "settings": deepcopy(DEFAULT_SETTINGS),
            "favorites": [{"id": uuid4().hex, "text": text} for text in DEFAULT_FAVORITES],
            "history": [],
            "sounds": [],
        }

    def _read(self, path: Path) -> dict:
        def reject_constant(value):
            raise ValueError(f"配置包含无效数值 {value}。")

        with path.open("r", encoding="utf-8") as stream:
            data = json.load(stream, parse_constant=reject_constant)
        if not isinstance(data, dict):
            raise ValueError("配置不是对象。")
        expected = {"settings": dict, "favorites": list, "history": list, "sounds": list}
        if any(key in data and not isinstance(data[key], kind) for key, kind in expected.items()):
            raise ValueError("配置字段类型无效。")
        result = self._default_state()
        result["settings"].update(data.get("settings", {}))
        issues = []
        if not isinstance(result["settings"].get("hotkeys_enabled"), bool):
            result["settings"]["hotkeys_enabled"] = False
            issues.append("全局快捷键开关无效，已暂停快捷键。")
        for key, label in GLOBAL_HOTKEYS:
            try:
                result["settings"][key] = normalize_hotkey(result["settings"].get(key))
            except (TypeError, ValueError):
                result["settings"][key] = None
                issues.append(f"{label}快捷键无效，已禁用该绑定。")
        self._validate_settings(result["settings"])
        for name, fields in (
            ("favorites", ("id", "text")),
            ("history", ("id", "text", "created")),
            ("sounds", ("id", "name", "group", "path", "source_url")),
        ):
            if name not in data:
                continue
            entries = data[name]
            if any(
                not isinstance(item, dict)
                or any(not isinstance(item.get(field), str) for field in fields)
                or not item["id"]
                for item in entries
            ):
                raise ValueError("配置条目信息无效。")
            if len({item["id"] for item in entries}) != len(entries):
                raise ValueError("配置条目标识重复。")
            if name == "sounds" and any(
                ("managed_file" in item and not self._valid_basename(item["managed_file"]))
                or ("content_sha256" in item and not re.fullmatch(r"[0-9a-f]{64}", str(item["content_sha256"])))
                for item in entries
            ):
                raise ValueError("音效文件信息无效。")
            result[name] = entries
        result["history"] = result["history"][:100]
        self._sanitize_loaded_hotkeys(result, issues)
        result = self._hydrate_portable_paths(result) if self.paths.portable else result
        self._hotkey_issues = issues
        return result

    @staticmethod
    def _sanitize_loaded_hotkeys(data: dict, issues: list[str]) -> None:
        """A damaged optional binding must not make the sound library fall back."""
        used = {}
        for sound in data["sounds"]:
            if "hotkey" not in sound:
                continue
            try:
                binding = normalize_hotkey(sound["hotkey"])
                if binding is not None:
                    identity = hotkey_identity(binding)
                    if identity in used:
                        raise ValueError("duplicate")
                    used[identity] = sound["id"]
                sound["hotkey"] = binding
            except (TypeError, ValueError):
                sound["hotkey"] = None
                issues.append(f"音效「{sound['name']}」的快捷键无效或重复，已禁用该绑定。")
        for key, label in GLOBAL_HOTKEYS:
            binding = data["settings"].get(key)
            if binding is None:
                continue
            identity = hotkey_identity(binding)
            if identity in used:
                data["settings"][key] = None
                issues.append(f"{label}快捷键与已有绑定重复，已禁用该绑定。")
            else:
                used[identity] = key

    @staticmethod
    def _validate_hotkey_assignments(data: dict) -> None:
        """Normalize a candidate copy and reject exact duplicates before commit."""
        used = {}
        for sound in data["sounds"]:
            if "hotkey" not in sound:
                continue
            binding = normalize_hotkey(sound["hotkey"])
            sound["hotkey"] = binding
            if binding is not None:
                identity = hotkey_identity(binding)
                if identity in used:
                    raise ValueError(f"快捷键已用于{used[identity]}，请更换组合。")
                used[identity] = f"音效「{sound['name']}」"
        for key, label in GLOBAL_HOTKEYS:
            binding = normalize_hotkey(data["settings"].get(key))
            data["settings"][key] = binding
            if binding is not None:
                identity = hotkey_identity(binding)
                if identity in used:
                    raise ValueError(f"{label}快捷键已用于{used[identity]}，请更换组合。")
                used[identity] = f"{label}快捷键"

    @property
    def hotkey_issues(self) -> list[str]:
        with self._lock:
            return list(self._hotkey_issues)

    def _portable_absolute_path(self, value: str) -> str:
        if not value:
            return value
        path = Path(value).expanduser()
        if path.is_absolute():
            return str(path)
        # Drive-relative paths such as C:clip.wav must never depend on the
        # process' current directory, nor may a portable path escape its data.
        if path.drive or path.root:
            raise ValueError("便携数据中的相对路径无效。")
        root = self.paths.root.resolve()
        absolute = (root / path).resolve()
        if not absolute.is_relative_to(root):
            raise ValueError("便携数据中的相对路径超出数据目录。")
        return str(absolute)

    def _hydrate_portable_paths(self, data: dict) -> dict:
        hydrated = deepcopy(data)
        settings = hydrated["settings"]
        settings["sound_library_dir"] = self._portable_absolute_path(settings.get("sound_library_dir", ""))
        for sound in hydrated["sounds"]:
            sound["path"] = self._portable_absolute_path(sound["path"])
        return hydrated

    def _serialize_portable_paths(self, data: dict) -> dict:
        serialized = deepcopy(data)
        root = self.paths.root.resolve()

        def relative(value):
            if not value:
                return value
            absolute = Path(self._portable_absolute_path(value)).resolve()
            return absolute.relative_to(root).as_posix() if absolute.is_relative_to(root) else str(absolute)

        settings = serialized["settings"]
        settings["sound_library_dir"] = relative(settings.get("sound_library_dir", ""))
        for sound in serialized["sounds"]:
            sound["path"] = relative(sound["path"])
        return serialized

    @staticmethod
    def _validate_settings(settings: dict) -> None:
        for key, default in DEFAULT_SETTINGS.items():
            value = settings.get(key, default)
            if isinstance(default, bool):
                valid = isinstance(value, bool)
            elif isinstance(default, str):
                valid = isinstance(value, str)
            elif key in ("master_db", "voice_db", "sfx_db"):
                valid = (
                    not isinstance(value, bool)
                    and isinstance(value, (int, float))
                    and math.isfinite(value)
                    and (value == -61 or -60 <= value <= 0)
                )
            elif key == "rate":
                valid = isinstance(value, int) and not isinstance(value, bool)
            elif key == "online_timeout":
                valid = isinstance(value, int) and value in ONLINE_TIMEOUTS
            elif key == "calibration":
                valid = value is None or isinstance(value, dict)
            elif key in ("hotkeys_pause", "hotkeys_stop"):
                normalize_hotkey(value)
                valid = True
            else:
                valid = True
            if not valid:
                raise ValueError(f"设置 {key} 的值无效。")

    def _preserve_corrupt(self, path: Path) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        destination = path.with_name(f"{path.name}.corrupt-{stamp}-{uuid4().hex[:8]}")
        shutil.copy2(path, destination)

    def _load(self) -> dict:
        if self._path.exists():
            try:
                return self._read(self._path)
            except (OSError, UnicodeError, ValueError):
                self._preserve_corrupt(self._path)
        data = self._default_state()
        if self._backup.exists():
            try:
                data = self._read(self._backup)
            except (OSError, UnicodeError, ValueError):
                self._preserve_corrupt(self._backup)
        self._persist(data, preserve_previous=False)
        return data

    def _persist(self, data: dict, *, preserve_previous: bool = True) -> None:
        temporary = None
        backup_temporary = None
        serialized = self._serialize_portable_paths(data) if self.paths.portable else data
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".state-", suffix=".tmp", dir=self.paths.root, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(serialized, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            if preserve_previous and self._path.exists():
                with tempfile.NamedTemporaryFile(prefix=".backup-", suffix=".tmp", dir=self.paths.root, delete=False) as stream:
                    backup_temporary = Path(stream.name)
                shutil.copy2(self._path, backup_temporary)
                os.replace(backup_temporary, self._backup)
                backup_temporary = None
            os.replace(temporary, self._path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if backup_temporary is not None:
                backup_temporary.unlink(missing_ok=True)

    def _commit(self, data: dict) -> None:
        if self.paths.portable:
            data = self._hydrate_portable_paths(data)
        self._persist(data)
        self._data = data
        self._hotkey_issues = []

    @property
    def settings(self) -> dict:
        with self._lock:
            return deepcopy(self._data["settings"])

    @property
    def library_directory(self) -> Path:
        with self._lock:
            configured = self._data["settings"].get("sound_library_dir", "")
        if configured and self.paths.portable:
            configured = self._portable_absolute_path(configured)
        return Path(configured).expanduser().resolve() if configured else self.paths.library.resolve()

    @staticmethod
    def _valid_basename(name) -> bool:
        return isinstance(name, str) and bool(name) and Path(name).name == name and not any(c in name for c in "\\/:") and name not in (".", "..")

    @staticmethod
    def _owns_sound(sound: dict, path: Path, directory: Path) -> bool:
        if path.parent.resolve() != directory.resolve() or path.suffix.lower() not in (".mp3", ".wav"):
            return False
        managed = sound.get("managed_file")
        actual = path.name if managed is not None else path.stem
        expected = managed if managed is not None else sound["id"]
        return os.path.normcase(actual) == os.path.normcase(expected)

    @property
    def needs_filename_update(self) -> bool:
        directory = self.library_directory
        for sound in self.sounds:
            path = Path(sound["path"])
            if ("managed_file" not in sound and path.stem == sound["id"]
                    and self._owns_sound(sound, path, directory)):
                return True
        return False

    def ensure_library_available(self) -> Path:
        directory = self.library_directory
        try:
            if not directory.is_dir():
                raise OSError("目录不存在或磁盘未连接")
            with tempfile.NamedTemporaryFile(prefix=".oopz-write-", dir=directory):
                pass
        except OSError as error:
            raise LibraryUnavailableError(f"音效库目录不可用，请在设置中重新选择位置。{error}") from error
        return directory

    @property
    def pending_library_cleanup(self) -> bool:
        return self._migration_path.exists()

    @staticmethod
    def _hash_file(path: Path, cancel: threading.Event | None = None) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                digest.update(chunk)
        return digest.hexdigest()

    def _write_migration(self, journal: dict) -> None:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".migration-", dir=self.paths.root, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(journal, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._migration_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _read_migration(self) -> dict:
        journal = json.loads(self._migration_path.read_text(encoding="utf-8"))
        if journal["version"] not in (1, 2):
            raise ValueError("迁移记录版本无效")
        source = Path(journal["source_directory"])
        target = Path(journal["target_directory"])
        token = journal["token"]
        if not source.is_absolute() or not target.is_absolute() or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("迁移记录无效")
        for item in journal["entries"]:
            original, destination = Path(item["source"]), Path(item["target"])
            identifier = item["id"]
            if (not original.is_absolute() or destination.parent != target
                    or not self._valid_basename(destination.name)
                    or (journal["version"] == 1 and destination.name != identifier + destination.suffix)
                    or destination.suffix not in (".mp3", ".wav")
                    or len(item["sha256"]) != 64 or not isinstance(item["created"], bool)
                    or not isinstance(item.get("published", False), bool)
                    or not isinstance(item.get("case_only", False), bool)
                    or not isinstance(item.get("owned_source", False), bool)):
                raise ValueError("迁移文件记录无效")
            if journal["version"] == 2 and item.get("owned_source") and original.parent not in (source, target):
                raise ValueError("迁移源文件位置无效")
        return journal

    def _migration_committed(self, journal: dict) -> bool:
        if self.library_directory != Path(journal["target_directory"]):
            return False
        indexed = {item["id"]: item["path"] for item in self.sounds}
        return all(indexed.get(item["id"]) in (None, item["target"]) for item in journal["entries"])

    @staticmethod
    def _migration_temp(journal: dict, item: dict) -> Path:
        return Path(journal["target_directory"]) / f".oopz-{journal['token']}-{Path(item['target']).name}.copy"

    def _rollback_library_migration(self, journal: dict) -> None:
        for item in journal["entries"]:
            destination = Path(item["target"])
            self._migration_temp(journal, item).unlink(missing_ok=True)
            if item.get("case_only", False) and destination.is_file() and self._hash_file(destination) == item["sha256"]:
                os.rename(destination, item["source"])
            elif item.get("published", False) and destination.is_file() and self._hash_file(destination) == item["sha256"]:
                destination.unlink()
        self._migration_path.unlink(missing_ok=True)

    def _recover_library_migration(self) -> None:
        if not self.pending_library_cleanup:
            return
        try:
            journal = self._read_migration()
            if self._migration_committed(journal):
                self.finish_library_migration()
            else:
                self._rollback_library_migration(journal)
                self.library_notice = "上次音效库迁移未完成，已恢复原位置；目标目录已有副本可在再次迁移时复用。"
        except (OSError, ValueError, KeyError, TypeError, LibraryMigrationError) as error:
            self.library_notice = f"音效库迁移恢复尚未完成，可重新连接磁盘后重试。{error}"

    def migrate_library(self, target: Path, cancel: threading.Event, progress=None) -> Path:
        with self._library_lock:
            return self._relocate_sounds(Path(target), cancel, progress)

    def _relocate_sounds(self, target: Path, cancel: threading.Event, progress=None, update=None) -> Path:
        if self.pending_library_cleanup:
            raise LibraryMigrationError("请等待播放队列结束并完成上次迁移的清理。")
        target = target.expanduser().resolve()
        source_directory = self.library_directory
        cache = self.paths.cache.resolve()
        if target == cache or target.is_relative_to(cache):
            raise LibraryMigrationError("请选择独立的音效文件夹，避免与临时缓存重叠。")
        try:
            target.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix=".oopz-write-", dir=target):
                pass
        except OSError as error:
            raise LibraryUnavailableError(f"所选文件夹无法写入。{error}") from error
        reserved = {path.name.casefold() for path in target.iterdir()}
        entries = []
        needed = 0
        for sound in self.sounds:
            if cancel.is_set():
                raise Cancelled()
            display_name = update[1] if update and sound["id"] == update[0] else sound["name"]
            original = Path(sound["path"]).expanduser().resolve()
            suffix = original.suffix.lower()
            if suffix not in (".mp3", ".wav"):
                raise LibraryMigrationError(f"音效格式无效：{sound['name']}")
            owned = self._owns_sound(sound, original, source_directory)
            source_exists = original.is_file()
            moved = False
            if not source_exists:
                # A moved managed folder may be relinked only to its recorded
                # basename/content. A normal import never adopts a foreign file.
                relink = target / sound.get("managed_file", original.name)
                if not relink.is_file():
                    raise LibraryMigrationError(f"找不到音效文件：{sound['name']}，请重新连接原磁盘。")
                validate_audio_file(relink)
                digest = self._hash_file(relink, cancel)
                expected = sound.get("content_sha256")
                if expected is not None and digest != expected:
                    raise LibraryMigrationError(f"重新定位的音效内容不一致：{sound['name']}")
                if expected is None and original.stem != sound["id"]:
                    raise LibraryMigrationError(f"无法确认音效文件归属：{sound['name']}，请重新导入。")
                original, owned, moved = relink, True, True
            else:
                validate_audio_file(original)
                digest = self._hash_file(original, cancel)
            matched = match_filename(display_name, suffix, original.name)
            unchanged = ("managed_file" in sound and display_name == sound["name"]
                         and owned and original.parent.resolve() == target)
            keep = owned and original.parent.resolve() == target and matched is not None
            if unchanged:
                filename = original.name
            elif keep:
                # Preserve a previous collision suffix to keep repeat runs stable.
                filename = matched
                if os.name != "nt" and filename != original.name:
                    filename = allocate_filename(display_name, suffix, reserved)
            elif moved and "managed_file" in sound:
                filename = original.name
            else:
                filename = allocate_filename(display_name, suffix, reserved)
            reserved.add(filename.casefold())
            destination = target / filename
            same_file = original == destination
            case_only = os.name == "nt" and same_file and original.name != destination.name
            created = not same_file
            if created:
                needed += original.stat().st_size
            entries.append({
                "id": sound["id"], "name": display_name, "source": str(original), "target": str(destination),
                "sha256": digest, "created": created, "published": False, "case_only": case_only,
                "owned_source": owned, "remove_source": owned and not same_file,
            })
        if shutil.disk_usage(target).free < needed:
            raise LibraryMigrationError("目标磁盘空间不足，无法迁移全部音效。")
        journal = {"version": 2, "token": uuid4().hex, "source_directory": str(source_directory), "target_directory": str(target), "entries": entries}
        changed_paths = any(item["source"] != item["target"] for item in entries)
        if changed_paths:
            self._write_migration(journal)
        try:
            for index, item in enumerate(entries, 1):
                if cancel.is_set():
                    raise Cancelled()
                if item["case_only"]:
                    os.rename(item["source"], item["target"])
                elif item["created"]:
                    temporary = self._migration_temp(journal, item)
                    with Path(item["source"]).open("rb") as incoming, temporary.open("xb") as outgoing:
                        while chunk := incoming.read(1024 * 1024):
                            if cancel.is_set():
                                raise Cancelled()
                            outgoing.write(chunk)
                        outgoing.flush()
                        os.fsync(outgoing.fileno())
                    if self._hash_file(temporary, cancel) != item["sha256"]:
                        raise LibraryMigrationError("复制校验失败，请重新尝试。")
                    if os.name == "nt":
                        os.rename(temporary, item["target"])
                    else:
                        os.link(temporary, item["target"])
                        temporary.unlink()
                    item["published"] = True
                    self._write_migration(journal)
                if progress:
                    progress(index, len(entries), item["name"])
            if cancel.is_set():
                raise Cancelled()
            with self._lock:
                data = deepcopy(self._data)
                mapping = {item["id"]: item for item in entries}
                for sound in data["sounds"]:
                    entry = mapping[sound["id"]]
                    sound.update(path=entry["target"], managed_file=Path(entry["target"]).name, content_sha256=entry["sha256"])
                    if update and sound["id"] == update[0]:
                        sound.update(name=update[1], group=update[2])
                        if len(update) > 3:
                            sound["hotkey"] = deepcopy(update[3])
                data["settings"]["sound_library_dir"] = str(target)
                if update and len(update) > 3:
                    self._validate_hotkey_assignments(data)
                if cancel.is_set():
                    raise Cancelled()
                self._commit(data)
            self.library_notice = "音效文件已更新，旧副本将在播放队列空闲后清理。" if changed_paths else "音效库位置已更新。"
            return target
        except BaseException:
            durable = self._read(self._path)
            with self._lock:
                self._data = durable
            if changed_paths and not self._migration_committed(journal):
                self._rollback_library_migration(journal)
            raise

    def finish_library_migration(self) -> bool:
        with self._library_lock:
            if not self.pending_library_cleanup:
                return True
            try:
                journal = self._read_migration()
                if not self._migration_committed(journal):
                    self._rollback_library_migration(journal)
                    return True
                # Advance the backup before deleting a byte from the old library.
                with self._lock:
                    self._persist(self._data)
                indexed = {item["id"]: item["path"] for item in self.sounds}
                active_paths = {Path(path).resolve() for path in indexed.values()}
                for item in journal["entries"]:
                    destination = Path(item["target"])
                    if item["id"] in indexed and (not destination.is_file() or self._hash_file(destination) != item["sha256"]):
                        raise LibraryMigrationError("新位置中的音效暂不可用，旧副本等待清理。")
                source_directory = Path(journal["source_directory"])
                for item in journal["entries"]:
                    original = Path(item["source"])
                    owned = item.get("owned_source", False) if journal["version"] == 2 else (
                        original.parent.resolve() == source_directory.resolve() and original.stem == item["id"]
                    )
                    if (item.get("remove_source", False) and owned
                            and original.suffix.lower() in (".mp3", ".wav")
                            and original.resolve() not in active_paths):
                        if not original.parent.is_dir():
                            raise LibraryMigrationError("原音效磁盘未连接，旧副本将在下次启动时清理。")
                        if original.is_file() and self._hash_file(original) == item["sha256"]:
                            original.unlink()
                    self._migration_temp(journal, item).unlink(missing_ok=True)
                self._migration_path.unlink()
                self.library_notice = "音效库迁移完成。"
                return True
            except (OSError, ValueError, KeyError, TypeError, LibraryMigrationError) as error:
                self.library_notice = f"音效库位置已保存，旧副本清理等待重试。{error}"
                return False

    @property
    def favorites(self) -> list[dict]:
        with self._lock:
            return deepcopy(self._data["favorites"])

    @property
    def history(self) -> list[dict]:
        with self._lock:
            return deepcopy(self._data["history"])

    @property
    def sounds(self) -> list[dict]:
        with self._lock:
            return deepcopy(self._data["sounds"])

    def save_settings(self, patch: dict) -> None:
        if not isinstance(patch, dict):
            raise TypeError("设置应为字典。")
        with self._lock:
            data = deepcopy(self._data)
            data["settings"].update(deepcopy(patch))
            if any(key in patch for key, _ in GLOBAL_HOTKEYS):
                for key, _ in GLOBAL_HOTKEYS:
                    data["settings"][key] = normalize_hotkey(data["settings"].get(key))
                self._validate_hotkey_assignments(data)
            self._validate_settings(data["settings"])
            self._commit(data)

    @staticmethod
    def _text(text: str) -> str:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("内容不能为空。")
        return text.strip()

    @staticmethod
    def _index(items: list[dict], identifier: str) -> int:
        for index, item in enumerate(items):
            if item["id"] == identifier:
                return index
        raise KeyError("条目不存在，可能已被删除。")

    def add_favorite(self, text: str) -> dict:
        text = self._text(text)
        with self._lock:
            for item in self._data["favorites"]:
                if item["text"] == text:
                    return deepcopy(item)
            item = {"id": uuid4().hex, "text": text}
            data = deepcopy(self._data)
            data["favorites"].append(item)
            self._commit(data)
            return deepcopy(item)

    def update_favorite(self, identifier: str, text: str) -> None:
        text = self._text(text)
        with self._lock:
            data = deepcopy(self._data)
            data["favorites"][self._index(data["favorites"], identifier)]["text"] = text
            self._commit(data)

    def delete_favorite(self, identifier: str) -> None:
        self._delete_entry("favorites", identifier)

    def _delete_entry(self, collection: str, identifier: str) -> dict:
        with self._lock:
            data = deepcopy(self._data)
            item = data[collection].pop(self._index(data[collection], identifier))
            self._commit(data)
            return item

    def _move_entry(self, collection: str, identifier: str, delta: int) -> None:
        if not isinstance(delta, int):
            raise TypeError("移动距离必须为整数。")
        with self._lock:
            data = deepcopy(self._data)
            items = data[collection]
            index = self._index(items, identifier)
            target = max(0, min(len(items) - 1, index + delta))
            if index != target:
                items.insert(target, items.pop(index))
                self._commit(data)

    def move_favorite(self, identifier: str, delta: int) -> None:
        self._move_entry("favorites", identifier, delta)

    def add_history(self, text: str) -> dict:
        item = {"id": uuid4().hex, "text": self._text(text), "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with self._lock:
            data = deepcopy(self._data)
            data["history"] = [item, *data["history"]][:100]
            self._commit(data)
        return deepcopy(item)

    def clear_history(self) -> None:
        with self._lock:
            data = deepcopy(self._data)
            data["history"] = []
            self._commit(data)

    def import_sound(self, path: Path, name: str = "", group: str = "", source_url: str = "") -> dict:
        with self._library_lock:
            return self._import_sound(path, name, group, source_url)

    def _import_sound(self, path: Path, name: str, group: str, source_url: str) -> dict:
        source = Path(path).expanduser().resolve(strict=True)
        suffix = validate_audio_file(source)
        identifier = uuid4().hex
        directory = self.ensure_library_available()
        display_name = name.strip() or source.stem
        reserved = {path.name.casefold() for path in directory.iterdir()}
        destination = directory / allocate_filename(display_name, suffix, reserved)
        temporary = directory / f".{identifier}.import"
        published = False
        try:
            shutil.copyfile(source, temporary)
            validate_audio_file(temporary)
            if os.name == "nt":
                os.rename(temporary, destination)
            else:
                os.link(temporary, destination)
                temporary.unlink()
            published = True
            item = {
                "id": identifier,
                "name": display_name,
                "group": group.strip() or "未分组",
                "path": str(destination.resolve()),
                "source_url": source_url.strip(),
                "managed_file": destination.name,
                "content_sha256": self._hash_file(destination),
            }
            with self._lock:
                data = deepcopy(self._data)
                data["sounds"].append(item)
                self._commit(data)
            return deepcopy(item)
        except BaseException:
            if published:
                destination.unlink(missing_ok=True)
            raise
        finally:
            temporary.unlink(missing_ok=True)

    def update_sound(self, identifier: str, name: str, group: str, cancel: threading.Event | None = None, *, hotkey=KEEP_HOTKEY) -> None:
        name = self._text(name)
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        group = group.strip() or "未分组"
        with self._lock:
            current = self._data["sounds"][self._index(self._data["sounds"], identifier)]
            binding = normalize_hotkey(hotkey) if hotkey is not KEEP_HOTKEY else KEEP_HOTKEY
            candidate = deepcopy(self._data)
            updated = candidate["sounds"][self._index(candidate["sounds"], identifier)]
            updated.update(name=name, group=group)
            if binding is not KEEP_HOTKEY:
                updated["hotkey"] = binding
                self._validate_hotkey_assignments(candidate)
            if current["name"] == name:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                self._commit(candidate)
                return
        with self._library_lock:
            update = (identifier, name, group) if binding is KEEP_HOTKEY else (identifier, name, group, binding)
            self._relocate_sounds(self.library_directory, cancel or threading.Event(), update=update)

    def delete_sound(self, identifier: str) -> None:
        with self._library_lock:
            self._delete_sound(identifier)

    def _delete_sound(self, identifier: str) -> None:
        with self._lock:
            previous = self._data
            item = self._delete_entry("sounds", identifier)
            path = Path(item["path"])
            try:
                if (
                    path.parent.resolve() == self.library_directory
                    and path.suffix.lower() in (".mp3", ".wav")
                    and self._owns_sound(item, path, self.library_directory)
                ):
                    path.unlink(missing_ok=True)
            except OSError:
                # Keep the item available for retry if Windows holds the file.
                try:
                    self._persist(previous, preserve_previous=False)
                except OSError:
                    # A full disk still has the previous index from this commit.
                    os.replace(self._backup, self._path)
                self._data = previous
                raise

    def move_sound(self, identifier: str, delta: int) -> None:
        self._move_entry("sounds", identifier, delta)

    def reorder_sounds(self, identifiers: list[str]) -> None:
        """Reorder the visible sounds while preserving all other slots."""
        if not isinstance(identifiers, list):
            raise TypeError("音效顺序应为标识列表。")
        identifiers = list(identifiers)
        if any(not isinstance(identifier, str) or not identifier for identifier in identifiers):
            raise ValueError("音效标识无效。")
        selected = set(identifiers)
        if len(selected) != len(identifiers):
            raise ValueError("音效顺序包含重复标识。")
        with self._lock:
            data = deepcopy(self._data)
            sounds = data["sounds"]
            by_identifier = {sound["id"]: sound for sound in sounds}
            if not selected.issubset(by_identifier):
                raise KeyError("音效已被删除，请刷新音效库后重试。")
            ordered = iter(by_identifier[identifier] for identifier in identifiers)
            data["sounds"] = [
                next(ordered) if sound["id"] in selected else sound
                for sound in sounds
            ]
            if data["sounds"] != self._data["sounds"]:
                self._commit(data)
