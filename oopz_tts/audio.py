from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from .local_voice import LocalVoice
from .models import AppPaths, Cancelled, PlaybackJob, PreparedAudio, is_local_voice
from .transport import EdgeTransport
from .voice_pack import PACK_SHA256, VoicePack


PROCESSING_VERSION = "pcm48-stereo-loudnorm18-tp3-strictgain12-v2"
CACHE_LIMIT = 200 * 1024 * 1024
TARGET_LUFS = -18.0
TRUE_PEAK_DB = -3.0
MAX_BOOST_DB = 12.0


def find_ffmpeg() -> Path:
    """Resolve the bundled executable first; never open an external player."""
    candidates = []
    if getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS) / "bin" / "ffmpeg.exe")
    candidates.extend(
        [
            Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe",
            # The packaged source/ tree shares the executable's dependencies.
            Path(__file__).resolve().parents[2] / "_internal" / "bin" / "ffmpeg.exe",
            Path(sys.executable).resolve().parent / "bin" / "ffmpeg.exe",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    executable = shutil.which("ffmpeg")
    if executable:
        return Path(executable)
    raise RuntimeError("缺少 ffmpeg，请使用完整的应用目录，保留 bin/ffmpeg.exe。")


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled()


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _file_digest(path: Path, cancel: threading.Event) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            _check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def _finite(value: object) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _measurement(stderr: str) -> dict:
    for block in reversed(re.findall(r"\{[^{}]*\}", stderr, re.DOTALL)):
        try:
            measurement = json.loads(block)
        except json.JSONDecodeError:
            continue
        if "input_i" in measurement:
            return measurement
    raise RuntimeError("ffmpeg 未返回有效的响度测量结果。")


def sapi_rate(percent: int) -> int:
    """Map a speed ratio to SAPI's engine-dependent -10..10 scale."""
    if percent <= -100:
        raise ValueError("语速必须大于 -100%。")
    return max(-10, min(10, round(10 * math.log2(1 + percent / 100))))


def _is_chinese_voice(token: object) -> bool:
    try:
        languages = token.GetAttribute("Language")
        for code in re.split(r"[;,\s]+", languages):
            if code and int(code, 16) & 0x3FF == 4:
                return True
    except Exception:
        # A third-party voice need not expose a language attribute.
        pass
    try:
        description = token.GetDescription().lower()
        return any(word in description for word in ("chinese", "中文", "汉语"))
    except Exception:
        return False


class AudioService:
    """Prepare files only. Playback is owned exclusively by the Qt UI process.

    ``prepare`` is intended for the application's preparation worker. Every
    blocking stage observes cancellation; no completed file is returned after
    cancellation. UI mixer gains are deliberately absent from cache identities.
    """

    def __init__(self, paths: AppPaths, *, cache_limit: int = CACHE_LIMIT, model_root: Path | None = None):
        self.paths = paths
        self.paths.create()
        self.cache_limit = cache_limit
        self._prepare_lock = threading.Lock()
        self._transport = EdgeTransport()
        self.voice_pack = VoicePack(model_root if model_root is not None else paths.root)
        self._local_voice = LocalVoice(self.voice_pack)

    def warm_online(self) -> None:
        self._transport.warm()

    def warm_local(self, cancel: threading.Event) -> None:
        self._local_voice.load(cancel)

    def close(self) -> None:
        self._transport.close()

    def prepare(self, job: PlaybackJob, cancel: threading.Event) -> PreparedAudio:
        _check_cancel(cancel)
        while not self._prepare_lock.acquire(timeout=0.05):
            _check_cancel(cancel)
        try:
            _check_cancel(cancel)
            return self._prepare_unlocked(job, cancel)
        finally:
            self._prepare_lock.release()

    def _prepare_unlocked(self, job: PlaybackJob, cancel: threading.Event) -> PreparedAudio:
        _check_cancel(cancel)
        notice = ""
        ffmpeg = find_ffmpeg()
        with tempfile.TemporaryDirectory(prefix=".work-", dir=self.paths.cache) as temporary:
            work = Path(temporary)
            if job.kind in ("tts", "voice", "text"):
                if not job.text.strip():
                    raise RuntimeError("请输入要朗读的文字。")
                if is_local_voice(job.voice):
                    source, identity = self._local_source(job, cancel, work)
                elif job.voice == "offline":
                    source, identity = self._offline_source(job, cancel, work)
                else:
                    try:
                        source, identity = self._online_source(job, cancel, work)
                    except Cancelled:
                        raise
                    except Exception as error:
                        _check_cancel(cancel)
                        if not job.offline_fallback:
                            raise RuntimeError(f"在线语音生成失败：{error}") from error
                        try:
                            source, identity = self._offline_source(job, cancel, work)
                        except Cancelled:
                            raise
                        except Exception as offline_error:
                            raise RuntimeError(
                                f"在线语音不可用，离线语音也无法生成：{offline_error}"
                            ) from offline_error
                        notice = "在线语音不可用，已改用 Windows 中文离线语音。"
            elif job.kind == "sound":
                source, identity = self._sound_source(job, cancel, work)
            else:
                raise RuntimeError(f"不支持的音频任务：{job.kind}")

            _check_cancel(cancel)
            content = _file_digest(source, cancel)
            key = _digest({"content": content, "source": identity, "processing": PROCESSING_VERSION})
            target = self.paths.cache / f"prepared_{key}.wav"
            metadata_path = target.with_suffix(".json")
            cached = self._read_prepared(target, metadata_path)
            if cached is None:
                decoded = work / "decoded.wav"
                try:
                    self._run(
                        ffmpeg,
                        ["-v", "error", "-xerror", "-i", str(source), "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(decoded)],
                        cancel,
                    )
                except RuntimeError:
                    # Allow a corrected download or synthesis to be retried.
                    # Managed library originals are never deleted here.
                    if source.parent == self.paths.cache:
                        source.unlink(missing_ok=True)
                    raise
                _check_cancel(cancel)
                output = work / "normalized.wav"
                metadata = self._normalize(ffmpeg, decoded, output, cancel)
                if output.stat().st_size > self.cache_limit:
                    raise RuntimeError("音频处理后超过缓存容量，请先裁短音频。")
                _check_cancel(cancel)
                staged_metadata = work / "metadata.json"
                staged_metadata.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
                os.replace(output, target)
                os.replace(staged_metadata, metadata_path)
                cached = self._read_prepared(target, metadata_path)
                if cached is None:
                    raise RuntimeError("处理后的音频文件校验失败。")
            _check_cancel(cancel)
            self._touch(source, target, metadata_path)
            self._prune_cache({target, metadata_path})
            _check_cancel(cancel)
            return PreparedAudio(
                target,
                " ".join(part for part in (notice, cached.get("notice", "")) if part),
                _finite(cached.get("integrated_lufs")),
                _finite(cached.get("true_peak_db")),
            )

    def _local_source(self, job: PlaybackJob, cancel: threading.Event, work: Path) -> tuple[Path, dict]:
        identity = {"engine": "kokoro", "model": PACK_SHA256, "voice": job.voice, "rate": job.rate, "text": job.text}
        target = self.paths.cache / f"source_{_digest(identity)}.wav"
        if not self._valid_cached_source(target):
            output = work / "kokoro.wav"
            self._local_voice.synthesize(job, output, cancel)
            _check_cancel(cancel)
            self._validate_source(output)
            os.replace(output, target)
        return target, identity

    def _online_source(self, job: PlaybackJob, cancel: threading.Event, work: Path) -> tuple[Path, dict]:
        identity = {"engine": "edge-tts", "voice": job.voice, "rate": job.rate, "text": job.text}
        target = self.paths.cache / f"source_{_digest(identity)}.mp3"
        if not self._valid_cached_source(target):
            output = work / "online.mp3"
            self._transport.save(job, output, cancel)
            _check_cancel(cancel)
            self._validate_source(output)
            os.replace(output, target)
        self._validate_source(target)
        return target, identity

    def _offline_source(self, job: PlaybackJob, cancel: threading.Event, work: Path) -> tuple[Path, dict]:
        try:
            import pythoncom
            import win32com.client
        except ImportError as error:
            raise RuntimeError("Windows 离线语音组件不可用。") from error

        _check_cancel(cancel)
        pythoncom.CoInitialize()
        voice = stream = selected = voices = None
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voices = voice.GetVoices()
            chinese = [voices.Item(index) for index in range(voices.Count) if _is_chinese_voice(voices.Item(index))]
            if not chinese:
                raise RuntimeError("未找到 Windows 中文离线语音，请在系统语言设置中安装中文语音。")
            selected = chinese[0]
            voice.Voice = selected
            voice.Rate = sapi_rate(job.rate)
            identity = {"engine": "sapi", "voice": selected.Id, "rate": job.rate, "text": job.text}
            target = self.paths.cache / f"source_{_digest(identity)}.wav"
            if not self._valid_cached_source(target):
                output = work / "offline.wav"
                stream = win32com.client.Dispatch("SAPI.SpFileStream")
                stream.Open(str(output), 3, False)  # SSFMCreateForWrite
                voice.AudioOutputStream = stream  # Synthesis must not reach a speaker.
                voice.Speak(job.text, 1 | 16)  # SVSFlagsAsync | SVSFIsNotXML
                deadline = time.monotonic() + 30
                while not voice.WaitUntilDone(50):
                    _check_cancel(cancel)
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Windows 离线语音生成超时。")
                _check_cancel(cancel)
                stream.Close()
                stream = None
                self._validate_source(output)
                os.replace(output, target)
            self._validate_source(target)
            return target, identity
        finally:
            if stream is not None:
                try:
                    voice.Speak("", 1 | 2 | 16)  # Purge queued work before closing the file.
                    voice.WaitUntilDone(100)
                    stream.Close()
                except Exception:
                    pass
            voice = stream = selected = voices = None
            pythoncom.CoUninitialize()

    def _sound_source(self, job: PlaybackJob, cancel: threading.Event, work: Path) -> tuple[Path, dict]:
        if job.source.lower().startswith(("https://", "http://")):
            from .online import download_audio

            request = {"url": job.source}
            target = self.paths.cache / f"source_{_digest(request)}.audio"
            if not self._valid_cached_source(target):
                output = work / "download.audio"
                download_audio(job.source, output, cancel)
                _check_cancel(cancel)
                self._validate_source(output)
                os.replace(output, target)
            self._validate_source(target)
            # The final processing key also includes the downloaded bytes.
            return target, {"engine": "sound"}
        source = Path(job.source)
        if not source.is_file():
            raise RuntimeError("音效文件不存在，请重新导入。")
        self._validate_source(source)
        content = _file_digest(source, cancel)
        target = self.paths.cache / f"source_{content}.audio"
        if not self._valid_cached_source(target):
            output = work / "original.audio"
            with source.open("rb") as incoming, output.open("wb") as outgoing:
                while chunk := incoming.read(1024 * 1024):
                    _check_cancel(cancel)
                    outgoing.write(chunk)
            _check_cancel(cancel)
            os.replace(output, target)
        return target, {"engine": "sound"}

    @staticmethod
    def _valid_cached_source(path: Path) -> bool:
        try:
            AudioService._validate_source(path)
            return True
        except RuntimeError:
            return False

    @staticmethod
    def _validate_source(path: Path) -> None:
        try:
            with path.open("rb") as stream:
                header = stream.read(512)
                size = os.fstat(stream.fileno()).st_size
        except OSError as error:
            raise RuntimeError("无法读取生成或导入的音频。") from error
        if len(header) < 12 or header.lstrip().lower().startswith((b"<html", b"<!doctype")):
            raise RuntimeError("下载内容不是有效音频。请提供 MP3/WAV 音频直链。")
        wav = header[:4] == b"RIFF" and header[8:12] == b"WAVE"
        if wav:
            declared_size = int.from_bytes(header[4:8], "little")
            # Streaming encoders may use an unspecified RIFF length.
            if declared_size != 0xFFFFFFFF and declared_size + 8 > size:
                raise RuntimeError("WAV 文件不完整，请重新下载或导入。")
        mp3 = header[:3] == b"ID3" or (header[0] == 0xFF and header[1] & 0xE0 == 0xE0)
        if not (wav or mp3):
            raise RuntimeError("仅支持 MP3 或 WAV 音频文件。")

    def _normalize(self, ffmpeg: Path, source: Path, output: Path, cancel: threading.Event) -> dict:
        with wave.open(str(source), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
        result = self._run(
            ffmpeg,
            ["-i", str(source), "-af", "loudnorm=I=-18:TP=-3:LRA=11:print_format=json", "-f", "null", "-"],
            cancel,
        )
        measured = _measurement(result)
        integrated = _finite(measured.get("input_i"))
        peak = _finite(measured.get("input_tp"))
        lra = _finite(measured.get("input_lra"))
        threshold = _finite(measured.get("input_thresh"))
        valid = duration >= 0.4 and integrated is not None and integrated >= -82 and peak is not None and lra is not None and threshold is not None
        notice = ""
        linear = False
        if valid:
            offset = _finite(measured.get("target_offset")) or 0.0
            target_i = min(TARGET_LUFS, integrated + MAX_BOOST_DB - max(offset, 0))
            target_i = max(-70.0, target_i)
            if target_i < TARGET_LUFS - 0.05:
                notice = "音频较轻，增益已限制为最多 +12 dB。"
            linear_filter = (
                f"loudnorm=I={target_i:.5f}:TP=-3:LRA=11:"
                f"measured_I={integrated}:measured_TP={peak}:"
                f"measured_LRA={lra}:measured_thresh={threshold}:"
                f"offset={offset}:linear=true:print_format=json"
            )
            linear = lra <= 11 and target_i - integrated + max(offset, 0) <= TRUE_PEAK_DB - peak
            if linear:
                second = self._run(
                    ffmpeg,
                    ["-i", str(source), "-af", linear_filter, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)],
                    cancel,
                )
                final = _measurement(second)
                linear = final.get("normalization_type") == "linear"
            if not linear:
                # loudnorm may silently switch to dynamic normalization, whose
                # momentary gain is not bounded by its integrated target. Keep
                # the original dynamics when a strict gain ceiling is needed.
                fixed_gain = min(TARGET_LUFS - integrated, MAX_BOOST_DB, TRUE_PEAK_DB - peak)
                self._run(
                    ffmpeg,
                    ["-i", str(source), "-af", self._fixed_gain_filter(fixed_gain), "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)],
                    cancel,
                )
                # Measure the actual limited file, without modifying it again.
                final = _measurement(self._run(
                    ffmpeg,
                    ["-i", str(output), "-af", "loudnorm=I=-18:TP=-3:LRA=11:print_format=json", "-f", "null", "-"],
                    cancel,
                ))
                final_i = _finite(final.get("input_i"))
                final_peak = _finite(final.get("input_tp"))
                notice = "已保留原动态并限制增益，任何片段最多提升 +12 dB。"
            else:
                final_i = _finite(final.get("output_i"))
                final_peak = _finite(final.get("output_tp"))
        else:
            # A fixed attenuation and a non-makeup limiter cannot raise silence
            # or a transient for which integrated loudness is not meaningful.
            attenuation = min(0.0, -3.1 - peak) if peak is not None else 0.0
            audio_filter = self._fixed_gain_filter(attenuation)
            notice = "音频过短、过轻或为静音，仅限制峰值，未提升音量。"
            self._run(
                ffmpeg,
                ["-i", str(source), "-af", audio_filter, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)],
                cancel,
            )
            final_i = None
            final_peak = min(peak + attenuation, -3.1) if peak is not None else None
        return {
            "processing": PROCESSING_VERSION,
            "notice": notice,
            "integrated_lufs": final_i,
            "true_peak_db": final_peak,
        }

    @staticmethod
    def _fixed_gain_filter(gain: float) -> str:
        return (
            f"volume={gain:.6f}dB,aresample=192000,"
            "alimiter=limit=0.699841996:level=false:latency=true,aresample=48000"
        )

    @staticmethod
    def _run(ffmpeg: Path, arguments: list[str], cancel: threading.Event, timeout: float = 120) -> str:
        _check_cancel(cancel)
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        process = subprocess.Popen(
            [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-y", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        deadline = time.monotonic() + timeout
        try:
            while True:
                _check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise RuntimeError("音频处理超时，请尝试更短的音频。")
                try:
                    _, stderr = process.communicate(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    continue
            _check_cancel(cancel)
            if process.returncode:
                detail = stderr.decode("utf-8", errors="replace")[-1600:].strip()
                raise RuntimeError(f"音频处理失败：{detail}")
            return stderr.decode("utf-8", errors="replace")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()

    @staticmethod
    def _read_prepared(target: Path, metadata_path: Path) -> dict | None:
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if not isinstance(metadata, dict) or metadata.get("processing") != PROCESSING_VERSION:
                return None
            with wave.open(str(target), "rb") as audio:
                if audio.getframerate() != 48000 or audio.getnchannels() != 2 or audio.getsampwidth() != 2 or audio.getnframes() == 0:
                    return None
                audio.setpos(audio.getnframes() - 1)
                if len(audio.readframes(1)) != 4:
                    return None
            return metadata
        except (OSError, ValueError, wave.Error, EOFError):
            return None

    @staticmethod
    def _touch(*paths: Path) -> None:
        for path in paths:
            try:
                os.utime(path, None)
            except OSError:
                pass

    def _prune_cache(self, exclude: set[Path]) -> None:
        """Evict least-recently-used cache groups; never inspect the sound library."""
        groups: dict[str, list[Path]] = {}
        for path in self.paths.cache.iterdir():
            if path.is_file() and path.name.startswith(("prepared_", "source_")):
                groups.setdefault(path.stem, []).append(path)
        entries = []
        total = 0
        for files in groups.values():
            try:
                size = sum(path.stat().st_size for path in files)
                modified = max(path.stat().st_mtime for path in files)
            except OSError:
                continue
            total += size
            entries.append((modified, size, files))
        for _, _, files in sorted(entries, key=lambda entry: entry[0]):
            if total <= self.cache_limit:
                break
            if any(path in exclude for path in files):
                continue
            for path in files:
                try:
                    size = path.stat().st_size
                    path.unlink()
                    total -= size
                except OSError:
                    # A playing file may legitimately be held open by Qt.
                    continue
