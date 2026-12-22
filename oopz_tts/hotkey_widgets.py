"""Keyboard-combination recording controls; no keystrokes are synthesized."""
from __future__ import annotations

from copy import deepcopy
import weakref

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .hotkeys import format_hotkey, normalize_hotkey


def binding_text(value):
    try:
        return format_hotkey(value) if value else "未设置"
    except (TypeError, ValueError, KeyError):
        return "无效快捷键，请重新录制"


class HotkeyRecorderField(QWidget):
    """A draft binding. It never saves or activates a binding by itself."""

    bindingChanged = Signal(object)
    recordingChanged = Signal(bool)
    _active = None

    def __init__(self, value=None, service=None, parent=None):
        super().__init__(parent)
        self._value = deepcopy(value)
        self._service = None
        self._recording = False
        self.dirty = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.preview = QLabel(binding_text(value))
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setWordWrap(True)
        self.preview.setMinimumWidth(70)
        row.addWidget(self.preview, 1)
        self.record_button = QPushButton("录制")
        self.record_button.setProperty("variant", "ghost")
        self.record_button.clicked.connect(self.start_recording)
        row.addWidget(self.record_button)
        self.clear_button = QPushButton("清除")
        self.clear_button.setProperty("variant", "ghost")
        self.clear_button.clicked.connect(self.clear_binding)
        row.addWidget(self.clear_button)
        self.cancel_button = QPushButton("取消录制")
        self.cancel_button.clicked.connect(self.cancel_recording)
        self.cancel_button.hide()
        row.addWidget(self.cancel_button)
        outer.addLayout(row)
        self.hint = QLabel("按住一个或多个前缀键，再点触发键，全部松开结束。")
        self.hint.setProperty("role", "muted")
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        outer.addWidget(self.hint)
        app = QApplication.instance()
        app.installEventFilter(self)
        app.focusChanged.connect(self._focus_changed)
        app.applicationStateChanged.connect(self._application_state_changed)
        self.set_service(service)

    @property
    def recording(self):
        return self._recording

    def value(self):
        return deepcopy(self._value)

    def set_value(self, value):
        self.cancel_recording()
        self._value = deepcopy(value)
        self.dirty = False
        self.preview.setText(binding_text(value))
        self.preview.setToolTip(self.preview.text())

    def set_service(self, service):
        if self._service is service:
            return
        self.cancel_recording()
        if self._service is not None:
            try:
                self._service.recorded.disconnect(self._recorded)
            except (RuntimeError, TypeError):
                pass
        self._service = service
        if service is not None:
            service.recorded.connect(self._recorded)

    def start_recording(self):
        if self._service is None:
            self.hint.setText("键盘监听尚未就绪，请稍后重试。")
            return
        previous = self._active() if self._active is not None else None
        if previous is not None and previous is not self:
            try:
                previous.cancel_recording()
            except RuntimeError:
                pass
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._recording = True
        type(self)._active = weakref.ref(self)
        self._refresh_recording_controls()
        self.recordingChanged.emit(True)
        self.preview.setText("等待按键…")
        self.hint.setText("正在录制；全部松开后显示结果。取消请点“取消录制”。")
        try:
            if self._service.begin_recording() is False:
                self.cancel_recording()
                self.hint.setText("键盘监听未能启动，请查看设置中的监听状态后重试。")
        except (OSError, RuntimeError, ValueError) as error:
            self.cancel_recording()
            self.hint.setText(f"无法开始录制：{error}")

    def cancel_recording(self):
        was_recording = self._recording
        self._recording = False
        active = self._active() if self._active is not None else None
        if active is self:
            type(self)._active = None
        if was_recording and self._service is not None:
            self._service.cancel_recording()
        self._refresh_recording_controls()
        if was_recording:
            self.recordingChanged.emit(False)
        self.preview.setText(binding_text(self._value))
        self.preview.setToolTip(self.preview.text())
        self.hint.setText("按住一个或多个前缀键，再点触发键，全部松开结束。")

    def clear_binding(self):
        self.cancel_recording()
        self._value = None
        self.dirty = True
        self.preview.setText("未设置")
        self.preview.setToolTip("")
        self.bindingChanged.emit(None)

    def _recorded(self, value):
        if not self._recording:
            return
        try:
            binding = normalize_hotkey(value)
            if binding is None:
                raise ValueError("请同时按住前缀键和触发键，至少两个不同按键。")
        except (TypeError, ValueError) as error:
            self.cancel_recording()
            self.hint.setText(str(error))
            return
        self.cancel_recording()
        self._value = binding
        self.dirty = True
        self.preview.setText(binding_text(binding))
        self.preview.setToolTip(self.preview.text())
        self.hint.setText("已录制；点击保存后才会生效。")
        self.bindingChanged.emit(deepcopy(binding))

    def _refresh_recording_controls(self):
        self.record_button.setEnabled(not self._recording)
        self.clear_button.setEnabled(not self._recording)
        self.cancel_button.setVisible(self._recording)

    def _focus_changed(self, _old, current):
        if self._recording and current is not None and current is not self and not self.isAncestorOf(current):
            self.cancel_recording()

    def _application_state_changed(self, state):
        if self._recording and state != Qt.ApplicationState.ApplicationActive:
            self.cancel_recording()

    def eventFilter(self, watched, event):
        if self._recording:
            kind = event.type()
            if kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride):
                # Raw Input handles the physical keys. Swallow only this app's
                # Qt events, so Esc/Enter/Tab cannot close or navigate the form.
                if isinstance(watched, QWidget) and watched.window() is self.window():
                    event.accept()
                    return True
            if kind == QEvent.Type.WindowDeactivate and watched is self.window():
                self.cancel_recording()
            elif kind == QEvent.Type.Hide and watched is self:
                self.cancel_recording()
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        self.cancel_recording()
        super().closeEvent(event)
