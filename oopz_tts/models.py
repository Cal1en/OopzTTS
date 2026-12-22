from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4


ONLINE_TIMEOUTS = (2, 4, 10)
DEFAULT_ONLINE_TIMEOUT = 10

DEFAULT_SETTINGS = {
    "voice": "zh-CN-XiaoxiaoNeural",
    "rate": 0,
    "offline_fallback": True,
    "online_timeout": DEFAULT_ONLINE_TIMEOUT,
    "master_db": 0.0,
    "voice_db": 0.0,
    "sfx_db": 0.0,
    "master_muted": False,
    "voice_muted": False,
    "sfx_muted": False,
    "output_device": "",
    "sound_library_dir": "",
    "calibration": None,
    "hotkeys_enabled": True,
    "hotkeys_pause": None,
    "hotkeys_stop": None,
}

VOICES = {
    "晓晓 · 自然女声": "zh-CN-XiaoxiaoNeural",
    "云希 · 自然男声": "zh-CN-YunxiNeural",
    "晓伊 · 轻柔女声": "zh-CN-XiaoyiNeural",
    "云健 · 浑厚男声": "zh-CN-YunjianNeural",
    "本地女声 · Kokoro": "kokoro:zf_001",
    "本地男声 · Kokoro": "kokoro:zm_009",
    "Windows 中文语音 · 离线": "offline",
}

LOCAL_SPEAKERS = {"kokoro:zf_001": 3, "kokoro:zm_009": 58}


def is_local_voice(voice: str) -> bool:
    return voice.startswith("kokoro:")


@dataclass(frozen=True)
class AppPaths:
    root: Path
    portable: bool = False

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def library(self) -> Path:
        return self.root / "sounds"

    def create(self) -> None:
        for path in (self.root, self.cache, self.library):
            path.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class PlaybackJob:
    kind: str
    name: str
    text: str = ""
    source: str = ""
    voice: str = "zh-CN-XiaoxiaoNeural"
    rate: int = 0
    offline_fallback: bool = True
    id: str = field(default_factory=lambda: uuid4().hex)
    online_timeout: int = DEFAULT_ONLINE_TIMEOUT


@dataclass(frozen=True)
class PreparedAudio:
    path: Path
    notice: str = ""
    integrated_lufs: float | None = None
    true_peak_db: float | None = None


class Cancelled(Exception):
    """An operation was cancelled by the user."""
