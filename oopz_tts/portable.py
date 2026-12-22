"""Locate the profile for regular and self-contained Windows releases."""
from __future__ import annotations

import os
from pathlib import Path
import sys


def data_location(explicit: Path | None = None, *, executable: Path | None = None,
                  frozen: bool | None = None, local_appdata: str | None = None) -> tuple[Path, bool]:
    executable = Path(executable or sys.executable).resolve()
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    portable = bool(frozen and (executable.parent / "portable.flag").is_file())
    if explicit is not None:
        return Path(explicit), portable
    if portable:
        return executable.parent / "data", True
    local_appdata = os.environ.get("LOCALAPPDATA", str(Path.home())) if local_appdata is None else local_appdata
    return Path(local_appdata) / "OopzTTS", False
