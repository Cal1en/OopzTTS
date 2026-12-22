"""Qt bridge for Raw Input: parsing stays off the UI thread, actions do not."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot

from .hotkeys import ChordMatcher, hotkey_identity, normalize_hotkey
from .hotkeys_win32 import RawKeyboardBackend


class HotkeyService(QObject):
    soundRequested = Signal(str)
    pauseRequested = Signal(bool)
    stopRequested = Signal()
    statusChanged = Signal(str)
    recorded = Signal(object)
    _queued = Signal(object)

    def __init__(self, parent=None, guard=None, backend_factory=None):
        super().__init__(parent)
        self._guard = guard
        self._lock = threading.RLock()
        self._matcher = ChordMatcher()
        self._epoch = 0
        # Toggling effect shortcuts invalidates queued playback, but must not
        # discard an intentional Stop already waiting on the UI thread.
        self._stop_epoch = 0
        self._configuration = None
        self._closed = False
        self._diagnostics = []
        self._startup_error = None
        self._queued.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        factory = backend_factory or RawKeyboardBackend
        self._backend = factory(self._raw_event, self._reset, self._backend_status)

    @property
    def is_recording(self):
        with self._lock:
            return self._matcher.recording

    @property
    def listening(self):
        return bool(not self._closed and self._backend.running)

    @property
    def enabled(self):
        with self._lock:
            return self._matcher.enabled

    def configure(self, sounds, *, enabled=True, pause_binding=None, stop_binding=None):
        diagnostics = []
        proposed = []
        for sound in sounds:
            name = str(sound.get('name', '音效'))
            identifier = sound.get('id')
            if not isinstance(identifier, str) or not identifier or identifier in (ChordMatcher.PAUSE, ChordMatcher.STOP):
                diagnostics.append(f'「{name}」的快捷键标识无效，已停用。')
                continue
            try:
                binding = normalize_hotkey(sound.get('hotkey'))
            except (ValueError, TypeError):
                diagnostics.append(f'「{name}」的快捷键无效，请重新录制。')
                continue
            if binding is not None:
                proposed.append((identifier, binding, name))
        try:
            pause = normalize_hotkey(pause_binding)
            if pause is not None:
                proposed.append((ChordMatcher.PAUSE, pause, '暂停／恢复快捷键'))
        except (ValueError, TypeError):
            diagnostics.append('暂停／恢复组合无效，请重新录制。')
        try:
            stop = normalize_hotkey(stop_binding)
            if stop is not None:
                proposed.append((ChordMatcher.STOP, stop, '停止全部快捷键'))
        except (ValueError, TypeError):
            diagnostics.append('停止全部组合无效，请重新录制。')
        grouped = {}
        for item in proposed:
            grouped.setdefault(hotkey_identity(item[1]), []).append(item)
        accepted = []
        for items in grouped.values():
            if len(items) != 1:
                diagnostics.append('快捷键重复，相关绑定已停用：' + '、'.join(item[2] for item in items))
            else:
                action, binding, _ = items[0]
                accepted.append((action, binding))
        # A card reorder or name change does not disarm an otherwise unchanged
        # keyboard configuration. Only actual binding/state changes invalidate.
        configuration = (tuple(sorted((action, hotkey_identity(binding)) for action, binding in accepted)), bool(enabled))
        with self._lock:
            if self._closed:
                return diagnostics
            if configuration != self._configuration:
                self._epoch += 1
                if self._configuration is None or configuration[0] != self._configuration[0]:
                    self._stop_epoch += 1
                disable_only = (self._configuration is not None
                                and configuration[0] == self._configuration[0]
                                and self._configuration[1] and not configuration[1]
                                and not self._matcher.recording)
                if disable_only:
                    # Pausing cannot start an effect. Keep existing recovery
                    # barriers, but allow a still-held prefix to issue Stop.
                    self._matcher.enabled = False
                else:
                    self._matcher.cancel_recording()
                    self._matcher.configure(accepted, enabled=enabled)
                self._configuration = configuration
            self._diagnostics = diagnostics
        startup_error = self._startup_error or self._backend.last_error
        if startup_error:
            self.statusChanged.emit(startup_error)
        elif diagnostics:
            self.statusChanged.emit(diagnostics[0])
        elif not accepted:
            self.statusChanged.emit('尚未设置音效快捷键')
        elif not enabled:
            has_stop = any(action == ChordMatcher.STOP for action, _ in accepted)
            self.statusChanged.emit('音效快捷键已暂停 · 停止全部仍可用' if has_stop else '音效快捷键已暂停')
        elif self.listening:
            self.statusChanged.emit('快捷键已启用 · 后台监听就绪')
        else:
            self.statusChanged.emit('快捷键已配置 · 监听未启动')
        return diagnostics

    def start(self):
        with self._lock:
            if self._closed:
                return False
        if self._backend.running:
            return True
        try:
            started = bool(self._backend.start())
        except Exception as error:
            self._startup_error = f'全局快捷键监听失败：{error}'
            started = False
        if started:
            self._startup_error = None
        else:
            self._startup_error = self._startup_error or self._backend.last_error or '全局快捷键监听未启动，请重试。'
            self.statusChanged.emit(self._startup_error)
        return started

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._epoch += 1
            self._stop_epoch += 1
            self._matcher.cancel_recording()
            self._matcher.reset()
        # The raw thread can be inside a callback waiting for _lock. Never
        # retain the lock while joining it.
        stopped = self._backend.close()
        if stopped is False:
            self.statusChanged.emit('键盘监听尚未结束，退出后将自动释放。')

    def invalidate(self):
        """Drop queued actions, and require held binding keys to be released."""
        with self._lock:
            self._epoch += 1
            self._stop_epoch += 1
            self._matcher.record_candidate = None
            self._matcher.rearm()

    def begin_recording(self):
        with self._lock:
            if self._closed:
                return False
            self._epoch += 1
            self._stop_epoch += 1
            self._matcher.begin_recording()
        started = self.start()
        if not started:
            self.cancel_recording()
            self.statusChanged.emit(self._startup_error or self._backend.last_error or '无法开始录制，请重新启用键盘监听。')
        return started

    def cancel_recording(self):
        with self._lock:
            self._epoch += 1
            self._stop_epoch += 1
            self._matcher.cancel_recording()

    def feed_event(self, key: int, down: bool, *, device=1):
        """Feed the matcher only; this never sends a key to Windows or a game.

        The real Raw Input backend and isolated acceptance tests use this same
        path. All resulting UI actions still pass the queued generation guard.
        """
        with self._lock:
            if self._closed:
                return
            result = self._matcher.event(device, key, bool(down))
            epoch = self._epoch
            if result.recorded is not None:
                self._queued.emit(('recorded', result.recorded, epoch))
            elif result.conflict:
                self._queued.emit(('conflict', None, epoch))
            elif result.action is not None:
                if result.action == ChordMatcher.STOP:
                    self._queued.emit(('stop', None, self._stop_epoch))
                else:
                    self._queued.emit(('action', result.action, epoch))

    def _raw_event(self, device, key, down):
        self.feed_event(key, down, device=device)

    def _reset(self, reason, device=None):
        with self._lock:
            if self._closed:
                return
            self._epoch += 1
            self._stop_epoch += 1
            if device is None:
                self._matcher.reset()
            else:
                self._matcher.remove_device(device)
                self._matcher.rearm()
            epoch = self._epoch
        self._queued.emit(('status', reason, epoch))

    def _backend_status(self, message):
        with self._lock:
            if self._closed:
                return
            epoch = self._epoch
        self._queued.emit(('status', message, epoch))

    @Slot(object)
    def _deliver(self, event):
        kind, value, epoch = event
        with self._lock:
            expected = self._stop_epoch if kind == 'stop' else self._epoch
            if self._closed or epoch != expected:
                return
            enabled = self._matcher.enabled
            recording = self._matcher.recording
        if kind == 'status':
            self.statusChanged.emit(value)
            return
        if kind == 'recorded':
            if recording:
                self.recorded.emit(value)
            return
        if recording:
            return
        if kind == 'stop':
            # Stopping is also useful while editing speech text or in a modal
            # dialog. Recording alone suppresses all command combinations.
            self.stopRequested.emit()
            return
        if self._guard is not None:
            try:
                if not self._guard():
                    return
            except Exception:
                return
        if kind == 'conflict':
            self.statusChanged.emit('同时匹配了多组快捷键，本次没有播放；请松开多余的前缀键。')
        elif value == ChordMatcher.PAUSE:
            self.pauseRequested.emit(not enabled)
        elif enabled:
            self.soundRequested.emit(value)
