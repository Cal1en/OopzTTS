"""Muted, isolated acceptance check for local speech in the frozen app."""
from __future__ import annotations

import json
import math
import os
import statistics
import tempfile
import threading
import time
from pathlib import Path


PHRASES = (
    "左边有脚步。", "先等我一下。", "我马上到 B 点。", "他们从后面绕了。",
    "我这里需要支援。", "先别开枪。", "道具还剩一个。", "对面少了两个人。",
    "队友还在复活。", "三秒后一起冲。", "我守这个路口。", "听见开门声了。",
    "你先退回来。", "先等下一个回合。", "守住中间就好。", "Nice，这波打得好。",
    "我从 A 点回防。", "你右手边还有一个。", "我先去拿补给。", "等我 ping 一下位置。",
)


def run(output: Path, model_root: Path) -> int:
    # Never open a visible window or use the real user profile in diagnostics.
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from .audio import AudioService
    from .models import AppPaths
    from .playback import pcm_levels
    from .storage import Storage
    from .window import MainWindow

    app = QApplication([])
    female, male = "kokoro:zf_001", "kokoro:zm_009"
    report = {"samples": [], "errors": [], "muted": True}
    with tempfile.TemporaryDirectory(prefix="oopz-kokoro-qa-") as directory:
        paths = AppPaths(Path(directory))
        storage = Storage(paths)
        storage.save_settings({"voice": female, "master_muted": True})
        service = AudioService(paths, model_root=model_root)

        def forbidden(*_args, **_kwargs):
            raise AssertionError("Local benchmark attempted a network or Windows voice request")

        service._transport.save = forbidden
        service._transport.warm = forbidden
        service._offline_source = forbidden
        window = MainWindow(storage, service, paths)
        controller = window.controller
        if controller.output.volume() != 0:
            raise RuntimeError("Benchmark requires muted playback")

        finished = False
        phase = "cold"
        started = 0.0
        captured = False
        prepare_seconds = None
        prepared_id = None
        mixed = []
        mixed_pcm = set()
        cancel_entered = threading.Event()

        def finish(error=None):
            nonlocal finished
            if finished:
                return
            finished = True
            if error:
                report["errors"].append(error)
            if report["samples"]:
                values = sorted(sample["first_non_silent_s"] for sample in report["samples"])
                report["median_s"] = round(statistics.median(values), 3)
                report["p90_s"] = round(values[math.ceil(len(values) * 0.90) - 1], 3)
                report["target_met"] = report["median_s"] <= 0.8 and report["p90_s"] <= 1.5
            report["ok"] = (not report["errors"] and report["muted"] and len(report["samples"]) == len(PHRASES)
                            and report.get("mixed_queue") == ["tts", "sound", "tts"]
                            and report.get("mixed_decoded_jobs") == 3 and report.get("stop_ok", False))
            window.close()
            app.exit(0 if report["ok"] else 1)

        def enter(text):
            nonlocal started, captured, prepare_seconds, prepared_id
            window.editor.setPlainText(text)
            captured = False
            prepare_seconds = None
            prepared_id = None
            started = time.perf_counter()
            event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
            QCoreApplication.sendEvent(window.editor, event)
            if window.editor.toPlainText():
                finish("Enter did not submit: " + window.status_label.text())

        def next_phrase():
            nonlocal phase
            if finished:
                return
            phase = "timed"
            index = len(report["samples"])
            if index == len(PHRASES):
                run_mixed_queue()
                return
            voice = female if index % 2 == 0 else male
            window.voice_combo.setCurrentIndex(window.voice_combo.findData(voice))
            enter(PHRASES[index])

        def prepared(audio):
            nonlocal prepare_seconds, prepared_id
            prepare_seconds = round(time.perf_counter() - started, 3)
            prepared_id = controller.active.id
            if phase == "mixed":
                mixed.append(controller.active.kind)
            if phase == "cancel":
                finish("Cancelled synthesis reached the player")
            if audio.true_peak_db is not None and audio.true_peak_db > -2.9:
                finish("Prepared audio exceeds the expected true-peak ceiling")

        def on_buffer(buffer):
            nonlocal captured
            if not buffer.isValid() or not buffer.byteCount():
                return
            if controller.output.volume() != 0:
                report["muted"] = False
                finish("Output lost mute")
                return
            if controller.active is None or controller.stage != "播放中":
                return
            if phase == "mixed":
                mixed_pcm.add(controller.active.id)
                return
            if phase not in ("cold", "timed") or captured or prepared_id != controller.active.id or prepare_seconds is None:
                return
            _, peak = pcm_levels(bytes(buffer.constData()), buffer.format().sampleFormat())
            if peak < -60:
                return
            captured = True
            sample = {"voice": controller.active.voice, "prepared_s": prepare_seconds,
                      "first_non_silent_s": round(time.perf_counter() - started, 3)}
            if phase == "cold":
                report["cold"] = sample
            else:
                report["samples"].append(sample)

        def changed():
            if finished or controller.active is not None or controller.pending:
                return
            if phase in ("cold", "timed") and captured:
                QTimer.singleShot(0, next_phrase)
            elif phase == "mixed" and len(mixed) == 3:
                report["mixed_queue"] = mixed.copy()
                report["mixed_decoded_jobs"] = len(mixed_pcm)
                QTimer.singleShot(0, run_cancel)
            elif phase in ("cold", "timed") and prepare_seconds is not None:
                finish("Finished a phrase without receiving non-silent PCM")

        def run_mixed_queue():
            nonlocal phase
            phase = "mixed"
            enter("走 B 点，等我的信号。")
            window.calibration_sound()
            window.rate_slider.setValue(15)
            enter("队长，这里 clear 了。")

        def run_cancel():
            nonlocal phase
            phase = "cancel"
            engine = service._local_voice._engine

            class ObservedEngine:
                sample_rate = engine.sample_rate

                def generate(self, **kwargs):
                    cancel_entered.set()
                    return engine.generate(**kwargs)

            service._local_voice._engine = ObservedEngine()
            enter("这里还有两个人，需要马上过来支援。" * 12)
            QTimer.singleShot(5, wait_for_synthesis)

        def wait_for_synthesis():
            if finished:
                return
            if not cancel_entered.is_set():
                QTimer.singleShot(5, wait_for_synthesis)
                return
            window.calibration_sound()
            controller.stop_all()
            QTimer.singleShot(5, check_cancel)

        def check_cancel():
            if finished:
                return
            if controller.pool.activeThreadCount() or controller.tasks:
                QTimer.singleShot(5, check_cancel)
                return
            report["stop_ok"] = controller.active is None and not controller.pending and not controller.player.source().isValid()
            finish()

        def status(message):
            if message.startswith(("无法播放", "播放器错误")):
                QTimer.singleShot(0, lambda: finish(message))

        controller.prepared.connect(prepared)
        controller.buffer_output.audioBufferReceived.connect(on_buffer)
        controller.status.connect(status)
        controller.changed.connect(changed)
        QTimer.singleShot(0, lambda: enter("语音控制台启动，检查 B 点。"))
        QTimer.singleShot(120_000, lambda: finish("Benchmark timed out"))
        code = app.exec()
        controller.pool.waitForDone()
        service.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return code
