"""Isolated, muted MP4 import and cross-drive library acceptance check."""
from __future__ import annotations

import array
import hashlib
import json
import math
from pathlib import Path
import shutil
import tempfile
import wave

from PySide6.QtCore import QTimer

from .audio import AudioService, find_ffmpeg
from .models import AppPaths
from .online import validate_audio_file
from .storage import Storage


def run_import_smoke_test(app, window, report_path: Path):
    report_path = report_path.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    controller = window.controller
    window.settings["master_muted"] = True
    controller.output.setVolume(0)
    fixture_dir = window.paths.cache / "import-fixtures"
    fixture_dir.mkdir()
    target = Path(tempfile.mkdtemp(prefix="oopz-library-qa-", dir=report_path.parent)).resolve()
    report = {"ok": False, "muted": True, "decoded_bytes": 0, "errors": [], "test_library": str(target)}
    phase = "fixtures"
    before = []
    prepared = []
    finished = False

    def fail(message):
        report["errors"].append(str(message))
        finish()

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        report["ok"] = (not report["errors"] and report["muted"] and report["decoded_bytes"] > 0
                        and report.get("migrated") and report.get("restart_persisted")
                        and report.get("new_import_uses_selected_directory")
                        and report.get("played_during_migration") and len(prepared) == 2)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        window.close()
        app.exit(0 if report["ok"] else 1)

    def fixtures():
        video = fixture_dir / "视频测试.mp4"
        AudioService._run(find_ffmpeg(), [
            "-f", "lavfi", "-i", "color=c=black:s=32x32:r=10:d=0.45",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.45",
            "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=0.45",
            "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-c:v", "mpeg4",
            "-c:a", "aac", "-metadata", "title=discarded-source-tag", "-shortest", str(video),
        ], window.misc_cancel, timeout=15)
        shutil.copyfile(video, fixture_dir / "第二次导入.mp4")
        (fixture_dir / "损坏视频.mp4").write_bytes(b"invalid mp4 fixture")
        with wave.open(str(fixture_dir / "本地声音.wav"), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(array.array("h", (int(8000 * math.sin(i * 2 * math.pi * 330 / 48000)) for i in range(9600))).tobytes())
        return hashlib.sha256(video.read_bytes()).hexdigest()

    def ready(digest):
        nonlocal phase
        report["input_hash"] = digest
        phase = "import"
        window._import_paths([str(fixture_dir / name) for name in ("视频测试.mp4", "损坏视频.mp4", "本地声音.wav")])
        QTimer.singleShot(20, poll)

    def poll():
        nonlocal phase, before
        if finished:
            return
        if window.library_busy or window.library_jobs or (phase == "migration" and window.storage.pending_library_cleanup):
            QTimer.singleShot(20, poll)
            return
        try:
            if phase == "import":
                before = window.storage.sounds
                assert len(before) == 2, "Mixed import must keep both valid files"
                report["batch_status"] = window.status_label.text()
                assert [item["name"] for item in before] == ["视频测试", "本地声音"]
                assert validate_audio_file(Path(before[0]["path"])) == ".mp3"
                assert hashlib.sha256((fixture_dir / "视频测试.mp4").read_bytes()).hexdigest() == report["input_hash"]
                phase = "migration"
                window.play_sound(before[0]["name"], before[0]["path"])
                window._start_library_migration(target)
            elif phase == "migration":
                assert window.storage.library_directory.resolve() == target, "Selected directory was not committed"
                after = window.storage.sounds
                assert [item["id"] for item in after] == [item["id"] for item in before]
                assert all(Path(item["path"]).parent == target for item in after)
                assert all(not Path(item["path"]).exists() for item in before), "Old managed copies were not cleaned"
                report["migrated"] = True
                phase = "second_import"
                window._import_paths([str(fixture_dir / "第二次导入.mp4")])
            elif phase == "second_import":
                items = window.storage.sounds
                assert len(items) == 3
                report["new_import_uses_selected_directory"] = Path(items[-1]["path"]).parent == target
                reopened = Storage(AppPaths(window.paths.root))
                report["restart_persisted"] = reopened.library_directory.resolve() == target and reopened.sounds == items
                (fixture_dir / "视频测试.mp4").rename(fixture_dir / "移动后的视频.mp4")
                phase = "play"
                for item in items[:2]:
                    window.play_sound(item["name"], item["path"])
                return
            QTimer.singleShot(20, poll)
        except Exception as error:
            fail(f"{phase}: {error}")

    def on_prepared(audio):
        if phase == "play":
            prepared.append(str(audio.path))
        elif phase == "migration":
            report["played_during_migration"] = True

    def on_buffer(buffer):
        if buffer.isValid():
            report["decoded_bytes"] += buffer.byteCount()
        if controller.output.volume() != 0:
            report["muted"] = False
            fail("Playback lost mute")

    def changed():
        if phase == "play" and len(prepared) == 2 and controller.active is None and not controller.pending:
            QTimer.singleShot(50, finish)

    def status(message):
        if phase == "play" and message.startswith(("无法播放", "播放器错误")):
            fail(message)

    controller.prepared.connect(on_prepared)
    controller.buffer_output.audioBufferReceived.connect(on_buffer)
    controller.changed.connect(changed)
    controller.status.connect(status)
    QTimer.singleShot(45000, lambda: fail("Import acceptance timed out"))
    controller.background(fixtures, ready, fail)
