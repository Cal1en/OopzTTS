"""Extract local MP4 audio into a validated, independently stored MP3."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading

from .audio import AudioService, find_ffmpeg
from .models import Cancelled
from .online import MAX_AUDIO_BYTES, validate_audio_file


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled()


def extract_mp3(source: Path, target: Path, cancel: threading.Event) -> Path:
    """Extract the first audio track without writing to the source video.

    The destination must be new. Work is staged beside it so publishing stays
    on the same filesystem, and all partial output belongs to the task.
    """
    _check_cancel(cancel)
    try:
        source = Path(source).expanduser().resolve(strict=True)
    except FileNotFoundError as error:
        raise FileNotFoundError("视频文件不存在，请重新选择。") from error
    target = Path(target).expanduser()
    if target.exists() or target.is_symlink():
        raise FileExistsError("转换目标文件已存在，请使用新的 MP3 文件名。")
    target = target.resolve()
    if source == target:
        raise FileExistsError("转换目标文件已存在，请使用新的 MP3 文件名。")
    if not source.is_file() or source.suffix.lower() != ".mp4":
        raise ValueError("请选择本地 MP4 视频文件。")
    if target.suffix.lower() != ".mp3":
        raise ValueError("转换目标应为 MP3 文件。")
    ffmpeg = find_ffmpeg()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".mp4-", dir=target.parent) as folder:
            staged = Path(folder) / "audio.mp3"
            try:
                AudioService._run(
                    ffmpeg,
                    [
                        "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                        "-f", "mov", "-i", str(source),
                        "-map", "0:a:0", "-vn", "-sn", "-dn",
                        "-map_metadata", "-1", "-map_metadata:s:a", "-1",
                        "-map_chapters", "-1", "-c:a", "libmp3lame",
                        "-b:a", "192k", "-ac", "2",
                        "-id3v2_version", "0", "-write_id3v1", "0", str(staged),
                    ],
                    cancel,
                )
            except RuntimeError as error:
                message = str(error)
                if "matches no streams" in message:
                    raise ValueError("这个 MP4 没有音轨，无法生成音效。") from error
                if "超时" in message:
                    raise RuntimeError("视频转换超时，请使用更短的视频。") from error
                if "No space left on device" in message:
                    raise OSError("磁盘空间不足，无法保存转换后的音频。") from error
                raise RuntimeError("无法提取音频，视频文件可能损坏或格式不受支持。") from error
            _check_cancel(cancel)
            if staged.stat().st_size > MAX_AUDIO_BYTES:
                raise ValueError("转换后的 MP3 超过 50 MiB，请先裁短视频。")
            if validate_audio_file(staged) != ".mp3":
                raise ValueError("视频转换结果不是有效的 MP3。")
            _check_cancel(cancel)
            # Windows rename is atomic and fails if a destination appeared
            # after the initial check. link provides that guarantee on POSIX.
            if os.name == "nt":
                os.rename(staged, target)
            else:
                os.link(staged, target)
                staged.unlink()
        return target
    except Cancelled:
        raise
    except OSError as error:
        raise OSError("无法保存 MP3，请检查目标目录权限和磁盘空间。") from error
