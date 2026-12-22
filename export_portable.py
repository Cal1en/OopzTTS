"""Create a verified portable snapshot without changing the source profile.

This is a stdlib-only build helper. It deliberately never imports Storage:
loading the live profile through Storage could recover a migration journal.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import wave


_CHUNK = 1024 * 1024
_CACHE_SOURCE = re.compile(r"source_[0-9a-f]{64}\.(?:audio|mp3|wav|json)\Z")
_CACHE_PREPARED = re.compile(r"prepared_[0-9a-f]{64}\.wav\Z")
_PACKAGE_IGNORED = {"log", "logs", "__pycache__", ".git", ".venv", "data"}
_TEMP_SUFFIXES = (".part", ".tmp", ".lock", ".pyc", ".pyo")


class ExportError(RuntimeError):
    pass


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            result.update(chunk)
    return result.hexdigest()


def regular_files(root: Path, *, package: bool = False, temporary: bool = False):
    """Do not follow junctions/symlinks out of a snapshot source."""
    for current, directories, filenames in os.walk(root, followlinks=False):
        current = Path(current)
        kept = []
        for name in sorted(directories, key=str.casefold):
            path = current / name
            info = path.lstat()
            if path.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                raise ExportError(f"不能通过链接目录复制迁移包：{path}")
            if package and name.casefold() in _PACKAGE_IGNORED:
                continue
            if temporary and name.startswith((".work-", ".download-", ".staging-")):
                continue
            kept.append(name)
        directories[:] = kept
        for name in sorted(filenames, key=str.casefold):
            path = current / name
            if path.is_symlink() or not path.is_file():
                raise ExportError(f"不能复制非普通文件：{path}")
            if package and (name.endswith((".pyc", ".pyo")) or name == "portable.flag"):
                continue
            if temporary and (name.endswith(_TEMP_SUFFIXES) or name.startswith(".oopz-")):
                continue
            yield path


def copy_verified(source: Path, target: Path) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise ExportError(f"输出文件冲突：{target}")
    shutil.copy2(source, target)
    source_hash = digest(source)
    if digest(target) != source_hash:
        raise ExportError(f"复制校验失败或源文件正在变化：{source}")
    return source_hash


def copy_tree(source: Path, target: Path, **options) -> int:
    count = 0
    if not source.is_dir():
        return count
    for path in regular_files(source, **options):
        copy_verified(path, target / path.relative_to(source))
        count += 1
    return count


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def _allocate_name(directory: Path, original: str, used: set[str]) -> str:
    """Preserve the original name, adding a suffix only for outside-library collisions."""
    name = Path(original).name
    if name in ("", ".", "..") or any(c in name for c in "\\/:"):
        raise ExportError("音效文件名无效。")
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate = name
    number = 2
    while candidate.casefold() in used or (directory / candidate).exists():
        candidate = f"{stem} ({number}){suffix}"
        number += 1
    used.add(candidate.casefold())
    return candidate


def copy_cache(source: Path, target: Path) -> dict:
    target.mkdir(parents=True, exist_ok=True)
    result = {"source_files": 0, "prepared_pairs": 0, "unavailable_skipped": 0}
    if not source.is_dir():
        return result
    for path in sorted(source.iterdir(), key=lambda p: p.name):
        if not path.is_file() or path.is_symlink():
            continue
        if _CACHE_SOURCE.fullmatch(path.name):
            try:
                if path.suffix == ".json":
                    json.loads(path.read_bytes())
                if path.stat().st_size == 0:
                    continue
                copy_verified(path, target / path.name)
                result["source_files"] += 1
            except FileNotFoundError:
                (target / path.name).unlink(missing_ok=True)
                result["unavailable_skipped"] += 1
            except (json.JSONDecodeError, UnicodeError):
                result["unavailable_skipped"] += 1
        elif _CACHE_PREPARED.fullmatch(path.name):
            metadata = path.with_suffix(".json")
            try:
                record = json.loads(metadata.read_bytes())
                if not isinstance(record, dict) or not isinstance(record.get("processing"), str):
                    continue
                with wave.open(str(path), "rb") as audio:
                    if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (48000, 2, 2):
                        continue
                    if audio.getnframes() == 0:
                        continue
                    audio.setpos(audio.getnframes() - 1)
                    if len(audio.readframes(1)) != 4:
                        continue
                copy_verified(path, target / path.name)
                copy_verified(metadata, target / metadata.name)
                result["prepared_pairs"] += 1
            except FileNotFoundError:
                (target / path.name).unlink(missing_ok=True)
                (target / metadata.name).unlink(missing_ok=True)
                result["unavailable_skipped"] += 1
            except (json.JSONDecodeError, UnicodeError, wave.Error, EOFError):
                result["unavailable_skipped"] += 1
    return result


def export_portable(package: Path, output: Path, profile: Path) -> dict:
    package, output, profile = package.resolve(), output.resolve(), profile.resolve()
    state_path = profile / "state.json"
    state_bytes = state_path.read_bytes()
    original = json.loads(state_bytes)
    if not isinstance(original, dict) or not isinstance(original.get("settings"), dict):
        raise ExportError("源配置无效。")
    if not isinstance(original.get("sounds"), list):
        raise ExportError("源音效索引无效。")
    if (profile / "library-migration.json").exists():
        raise ExportError("音效库迁移尚未结束，请迁移完成后重新打包。")
    configured = original["settings"].get("sound_library_dir", "")
    library = Path(configured).expanduser() if configured else profile / "sounds"
    if not library.is_absolute():
        library = profile / library
    library = library.resolve()
    if not (package / "OopzTTS.exe").is_file() or not (package / "_internal").is_dir():
        raise ExportError("请输入完整的 OopzTTS 程序目录。")
    for source in (package, profile, library):
        if output == source or output.is_relative_to(source):
            raise ExportError("输出目录不能放在源程序、源数据或音效库里面。")
    if output.exists():
        raise ExportError("输出目录已存在，请使用新的空目录以免覆盖已有文件。")
    if not library.is_dir():
        raise ExportError("当前音效库不可访问，无法完整迁移。")
    output.mkdir(parents=True)
    incomplete = output / "EXPORT_INCOMPLETE.txt"
    incomplete.write_text("此目录尚未完成迁移校验，不要使用或压缩。\n", encoding="utf-8")
    try:
        program_files = copy_tree(package, output, package=True)
        data = output / "data"
        sounds_dir = data / "sounds"
        sounds_dir.mkdir(parents=True)
        library_files = copy_tree(library, sounds_dir, temporary=True)
        state = deepcopy(original)
        state["settings"].update(sound_library_dir="", output_device="", calibration=None)
        used = {p.name.casefold() for p in sounds_dir.iterdir()}
        aliases: dict[str, Path] = {}
        outside_files = 0
        for sound in state["sounds"]:
            source = Path(sound["path"])
            if not source.is_absolute():
                source = profile / source
            source = source.resolve()
            if not source.is_file():
                raise ExportError(f"存在无法读取的已收藏音效：{sound['id']}")
            source_hash = digest(source)
            expected = sound.get("content_sha256")
            if expected and source_hash != expected:
                raise ExportError(f"音效内容与索引校验值不一致：{sound['id']}")
            # Existing subdirectories are retained. Most libraries are flat.
            if source.is_relative_to(library):
                relative = source.relative_to(library)
                destination = sounds_dir / relative
                if not destination.is_file() or digest(destination) != source_hash:
                    raise ExportError(f"音效库副本校验失败：{sound['id']}")
                if len(relative.parts) != 1:
                    # The app's managed-file ownership is intentionally flat.
                    # Keep the original tree as a backup and import a flat copy.
                    key = os.path.normcase(str(source))
                    if key not in aliases:
                        filename = _allocate_name(sounds_dir, source.name, used)
                        aliases[key] = sounds_dir / filename
                        copy_verified(source, aliases[key])
                    destination = aliases[key]
            else:
                key = os.path.normcase(str(source))
                if key not in aliases:
                    filename = _allocate_name(sounds_dir, source.name, used)
                    aliases[key] = sounds_dir / filename
                    copy_verified(source, aliases[key])
                    outside_files += 1
                destination = aliases[key]
            sound.update(path=destination.relative_to(data).as_posix(),
                         managed_file=destination.name, content_sha256=source_hash)
        legacy_files = 0
        legacy = profile / "sounds"
        if legacy.is_dir() and not _same_path(legacy, library):
            legacy_files = copy_tree(legacy, data / "legacy-sounds", temporary=True)
        model_files = copy_tree(profile / "models", data / "models", temporary=True)
        cache = copy_cache(profile / "cache", data / "cache")
        serialized = (json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        (data / "state.json").write_bytes(serialized)
        (data / "state.json.bak").write_bytes(serialized)
        (output / "portable.flag").write_text("OopzTTS portable profile: ./data\n", encoding="utf-8")
        readme = """OopzTTS 迁移包使用说明

1. 在另一台 Windows 10 / 11（64 位）电脑上把整个 ZIP 解压到普通可写文件夹。
2. 双击 OopzTTS.exe。无需安装 Python。请保留整个文件夹，不要只复制 exe。
3. 本包使用旁边 data 文件夹保存数据。以后移动或备份时，请把整个文件夹一起移动。
4. 当前音效名称、分组、排序、常用语、最近记录、音色、语速和推子设置已带入。
   data/sounds 保留原音效文件及库内额外文件；若有旧库备份，位于 data/legacy-sounds。
5. 晓晓等在线声音需要联网。已安装的本地语音包、可用的语音缓存也已带入；
   Windows 自带离线声音由新电脑系统提供，不同电脑可能不一致。
6. 在新电脑的 Oopz 伴奏中重新选择 OopzTTS；若列表里没有，先播放一次音效。
   输出设备跟随新电脑默认设备。Windows、耳机以及 Oopz 的音量需在新电脑确认。
7. 全局音效快捷键：在“我的音效”里点“编辑”并“录制”，先按住前缀键，再按触发键，
   全部松开后保存，例如 O + 小键盘1。程序最小化后也能使用，按键仍会传给游戏。
   “设置”提供启用开关、暂停／恢复组合和独立的“停止全部”组合。
   停止组合会停止当前声音并清空队列，暂停音效快捷键后仍有效。绑定会随 data 一起迁移。

本包不会安装或迁移 Oopz 本体，也不会改动新电脑原有的 OopzTTS 用户目录。
portable.flag 和 data 文件夹是便携模式的一部分，请保留。
导出未包含运行日志、账号或聊天数据；本软件自己的最近发言记录按要求保留。
"""
        (output / "迁移包使用说明.txt").write_text(readme, encoding="utf-8-sig")
        if state_path.read_bytes() != state_bytes or (profile / "library-migration.json").exists():
            raise ExportError("复制期间源配置发生变化，请在操作结束后重新打包。")
        # Revalidate every source library file once after the whole copy.
        for source in regular_files(library, temporary=True):
            destination = sounds_dir / source.relative_to(library)
            if not destination.is_file() or digest(source) != digest(destination):
                raise ExportError("复制期间源音效库发生变化，请重新打包。")
        incomplete.unlink()
        files = []
        for path in regular_files(output):
            files.append({"path": path.relative_to(output).as_posix(), "bytes": path.stat().st_size, "sha256": digest(path)})
        counts = {"program_files": program_files, "indexed_sounds": len(state["sounds"]),
                  "library_original_files": library_files, "outside_indexed_files": outside_files,
                  "legacy_backup_files": legacy_files, "model_files": model_files,
                  "favorites": len(state.get("favorites", [])), "history": len(state.get("history", [])),
                  **cache}
        manifest = {"format": 1, "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                    "source_state_sha256": hashlib.sha256(state_bytes).hexdigest(), "counts": counts,
                    "bytes_before_zip": sum(item["bytes"] for item in files), "files": files}
        if state_path.read_bytes() != state_bytes or (profile / "library-migration.json").exists():
            raise ExportError("生成清单期间源配置发生变化，请重新打包。")
        (output / "portable-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return manifest
    except Exception:
        if not incomplete.exists():
            incomplete.write_text("此目录未完成迁移校验，不要使用或压缩。\n", encoding="utf-8")
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a verified OopzTTS portable snapshot")
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", type=Path, default=Path(os.environ.get("LOCALAPPDATA", Path.home())) / "OopzTTS")
    args = parser.parse_args()
    report = export_portable(args.package, args.output, args.profile)
    # Do not print titles, recent utterances or any other personal content.
    print(json.dumps({"ok": True, "counts": report["counts"], "bytes_before_zip": report["bytes_before_zip"]}))


if __name__ == "__main__":
    main()
