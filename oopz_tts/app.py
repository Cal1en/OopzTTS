from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Oopz voice and sound console")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--screenshot", type=Path, help="Save a UI snapshot and exit without playing audio")
    parser.add_argument("--page", choices=("voice", "sound", "settings"), default="voice")
    parser.add_argument("--smoke-test", type=Path, help="Run muted offline synthesis and playback checks, write JSON, and exit")
    parser.add_argument("--local-benchmark", type=Path, help="Measure muted local speech latency and write a JSON report")
    parser.add_argument("--local-model-root", type=Path, help="Profile containing the installed Kokoro voice pack for benchmarking")
    args = parser.parse_args()
    from .portable import data_location
    root, portable = data_location(args.data_dir)
    if args.local_benchmark:
        from .local_benchmark import run
        return run(args.local_benchmark, args.local_model_root or root)
    if args.local_model_root:
        parser.error("--local-model-root requires --local-benchmark")
    diagnostic = bool(args.screenshot or args.smoke_test)
    profile = tempfile.TemporaryDirectory(prefix="oopz-diagnostic-") if diagnostic and not args.data_dir else nullcontext(root)
    with profile as directory:
        try:
            return _run(args, Path(directory).resolve(), diagnostic, portable=portable)
        finally:
            logging.shutdown()


def _run(args, directory: Path, diagnostic: bool, *, portable: bool = False):
    os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
    from PySide6.QtCore import QLockFile, Qt, QTimer
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication, QMessageBox
    from .audio import AudioService
    from .models import AppPaths
    from .storage import Storage
    from .theme import STYLE_SHEET
    from .window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("OopzTTS")
    paths = AppPaths(directory, portable=portable)
    directory.mkdir(parents=True, exist_ok=True)
    # The state and cache are shared by all windows for a given profile.
    # Keep this lock alive until the event loop and its workers have stopped.
    profile_lock = QLockFile(str(directory / "instance.lock"))
    profile_lock.setStaleLockTime(0)
    if not profile_lock.tryLock(0):
        if profile_lock.error() != QLockFile.LockError.LockFailedError:
            raise OSError(f"无法锁定数据目录 {directory}")
        if not diagnostic:
            QMessageBox.information(None, "OopzTTS", "控制台已在运行，可以从 Windows 任务栏切回。")
        return 2
    logging.basicConfig(filename=paths.root / "app.log", level=logging.INFO, encoding="utf-8", format="%(asctime)s %(levelname)s %(message)s")
    app.setOrganizationName("OopzTTS")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(STYLE_SHEET)
    pixmap = QPixmap(64, 64)
    pixmap.fill(QColor("#141819"))
    painter = QPainter(pixmap)
    painter.setPen(QColor("#18d1ff"))
    painter.setFont(QFont("Segoe UI", 28, QFont.Weight.Bold))
    painter.drawText(pixmap.rect(), 0x84, "V/")
    painter.end()
    app.setWindowIcon(QIcon(pixmap))

    def error_hook(kind, value, traceback):
        logging.error("Unhandled exception", exc_info=(kind, value, traceback))
        if diagnostic:
            app.exit(1)
        else:
            QMessageBox.critical(None, "OopzTTS", f"发生错误：{value}\n详细信息已记录到 {paths.root / 'app.log'}")

    sys.excepthook = error_hook
    storage = Storage(paths)
    audio_service = AudioService(paths)
    window = MainWindow(storage, audio_service, paths)
    screen = app.primaryScreen().availableGeometry()
    window.resize(min(1080, screen.width() - 32), min(680, screen.height() - 48))
    window.change_page({"voice": 0, "sound": 1, "settings": 2}[args.page])
    if diagnostic:
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.show()
    if not diagnostic:
        QTimer.singleShot(0, window.start_hotkeys)
        QTimer.singleShot(0, window.warm_selected_voice)
    if args.smoke_test:
        from .smoke import run_smoke_test
        run_smoke_test(app, window, args.smoke_test)
    if args.screenshot:
        args.screenshot.parent.mkdir(parents=True, exist_ok=True)

        def capture():
            saved = window.grab().save(str(args.screenshot))
            window.close()
            app.exit(0 if saved else 1)

        QTimer.singleShot(700, capture)
    try:
        return app.exec()
    finally:
        window.hotkey_service.close()
        window.controller.pool.waitForDone()
        audio_service.close()
        profile_lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
