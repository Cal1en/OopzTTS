"""Install a pinned, optional Kokoro release outside the disposable audio cache."""
from __future__ import annotations

from collections.abc import Callable
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import tarfile
import tempfile
import threading
import time
from urllib.request import Request, urlopen
from uuid import uuid4

from .models import Cancelled


PACK_NAME = "kokoro-int8-multi-lang-v1_1"
PACK_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{PACK_NAME}.tar.bz2"
PACK_SHA256 = "259c9c8bc906d6078e4e0570421885dabb68b539c2f970fcbb890a58eeaf3e9c"
_REQUIRED = {"model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-zh.txt", "lexicon-us-en.txt"}
_MANIFEST = "oopz-pack.json"
_BUFFER = 512 * 1024
_MAX_DOWNLOAD = 180 * 1024 * 1024


class VoicePackError(RuntimeError):
    """User-facing error; the caller may offer a retry or repair."""


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled("已取消语音包操作。")


def _digest(stream, cancel):
    digest = hashlib.sha256()
    while True:
        _check_cancel(cancel)
        chunk = stream.read(_BUFFER)
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)


def _relative(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or ":" in name or "\\" in name:
        raise VoicePackError("语音包中的文件路径无效。")
    return path


class VoicePack:
    def __init__(self, data_root: Path):
        self.root = Path(data_root) / "models" / PACK_NAME
        self._install_lock = threading.Lock()

    def _active(self) -> tuple[Path, str]:
        try:
            receipt = json.loads((self.root / "active.json").read_bytes())
            generation = receipt["generation"]
            manifest_digest = receipt["manifest"]
            if (receipt["archive"] != PACK_SHA256 or not re.fullmatch("[0-9a-f]{32}", generation)
                    or not re.fullmatch("[0-9a-f]{64}", manifest_digest)):
                raise ValueError
            return self.root / generation, manifest_digest
        except (OSError, TypeError, KeyError, ValueError) as exc:
            raise VoicePackError("本地语音包缺失或损坏，请下载或修复。") from exc

    @property
    def directory(self) -> Path:
        try:
            return self._active()[0]
        except VoicePackError:
            return self.root / "missing"

    def has_receipt(self) -> bool:
        """Even an unreadable or malformed receipt marks a previous installation."""
        return (self.root / "active.json").exists()

    def installed(self) -> bool:
        """Cheap enough for the UI. Full validation runs on the model worker."""
        try:
            directory, _ = self._active()
            return (directory / _MANIFEST).is_file() and all((directory / name).is_file() for name in _REQUIRED)
        except (OSError, VoicePackError):
            return False

    def verify(self, cancel: threading.Event | None = None) -> Path:
        """Return this verified generation, including pronunciation dictionaries."""
        _check_cancel(cancel)
        directory, expected = self._active()
        try:
            raw = (directory / _MANIFEST).read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError
            files = json.loads(raw)
            if not _REQUIRED.issubset(files):
                raise ValueError
            for name, file_hash in files.items():
                with (directory / _relative(name)).open("rb") as stream:
                    if _digest(stream, cancel) != file_hash:
                        raise ValueError
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise VoicePackError("本地语音包文件缺失或校验失败，请修复语音包。") from exc
        return directory

    def install(self, cancel: threading.Event, progress: Callable[[int, int], None]) -> Path:
        """Download in a private directory and publish only a complete installation."""
        with self._install_lock:
            _check_cancel(cancel)
            if self.installed():
                try:
                    return self.verify(cancel)
                except VoicePackError:
                    pass  # Repair from a freshly checked archive.
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root, prefix=".download-") as work:
                archive = Path(work) / "model.tar.bz2"
                self._download(archive, cancel, progress)
                return self.install_archive(archive, cancel)

    @staticmethod
    def _download(archive: Path, cancel: threading.Event, progress: Callable[[int, int], None]) -> None:
        request = Request(PACK_URL, headers={"User-Agent": "OopzTTS", "Accept": "application/octet-stream"})
        try:
            with urlopen(request, timeout=12) as response, archive.open("xb") as output:
                length = int(response.headers.get("Content-Length") or 0)
                if length > _MAX_DOWNLOAD:
                    raise VoicePackError("下载的语音包大小异常，请重试。")
                progress(0, length)
                received = 0
                previous = 0.0
                while True:
                    _check_cancel(cancel)
                    chunk = response.read1(_BUFFER)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > _MAX_DOWNLOAD:
                        raise VoicePackError("下载的语音包大小异常，请重试。")
                    output.write(chunk)
                    now = time.monotonic()
                    if now - previous >= 0.12:
                        progress(received, length)
                        previous = now
                _check_cancel(cancel)
                if length and length != received:
                    raise VoicePackError("语音包下载中断，请重试。")
                progress(received, received)
        except (OSError, ValueError, HTTPException) as exc:
            _check_cancel(cancel)
            raise VoicePackError(f"语音包下载失败，请检查网络及磁盘空间后重试（{exc}）。") from exc

    def install_archive(self, archive: Path, cancel: threading.Event) -> Path:
        """Same checked install path for downloaded and pre-downloaded official archives."""
        _check_cancel(cancel)
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".install-") as work:
            work = Path(work)
            generation = uuid4().hex
            payload = work / generation
            payload.mkdir()
            with Path(archive).open("rb") as stream:
                if _digest(stream, cancel) != PACK_SHA256:
                    raise VoicePackError("语音包下载校验失败，请重新下载。")
                stream.seek(0)
                hashes = self._extract(stream, payload, cancel)
            if not _REQUIRED.issubset(hashes) or not (payload / "espeak-ng-data").is_dir():
                raise VoicePackError("语音包缺少模型或发音词典，请重新下载。")
            manifest = json.dumps(hashes, sort_keys=True, ensure_ascii=False).encode("utf-8")
            (payload / _MANIFEST).write_bytes(manifest)
            receipt = {"generation": generation, "archive": PACK_SHA256, "manifest": hashlib.sha256(manifest).hexdigest()}
            staged_receipt = work / "active.json"
            staged_receipt.write_text(json.dumps(receipt), encoding="utf-8")
            _check_cancel(cancel)
            destination = self.root / generation
            # Publish a pointer, not individual files. A live engine may still
            # read dictionaries from its previous generation during a repair.
            payload.rename(destination)
            try:
                _check_cancel(cancel)
                os.replace(staged_receipt, self.root / "active.json")
            except BaseException:
                destination.rename(payload)
                raise
            return destination

    @staticmethod
    def _extract(stream, destination: Path, cancel: threading.Event) -> dict[str, str]:
        hashes = {}
        with tarfile.open(fileobj=stream, mode="r|bz2") as contents:
            for member in contents:
                _check_cancel(cancel)
                parts = _relative(member.name).parts
                if not parts or parts[0] != PACK_NAME:
                    raise VoicePackError("语音包目录结构无效。")
                if member.isdir():
                    continue
                if not member.isfile() or len(parts) < 2:
                    raise VoicePackError("语音包包含无效的文件类型。")
                name = "/".join(parts[1:])
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with contents.extractfile(member) as source, target.open("xb") as output:
                    while True:
                        _check_cancel(cancel)
                        chunk = source.read(_BUFFER)
                        if not chunk:
                            break
                        output.write(chunk)
                        digest.update(chunk)
                hashes[name] = digest.hexdigest()
        return hashes
