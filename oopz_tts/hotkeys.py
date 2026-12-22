"""Physical-key bindings and a platform-independent, anchored-chord matcher.

Only configured scan codes and the current down state are retained. This module
never reconstructs typed text, registers system hotkeys, or changes game input.
"""
from __future__ import annotations

from dataclasses import dataclass
import os


def _key(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("快捷键必须使用物理键代码。")
    if not 0 < value <= 0xFFFF or value & 0xFF00 not in (0, 0xE000, 0xE100) or not 0 < (value & 0xFF) < 0x7F:
        raise ValueError("包含无法识别的物理键。")
    if value in (0xE02A, 0xE036):
        raise ValueError("此按键是系统生成的辅助键，不能绑定。")
    return value


def normalize_hotkey(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"prefixes", "trigger"}:
        raise ValueError("快捷键格式无效，请重新录制。")
    prefixes = value["prefixes"]
    if not isinstance(prefixes, (list, tuple)) or not prefixes:
        raise ValueError("请至少按住一个前缀键，再按触发键。")
    prefixes = sorted({_key(key) for key in prefixes})
    trigger = _key(value["trigger"])
    if trigger in prefixes:
        raise ValueError("前缀键和触发键不能相同。")
    return {"prefixes": prefixes, "trigger": trigger}


def hotkey_identity(value):
    value = normalize_hotkey(value)
    return None if value is None else (tuple(value["prefixes"]), value["trigger"])


_NAMES = {
    0x01: "Esc", 0x0E: "Backspace", 0x0F: "Tab", 0x1C: "Enter", 0x39: "空格",
    0x2A: "左 Shift", 0x36: "右 Shift", 0x1D: "左 Ctrl", 0xE01D: "右 Ctrl",
    0x38: "左 Alt", 0xE038: "右 Alt", 0xE05B: "左 Win", 0xE05C: "右 Win",
    0x3A: "CapsLock", 0x45: "NumLock", 0x46: "ScrollLock", 0xE145: "Pause",
    0xE037: "PrintScreen", 0xE05D: "菜单", 0xE01C: "小键盘 Enter",
    0x37: "小键盘 *", 0x4A: "小键盘 -", 0x4E: "小键盘 +", 0xE035: "小键盘 /",
    0x53: "小键盘 .", 0xE047: "Home", 0xE048: "↑", 0xE049: "PageUp",
    0xE04B: "←", 0xE04D: "→", 0xE04F: "End", 0xE050: "↓", 0xE051: "PageDown",
    0xE052: "Insert", 0xE053: "Delete",
    0x0C: "-", 0x0D: "=", 0x1A: "[", 0x1B: "]", 0x27: ";", 0x28: "'",
    0x29: "`", 0x2B: "\\", 0x33: ",", 0x34: ".", 0x35: "/",
}
for _scan, _letter in zip(range(0x10, 0x1A), "QWERTYUIOP"):
    _NAMES[_scan] = _letter
for _scan, _letter in zip(range(0x1E, 0x27), "ASDFGHJKL"):
    _NAMES[_scan] = _letter
for _scan, _letter in zip(range(0x2C, 0x33), "ZXCVBNM"):
    _NAMES[_scan] = _letter
for _scan, _digit in zip(range(0x02, 0x0C), "1234567890"):
    _NAMES[_scan] = _digit
for _scan, _digit in ((0x52, 0), (0x4F, 1), (0x50, 2), (0x51, 3), (0x4B, 4),
                      (0x4C, 5), (0x4D, 6), (0x47, 7), (0x48, 8), (0x49, 9)):
    _NAMES[_scan] = f"小键盘{_digit}"
for _number, _scan in enumerate(list(range(0x3B, 0x45)) + [0x57, 0x58], 1):
    _NAMES[_scan] = f"F{_number}"
for _number, _scan in enumerate(range(0x64, 0x70), 13):
    _NAMES[_scan] = f"F{_number}"


def key_name(code):
    code = _key(code)
    if code in _NAMES:
        return _NAMES[code]
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(80)
        extended = bool(code & 0xFF00)
        if ctypes.windll.user32.GetKeyNameTextW(((code & 0xFF) << 16) | (int(extended) << 24), buffer, 80):
            return buffer.value
    return f"键 {code:04X}"


def format_hotkey(value):
    try:
        value = normalize_hotkey(value)
    except (ValueError, TypeError):
        return "无效快捷键"
    if value is None:
        return "未设置"
    return " + ".join([*(key_name(key) for key in value["prefixes"]), key_name(value["trigger"])])


@dataclass(frozen=True)
class MatchResult:
    action: str | None = None
    conflict: bool = False
    recorded: dict | None = None


class ChordMatcher:
    """State machine; its owner serializes calls from UI and raw-input threads."""

    PAUSE = "__pause_hotkeys__"
    STOP = "__stop_all__"

    def __init__(self):
        self.devices = {}
        self.bindings = []
        self.enabled = True
        self.blocked = set()
        self.recording = False
        self.record_candidate = None

    @property
    def held(self):
        return set().union(*self.devices.values()) if self.devices else set()

    def configure(self, bindings, *, enabled=True):
        self.bindings = [(action, frozenset(binding["prefixes"]), binding["trigger"])
                         for action, binding in bindings]
        self.enabled = bool(enabled)
        self.rearm()

    def rearm(self):
        relevant = set()
        for _, prefixes, trigger in self.bindings:
            relevant.update(prefixes)
            relevant.add(trigger)
        self.blocked = ({(device, key) for device, key in self.blocked if key in relevant}
                        | {(device, key) for device, keys in self.devices.items() for key in keys if key in relevant})

    def reset(self):
        # Resume/overflow can lose a break notification. Preserve a release
        # barrier for known held binding keys, otherwise repeat makes could
        # become a new chord immediately after the reset.
        relevant = {key for _, prefixes, trigger in self.bindings for key in (*prefixes, trigger)}
        self.blocked.update((device, key) for device, keys in self.devices.items() for key in keys
                            if self.recording or key in relevant)
        self.devices.clear()
        self.record_candidate = None

    def remove_device(self, device):
        self.devices.pop(device, None)
        self.blocked = {(d, key) for d, key in self.blocked if d != device}
        self.record_candidate = None

    def begin_recording(self):
        self.recording = True
        self.record_candidate = None
        # Ignore all keys already down before the user selected Record.
        self.blocked = {(device, key) for device, keys in self.devices.items() for key in keys}

    def cancel_recording(self):
        self.recording = False
        self.record_candidate = None
        self.rearm()

    def event(self, device, key, down):
        key = _key(key)
        keys = self.devices.setdefault(device, set())
        was_down = key in keys
        if down:
            if was_down:
                return MatchResult()
            before = self.held
            keys.add(key)
        else:
            keys.discard(key)
            if not keys:
                self.devices.pop(device, None)
            self.blocked.discard((device, key))
            if self.recording and not self.held and not self.blocked and self.record_candidate is not None:
                candidate = self.record_candidate
                self.record_candidate = None
                # Stay in recording mode until the UI closes the recorder;
                # another ordinary key must not accidentally play an effect.
                return MatchResult(recorded=candidate)
            return MatchResult()
        if self.blocked:
            return MatchResult()
        if self.recording:
            self.record_candidate = ({"prefixes": sorted(before - {key}), "trigger": key}
                                     if before - {key} else None)
            return MatchResult()
        candidates = [(action, prefixes) for action, prefixes, trigger in self.bindings
                      if trigger == key and prefixes.issubset(before)
                      and (self.enabled or action in (self.PAUSE, self.STOP))]
        if not candidates:
            return MatchResult()
        # A stop request must not turn into another effect merely because an
        # additional game movement/modifier key is also being held.
        if any(action == self.STOP for action, _ in candidates):
            return MatchResult(action=self.STOP)
        best = max(len(prefixes) for _, prefixes in candidates)
        winners = [action for action, prefixes in candidates if len(prefixes) == best]
        if len(winners) != 1:
            return MatchResult(conflict=True)
        return MatchResult(action=winners[0])
