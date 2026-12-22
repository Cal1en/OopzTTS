from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QMimeData, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QFocusEvent, QGuiApplication, QInputMethodEvent, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSlider, QVBoxLayout, QWidget


class SpeakEdit(QPlainTextEdit):
    """A chat composer that keeps IME confirmation separate from submission."""

    submitted = Signal(str)
    compositionStarted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._composing = False
        self._ime_commit_pending = False
        self._ime_commit_timer = QTimer(self)
        self._ime_commit_timer.setSingleShot(True)
        self._ime_commit_timer.setInterval(80)
        self._ime_commit_timer.timeout.connect(self._clear_commit_guard)
        self.setPlaceholderText("输入你想说的话…")
        self.setAccessibleName("语音文本输入框")
        self.setTabChangesFocus(True)

    def _clear_commit_guard(self):
        self._ime_commit_pending = False

    def inputMethodEvent(self, event: QInputMethodEvent):
        was_composing = self._composing
        self._composing = bool(event.preeditString())
        if self._composing and not was_composing:
            self.compositionStarted.emit()
        if was_composing and not self._composing and event.commitString():
            # Some Windows IMEs deliver the commit immediately before Enter.
            # Release/non-Enter input clears this guard; a timer handles mouse
            # candidate selection without consuming a later deliberate send.
            self._ime_commit_pending = True
            self._ime_commit_timer.start()
        super().inputMethodEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.isAutoRepeat():
                event.accept()
                return
            if self._composing or self._ime_commit_pending:
                if self._composing:
                    QGuiApplication.inputMethod().commit()
                self._clear_commit_guard()
                event.accept()
                return
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            text = self.toPlainText().strip()
            if text:
                self.submitted.emit(text)
            event.accept()
            return
        self._clear_commit_guard()
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent):
        if not event.isAutoRepeat():
            self._clear_commit_guard()
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event: QFocusEvent):
        super().focusOutEvent(event)
        self._composing = False
        self._clear_commit_guard()


class LevelMeter(QWidget):
    """A real-value vertical meter; inputs are application-estimate dBFS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rms_db = -math.inf
        self.peak_db = -math.inf
        self._held_peak = -math.inf
        self._held_at = 0.0
        self.setFixedWidth(13)
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("应用内音频电平估计")
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(100)
        self._hold_timer.timeout.connect(self._expire_hold)
        self._hold_timer.start()

    @staticmethod
    def _finite_level(value: float) -> float:
        value = float(value)
        if math.isnan(value):
            return -math.inf
        return min(3.0, value)

    def set_levels(self, rms_db: float, peak_db: float):
        self.rms_db = self._finite_level(rms_db)
        self.peak_db = self._finite_level(peak_db)
        now = time.monotonic()
        if self.rms_db == self.peak_db == -math.inf:
            self._held_peak = -math.inf
        elif self.peak_db >= self._held_peak or now - self._held_at >= 1.0:
            self._held_peak = self.peak_db
            self._held_at = now
        self.update()

    def _expire_hold(self):
        if time.monotonic() - self._held_at >= 1.0 and self._held_peak != self.peak_db:
            self._held_peak = self.peak_db
            self._held_at = time.monotonic()
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        area = QRectF(2, 2, self.width() - 4, self.height() - 4)
        painter.fillRect(area, QColor("#0a1116"))
        fraction = max(0.0, min(1.0, (self.rms_db + 60.0) / 60.0))
        fill_height = area.height() * fraction
        color = QColor("#4db99d")
        if self.rms_db >= -18:
            color = QColor("#18d1ff")
        if self.rms_db >= -6:
            color = QColor("#e8c86b")
        if self.rms_db >= -1:
            color = QColor("#f28374")
        painter.fillRect(QRectF(area.left(), area.bottom() - fill_height, area.width(), fill_height), color)
        painter.setPen(QPen(QColor("#263946"), 1))
        for db in (-48, -36, -24, -12):
            y = area.bottom() - area.height() * ((db + 60) / 60)
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        if self._held_peak > -60:
            y = area.bottom() - area.height() * max(0.0, min(1.0, (self._held_peak + 60) / 60))
            peak_color = "#ff8172" if self._held_peak >= -1 else "#d9f6ff"
            painter.setPen(QPen(QColor(peak_color), 2))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        if self.peak_db >= 0:
            painter.fillRect(QRectF(1, 0, self.width() - 2, 3), QColor("#ff6d5c"))


class _Fader(QSlider):
    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(0)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class MixerStrip(QFrame):
    gainChanged = Signal(float)
    muteChanged = Signal(bool)

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("MixerStrip")
        self.setMinimumWidth(72)
        self.setMaximumWidth(100)
        self.db = 0.0
        self.muted = False
        self.setAccessibleName(f"{title}音量推子")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(9, 8, 9, 8)
        outer.setSpacing(3)
        title_label = QLabel(title)
        title_label.setObjectName("FaderTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(title_label)
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("FaderSubtitle")
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(subtitle_label)
        self.value_label = QLabel("0 dB")
        self.value_label.setObjectName("FaderValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.value_label)
        middle = QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(6)
        self.slider = _Fader(Qt.Orientation.Vertical)
        self.slider.setRange(-61, 0)
        self.slider.setValue(0)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(6)
        self.slider.setMinimumHeight(90)
        self.slider.setAccessibleName(f"{title}推子，0 dB 为原音量，双击恢复")
        self.slider.setToolTip("0 dB = 原音量 · 最底端静音 · 双击恢复 0 dB")
        middle.addWidget(self.slider, 1)
        self.meter = LevelMeter()
        middle.addWidget(self.meter)
        outer.addLayout(middle, 1)
        self.mute_button = QPushButton("M")
        self.mute_button.setObjectName("MuteButton")
        self.mute_button.setCheckable(True)
        self.mute_button.setAccessibleName(f"{title}静音")
        self.mute_button.setToolTip("静音 / 恢复；保留推子位置")
        outer.addWidget(self.mute_button)
        self.slider.valueChanged.connect(self._slider_changed)
        self.mute_button.toggled.connect(self._mute_changed)

    def _slider_changed(self, value: int):
        self.db = -math.inf if value == -61 else float(value)
        self.value_label.setText("−∞ dB" if not math.isfinite(self.db) else f"{self.db:g} dB")
        self.gainChanged.emit(self.db)

    def _mute_changed(self, muted: bool):
        self.muted = muted
        self.muteChanged.emit(muted)

    def set_gain(self, db: float):
        numeric_db = float(db)
        value = -61 if not math.isfinite(numeric_db) or numeric_db <= -61 else round(max(-60, min(0, numeric_db)))
        self.slider.setValue(value)

    def set_muted(self, muted: bool):
        self.mute_button.setChecked(bool(muted))

    def set_levels(self, rms_db: float, peak_db: float):
        self.meter.set_levels(rms_db, peak_db)


class SoundCard(QFrame):
    MIME_TYPE = "application/x-oopz-sound-id"
    playRequested = Signal()
    saveRequested = Signal()
    editRequested = Signal()
    deleteRequested = Signal()

    def __init__(self, name: str, detail: str = "", online: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("SoundCard")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(76)
        self.drag_identifier = ""
        self._press_position = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(f"音效：{name}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(9, 6, 9, 6)
        outer.setSpacing(3)
        heading = QHBoxLayout()
        heading.setSpacing(8)
        self.indicator = QLabel("◩")
        self.indicator.setProperty("role", "accent")
        self.indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        heading.addWidget(self.indicator)
        self.name_label = QLabel(name)
        self.name_label.setWordWrap(True)
        self.name_label.setMinimumWidth(0)
        self.name_label.setMaximumHeight(30)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setProperty("role", "section")
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.name_label.setToolTip(name)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        heading.addWidget(self.name_label, 1)
        self.hotkey_label = QLabel()
        self.hotkey_label.setProperty("role", "accent")
        self.hotkey_label.setTextFormat(Qt.TextFormat.PlainText)
        self.hotkey_label.setMaximumWidth(116)
        self.hotkey_label.setMaximumHeight(18)
        self.hotkey_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hotkey_label.hide()
        heading.addWidget(self.hotkey_label)
        outer.addLayout(heading)
        self.detail_label = QLabel(detail)
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label.setProperty("role", "muted")
        self.detail_label.setWordWrap(False)
        self.detail_label.setMinimumWidth(0)
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_label.setMaximumHeight(16)
        self.detail_label.setToolTip(detail)
        self.detail_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.play_button = QPushButton("▶  播放")
        self.play_button.setProperty("variant", "primary")
        self.play_button.setToolTip("加入播放队列；连接 Oopz 伴奏后频道可听")
        self.play_button.clicked.connect(lambda checked=False: self.playRequested.emit())
        actions.addWidget(self.play_button)
        actions.addWidget(self.detail_label, 1)
        if online:
            self.save_button = QPushButton("＋ 收藏")
            self.save_button.clicked.connect(lambda checked=False: self.saveRequested.emit())
            actions.addWidget(self.save_button)
        else:
            self.edit_button = QPushButton("编辑")
            self.edit_button.setProperty("variant", "ghost")
            self.edit_button.clicked.connect(lambda checked=False: self.editRequested.emit())
            actions.addWidget(self.edit_button)
            self.delete_button = QPushButton("移除")
            self.delete_button.setProperty("variant", "ghost")
            self.delete_button.clicked.connect(lambda checked=False: self.deleteRequested.emit())
            actions.addWidget(self.delete_button)
        outer.addLayout(actions)

    def set_hotkey_text(self, text):
        self.hotkey_label.setToolTip(text)
        self.hotkey_label.setText(self.hotkey_label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 116))
        self.hotkey_label.setVisible(bool(text))

    def set_drag_identifier(self, identifier):
        self.drag_identifier = identifier
        self.indicator.setText("⠿")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.name_label.setToolTip(self.name_label.text() + "\n拖动标题或空白处排序")
        for action in self.findChildren(QPushButton):
            action.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.drag_identifier:
            self._press_position = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_position is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._press_position).manhattanLength() >= QApplication.startDragDistance():
                self._press_position = None
                mime = QMimeData()
                mime.setData(self.MIME_TYPE, self.drag_identifier.encode("utf-8"))
                # The window outlives cards refreshed during a library import.
                drag = QDrag(self.window())
                drag.setMimeData(mime)
                drag.setPixmap(self.grab())
                event.accept()
                drag.exec(Qt.DropAction.MoveAction)
                drag.deleteLater()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press_position = None
        super().mouseReleaseEvent(event)


class SoundGrid(QScrollArea):
    orderChanged = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport().setAcceptDrops(True)
        self.cards = []
        self.columns = 0
        self.content = QWidget()
        self.grid = QGridLayout(self.content)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.content)
        self.marker = QFrame(self.viewport())
        self.marker.setStyleSheet("background: #18d1ff; border: none;")
        self.marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.marker.hide()
        self._drag_point = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(40)
        self._scroll_timer.timeout.connect(self._auto_scroll)

    def set_cards(self, cards, empty_text=""):
        while self.grid.count():
            widget = self.grid.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        self.cards = list(cards)
        if not self.cards:
            empty = QLabel(empty_text)
            empty.setWordWrap(True)
            empty.setProperty("role", "muted")
            self.grid.addWidget(empty, 0, 0)
        self._relayout()

    def _relayout(self):
        previous_columns = self.columns
        self.columns = max(1, (self.viewport().width() + 8) // 194)
        for column in range(max(previous_columns, self.columns)):
            self.grid.setColumnStretch(column, 1 if column < self.columns else 0)
        for _, card in self.cards:
            self.grid.removeWidget(card)
        for index, (_, card) in enumerate(self.cards):
            self.grid.addWidget(card, index // self.columns, index % self.columns)
            card.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "grid"):
            self._relayout()

    def _source(self, event):
        raw = bytes(event.mimeData().data(SoundCard.MIME_TYPE))
        identifier = raw.decode("utf-8", errors="replace")
        return identifier if any(key == identifier for key, _ in self.cards) else None

    def dragEnterEvent(self, event):
        if self._source(event):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            self._scroll_timer.start()
        else:
            event.ignore()

    def insertion_index(self, point):
        for index, (_, card) in enumerate(self.cards):
            rect = card.geometry()
            if point.y() < rect.top():
                return index
            if point.y() <= rect.bottom():
                if self.columns == 1:
                    return index if point.y() < rect.center().y() else index + 1
                if point.x() <= rect.center().x():
                    return index
                if point.x() <= rect.right():
                    return index + 1
        return len(self.cards)

    def _show_marker(self):
        point = self.content.mapFrom(self.viewport(), self._drag_point)
        index = self.insertion_index(point)
        if not self.cards:
            return
        card = self.cards[min(index, len(self.cards) - 1)][1]
        rect = card.geometry()
        origin = self.content.mapTo(self.viewport(), rect.topLeft())
        if self.columns == 1:
            y = origin.y() + (rect.height() if index == len(self.cards) else 0)
            self.marker.setGeometry(origin.x(), y - 2, rect.width(), 3)
        else:
            x = origin.x() + (rect.width() if index == len(self.cards) else 0)
            self.marker.setGeometry(x - 2, origin.y(), 3, rect.height())
        self.marker.show()
        self.marker.raise_()

    def dragMoveEvent(self, event):
        if not self._source(event):
            event.ignore()
            return
        self._drag_point = event.position().toPoint()
        self._show_marker()
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def _auto_scroll(self):
        if self._drag_point is None:
            return
        y = self._drag_point.y()
        direction = -1 if y < 30 else 1 if y > self.viewport().height() - 30 else 0
        if direction:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + direction * 14)
            self._show_marker()

    def _end_drag(self):
        self._drag_point = None
        self._scroll_timer.stop()
        self.marker.hide()

    def dragLeaveEvent(self, event):
        self._end_drag()
        event.accept()

    def dropEvent(self, event):
        source = self._source(event)
        self._end_drag()
        if source is None:
            event.ignore()
            return
        index = self.insertion_index(self.content.mapFrom(self.viewport(), event.position().toPoint()))
        old_index = next(i for i, (key, _) in enumerate(self.cards) if key == source)
        index -= old_index < index
        if old_index != index:
            self.cards.insert(index, self.cards.pop(old_index))
            self._relayout()
            self.orderChanged.emit([key for key, _ in self.cards])
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()
