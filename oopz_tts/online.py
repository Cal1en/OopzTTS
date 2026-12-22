from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import Cancelled


MAX_AUDIO_BYTES = 50 * 1024 * 1024
API_URL = "https://www.myinstants.com/api/v1/instants/"
USER_AGENT = "OopzTTS/0.1 (personal desktop soundboard)"


class RateLimitError(RuntimeError):
    def __init__(self, retry_after: float = 60) -> None:
        self.retry_after = max(1, math.ceil(retry_after))
        super().__init__(f"搜索请求过于频繁，请在 {self.retry_after} 秒后再试。")


class DownloadError(RuntimeError):
    pass


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled("操作已取消。")


def _http_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError("请提供 HTTP 或 HTTPS 音频链接。")
    try:
        parts = urlsplit(url.strip())
        valid = (
            parts.scheme.lower() in ("http", "https")
            and parts.hostname
            and not parts.username
            and not parts.password
        )
        _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("仅支持不含登录信息的 HTTP 或 HTTPS 链接。")
    return url.strip()


class _SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = build_opener(_SafeRedirectHandler())


def _open_url(request: Request, timeout: float):
    return _OPENER.open(request, timeout=timeout)


def _retry_seconds(value: str | None) -> float:
    if value:
        try:
            number = float(value)
            if math.isfinite(number):
                return max(1, number)
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                return max(1, (when - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    return 60


def _content_length(headers) -> int | None:
    value = headers.get("Content-Length")
    if not value:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _mp3_frame_length(header: bytes) -> int:
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xE6 != 0xE2:
        return 0
    version = (header[1] >> 3) & 3
    rate_index = (header[2] >> 2) & 3
    bitrate_index = header[2] >> 4
    if version == 1 or rate_index == 3 or bitrate_index in (0, 15):
        return 0
    rates = (44100, 48000, 32000)
    if version == 3:  # MPEG-1 Layer III
        bitrates = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        samples = 1152
        rate = rates[rate_index]
    else:  # MPEG-2 and MPEG-2.5 Layer III
        bitrates = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        samples = 576
        rate = rates[rate_index] // (2 if version == 2 else 4)
    padding = (header[2] >> 1) & 1
    return samples * bitrates[bitrate_index] * 1000 // (8 * rate) + padding


def validate_audio_file(path: Path) -> str:
    """Inspect file structure without loading codecs; return .mp3 or .wav."""
    path = Path(path)
    size = path.stat().st_size
    if size > MAX_AUDIO_BYTES:
        raise ValueError("音频不能超过 50 MB。")
    if size < 12:
        raise ValueError("文件不是有效的 MP3 或 WAV 音频。")
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
            declared_size = int.from_bytes(header[4:8], "little")
            if declared_size != 0xFFFFFFFF and declared_size + 8 > size:
                raise ValueError("WAV 文件不完整。")
            has_format = False
            has_data = False
            while stream.tell() + 8 <= size:
                chunk_header = stream.read(8)
                chunk_type, chunk_size = struct.unpack("<4sI", chunk_header)
                chunk_start = stream.tell()
                if chunk_start + chunk_size > size:
                    raise ValueError("WAV 文件不完整。")
                if chunk_type == b"fmt ":
                    if chunk_size < 16:
                        raise ValueError("WAV 格式信息不完整。")
                    fmt = stream.read(16)
                    codec, channels, sample_rate = struct.unpack("<HHI", fmt[:8])
                    has_format = bool(codec and 0 < channels <= 32 and sample_rate)
                elif chunk_type == b"data":
                    has_data = chunk_size > 0
                if has_format and has_data:
                    return ".wav"
                stream.seek(chunk_start + chunk_size + chunk_size % 2)
            raise ValueError("WAV 文件缺少有效的格式或声音数据。")

        start = 0
        if header[:3] == b"ID3":
            if header[3] not in (2, 3, 4) or any(byte & 0x80 for byte in header[6:10]):
                raise ValueError("MP3 文件的 ID3 信息无效。")
            tag_size = sum(byte << (7 * (3 - index)) for index, byte in enumerate(header[6:10]))
            start = 10 + tag_size
            if header[3] == 4 and header[5] & 0x10:
                start += 10
        if start < size:
            stream.seek(start)
            first = _mp3_frame_length(stream.read(4))
            if first:
                following = start + first
                if following == size:
                    return ".mp3"
                if following < size:
                    stream.seek(following)
                    second = _mp3_frame_length(stream.read(4))
                    if second and following + second <= size:
                        return ".mp3"
    raise ValueError("文件不是有效的 MP3 或 WAV 音频，请下载声音文件后再导入。")


def download_audio(url: str, destination: Path, cancel: threading.Event | None = None) -> Path:
    """Download an audio file atomically. Never launch a player or a browser."""
    _check_cancel(cancel)
    url = _http_url(url)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "audio/*,application/octet-stream;q=0.8"})
    started = time.monotonic()
    try:
        with _open_url(request, timeout=15) as response:
            _http_url(response.geturl())
            content_type = str(response.headers.get("Content-Type", "")).lower()
            if "html" in content_type or "json" in content_type:
                raise DownloadError("链接返回的是网页，请使用音频直链或下载后本地导入。")
            length = _content_length(response.headers)
            if length is not None and length > MAX_AUDIO_BYTES:
                raise DownloadError("音频不能超过 50 MB。")
            with tempfile.NamedTemporaryFile(mode="wb", prefix=".audio-", suffix=".download", dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                total = 0
                while True:
                    _check_cancel(cancel)
                    if time.monotonic() - started > 60:
                        raise DownloadError("音频下载超时，请稍后重试或本地导入。")
                    chunk = response.read(64 * 1024)
                    _check_cancel(cancel)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_AUDIO_BYTES:
                        raise DownloadError("音频不能超过 50 MB。")
                    output.write(chunk)
                if length is not None and total != length:
                    raise DownloadError("音频下载不完整，请重试。")
                output.flush()
                os.fsync(output.fileno())
        validate_audio_file(temporary)
        _check_cancel(cancel)
        os.replace(temporary, destination)
        temporary = None
        return destination
    except HTTPError as error:
        if error.code == 429:
            raise RateLimitError(_retry_seconds(error.headers.get("Retry-After"))) from error
        raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class MyinstantsClient:
    """One shared client enforces a rolling request budget, including failures."""

    def __init__(self, *, clock=None) -> None:
        self._clock = clock or time.monotonic
        self._requests: deque[float] = deque()
        self._blocked_until = 0.0
        self._lock = threading.Lock()

    def _reserve_request(self) -> None:
        with self._lock:
            now = self._clock()
            while self._requests and self._requests[0] <= now - 60:
                self._requests.popleft()
            if now < self._blocked_until:
                raise RateLimitError(self._blocked_until - now)
            if len(self._requests) >= 10:
                raise RateLimitError(60 - (now - self._requests[0]))
            self._requests.append(now)

    @staticmethod
    def _pagination_url(value) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        value = urljoin(API_URL, value)
        parts = urlsplit(value)
        if (
            parts.scheme == "https"
            and parts.netloc == "www.myinstants.com"
            and parts.path.rstrip("/") == "/api/v1/instants"
        ):
            return value
        return None

    def search(self, name: str, page: int = 1, cancel: threading.Event | None = None) -> dict:
        _check_cancel(cancel)
        if not isinstance(name, str) or not name.strip():
            raise ValueError("请输入要搜索的音效名称。")
        if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 10000:
            raise ValueError("页码无效。")
        self._reserve_request()
        url = API_URL + "?" + urlencode({"name": name.strip(), "page": page})
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        started = self._clock()
        try:
            with _open_url(request, timeout=10) as response:
                final_url = response.geturl()
                if not self._pagination_url(final_url):
                    raise RuntimeError("音效服务返回了非预期地址。")
                if (_content_length(response.headers) or 0) > 2 * 1024 * 1024:
                    raise RuntimeError("音效搜索结果过大。")
                chunks = []
                total = 0
                while True:
                    _check_cancel(cancel)
                    if self._clock() - started > 20:
                        raise TimeoutError("音效搜索超时。")
                    chunk = response.read(64 * 1024)
                    _check_cancel(cancel)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 2 * 1024 * 1024:
                        raise RuntimeError("音效搜索结果过大。")
                    chunks.append(chunk)
            data = json.loads(b"".join(chunks).decode("utf-8"))
        except HTTPError as error:
            if error.code == 429:
                retry_after = _retry_seconds(error.headers.get("Retry-After"))
                with self._lock:
                    self._blocked_until = max(self._blocked_until, self._clock() + retry_after)
                raise RateLimitError(retry_after) from error
            raise
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise RuntimeError("音效服务返回的数据格式无效。")
        results = []
        for item in data["results"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            try:
                sound = _http_url(urljoin(API_URL, item.get("sound", "")))
            except (ValueError, TypeError):
                continue
            if not item.get("sound"):
                continue
            result = dict(item)
            result["sound"] = sound
            results.append(result)
        count = data.get("count", len(results))
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            count = len(results)
        _check_cancel(cancel)
        return {
            "count": count,
            "next": self._pagination_url(data.get("next")),
            "previous": self._pagination_url(data.get("previous")),
            "results": results,
        }
