from __future__ import annotations

import array
import math
import os
import threading
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Callable

os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
# This is an audio-only application. Avoid probing video GPU/MFT encoders.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", ",")
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat, QAudioOutput, QMediaDevices, QMediaPlayer

from .models import Cancelled, PlaybackJob, PreparedAudio


def gain_from_db(value: float, muted: bool = False) -> float:
    if muted or not math.isfinite(value) or value < -60:
        return 0.0
    return 10 ** (min(value, 0.0) / 20.0)


def shifted_db(value: float, gain: float) -> float:
    return max(-120.0, value + 20 * math.log10(gain)) if gain > 0 else -120.0


def pcm_levels(raw: bytes, sample_format: QAudioFormat.SampleFormat) -> tuple[float, float]:
    formats = {
        QAudioFormat.SampleFormat.Float: ("f", 1.0),
        QAudioFormat.SampleFormat.Int16: ("h", 32768.0),
        QAudioFormat.SampleFormat.Int32: ("i", 2147483648.0),
        QAudioFormat.SampleFormat.UInt8: ("B", 128.0),
    }
    spec = formats.get(sample_format)
    if not spec or not raw:
        return -120.0, -120.0
    values = array.array(spec[0])
    size = values.itemsize
    values.frombytes(raw[: len(raw) - len(raw) % size])
    if not values:
        return -120.0, -120.0
    if spec[0] == "B":
        scaled = [(v - 128) / 128 for v in values]
    else:
        scaled = [v / spec[1] for v in values]
    scaled = [v if math.isfinite(v) else 0.0 for v in scaled]
    peak = max(abs(v) for v in scaled)
    rms = math.sqrt(sum(v * v for v in scaled) / len(scaled))
    return (20 * math.log10(max(rms, 1e-6)), 20 * math.log10(max(peak, 1e-6)))


class TaskSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()


class BackgroundTask(QRunnable):
    def __init__(self, fn: Callable):
        super().__init__()
        self.fn = fn
        self.signals = TaskSignals()

    def run(self):
        try:
            self.signals.succeeded.emit(self.fn())
        except Cancelled:
            pass
        except Exception as exc:
            self.signals.failed.emit(str(exc) or type(exc).__name__)
        finally:
            self.signals.finished.emit()


@dataclass
class _Preparation:
    job: PlaybackJob
    outcome: PreparedAudio | Exception | None = None


class PlaybackController(QObject):
    stopped = Signal()
    changed = Signal()
    status = Signal(str)
    levels = Signal(float, float, float, float, float, float)
    progress = Signal(int, int)
    prepared = Signal(object)
    preparationFailed = Signal(object, object)

    def __init__(self, audio_service, settings: dict, parent=None):
        super().__init__(parent)
        self.audio_service = audio_service
        self.settings = settings
        self.pending: deque[PlaybackJob] = deque()
        self.active: PlaybackJob | None = None
        self.stage = "就绪"
        self.cancel = threading.Event()
        self._preparation: _Preparation | None = None
        self._playing_files = ExitStack()
        self.tasks: set[BackgroundTask] = set()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.player.setAudioOutput(self.output)
        self.buffer_output = QAudioBufferOutput(self)
        self.player.setAudioBufferOutput(self.buffer_output)
        self.buffer_output.audioBufferReceived.connect(self._buffer)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._error)
        self.player.positionChanged.connect(self._progress)
        self.player.durationChanged.connect(self._progress)
        self.raw_levels = (-120.0, -120.0)
        self.level_timer = QTimer(self)
        self.level_timer.setInterval(33)
        self.level_timer.timeout.connect(self._emit_levels)
        self.level_timer.start()
        self.ramp = QTimer(self)
        self.ramp.setInterval(10)
        self.ramp.timeout.connect(self._ramp_step)
        self.ramp_target = 1.0
        self.ramp_steps = 0
        self.devices = QMediaDevices(self)
        self.devices.audioOutputsChanged.connect(self._devices_changed)
        self.select_output(settings.get("output_device", ""))
        self.output.setVolume(self.effective_gain())

    def background(self, fn, success=None, failure=None, *, priority=0):
        task = BackgroundTask(fn)
        self.tasks.add(task)
        if success:
            task.signals.succeeded.connect(success)
        task.signals.failed.connect(failure or self.status.emit)
        task.signals.finished.connect(lambda t=task: self.tasks.discard(t))
        self.pool.start(task, priority)
        return task

    def enqueue(self, job: PlaybackJob) -> bool:
        if len(self.pending) >= 100:
            self.status.emit("队列已满，请先播放或停止全部。")
            return False
        self.pending.append(job)
        self.changed.emit()
        if self.active is None:
            self._advance()
        else:
            self._prepare_next()
        return True

    def _advance(self):
        if self.active is not None or not self.pending:
            return
        job = self.pending.popleft()
        self.active = job
        self.stage = "准备音频"
        self.status.emit("正在准备音频 · 合成 / 下载 / 响度调整")
        self.changed.emit()
        if self.active is not job:
            return
        if self._preparation is None:
            self._prepare(job)
        else:
            self._consume_preparation()

    def _prepare_next(self):
        if self.stage == "播放中" and self.pending and self._preparation is None:
            self._prepare(self.pending[0])

    def _prepare(self, job: PlaybackJob):
        # One slot serves both the current job and one lookahead. If the player
        # finishes first, the next job inherits its outstanding preparation.
        request = _Preparation(job)
        self._preparation = request
        cancel = self.cancel

        def completed(outcome):
            if self._preparation is request and not cancel.is_set():
                request.outcome = outcome
                self._consume_preparation()

        def prepare():
            try:
                return self.audio_service.prepare(job, cancel)
            except Cancelled:
                raise
            except Exception as error:
                # A lookahead can fail while another clip is still playing.
                # Pass its error type to the UI when this job reaches the head.
                return error.with_traceback(None)

        self.background(prepare, completed, priority=1)

    def _consume_preparation(self):
        request = self._preparation
        if request is None or request.job is not self.active or self.stage != "准备音频" or request.outcome is None:
            return
        self._preparation = None
        result = request.outcome
        if isinstance(result, Exception):
            self.status.emit(f"无法播放「{request.job.name}」：{str(result) or type(result).__name__}")
            self.preparationFailed.emit(request.job, result)
            if self.active is request.job:
                self._finish_current()
            return

        try:
            # Windows keeps open files safe from cache eviction while the
            # next clip is processed, even before Qt has opened this source.
            self._playing_files.enter_context(result.path.open("rb"))
            metadata = result.path.with_suffix(".json")
            if metadata.is_file():
                self._playing_files.enter_context(metadata.open("rb"))
        except OSError as error:
            self.status.emit(f"无法播放「{request.job.name}」：{error}")
            self._finish_current()
            return
        self.stage = "播放中"
        self.prepared.emit(result)
        if self.active is not request.job:
            return
        self.raw_levels = (-120.0, -120.0)
        self.ramp.stop()
        self.output.setVolume(self.effective_gain())
        self.player.setSource(QUrl.fromLocalFile(str(result.path)))
        self.player.play()
        if self.active is request.job and self.stage == "播放中":
            self.status.emit(result.notice or f"正在播放 · {request.job.name}")
            self.changed.emit()
            self._prepare_next()

    def _finish_current(self):
        self.active = None
        self.stage = "就绪"
        self.ramp.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self._playing_files.close()
        self.raw_levels = (-120.0, -120.0)
        self.changed.emit()
        self.progress.emit(0, 0)
        QTimer.singleShot(0, self._advance)

    def _media_status(self, state):
        if state == QMediaPlayer.MediaStatus.EndOfMedia and self.active is not None and self.stage == "播放中":
            self._finish_current()

    def _error(self, error, message):
        if self.active is not None and self.stage == "播放中" and error != QMediaPlayer.Error.NoError:
            self.status.emit(f"播放器错误：{message}")
            self._finish_current()

    def stop_all(self):
        self.stopped.emit()
        self.cancel.set()
        self.cancel = threading.Event()
        self._preparation = None
        self.active = None
        self.pending.clear()
        self.stage = "就绪"
        self.ramp.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self._playing_files.close()
        self.raw_levels = (-120.0, -120.0)
        self.levels.emit(*([-120.0] * 6))
        self.progress.emit(0, 0)
        self.changed.emit()
        self.status.emit("已停止并清空队列")

    def channel_gain(self, channel):
        return gain_from_db(float(self.settings.get(f"{channel}_db", 0)), self.settings.get(f"{channel}_muted", False))

    def effective_gain(self):
        track = "voice" if self.active is None or self.active.kind == "tts" else "sfx"
        return self.channel_gain(track) * self.channel_gain("master")

    def update_gain(self):
        self.ramp_target = self.effective_gain()
        self.ramp_steps = 3
        self.ramp.start()
        self._emit_levels()

    def _ramp_step(self):
        current = self.output.volume()
        self.output.setVolume(current + (self.ramp_target - current) / self.ramp_steps)
        self.ramp_steps -= 1
        if self.ramp_steps <= 0:
            self.ramp.stop()

    def _buffer(self, buffer):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState and buffer.isValid():
            self.raw_levels = pcm_levels(bytes(buffer.constData()), buffer.format().sampleFormat())
        elif not buffer.isValid():
            self.raw_levels = (-120.0, -120.0)

    def _emit_levels(self):
        if self.active is None or self.stage != "播放中" or self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.levels.emit(*([-120.0] * 6))
            return
        track = "voice" if self.active.kind == "tts" else "sfx"
        rms, peak = self.raw_levels
        gain = self.channel_gain(track)
        track_levels = (shifted_db(rms, gain), shifted_db(peak, gain))
        master_levels = (shifted_db(rms, self.output.volume()), shifted_db(peak, self.output.volume()))
        silent = (-120.0, -120.0)
        self.levels.emit(*(track_levels if track == "voice" else silent), *(track_levels if track == "sfx" else silent), *master_levels)

    def _progress(self, _=0):
        self.progress.emit(self.player.position(), self.player.duration())

    def select_output(self, device_id: str):
        selected = next((d for d in QMediaDevices.audioOutputs() if bytes(d.id()).hex() == device_id), QMediaDevices.defaultAudioOutput())
        self.output.setDevice(selected)

    def _devices_changed(self):
        self.select_output(self.settings.get("output_device", ""))
        self.status.emit("音频设备已变化，请检查输出设备并重新校准。")

    def shutdown(self):
        self.stop_all()
        self.pool.clear()
