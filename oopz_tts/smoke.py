"""A silent end-to-end check that also works inside the frozen application."""
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer

from .audio import find_ffmpeg
from .models import PlaybackJob
from .playback import pcm_levels


def run_smoke_test(app, window, report_path: Path):
    if os.environ.get("OOPZTTS_SMOKE_HOTKEYS") == "1":
        from .hotkey_smoke import run_hotkey_smoke_test
        return run_hotkey_smoke_test(app, window, report_path)
    if os.environ.get("OOPZTTS_SMOKE_PORTABLE") == "1":
        from .portable_smoke import run_portable_smoke_test
        return run_portable_smoke_test(app, window, report_path)
    if os.environ.get("OOPZTTS_SMOKE_FILENAMES") == "1":
        from .filename_smoke import run_filename_smoke_test
        return run_filename_smoke_test(app, window, report_path)
    if os.environ.get("OOPZTTS_SMOKE_IMPORT") == "1":
        from .import_smoke import run_import_smoke_test
        return run_import_smoke_test(app, window, report_path)
    controller = window.controller
    window.settings["master_muted"] = True
    controller.output.setVolume(0)
    prepared = []
    decoded_bytes = [0]
    errors = []
    finished = [False]
    network_requested = os.environ.get("OOPZTTS_SMOKE_NETWORK") == "1"
    online_voice_requested = os.environ.get("OOPZTTS_SMOKE_ONLINE_VOICE") == "1"
    online_voice_result = {"requested": online_voice_requested}
    online_started = [None]
    network_result = {"requested": network_requested, "done": not network_requested}
    report_path = report_path.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)

    def prepared_audio(result):
        prepared.append({"kind": controller.active.kind, "path": str(result.path), "lufs": result.integrated_lufs, "true_peak": result.true_peak_db})
        if online_voice_requested and controller.active.kind == "tts":
            online_voice_result["prepared_seconds"] = round(time.perf_counter() - online_started[0], 3)

    def buffer_audio(buffer):
        if buffer.isValid():
            decoded_bytes[0] += buffer.byteCount()
            if (online_voice_requested and controller.active is not None and controller.active.kind == "tts"
                    and "first_non_silent_seconds" not in online_voice_result
                    and pcm_levels(bytes(buffer.constData()), buffer.format().sampleFormat())[1] > -60):
                online_voice_result["first_non_silent_seconds"] = round(time.perf_counter() - online_started[0], 3)

    def status(message):
        if "无法播放" in message or "播放器错误" in message:
            errors.append(message)

    def finish(timed_out=False):
        if finished[0]:
            return
        finished[0] = True
        ok = not timed_out and not errors and len(prepared) == 2 and decoded_bytes[0] > 0 and controller.output.volume() == 0 and network_result["done"]
        if online_voice_requested:
            ok = ok and "first_non_silent_seconds" in online_voice_result
        result = {"ok": ok, "timed_out": timed_out, "prepared": prepared, "decoded_bytes": decoded_bytes[0], "muted": controller.output.volume() == 0, "ffmpeg": str(find_ffmpeg()), "network": network_result, "errors": errors}
        if online_voice_requested:
            result["online_voice"] = online_voice_result
        report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        window.close()
        app.exit(0 if ok else 1)

    def changed():
        if len(prepared) >= 2 and controller.active is None and not controller.pending and network_result["done"]:
            QTimer.singleShot(50, finish)

    controller.prepared.connect(prepared_audio)
    controller.buffer_output.audioBufferReceived.connect(buffer_audio)
    controller.status.connect(status)
    controller.changed.connect(changed)
    timeout_ms = 60000 if network_requested else 25000
    if online_voice_requested:
        timeout_ms += 8000
    QTimer.singleShot(timeout_ms, lambda: finish(True))

    def check_network():
        from .online import MyinstantsClient, download_audio
        cancel = threading.Event()
        started = time.perf_counter()
        voice = controller.audio_service.prepare(PlaybackJob("tts", "在线自检", text="你好，在线语音功能测试。", offline_fallback=False), cancel)
        preparation_seconds = time.perf_counter() - started
        results = MyinstantsClient().search("vine boom", cancel=cancel)
        sounds = results.get("results", [])
        if not sounds:
            raise RuntimeError("在线音效搜索没有返回测试结果")
        with tempfile.TemporaryDirectory(dir=window.paths.cache) as folder:
            target = Path(folder) / "download.mp3"
            download_audio(sounds[0]["sound"], target, cancel)
            downloaded = target.stat().st_size
        return {"online_voice_lufs": voice.integrated_lufs, "online_voice_bytes": voice.path.stat().st_size, "online_preparation_seconds": round(preparation_seconds, 3), "prewarm_lead_seconds": 8, "search_count": results["count"], "downloaded_bytes": downloaded}

    def network_ready(result):
        network_result.update(result, done=True)
        changed()

    def network_failed(message):
        errors.append("网络检查：" + message)
        network_result.update(done=True, error=message)
        changed()

    def begin():
        if online_voice_requested:
            online_started[0] = time.perf_counter()
            controller.enqueue(PlaybackJob("tts", "晓晓在线自检", text="左边有脚步，等我一下。", voice="zh-CN-XiaoxiaoNeural", offline_fallback=False))
        else:
            controller.enqueue(PlaybackJob("tts", "离线语音自检", text="你好，语音功能测试。", voice="offline"))
        window.calibration_sound()
        if network_requested:
            controller.audio_service.warm_online()
            QTimer.singleShot(8000, lambda: controller.background(check_network, network_ready, network_failed))

    if online_voice_requested:
        controller.audio_service.warm_online()
        online_voice_result["prewarm_lead_seconds"] = 8
    QTimer.singleShot(8000 if online_voice_requested else 0, begin)
