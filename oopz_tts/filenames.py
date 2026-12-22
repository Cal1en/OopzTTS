"""Readable audio basenames that follow Windows filename conventions."""
from __future__ import annotations

import re


MAX_STEM_UNITS = 100
_REPLACEMENTS = str.maketrans('<>:"/\\|?*', '＜＞：＂／＼｜？＊')
_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
_DEVICES.update(f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³")


def _truncate(value: str, limit: int) -> str:
    units = 0
    result = []
    for character in value:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > limit:
            break
        # A lone UTF-16 surrogate cannot be written as a normal UTF-8 path.
        if 0xD800 <= ord(character) <= 0xDFFF:
            continue
        result.append(character)
        units += width
    return "".join(result)


def safe_stem(name: str) -> str:
    """Keep a title readable while producing a bounded, safe Windows stem."""
    if not isinstance(name, str):
        raise TypeError("音效名称应为文字。")
    stem = "".join(character for character in name if ord(character) >= 32)
    stem = stem.translate(_REPLACEMENTS).strip().rstrip(" .")
    stem = _truncate(stem, MAX_STEM_UNITS).rstrip(" .") or "音效"
    if stem.split(".", 1)[0].rstrip(" .").upper() in _DEVICES:
        stem = "_" + stem
    return _truncate(stem, MAX_STEM_UNITS).rstrip(" .")


def _stem_and_suffix(name: str, suffix: str) -> tuple[str, str]:
    if not isinstance(name, str):
        raise TypeError("音效名称应为文字。")
    suffix = suffix.lower()
    if suffix not in (".mp3", ".wav"):
        raise ValueError("音效文件应为 MP3 或 WAV。")
    title = name.strip().rstrip(" .")
    if title.casefold().endswith(suffix):
        title = title[:-len(suffix)]
    return safe_stem(title), suffix


def _numbered_filename(stem: str, suffix: str, number: int) -> str:
    marker = f" ({number})"
    base = _truncate(stem, MAX_STEM_UNITS - len(marker)).rstrip(" .") or "音效"
    return base + marker + suffix


def allocate_filename(name: str, suffix: str, reserved: set[str]) -> str:
    """Reserve a unique basename. ``reserved`` stores case-folded basenames."""
    stem, suffix = _stem_and_suffix(name, suffix)
    candidate = stem + suffix
    number = 2
    while candidate.casefold() in reserved:
        candidate = _numbered_filename(stem, suffix, number)
        number += 1
    reserved.add(candidate.casefold())
    return candidate


def match_filename(name: str, suffix: str, basename: str) -> str | None:
    """Return the desired casing when a managed basename fits this title."""
    stem, suffix = _stem_and_suffix(name, suffix)
    canonical = stem + suffix
    if basename.casefold() == canonical.casefold():
        return canonical
    numbered = re.search(r" \(([0-9]+)\)(\.[^.]+)$", basename)
    if numbered is None or numbered.group(2).casefold() != suffix:
        return None
    digits = numbered.group(1)
    number = int(digits)
    if number < 2 or str(number) != digits or len(digits) + 3 > MAX_STEM_UNITS - 2:
        return None
    candidate = _numbered_filename(stem, suffix, number)
    return candidate if basename.casefold() == candidate.casefold() else None
