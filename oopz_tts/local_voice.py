"""CPU-only Kokoro synthesis. The desktop player's queue owns all audible output."""

from __future__ import annotations

import array
import os
import threading
import wave
from pathlib import Path

from .models import Cancelled, LOCAL_SPEAKERS, PlaybackJob
from .voice_pack import VoicePack, VoicePackError


def _create_engine(directory: Path):
    try:
        import sherpa_onnx
    except (ImportError, OSError) as error:
        raise RuntimeError("无法载入本地语音运行库，请使用完整的 OopzTTS 程序目录。") from error

    kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
        model=str(directory / "model.int8.onnx"),
        tokens=str(directory / "tokens.txt"),
        voices=str(directory / "voices.bin"),
        data_dir=str(directory / "espeak-ng-data"),
        lexicon=",".join(str(directory / name) for name in ("lexicon-us-en.txt", "lexicon-zh.txt")),
    )
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            kokoro=kokoro, provider="cpu", num_threads=min(4, os.cpu_count() or 1)
        ),
        rule_fsts=",".join(str(directory / name) for name in ("phone-zh.fst", "date-zh.fst", "number-zh.fst")),
    )
    if not config.validate():
        raise VoicePackError("本地语音配置不可用，请在音色下方修复语音包。")
    try:
        return sherpa_onnx.OfflineTts(config)
    except RuntimeError as error:
        raise VoicePackError(f"本地语音加载失败，可在音色下方修复语音包。{error}") from error


def _segments(text: str):
    # Keep quick callouts in one inference. Bound native work between stop
    # checks on long pastes, preferring sentence boundaries and whole words.
    limit = 64
    while len(text) > limit:
        prefix = text[:limit]
        end = max((prefix.rfind(mark) for mark in "。！？!?；;\n"), default=-1)
        if end < 0:
            end = max((prefix.rfind(mark) for mark in " ，,、\t"), default=-1)
        cut = end + 1 if end >= 0 else limit
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


class LocalVoice:
    def __init__(self, pack: VoicePack):
        self.pack = pack
        self._load_lock = threading.Lock()
        self._generation: Path | None = None
        self._engine = None

    def load(self, cancel: threading.Event):
        # Selection can start a preload just before Enter starts a queue job.
        while not self._load_lock.acquire(timeout=0.05):
            if cancel.is_set():
                raise Cancelled()
        try:
            if cancel.is_set():
                raise Cancelled()
            if self._engine is None or self.pack.directory != self._generation:
                directory = self.pack.verify(cancel)
                if cancel.is_set():
                    raise Cancelled()
                engine = _create_engine(directory)
                if cancel.is_set():
                    raise Cancelled()
                self._engine = engine
                self._generation = directory
            return self._engine
        finally:
            self._load_lock.release()

    def synthesize(self, job: PlaybackJob, output: Path, cancel: threading.Event) -> None:
        if job.voice not in LOCAL_SPEAKERS:
            raise RuntimeError("未知的本地音色，请重新选择。")
        engine = self.load(cancel)
        # The normal preparation worker serializes calls to generate(). The
        # in-flight reference remains valid if a repaired pack is preloaded.
        with wave.open(str(output), "wb") as stream:
            stream.setparams((1, 2, engine.sample_rate, 0, "NONE", "not compressed"))
            written = 0
            for part in _segments(job.text.strip()):
                if cancel.is_set():
                    raise Cancelled()
                generated = engine.generate(text=part, sid=LOCAL_SPEAKERS[job.voice], speed=1 + job.rate / 100)
                if cancel.is_set():
                    raise Cancelled()
                pcm = array.array("h", (max(-32768, min(32767, round(value * 32768))) for value in generated.samples))
                stream.writeframesraw(pcm.tobytes())
                written += len(pcm)
        if not written:
            raise RuntimeError("本地音色没有生成音频，请输入中文或英文。")
        if cancel.is_set():
            raise Cancelled()
