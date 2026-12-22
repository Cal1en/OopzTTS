"""Muted acceptance of filename upgrade, rename, deletion and playback."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QTimer

from .storage import Storage


def run_filename_smoke_test(app, window, report_path: Path):
    expected = json.loads((window.paths.root / "expected-names.json").read_text(encoding="utf-8"))
    controller = window.controller
    window.settings["master_muted"] = True
    controller.output.setVolume(0)
    report = {"ok": False, "muted": True, "decoded_bytes": 0, "errors": []}
    phase = "upgrade"
    prepared = []
    finished = False
    rename_source = None

    def digest(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def finish(error=None):
        nonlocal finished
        if finished:
            return
        finished = True
        if error:
            report["errors"].append(str(error))
        report["ok"] = (not report["errors"] and report["muted"] and report["decoded_bytes"] > 0
                        and report.get("upgraded") and report.get("renamed") and report.get("deleted_owned_only")
                        and len(prepared) == 2)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        window.close()
        app.exit(0 if report["ok"] else 1)

    def poll():
        nonlocal phase, rename_source
        if finished:
            return
        if window.library_busy or window.library_jobs or window.storage.pending_library_cleanup:
            QTimer.singleShot(20, poll)
            return
        try:
            items = window.storage.sounds
            library = window.storage.library_directory
            if phase == "upgrade":
                assert len(items) == 5
                assert [item["id"] for item in items] == [item["id"] for item in expected["sounds"]]
                assert [item["name"] for item in items] == [item["name"] for item in expected["sounds"]]
                assert all(Path(item["path"]).stem != item["id"] for item in items)
                assert all(Path(item["path"]).name == item["managed_file"] for item in items)
                assert all(digest(item["path"]) == expected["sha256"] for item in items)
                assert all(not Path(item["path"]).exists() for item in expected["sounds"])
                assert [Path(item["path"]).name for item in items[:2]] == ["笑声 (2).wav", "笑声 (3).wav"]
                assert digest(library / "笑声.wav") == expected["sha256"]
                report["upgraded"] = True
                report["filenames"] = [Path(item["path"]).name for item in items]
                rename_source = items[-1]["path"]
                phase = "rename"
                assert window._save_sound_edit(items[-1]["id"], "修改后的声音", "新分组")
            elif phase == "rename":
                renamed = items[-1]
                assert Path(renamed["path"]).name == "修改后的声音.wav"
                assert renamed["group"] == "新分组"
                assert digest(renamed["path"]) == expected["sha256"]
                assert not Path(rename_source).exists()
                assert Storage(window.paths).sounds == items
                report["renamed"] = True
                phase = "delete"
                window.delete_sound(items[0])
            elif phase == "delete":
                assert len(items) == 4
                assert digest(library / "笑声.wav") == expected["sha256"]
                assert not (library / "笑声 (2).wav").exists()
                report["deleted_owned_only"] = True
                phase = "play"
                for item in (items[0], items[-1]):
                    window.play_library_sound(item["id"])
                return
            QTimer.singleShot(20, poll)
        except Exception as error:
            finish(f"{phase}: {error}")

    def on_prepared(audio):
        prepared.append(str(audio.path))

    def on_buffer(buffer):
        if buffer.isValid():
            report["decoded_bytes"] += buffer.byteCount()
        if controller.output.volume() != 0:
            report["muted"] = False
            finish("Playback lost mute")

    def changed():
        if phase == "play" and len(prepared) == 2 and controller.active is None and not controller.pending:
            QTimer.singleShot(50, finish)

    def status(message):
        if phase == "play" and message.startswith(("无法播放", "播放器错误")):
            finish(message)

    controller.prepared.connect(on_prepared)
    controller.buffer_output.audioBufferReceived.connect(on_buffer)
    controller.changed.connect(changed)
    controller.status.connect(status)
    QTimer.singleShot(20, poll)
    QTimer.singleShot(30000, lambda: finish("Filename acceptance timed out"))
