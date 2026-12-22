if __name__ == "__main__":
    import os
    import sys
    import traceback
    from pathlib import Path

    try:
        from oopz_tts.app import main
        raise SystemExit(main())
    except Exception as error:
        # Windowed builds have no stderr. Keep early import failures diagnosable.
        data_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "OopzTTS"
        if getattr(sys, "frozen", False) and (Path(sys.executable).resolve().parent / "portable.flag").is_file():
            data_root = Path(sys.executable).resolve().parent / "data"
        for flag in ("--data-dir", "--smoke-test", "--screenshot", "--local-benchmark"):
            if flag in sys.argv and sys.argv.index(flag) + 1 < len(sys.argv):
                target = Path(sys.argv[sys.argv.index(flag) + 1])
                data_root = target if flag == "--data-dir" else target.resolve().parent
                break
        try:
            data_root.mkdir(parents=True, exist_ok=True)
            (data_root / "startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        if sys.stderr is not None:
            traceback.print_exc()
        if not any(flag in sys.argv for flag in ("--smoke-test", "--screenshot", "--local-benchmark")):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"程序启动失败：{error}\n\n错误记录：{data_root / 'startup-error.log'}", "OopzTTS", 0x10)
        raise SystemExit(1)
