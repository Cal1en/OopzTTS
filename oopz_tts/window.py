from __future__ import annotations

import math
import logging
import tempfile
import threading
import wave
from collections import deque
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton,
    QPlainTextEdit, QScrollArea, QSizePolicy, QSlider, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from .models import AppPaths, Cancelled, DEFAULT_ONLINE_TIMEOUT, ONLINE_TIMEOUTS, PlaybackJob, VOICES, is_local_voice
from .audio import PROCESSING_VERSION
from .online import MyinstantsClient, download_audio
from .playback import PlaybackController
from .voice_pack import VoicePackError
from .video import extract_mp3
from .widgets import MixerStrip, SoundCard, SoundGrid, SpeakEdit
from .hotkey_service import HotkeyService
from .hotkeys import hotkey_identity, normalize_hotkey
from .hotkey_widgets import HotkeyRecorderField, binding_text
from .storage import KEEP_HOTKEY


def label(text, role="", wrap=False):
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback, role=""):
    widget = QPushButton(text)
    if role:
        widget.setProperty("variant", role)
    widget.clicked.connect(callback)
    return widget


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def scroll_panel(content):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(content)
    return scroll


class ConsoleColumns(QHBoxLayout):
    # The body has stretchable panes. Let QScrollArea shrink them down to
    # minimumSizeHint before scrolling, including when a child label wraps.
    def hasHeightForWidth(self):
        return False


class MainWindow(QMainWindow):
    _pack_progress = Signal(object, int, int)
    _library_progress = Signal(object, str)

    def __init__(self, storage, audio_service, paths: AppPaths):
        super().__init__()
        self.storage = storage
        self.settings = dict(storage.settings)
        self.paths = paths
        self.controller = PlaybackController(audio_service, self.settings, self)
        self.client = MyinstantsClient()
        self.search_epoch = 0
        self.search_cancel = threading.Event()
        self.misc_cancel = threading.Event()
        self.library_jobs = deque()
        self.library_busy = False
        self._library_token = None
        self._migration_pending = False
        self._closing = False
        self._pack_cancel = None
        self._pack_state = "idle"
        self.online_page = 1
        self.online_query = ""
        self.online_count = 0
        self.last_prepared = None
        self._hotkeys_status = "尚未启动"
        self._hotkeys_issues = []
        self.setWindowTitle("OopzTTS · 语音与音效控制台")
        self.setMinimumSize(520, 320)
        self.resize(1080, 700)
        self.setAcceptDrops(True)
        self._build()
        self.hotkey_service = HotkeyService(self, guard=self._hotkeys_allowed)
        self.hotkeys_pause_field.set_service(self.hotkey_service)
        self.hotkeys_stop_field.set_service(self.hotkey_service)
        self.hotkey_service.soundRequested.connect(self._hotkey_sound_requested)
        self.hotkey_service.pauseRequested.connect(self._hotkey_pause_requested)
        self.hotkey_service.stopRequested.connect(self._hotkey_stop_requested)
        self.hotkey_service.statusChanged.connect(self._hotkeys_status_changed)
        self.controller.stopped.connect(self.hotkey_service.invalidate)
        self._connect()
        self.refresh_favorites()
        self.refresh_history()
        self.refresh_library()
        self.refresh_queue()
        self.refresh_calibration()
        self.refresh_library_location()
        self.library_cleanup_timer = QTimer(self)
        self.library_cleanup_timer.setInterval(1000)
        self.library_cleanup_timer.timeout.connect(self._try_library_cleanup)
        if self.storage.pending_library_cleanup:
            self.library_cleanup_timer.start()
        QApplication.instance().installEventFilter(self)
        QTimer.singleShot(0, self._normalize_legacy_filenames)

    def _build(self):
        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("appHeader")
        row = QHBoxLayout(header)
        row.setContentsMargins(24, 16, 24, 16)
        mark = label("V /", "brandMark")
        row.addWidget(mark)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("OOPZ / VOICE CONSOLE", "brand"))
        titles.addWidget(label("语音与音效控制台", "muted"))
        row.addLayout(titles)
        row.addStretch()
        row.addWidget(label("●  本地音频输出", "accent"))
        row.addSpacing(18)
        row.addWidget(label("DESKTOP  /  01", "micro"))
        outer.addWidget(header)

        body_host = QWidget()
        body = ConsoleColumns(body_host)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.navigation = QFrame()
        self.navigation.setObjectName("navigation")
        self.navigation.setFixedWidth(88)
        nav = QVBoxLayout(self.navigation)
        nav.setContentsMargins(10, 20, 10, 18)
        nav.setSpacing(12)
        self.nav_buttons = []
        for index, title in enumerate(("语音", "音效", "设置")):
            b = button(f"0{index + 1}\n{title}", lambda checked=False, i=index: self.change_page(i))
            b.setProperty("variant", "nav")
            b.setCheckable(True)
            b.setMinimumHeight(68)
            nav.addWidget(b)
            self.nav_buttons.append(b)
        nav.addStretch()
        nav.addWidget(label("VOICE\n     +\nSOUND", "micro"))
        body.addWidget(self.navigation)

        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")
        self.pages.addWidget(self._voice_page())
        self.pages.addWidget(self._sound_page())
        self.pages.addWidget(self._settings_page())
        body.addWidget(self.pages, 1)
        body.addWidget(self._right_rail())
        # Small logical screens at high Windows scaling can be shorter than the
        # console. Keep all body controls reachable while the footer stays put.
        self.body_scroll = scroll_panel(body_host)
        outer.addWidget(self.body_scroll, 1)

        footer = QFrame()
        footer.setObjectName("footer")
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(20, 10, 20, 10)
        self.status_label = label("就绪 · 在 Oopz 伴奏中选择 OopzTTS", "muted")
        self.status_label.setWordWrap(True)
        foot.addWidget(self.status_label, 1)
        self.stop_button = button("■  停止全部", self.controller.stop_all, "danger")
        self.stop_button.setMinimumWidth(120)
        foot.addWidget(self.stop_button)
        outer.addWidget(footer)
        self.change_page(0)

    def _page_layout(self, widget):
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 16, 24, 14)
        layout.setSpacing(9)
        return layout

    def _heading(self, layout, english, title, description):
        layout.addWidget(label(english, "eyebrow"))
        layout.addWidget(label(title, "heading"))
        layout.addWidget(label(description, "muted", True))

    def _voice_page(self):
        page = QWidget()
        layout = self._page_layout(page)
        self.voice_layout = layout
        self._heading(layout, "01 / VOICE SYNTHESIS", "把想说的话，交给声音。", "回车即朗读。所有播放都会输出到 Oopz 所选伴奏音源。")
        options = QHBoxLayout()
        self.voice_combo = QComboBox()
        self.voice_combo.setMinimumWidth(170)
        for title, voice in VOICES.items():
            self.voice_combo.addItem(title, voice)
        index = self.voice_combo.findData(self.settings.get("voice"))
        self.voice_combo.setCurrentIndex(max(0, index))
        options.addWidget(self.voice_combo, 1)
        options.addWidget(label("语速", "muted"))
        self.rate_slider = QSlider(Qt.Orientation.Horizontal)
        self.rate_slider.setRange(-50, 100)
        self.rate_slider.setValue(int(self.settings.get("rate", 0)))
        self.rate_slider.setMaximumWidth(115)
        options.addWidget(self.rate_slider)
        self.rate_label = label(f"{self.rate_slider.value():+d}%", "accent")
        self.rate_label.setMinimumWidth(42)
        options.addWidget(self.rate_label)
        layout.addLayout(options)

        self.pack_panel = QWidget()
        pack_row = QHBoxLayout(self.pack_panel)
        pack_row.setContentsMargins(0, 0, 0, 0)
        self.pack_info = label("", "muted", True)
        self.pack_info.setTextFormat(Qt.TextFormat.PlainText)
        self.pack_action = button("", self._pack_action_clicked, "ghost")
        pack_row.addWidget(self.pack_info, 1)
        pack_row.addWidget(self.pack_action)
        self.pack_panel.hide()
        layout.addWidget(self.pack_panel)

        heading = QHBoxLayout()
        heading.addWidget(label("常用语  /  QUICK PHRASES", "section"))
        heading.addStretch()
        heading.addWidget(button("＋ 添加", self.add_favorite, "ghost"))
        heading.addWidget(button("管理", self.manage_favorites, "ghost"))
        layout.addLayout(heading)
        favorites_host = QWidget()
        self.favorites_grid = QGridLayout(favorites_host)
        self.favorites_grid.setContentsMargins(0, 0, 0, 0)
        self.favorites_grid.setSpacing(8)
        self.favorites_scroll = scroll_panel(favorites_host)
        self.favorites_scroll.setMinimumHeight(76)
        self.favorites_scroll.setMaximumHeight(100)
        layout.addWidget(self.favorites_scroll)

        self.editor = SpeakEdit()
        self.editor.setObjectName("speechEditor")
        self.editor.setPlaceholderText("想说点什么？\n\n例如：我现在不方便开麦，我们打字聊。")
        self.editor.setMinimumHeight(100)
        layout.addWidget(self.editor, 2)
        submit = QHBoxLayout()
        submit.addWidget(label("ENTER 朗读   /   SHIFT + ENTER 换行", "micro"))
        submit.addStretch()
        submit.addWidget(button("朗读  ↗", self.submit_editor, "primary"))
        layout.addLayout(submit)

        history_bar = QHBoxLayout()
        history_bar.addWidget(label("最近说过  /  RECENT", "section"))
        history_bar.addStretch()
        history_bar.addWidget(button("收藏所选", self.favorite_history, "ghost"))
        history_bar.addWidget(button("清空", self.clear_history, "ghost"))
        layout.addLayout(history_bar)
        self.history_list = QListWidget()
        self.history_list.setMinimumHeight(48)
        self.history_list.setMaximumHeight(118)
        self.history_list.setToolTip("双击一条记录即可重播")
        layout.addWidget(self.history_list, 1)
        return page

    def _sound_page(self):
        page = QWidget()
        layout = self._page_layout(page)
        self._heading(layout, "02 / SOUND LIBRARY", "让气氛，有声有色。", "拖入 MP3 / WAV / MP4。视频会自动提取音频并加入音效库。")
        tabs = QHBoxLayout()
        self.local_tab = button("我的音效", lambda: self._sound_tab(0), "tab")
        self.online_tab = button("在线搜索", lambda: self._sound_tab(1), "tab")
        for tab in (self.local_tab, self.online_tab):
            tab.setCheckable(True)
            tabs.addWidget(tab)
        tabs.addStretch()
        self.hotkeys_badge = button("快捷键 · 启用", self._toggle_hotkeys, "ghost")
        self.hotkeys_badge.setToolTip("点击暂停或恢复全局快捷键；游戏仍会正常收到按键")
        tabs.addWidget(self.hotkeys_badge)
        self.import_button = button("＋ 导入文件", self.import_files, "ghost")
        self.import_link_button = button("链接", self.import_url, "ghost")
        tabs.addWidget(self.import_button)
        tabs.addWidget(self.import_link_button)
        layout.addLayout(tabs)
        self.library_status = label("", "muted")
        self.library_status.setTextFormat(Qt.TextFormat.PlainText)
        self.library_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.library_status.hide()
        layout.addWidget(self.library_status)
        self.sound_pages = QStackedWidget()

        local = QWidget()
        local_layout = QVBoxLayout(local)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(12)
        filters = QHBoxLayout()
        self.local_search = QLineEdit()
        self.local_search.setPlaceholderText("搜索我的音效…")
        self.group_filter = QComboBox()
        self.group_filter.setMinimumWidth(105)
        self.group_filter.addItem("全部分组")
        filters.addWidget(self.local_search, 1)
        filters.addWidget(self.group_filter)
        local_layout.addLayout(filters)
        self.sound_grid = SoundGrid()
        self.sound_grid.orderChanged.connect(self.reorder_sounds)
        self.sound_grid.setToolTip("拖动音效标题或空白处排序，顺序会自动保存")
        local_layout.addWidget(self.sound_grid, 1)
        self.sound_pages.addWidget(local)

        online = QWidget()
        online_layout = QVBoxLayout(online)
        online_layout.setContentsMargins(0, 0, 0, 0)
        online_layout.setSpacing(12)
        searches = QHBoxLayout()
        self.online_search = QLineEdit()
        self.online_search.setPlaceholderText("搜索音效名称，例如：vine boom、鸡你太美")
        self.search_button = button("搜索", lambda: self.search_online(1), "primary")
        searches.addWidget(self.online_search, 1)
        searches.addWidget(self.search_button)
        online_layout.addLayout(searches)
        self.search_info = label("MYINSTANTS / 官方接口 · 匿名每分钟最多 10 次请求", "micro", True)
        online_layout.addWidget(self.search_info)
        online_host = QWidget()
        self.online_grid = QGridLayout(online_host)
        self.online_grid.setContentsMargins(0, 0, 0, 0)
        self.online_grid.setSpacing(10)
        self.online_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        online_layout.addWidget(scroll_panel(online_host), 1)
        pagination = QHBoxLayout()
        self.previous_button = button("← 上一页", lambda: self.search_online(self.online_page - 1), "ghost")
        self.next_button = button("下一页 →", lambda: self.search_online(self.online_page + 1), "ghost")
        self.page_label = label("", "muted")
        pagination.addWidget(self.previous_button)
        pagination.addStretch()
        pagination.addWidget(self.page_label)
        pagination.addStretch()
        pagination.addWidget(self.next_button)
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        online_layout.addLayout(pagination)
        self.sound_pages.addWidget(online)
        layout.addWidget(self.sound_pages, 1)
        self._sound_tab(0)
        return page

    def _settings_page(self):
        page = QWidget()
        scroll_host = QWidget()
        layout = self._page_layout(scroll_host)
        self._heading(layout, "03 / SETTINGS & CALIBRATION", "先调准，再尽兴。", "本地电平是参考。真实频道响度，用接收端反馈来确认。")
        layout.addWidget(label("音效库位置  /  SOUND LIBRARY", "section"))
        folder_row = QHBoxLayout()
        self.library_path = QLineEdit()
        self.library_path.setReadOnly(True)
        self.library_path.setToolTip("本地导入、MP4 提取和在线收藏的音效统一保存到这里")
        self.library_select_button = button("选择文件夹", self.choose_library_directory, "ghost")
        self.library_open_button = button("打开文件夹", self.open_library_directory, "ghost")
        folder_row.addWidget(self.library_path, 1)
        folder_row.addWidget(self.library_select_button)
        folder_row.addWidget(self.library_open_button)
        layout.addLayout(folder_row)
        self.library_location_info = label("更换位置会一起迁移已有音效，保留名称、分组和排序。", "muted", True)
        self.library_location_info.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.library_location_info)
        layout.addWidget(label("全局音效快捷键  /  HOTKEYS", "section"))
        self.hotkeys_enabled_box = QCheckBox("启用全局音效快捷键")
        self.hotkeys_enabled_box.setChecked(bool(self.settings.get("hotkeys_enabled", True)))
        layout.addWidget(self.hotkeys_enabled_box)
        self.hotkeys_status_label = label(self._hotkeys_status, "muted", True)
        self.hotkeys_status_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hotkeys_status_label)
        layout.addWidget(label("在音效的“编辑”里设置组合。按住前缀键，再点触发键；最小化后仍有效。\n按键也会传给游戏。暂停快捷键只禁止新触发，不会停止当前声音。", "muted", True))
        pause_row = QHBoxLayout()
        pause_row.addWidget(label("暂停 / 恢复", "muted"))
        self.hotkeys_pause_field = HotkeyRecorderField(self.settings.get("hotkeys_pause"))
        pause_row.addWidget(self.hotkeys_pause_field, 1)
        self.hotkeys_pause_save = button("保存", self._save_pause_hotkey, "ghost")
        self.hotkeys_pause_field.recordingChanged.connect(lambda recording: self.hotkeys_pause_save.setEnabled(not recording))
        pause_row.addWidget(self.hotkeys_pause_save)
        layout.addLayout(pause_row)
        stop_row = QHBoxLayout()
        stop_row.addWidget(label("停止全部", "muted"))
        self.hotkeys_stop_field = HotkeyRecorderField(self.settings.get("hotkeys_stop"))
        stop_row.addWidget(self.hotkeys_stop_field, 1)
        self.hotkeys_stop_save = button("保存", self._save_stop_hotkey, "ghost")
        self.hotkeys_stop_field.recordingChanged.connect(lambda recording: self.hotkeys_stop_save.setEnabled(not recording))
        stop_row.addWidget(self.hotkeys_stop_save)
        layout.addLayout(stop_row)
        layout.addWidget(label("停止全部会立即停止当前声音、清空队列并取消准备中的任务。\n音效快捷键已暂停时，停止全部组合仍然有效。", "muted", True))
        layout.addWidget(label("语音与输出  /  OUTPUT", "section"))
        self.fallback_box = QCheckBox("在线语音失败或超时时，改用 Windows 中文音色")
        self.fallback_box.setChecked(bool(self.settings.get("offline_fallback", True)))
        layout.addWidget(self.fallback_box)
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(label("在线等待", "muted"))
        self.timeout_combo = QComboBox()
        for seconds in ONLINE_TIMEOUTS:
            self.timeout_combo.addItem(f"{seconds} 秒", seconds)
        self.timeout_combo.setToolTip("等待越短，网络慢时越早切换到 Windows 中文音色。关闭自动回退时，在线等待为 10 秒。")
        self._refresh_online_timeout()
        timeout_row.addWidget(self.timeout_combo)
        timeout_row.addStretch()
        layout.addLayout(timeout_row)
        device_row = QHBoxLayout()
        device_row.addWidget(label("播放设备", "muted"))
        self.device_combo = QComboBox()
        device_row.addWidget(self.device_combo, 1)
        device_row.addWidget(button("刷新", self.refresh_devices, "ghost"))
        layout.addLayout(device_row)
        self.refresh_devices()
        layout.addWidget(label("响度统一：目标 −18 LUFS / 真峰值 −3 dBTP / 最大提升 12 dB。\n三条推子在响度处理之后生效；0 dB 表示原音量，底部为静音。", "muted", True))
        layout.addWidget(label("频道音量校准  /  CALIBRATION", "section"))
        layout.addWidget(label("1  在 Oopz 伴奏中选择 OopzTTS，并设置合适的伴奏音量。\n2  播放下面两种校准声音，请朋友反馈；或用手机小号进频道、关麦并戴耳机回听。\n3  调整语音、音效、总输出推子，使两类内容与普通说话声协调，然后保存预设。", "muted", True))
        test_row = QHBoxLayout()
        test_row.addWidget(button("▷ 校准语音", self.calibration_voice))
        test_row.addWidget(button("▷ 校准音效", self.calibration_sound))
        test_row.addStretch()
        layout.addLayout(test_row)
        layout.addWidget(label("以上声音会传入频道，请先告知正在通话的朋友。", "accent", True))
        form = QFormLayout()
        self.oopz_reference = QLineEdit()
        self.oopz_reference.setPlaceholderText("手动记录，例如：Oopz 伴奏音量 50%")
        calibration = self.settings.get("calibration") or {}
        self.oopz_reference.setText(calibration.get("oopz_reference", ""))
        form.addRow("伴奏参考", self.oopz_reference)
        layout.addLayout(form)
        preset = QHBoxLayout()
        preset.addWidget(button("保存当前校准", self.save_calibration, "primary"))
        preset.addWidget(button("恢复校准预设", self.restore_calibration))
        layout.addLayout(preset)
        self.calibration_label = label("", "muted", True)
        layout.addWidget(self.calibration_label)
        layout.addWidget(label("连接 Oopz  /  QUICK START", "section"))
        layout.addWidget(label("先在本工具播放一段声音，再打开 Oopz 的伴奏音源选择列表，选择 OopzTTS。\n播放设备切换或程序重启后，检查音源是否需要重新选择。\n应用内电平未包含 Windows 混音器、Oopz 伴奏设置和接收者设备音量。", "muted", True))
        layout.addWidget(label("数据与隐私  /  LOCAL FIRST", "section"))
        layout.addWidget(label("常用语、历史和收藏保存在本机。本地音色在电脑上合成语音，语音包安装后可离线使用。在线音色会预先连接语音服务，提交朗读时才发送文字。音效搜索会将关键词发送至 Myinstants。\n播放按钮会输出到所选伴奏音源。在线服务可用性由提供方决定。", "muted", True))
        layout.addWidget(label(str(self.paths.root), "micro", True))
        layout.addStretch()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll_panel(scroll_host))
        return page

    def _right_rail(self):
        rail = QFrame()
        rail.setObjectName("rightRail")
        rail.setFixedWidth(278)
        layout = QVBoxLayout(rail)
        self.rail_layout = layout
        layout.setContentsMargins(18, 22, 18, 16)
        layout.setSpacing(10)
        queue_title = QHBoxLayout()
        queue_title.addWidget(label("播放队列", "section"))
        queue_title.addStretch()
        self.queue_count = label("00", "accent")
        queue_title.addWidget(self.queue_count)
        layout.addLayout(queue_title)
        layout.addWidget(label("PLAYBACK / FIFO", "micro"))
        self.queue_list = QListWidget()
        self.queue_list.setMinimumHeight(90)
        layout.addWidget(self.queue_list, 1)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(3)
        layout.addWidget(self.progress_bar)
        self.audio_info = label("目标 −18 LUFS / −3 dBTP", "micro", True)
        self.audio_info.setToolTip("整段响度与真峰值按当前轨道及总输出推子估算。下方电平表显示实时 RMS 与峰值。")
        layout.addWidget(self.audio_info)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)
        layout.addWidget(label("调音台  /  MIXER", "section"))
        mixer = QHBoxLayout()
        mixer.setSpacing(6)
        self.strips = {}
        for channel, title, subtitle in (("voice", "语音", "VOICE"), ("sfx", "音效", "SFX"), ("master", "总输出", "MASTER")):
            strip = MixerStrip(title, subtitle)
            strip.set_gain(float(self.settings.get(f"{channel}_db", 0)))
            strip.set_muted(bool(self.settings.get(f"{channel}_muted", False)))
            strip.gainChanged.connect(lambda db, c=channel: self.set_gain(c, db))
            strip.muteChanged.connect(lambda muted, c=channel: self.set_mute(c, muted))
            self.strips[channel] = strip
            mixer.addWidget(strip, 1)
        layout.addLayout(mixer)
        self.master_level = label("输出 RMS −∞  /  峰值 −∞ dBFS", "micro")
        layout.addWidget(self.master_level)
        layout.addWidget(label("轨道表：总推子前\n总输出表：应用最终输出估计", "muted", True))
        self.calibration_badge = label("尚未校准", "accent")
        layout.addWidget(self.calibration_badge)
        return rail

    def _connect(self):
        self.hotkeys_enabled_box.toggled.connect(self._set_hotkeys_enabled)
        self.editor.submitted.connect(self.submit_editor)
        self.editor.compositionStarted.connect(self.warm_online)
        self.editor.textChanged.connect(self._draft_changed)
        self.voice_combo.currentIndexChanged.connect(self._voice_changed)
        self._pack_progress.connect(self._update_pack_progress, Qt.ConnectionType.QueuedConnection)
        self._library_progress.connect(self._show_library_progress, Qt.ConnectionType.QueuedConnection)
        self.rate_slider.valueChanged.connect(self._rate_changed)
        self.fallback_box.toggled.connect(self._fallback_changed)
        self.timeout_combo.currentIndexChanged.connect(lambda: self._save_settings({"online_timeout": self.timeout_combo.currentData()}))
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.history_list.itemDoubleClicked.connect(lambda item: self.speak(item.data(Qt.ItemDataRole.UserRole)))
        self.local_search.textChanged.connect(self.refresh_library)
        self.group_filter.currentTextChanged.connect(self.refresh_library)
        self.online_search.returnPressed.connect(lambda: self.search_online(1))
        self.controller.changed.connect(self.refresh_queue)
        self.controller.status.connect(self.show_status)
        self.controller.levels.connect(self._levels)
        self.controller.progress.connect(lambda p, d: self.progress_bar.setValue(int(p / d * 1000) if d else 0))
        self.controller.prepared.connect(self._prepared)
        self.controller.preparationFailed.connect(self._preparation_failed)
        self.controller.devices.audioOutputsChanged.connect(self._refresh_output_state)
        stop_action = QAction("停止全部", self)
        stop_action.setShortcut("Ctrl+.")
        stop_action.triggered.connect(self.controller.stop_all)
        self.addAction(stop_action)

    def change_page(self, index):
        self.pages.setCurrentIndex(index)
        for i, b in enumerate(self.nav_buttons):
            b.setChecked(index == i)

    def _sound_tab(self, index):
        self.sound_pages.setCurrentIndex(index)
        self.local_tab.setChecked(index == 0)
        self.online_tab.setChecked(index == 1)

    def _save_settings(self, patch):
        if any(key in patch for key in ("hotkeys_enabled", "hotkeys_pause", "hotkeys_stop")):
            # Keyboard bindings become live only after a successful commit.
            try:
                self.storage.save_settings(patch)
            except (OSError, ValueError, TypeError) as error:
                self.show_status(f"快捷键设置未保存：{error}")
                self._refresh_hotkeys_controls()
                return False
            saved = self.storage.settings
            self.settings.update({key: saved[key] for key in patch})
            self._configure_hotkeys()
            return True
        self.settings.update(patch)
        try:
            self.storage.save_settings(patch)
        except OSError:
            logging.exception("Could not persist settings")
            self.show_status("本次调整已生效，但未能保存到磁盘，请检查数据目录权限。")
            return False
        return True

    def start_hotkeys(self):
        """Called by ordinary app startup, never implicitly by UI tests."""
        if not self._closing:
            self._configure_hotkeys()
            self.hotkey_service.start()

    def _hotkeys_allowed(self):
        if self._closing:
            return False
        app = QApplication.instance()
        # Qt can retain the last editor focus while the game is foreground.
        if app.applicationState() != Qt.ApplicationState.ApplicationActive:
            return True
        active = app.activeWindow()
        if app.activeModalWidget() is not None or isinstance(active, QDialog):
            return False
        focused = app.focusWidget()
        if isinstance(focused, (QLineEdit, QPlainTextEdit, QTextEdit)) and not focused.isReadOnly():
            return False
        if isinstance(focused, QComboBox) and focused.isEditable():
            return False
        return True

    def _hotkey_sound_requested(self, identifier):
        if (not self._closing and self.settings.get("hotkeys_enabled", True)
                and not self.hotkey_service.is_recording and self._hotkeys_allowed()):
            self.play_library_sound(identifier)

    def _hotkey_pause_requested(self, enabled):
        if not self._closing and not self.hotkey_service.is_recording and self._hotkeys_allowed():
            self._set_hotkeys_enabled(enabled)

    def _hotkey_stop_requested(self):
        # Stop is a safety command: it remains available while sound hotkeys
        # are paused or this app has an editor/dialog focused.
        if not self._closing and not self.hotkey_service.is_recording:
            self.controller.stop_all()

    def _set_hotkeys_enabled(self, enabled):
        if self._save_settings({"hotkeys_enabled": bool(enabled)}):
            self.show_status("全局快捷键已启用；松开已按住的组合键后使用" if enabled else "全局快捷键已暂停；当前播放保持不变")

    def _toggle_hotkeys(self):
        self._set_hotkeys_enabled(not self.settings.get("hotkeys_enabled", True))

    def _save_pause_hotkey(self):
        if self._save_settings({"hotkeys_pause": self.hotkeys_pause_field.value()}):
            self.hotkeys_pause_field.set_value(self.settings.get("hotkeys_pause"))
            self.show_status("暂停 / 恢复组合已保存" if self.settings.get("hotkeys_pause") else "已清除暂停 / 恢复组合")

    def _save_stop_hotkey(self):
        if self._save_settings({"hotkeys_stop": self.hotkeys_stop_field.value()}):
            self.hotkeys_stop_field.set_value(self.settings.get("hotkeys_stop"))
            self.show_status("停止全部组合已保存" if self.settings.get("hotkeys_stop") else "已清除停止全部组合")

    def _configure_hotkeys(self):
        if not hasattr(self, "hotkey_service"):
            return
        issues = self.hotkey_service.configure(
            self.storage.sounds, enabled=bool(self.settings.get("hotkeys_enabled", True)),
            pause_binding=self.settings.get("hotkeys_pause"),
            stop_binding=self.settings.get("hotkeys_stop"),
        )
        self._hotkeys_issues = list(dict.fromkeys(list(getattr(self.storage, "hotkey_issues", [])) + list(issues or [])))
        self._refresh_hotkeys_controls()

    def _hotkeys_status_changed(self, text):
        self._hotkeys_status = text
        self._refresh_hotkeys_controls()

    def _refresh_hotkeys_controls(self):
        enabled = bool(self.settings.get("hotkeys_enabled", True))
        with QSignalBlocker(self.hotkeys_enabled_box):
            self.hotkeys_enabled_box.setChecked(enabled)
        configured = (any(sound.get("hotkey") for sound in self.storage.sounds)
                      or bool(self.settings.get("hotkeys_pause")) or bool(self.settings.get("hotkeys_stop")))
        self.hotkeys_badge.setText("快捷键 · 已暂停" if not enabled else "快捷键 · 启用" if configured else "快捷键 · 未设置")
        text = self._hotkeys_status
        if self._hotkeys_issues:
            text += f"\n有 {len(self._hotkeys_issues)} 条绑定未启用：" + "；".join(self._hotkeys_issues)
        self.hotkeys_status_label.setText(text)
        self.hotkeys_status_label.setToolTip(text)

    def _rate_changed(self, value):
        self.rate_label.setText(f"{value:+d}%")
        self._save_settings({"rate": value})

    def warm_online(self):
        voice = self.voice_combo.currentData()
        if voice != "offline" and not is_local_voice(voice):
            self.controller.audio_service.warm_online()

    def _draft_changed(self):
        if not self.editor.document().isEmpty():
            self.warm_online()

    def _voice_changed(self):
        self._save_settings({"voice": self.voice_combo.currentData()})
        self.warm_selected_voice()

    def warm_selected_voice(self):
        if not is_local_voice(self.voice_combo.currentData()):
            self._cancel_pack_task()
            self._set_pack_state("idle")
            self.warm_online()
            return
        if self._pack_cancel is not None:
            return
        pack = self.controller.audio_service.voice_pack
        if not pack.installed():
            if pack.has_receipt() or self._pack_state == "ready":
                self._set_pack_state("error", "本地语音包文件不完整，修复后可继续使用原来的音色。", "修复语音包")
            else:
                self._set_pack_state("missing", "本地男女声共用约 140 MB 的语音包，安装后可离线朗读。", "下载语音包")
        elif self._pack_state != "ready":
            self._start_pack_task(download=False)

    def _set_pack_state(self, state, message="", action=""):
        self._pack_state = state
        self.pack_info.setText(message)
        self.pack_action.setText(action)
        self.pack_action.setVisible(bool(action))
        self.pack_panel.setVisible(bool(message))

    def _preparation_failed(self, job, error):
        if not isinstance(error, VoicePackError) or not is_local_voice(job.voice):
            return
        if not is_local_voice(self.voice_combo.currentData()) or self._pack_state == "downloading":
            return
        # A preload completing just after a queue error must not hide repair.
        self._cancel_pack_task()
        self._set_pack_state("error", f"本地语音暂不可用 · {error}", "修复语音包")

    def _cancel_pack_task(self):
        if self._pack_cancel is not None:
            self._pack_cancel.set()
            self._pack_cancel = None

    def _pack_action_clicked(self):
        if self._pack_state == "downloading":
            self._cancel_pack_task()
            self._set_pack_state("retry", "已取消下载。", "重新下载")
        elif is_local_voice(self.voice_combo.currentData()):
            self._start_pack_task(download=True)

    def _start_pack_task(self, *, download):
        if self._pack_cancel is not None:
            return
        cancel = threading.Event()
        self._pack_cancel = cancel
        service = self.controller.audio_service
        if download:
            self._set_pack_state("downloading", "正在连接，准备下载本地语音包…", "取消下载")
        else:
            self._set_pack_state("loading", "正在载入本地语音，可以直接输入并朗读。")

        def work():
            if download:
                service.voice_pack.install(cancel, lambda done, total: self._pack_progress.emit(cancel, done, total))
            if not cancel.is_set():
                service.warm_local(cancel)

        def ready(_result):
            if self._pack_cancel is cancel:
                self._pack_cancel = None
                self._set_pack_state("ready")

        def failed(message):
            if self._pack_cancel is cancel:
                self._pack_cancel = None
                action = "重新下载" if download else "修复语音包"
                self._set_pack_state("error", f"本地语音暂不可用 · {message}", action)

        self.controller.background(work, ready, failed)

    def _update_pack_progress(self, cancel, done, total):
        if self._pack_cancel is not cancel or self._pack_state != "downloading":
            return
        if total > 0 and done >= total:
            self.pack_info.setText("下载完成，正在校验并载入语音包…")
        elif total > 0:
            self.pack_info.setText(f"正在下载语音包 · {done * 100 // total}%")
        else:
            self.pack_info.setText(f"正在下载语音包 · 已收到 {done / (1024 * 1024):.1f} MiB")

    def _fallback_changed(self, enabled):
        self._save_settings({"offline_fallback": enabled})
        self._refresh_online_timeout()

    def _refresh_online_timeout(self):
        enabled = self.fallback_box.isChecked()
        deadline = self.settings.get("online_timeout", DEFAULT_ONLINE_TIMEOUT) if enabled else DEFAULT_ONLINE_TIMEOUT
        with QSignalBlocker(self.timeout_combo):
            self.timeout_combo.setCurrentIndex(self.timeout_combo.findData(deadline))
        self.timeout_combo.setEnabled(enabled)

    def set_gain(self, channel, db):
        self._save_settings({f"{channel}_db": db if math.isfinite(db) else -61.0})
        self.controller.update_gain()
        self._update_loudness()
        self.refresh_calibration()

    def set_mute(self, channel, muted):
        self._save_settings({f"{channel}_muted": muted})
        self.controller.update_gain()
        self._update_loudness()
        self.refresh_calibration()

    def _levels(self, vr, vp, sr, sp, mr, mp):
        job = self.controller.active
        playing = job is not None and self.controller.stage == "播放中"
        track = "voice" if job and job.kind == "tts" else "sfx"
        for channel, rms, peak in (("voice", vr, vp), ("sfx", sr, sp), ("master", mr, mp)):
            if playing and (channel == track or channel == "master"):
                self.strips[channel].set_levels(rms, peak)
            else:
                self.strips[channel].set_levels(-math.inf, -math.inf)
        rms = f"{mr:.1f}" if mr > -120 else "−∞"
        peak = f"{mp:.1f}" if mp > -120 else "−∞"
        self.master_level.setText(f"输出 RMS {rms}  /  峰值 {peak} dBFS")

    def _prepared(self, result):
        job = self.controller.active
        if job:
            channel = "voice" if job.kind == "tts" else "sfx"
            self.last_prepared = (job.id, channel, result)
            self._update_loudness()

    def _update_loudness(self):
        if self.last_prepared is None:
            return
        identifier, channel, result = self.last_prepared
        active = self.controller.active
        title = "整段估计" if active and active.id == identifier else "上段估计"
        gain = self.controller.channel_gain(channel) * self.controller.channel_gain("master")
        if gain <= 0:
            values = "静音"
        else:
            trim = 20 * math.log10(gain)
            loudness = f"{result.integrated_lufs + trim:.1f} LUFS" if result.integrated_lufs is not None else "响度未测得"
            peak = f"{result.true_peak_db + trim:.1f} dBTP" if result.true_peak_db is not None else "真峰值未测得"
            values = f"{loudness} / {peak}"
        self.audio_info.setText(f"{title}  {values}")

    def show_status(self, message):
        self.status_label.setText(str(message))

    def speak(self, text):
        text = text.strip()
        if not text:
            return False
        if len(text) > 3000:
            self.show_status("单次最多朗读 3000 字，请分段发送。")
            return False
        voice = self.voice_combo.currentData()
        local = is_local_voice(voice)
        if local:
            if self._pack_state in ("idle", "ready") and not self.controller.audio_service.voice_pack.installed():
                self.warm_selected_voice()
            if self._pack_state in ("missing", "downloading", "error", "retry"):
                self.show_status("请先在音色下方完成语音包安装或修复。")
                return False
        fallback = not local and self.settings.get("offline_fallback", True)
        job = PlaybackJob(
            "tts", text[:45], text=text, voice=voice,
            rate=int(self.settings.get("rate", 0)), offline_fallback=fallback,
            online_timeout=self.settings.get("online_timeout", DEFAULT_ONLINE_TIMEOUT) if fallback else DEFAULT_ONLINE_TIMEOUT,
        )
        accepted = self.controller.enqueue(job)
        if accepted:
            try:
                self.storage.add_history(text)
                self.refresh_history()
            except OSError:
                logging.exception("Could not save speech history")
                self.show_status("已加入播放队列，但本次历史未能保存到磁盘。")
        return accepted

    def submit_editor(self):
        text = self.editor.toPlainText().strip()
        if self.speak(text):
            self.editor.clear()
            self.editor.setFocus()

    def play_sound(self, name, source):
        self.controller.enqueue(PlaybackJob("sound", name, source=str(source)))

    def refresh_queue(self):
        self._update_loudness()
        self.queue_list.clear()
        active = self.controller.active
        if active:
            kind = "语音" if active.kind == "tts" else "音效"
            self.queue_list.addItem(f"▶ {kind} · {self.controller.stage}\n{active.name}")
        for index, job in enumerate(self.controller.pending, 1):
            kind = "语音" if job.kind == "tts" else "音效"
            self.queue_list.addItem(f"{index:02d}  {kind} · 等待\n{job.name}")
        count = len(self.controller.pending) + bool(active)
        self.queue_count.setText(f"{count:02d}")
        if not count:
            self.queue_list.addItem("队列为空\n发送文字或点播一个音效。")

    def refresh_favorites(self):
        clear_layout(self.favorites_grid)
        for index, item in enumerate(self.storage.favorites):
            display = item["text"].replace("\n", " ")
            display = display if len(display) <= 14 else display[:13] + "…"
            b = button(display, lambda checked=False, text=item["text"]: self.speak(text), "phrase")
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            b.setToolTip(item["text"])
            b.setMinimumHeight(38)
            self.favorites_grid.addWidget(b, index // 3, index % 3)
        for col in range(3):
            self.favorites_grid.setColumnStretch(col, 1)

    def add_favorite(self):
        text, ok = QInputDialog.getMultiLineText(self, "添加常用语", "想要收藏的话：")
        if ok and text.strip():
            self.storage.add_favorite(text.strip())
            self.refresh_favorites()

    def manage_favorites(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("管理常用语")
        dialog.resize(440, 360)
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        layout.addWidget(listing)

        def refresh(selected=0):
            listing.clear()
            for entry in self.storage.favorites:
                item = QListWidgetItem(entry["text"])
                item.setData(Qt.ItemDataRole.UserRole, entry["id"])
                listing.addItem(item)
            if listing.count():
                listing.setCurrentRow(max(0, min(selected, listing.count() - 1)))
            self.refresh_favorites()

        def move(delta):
            row = listing.currentRow()
            item = listing.currentItem()
            if item:
                self.storage.move_favorite(item.data(Qt.ItemDataRole.UserRole), delta)
                refresh(row + delta)

        def edit():
            item = listing.currentItem()
            if item:
                text, ok = QInputDialog.getMultiLineText(dialog, "编辑常用语", "内容：", item.text())
                if ok and text.strip():
                    self.storage.update_favorite(item.data(Qt.ItemDataRole.UserRole), text.strip())
                    refresh(listing.currentRow())

        def remove():
            item = listing.currentItem()
            if item:
                self.storage.delete_favorite(item.data(Qt.ItemDataRole.UserRole))
                refresh(listing.currentRow())

        actions = QHBoxLayout()
        for title, action in (("↑", lambda: move(-1)), ("↓", lambda: move(1)), ("编辑", edit), ("移除", remove), ("完成", dialog.accept)):
            actions.addWidget(button(title, action))
        layout.addLayout(actions)
        refresh()
        dialog.exec()

    def refresh_history(self):
        self.history_list.clear()
        for entry in self.storage.history:
            item = QListWidgetItem(entry["text"].replace("\n", "  "))
            item.setData(Qt.ItemDataRole.UserRole, entry["text"])
            item.setToolTip(entry["text"] + "\n双击重播")
            self.history_list.addItem(item)

    def favorite_history(self):
        item = self.history_list.currentItem()
        if item:
            self.storage.add_favorite(item.data(Qt.ItemDataRole.UserRole))
            self.refresh_favorites()
            self.show_status("已收藏到常用语")

    def clear_history(self):
        self.storage.clear_history()
        self.refresh_history()

    def refresh_library(self, _=None):
        selected_group = self.group_filter.currentText()
        groups = sorted({s.get("group", "") or "未分组" for s in self.storage.sounds})
        expected = ["全部分组"] + groups
        if [self.group_filter.itemText(i) for i in range(self.group_filter.count())] != expected:
            self.group_filter.blockSignals(True)
            self.group_filter.clear()
            self.group_filter.addItems(expected)
            idx = self.group_filter.findText(selected_group)
            self.group_filter.setCurrentIndex(max(0, idx))
            self.group_filter.blockSignals(False)
        query = self.local_search.text().strip().lower()
        group = self.group_filter.currentText()
        sounds = [s for s in self.storage.sounds if query in s["name"].lower() and (group == "全部分组" or (s.get("group") or "未分组") == group)]
        cards = []
        for sound in sounds:
            card = SoundCard(sound["name"], sound.get("group") or "未分组")
            if sound.get("hotkey"):
                card.set_hotkey_text(binding_text(sound["hotkey"]))
            card.set_drag_identifier(sound["id"])
            card.playRequested.connect(lambda s=sound: self.play_library_sound(s["id"]))
            card.editRequested.connect(lambda s=sound: self.edit_sound(s))
            card.deleteRequested.connect(lambda s=sound: self.delete_sound(s))
            card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda point, s=sound, c=card: self.sound_menu(s, c, point))
            cards.append((sound["id"], card))
        empty_text = "音效库还是空的。\n\n拖入 MP3 / WAV / MP4，或在线搜索并收藏喜欢的音效。" if not self.storage.sounds else "没有匹配的音效。"
        self.sound_grid.set_cards(cards, empty_text)
        self._set_library_controls()
        self._configure_hotkeys()

    def reorder_sounds(self, identifiers):
        if not self._library_mutations_allowed():
            self.refresh_library()
            return
        try:
            self.storage.reorder_sounds(identifiers)
            self.show_status("音效顺序已保存")
        except (OSError, ValueError, KeyError):
            logging.exception("Could not save sound order")
            self.show_status("音效顺序保存失败，请重试。")
            QTimer.singleShot(0, self.refresh_library)

    def play_library_sound(self, identifier):
        sound = next((item for item in self.storage.sounds if item["id"] == identifier), None)
        if sound is not None:
            self.play_sound(sound["name"], sound["path"])

    def refresh_library_location(self):
        directory = self.storage.library_directory
        self.library_path.setText(str(directory))
        self.library_path.setToolTip(str(directory))
        if self._migration_pending:
            return
        try:
            available = directory.is_dir()
        except OSError:
            available = False
        notice = self.storage.library_notice
        if not available:
            self.library_location_info.setText("音效库文件夹不可用，请重新连接磁盘或选择文件夹。")
        else:
            self.library_location_info.setText(notice or "更换位置会一起迁移已有音效，保留名称、分组和排序。")

    def choose_library_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "选择音效库保存文件夹", str(self.storage.library_directory))
        if directory:
            self._start_library_migration(Path(directory))

    def open_library_directory(self):
        directory = self.storage.library_directory
        try:
            available = directory.is_dir()
        except OSError:
            available = False
        if not available:
            self.refresh_library_location()
            self.show_status("音效库文件夹不可用，请重新选择保存位置。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            self.show_status("无法打开文件夹，请检查系统文件管理器。")

    def _set_library_controls(self):
        enabled = not self._migration_pending
        self.import_button.setEnabled(enabled)
        self.import_link_button.setEnabled(enabled)
        self.library_select_button.setEnabled(enabled and not self.storage.pending_library_cleanup)
        for identifier, card in self.sound_grid.cards:
            card.edit_button.setEnabled(enabled)
            card.delete_button.setEnabled(enabled)
            card.drag_identifier = identifier if enabled else ""
        for index in range(self.online_grid.count()):
            card = self.online_grid.itemAt(index).widget()
            if isinstance(card, SoundCard):
                card.save_button.setEnabled(enabled)

    def _library_mutations_allowed(self):
        if self._migration_pending:
            self.show_status("音效库正在迁移，请等待完成后再编辑或导入。")
            return False
        return not self._closing

    def _show_library_progress(self, token, message):
        if self._closing or self._library_token is not token:
            return
        self.library_status.setText(message)
        self.library_status.setToolTip(message)
        self.library_status.show()
        if self._migration_pending:
            self.library_location_info.setText(message)

    def _queue_library_job(self, work, completed, failed=None, *, requires_clean_library=False):
        if self._closing:
            return False
        self.library_jobs.append((work, completed, failed, requires_clean_library))
        self._run_library_job()
        return True

    def _run_library_job(self):
        if self._closing or self.library_busy or not self.library_jobs:
            return
        if self.library_jobs[0][3] and self.storage.pending_library_cleanup:
            self.library_cleanup_timer.start()
            self.show_status("已排队，等待旧音效释放后继续处理。")
            return
        work, completed, failed, _requires_clean_library = self.library_jobs.popleft()
        token = object()
        self._library_token = token
        self.library_busy = True

        def success(result):
            if not self._closing and self._library_token is token:
                completed(result)

        def failure(message):
            if self._closing or self._library_token is not token:
                return
            if failed:
                failed(message)
            else:
                self.refresh_library_location()
                self.show_status(message)

        task = self.controller.background(lambda: work(lambda message: self._library_progress.emit(token, message)), success, failure)
        task.signals.finished.connect(lambda: self._finish_library_job(token))

    def _finish_library_job(self, token):
        if self._library_token is not token:
            return
        self._library_token = None
        self.library_busy = False
        self.library_status.hide()
        if not self._closing:
            self._run_library_job()

    def _normalize_legacy_filenames(self):
        if self._closing or self._migration_pending or self.storage.pending_library_cleanup:
            return
        if self.storage.needs_filename_update:
            self._start_library_migration(self.storage.library_directory)

    def _start_library_migration(self, target: Path):
        if not self._library_mutations_allowed():
            return False
        self._migration_pending = True
        self._set_library_controls()
        renaming = target.expanduser().resolve() == self.storage.library_directory
        action = "正在同步文件名" if renaming else "正在迁移"
        self.library_location_info.setText(f"{action}，等待已有导入任务完成…")

        def work(progress):
            return self.storage.migrate_library(target, self.misc_cancel,
                lambda done, total, name: progress(f"{action} {done}/{total} · {name}"))

        def completed(_):
            self._migration_pending = False
            self.settings["sound_library_dir"] = self.storage.settings.get("sound_library_dir", "")
            self.refresh_library_location()
            self.refresh_library()
            self.show_status("音效文件名已与软件名称同步。" if renaming else "音效库已迁移到所选文件夹。")
            if self.storage.pending_library_cleanup:
                self.library_cleanup_timer.start()

        def failed(message):
            self._migration_pending = False
            self.refresh_library_location()
            self._set_library_controls()
            self.show_status(f"音效库迁移失败 · {message}")

        return self._queue_library_job(work, completed, failed, requires_clean_library=True)

    def _try_library_cleanup(self):
        if self._closing or not self.storage.pending_library_cleanup:
            self.library_cleanup_timer.stop()
            return
        blocked_transaction = bool(self.library_jobs and self.library_jobs[0][3])
        if (self.library_busy or (self.library_jobs and not blocked_transaction) or self.controller.active is not None
                or self.controller.pending or self.controller._preparation is not None
                or self.controller.pool.activeThreadCount()):
            return

        def completed(done):
            self.refresh_library_location()
            self._set_library_controls()
            if done:
                self.library_cleanup_timer.stop()
                QTimer.singleShot(0, self._normalize_legacy_filenames)

        # A transaction at the front needs this cleanup before it can start.
        # Other library jobs retain their submission order.
        self.library_jobs.appendleft((lambda _progress: self.storage.finish_library_migration(), completed, None, False))
        self._run_library_job()

    def import_files(self):
        if not self._library_mutations_allowed():
            return
        filenames, _ = QFileDialog.getOpenFileNames(self, "导入音效", "", "音频与视频 (*.mp3 *.wav *.mp4)")
        if filenames:
            self._import_paths(filenames)

    def _import_paths(self, filenames):
        if not self._library_mutations_allowed():
            return False
        filenames = tuple(filenames)

        def work(progress):
            self.storage.ensure_library_available()
            imported, errors = 0, []
            for index, filename in enumerate(filenames, 1):
                if self.misc_cancel.is_set():
                    raise Cancelled()
                source = Path(filename)
                action = "正在提取音频" if source.suffix.lower() == ".mp4" else "正在导入"
                progress(f"{action} {index}/{len(filenames)} · {source.name}")
                try:
                    if source.suffix.lower() == ".mp4":
                        with tempfile.TemporaryDirectory(prefix="video-import-", dir=self.paths.cache) as folder:
                            target = extract_mp3(source, Path(folder) / "audio.mp3", self.misc_cancel)
                            if self.misc_cancel.is_set():
                                raise Cancelled()
                            self.storage.import_sound(target, name=source.stem)
                    else:
                        self.storage.import_sound(source)
                    imported += 1
                except Cancelled:
                    raise
                except Exception as exc:
                    errors.append(f"{source.name}：{exc}")
            return imported, errors

        def done(result):
            self.refresh_library()
            count, errors = result
            self.show_status(f"已导入 {count} 个音效" + (f"；{errors[0]}" if errors else ""))
            self.status_label.setToolTip("\n".join(errors))
            self.refresh_library_location()

        self.show_status("正在导入音效…")
        return self._queue_library_job(work, done)

    def import_url(self):
        if not self._library_mutations_allowed():
            return
        url, ok = QInputDialog.getText(self, "从音频链接导入", "MP3 / WAV 的直接下载链接：")
        if ok and url.strip():
            self.save_online_sound({"name": "链接音效", "sound": url.strip()})

    def save_online_sound(self, sound):
        if not self._library_mutations_allowed():
            return False
        url = sound.get("sound", "")
        if any(s.get("source_url") == url for s in self.storage.sounds):
            self.show_status("这个音效已经在收藏中")
            return
        self.show_status(f"正在收藏 · {sound['name']}")

        def work(progress):
            self.storage.ensure_library_available()
            existing = next((item for item in self.storage.sounds if item.get("source_url") == url), None)
            if existing is not None:
                return existing
            progress(f"正在收藏 · {sound['name']}")
            with tempfile.TemporaryDirectory(prefix="import-", dir=self.paths.cache) as folder:
                target = Path(folder) / "download.mp3"
                download_audio(url, target, self.misc_cancel)
                return self.storage.import_sound(target, name=sound["name"], source_url=url)

        def done(_):
            self.refresh_library()
            self.show_status(f"已收藏 · {sound['name']}，可离线播放")

        return self._queue_library_job(work, done)

    def edit_sound(self, sound):
        if not self._library_mutations_allowed():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑音效")
        dialog.setMinimumWidth(450)
        layout = QFormLayout(dialog)
        name = QLineEdit(sound["name"])
        group = QLineEdit(sound.get("group", ""))
        layout.addRow("名称", name)
        layout.addRow("分组", group)
        hotkey = HotkeyRecorderField(sound.get("hotkey"), self.hotkey_service, dialog)
        layout.addRow("快捷键", hotkey)
        error_label = label("", "accent", True)
        error_label.setObjectName("hotkeyEditError")
        error_label.setTextFormat(Qt.TextFormat.PlainText)
        error_label.hide()
        layout.addRow(error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        hotkey.recordingChanged.connect(lambda recording: buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(not recording))

        def accept_edit():
            if not name.text().strip():
                error_label.setText("请输入音效名称。")
                error_label.show()
                return
            if hotkey.dirty:
                try:
                    self._validate_hotkey_edit(sound["id"], hotkey.value())
                except (ValueError, TypeError) as error:
                    error_label.setText(str(error))
                    error_label.show()
                    return
            dialog.accept()

        buttons.accepted.connect(accept_edit)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and name.text().strip():
                self._save_sound_edit(sound["id"], name.text().strip(), group.text().strip(),
                                      hotkey=hotkey.value() if hotkey.dirty else KEEP_HOTKEY)
        finally:
            hotkey.cancel_recording()
            dialog.deleteLater()

    def _validate_hotkey_edit(self, identifier, value):
        candidate = normalize_hotkey(value)
        identity = hotkey_identity(candidate)
        if identity is None:
            return
        for sound in self.storage.sounds:
            if sound["id"] == identifier:
                continue
            try:
                duplicate = hotkey_identity(sound.get("hotkey")) == identity
            except (TypeError, ValueError):
                duplicate = False
            if duplicate:
                raise ValueError(f"此组合已用于「{sound['name']}」，请重新录制或先清除原绑定。")
        for setting, caption in (("hotkeys_pause", "暂停 / 恢复快捷键"), ("hotkeys_stop", "停止全部快捷键")):
            try:
                duplicate = hotkey_identity(self.settings.get(setting)) == identity
            except (TypeError, ValueError):
                duplicate = False
            if duplicate:
                raise ValueError(f"此组合已用于{caption}，请选择其他组合。")

    def _save_sound_edit(self, identifier, name, group, *, hotkey=KEEP_HOTKEY):
        if not self._library_mutations_allowed():
            return False

        def completed(_):
            self.refresh_library()
            self.refresh_library_location()
            self.show_status(f"已保存音效 · {name}")
            if self.storage.pending_library_cleanup:
                self.library_cleanup_timer.start()

        def failed(message):
            self.refresh_library_location()
            self.show_status(f"音效保存失败 · {message}")

        self.show_status("正在保存音效名称…")
        def save(_progress):
            if hotkey is KEEP_HOTKEY:
                return self.storage.update_sound(identifier, name, group, cancel=self.misc_cancel)
            return self.storage.update_sound(identifier, name, group, cancel=self.misc_cancel, hotkey=hotkey)

        return self._queue_library_job(
            save,
            completed, failed, requires_clean_library=True,
        )

    def delete_sound(self, sound):
        if not self._library_mutations_allowed():
            return

        def completed(_):
            self.refresh_library()
            self.show_status("已移除库内副本，原文件保留")

        self._queue_library_job(lambda _progress: self.storage.delete_sound(sound["id"]), completed)

    def sound_menu(self, sound, card, point):
        if not self._library_mutations_allowed():
            return
        menu = QMenu(self)
        menu.addAction("前移", lambda: self.move_sound(sound, -1))
        menu.addAction("后移", lambda: self.move_sound(sound, 1))
        menu.exec(card.mapToGlobal(point))

    def move_sound(self, sound, delta):
        if not self._library_mutations_allowed():
            return
        self.storage.move_sound(sound["id"], delta)
        self.refresh_library()

    def search_online(self, page=1):
        query = self.online_search.text().strip()
        if not query:
            self.online_search.setFocus()
            return
        if not self.search_button.isEnabled():
            return
        if query != self.online_query:
            page = 1
        had_previous = self.previous_button.isEnabled()
        had_next = self.next_button.isEnabled()
        self.search_epoch += 1
        epoch = self.search_epoch
        self.search_cancel.set()
        self.search_cancel = threading.Event()
        cancel = self.search_cancel
        self.search_button.setEnabled(False)
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.search_info.setText("正在搜索…")

        def done(result):
            if epoch != self.search_epoch:
                return
            self.search_button.setEnabled(True)
            self.online_query, self.online_page = query, page
            self.online_count = result.get("count", 0)
            clear_layout(self.online_grid)
            results = result.get("results", [])
            for index, sound in enumerate(results):
                card = SoundCard(sound.get("name", "未命名音效"), "MYINSTANTS / 在线音效", online=True)
                card.playRequested.connect(lambda s=sound: self.play_sound(s["name"], s["sound"]))
                card.saveRequested.connect(lambda s=sound: self.save_online_sound(s))
                self.online_grid.addWidget(card, index // 2, index % 2)
            if not results:
                self.online_grid.addWidget(label("没有找到结果。试试其他关键词，或导入本地音效。", "muted", True), 0, 0, 1, 2)
            self.previous_button.setEnabled(bool(result.get("previous")))
            self.next_button.setEnabled(bool(result.get("next")))
            self.page_label.setText(f"第 {page} 页")
            self.search_info.setText(f"找到 {self.online_count} 个音效  /  点击播放将传入所选伴奏音源")
            self._set_library_controls()

        def failed(message):
            if epoch == self.search_epoch:
                self.search_button.setEnabled(True)
                self.previous_button.setEnabled(had_previous)
                self.next_button.setEnabled(had_next)
                self.search_info.setText(f"搜索失败：{message}")
                self.show_status("在线搜索暂不可用，本地音效仍可使用。")

        self.controller.background(lambda: self.client.search(query, page=page, cancel=cancel), done, failed)

    def refresh_devices(self):
        previous = self.settings.get("output_device", "")
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("跟随系统默认设备", "")
        for device in QMediaDevices.audioOutputs():
            self.device_combo.addItem(device.description(), bytes(device.id()).hex())
        self.device_combo.setCurrentIndex(max(0, self.device_combo.findData(previous)))
        self.device_combo.blockSignals(False)

    def _device_changed(self):
        value = self.device_combo.currentData() or ""
        self._save_settings({"output_device": value})
        self.controller.select_output(value)
        self.refresh_calibration()

    def _refresh_output_state(self):
        self.refresh_devices()
        self.refresh_calibration()

    def calibration_voice(self):
        self.speak("你好，这是一段音量校准语音。请帮我确认，这个声音和大家正常说话的音量是否接近。")

    def calibration_sound(self):
        path = self.paths.root / "calibration.wav"
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(48000)
            import array
            samples = array.array("h")
            for index in range(48000):
                t = index / 48000
                envelope = min(1.0, t / .02) * max(0.0, 1 - t) ** 2
                samples.append(int(7000 * envelope * (math.sin(2 * math.pi * 660 * t) + .4 * math.sin(2 * math.pi * 990 * t))))
            output.writeframes(samples.tobytes())
        self.play_sound("校准音效 · 柔和提示音", path)

    def _calibration_values(self):
        keys = [f"{channel}_{suffix}" for channel in ("voice", "sfx", "master") for suffix in ("db", "muted")]
        keys.append("output_device")
        values = {key: self.settings.get(key) for key in keys}
        values["actual_output_device"] = bytes(self.controller.output.device().id()).hex()
        return values

    def save_calibration(self):
        values = self._calibration_values()
        if any(values.get(f"{c}_muted") or values.get(f"{c}_db", 0) < -60 for c in ("voice", "sfx", "master")):
            self.show_status("请先解除三条通道的静音，再保存校准。")
            return
        calibration = {"values": values, "created": datetime.now().strftime("%Y-%m-%d %H:%M"), "oopz_reference": self.oopz_reference.text().strip(), "profile": PROCESSING_VERSION}
        try:
            self.storage.save_settings({"calibration": calibration})
        except OSError:
            logging.exception("Could not save calibration")
            self.show_status("校准预设未能写入磁盘，请检查数据目录后重试。")
            return
        self.settings["calibration"] = calibration
        self.refresh_calibration()
        self.show_status("已保存校准预设；Oopz 伴奏设置请按参考值手动确认。")

    def restore_calibration(self):
        calibration = self.settings.get("calibration")
        if not calibration:
            self.show_status("还没有保存过校准预设")
            return
        saved = self._save_settings({key: value for key, value in calibration["values"].items() if key != "actual_output_device"})
        for channel, strip in self.strips.items():
            strip.blockSignals(True)
            strip.set_gain(float(self.settings[f"{channel}_db"]))
            strip.set_muted(bool(self.settings[f"{channel}_muted"]))
            strip.blockSignals(False)
        self.refresh_devices()
        self.controller.select_output(self.settings.get("output_device", ""))
        self.controller.update_gain()
        self._update_loudness()
        self.oopz_reference.setText(calibration.get("oopz_reference", ""))
        self.refresh_calibration()
        if saved:
            self.show_status("已恢复工具校准预设，请同时检查 Oopz 伴奏音量。")

    def refresh_calibration(self):
        calibration = self.settings.get("calibration")
        if not calibration:
            text = "尚未校准 · 建议首次连接后确认频道音量"
        elif calibration.get("values") != self._calibration_values() or calibration.get("profile") != PROCESSING_VERSION:
            text = "设置已变化 · 建议重新校准或恢复预设"
        else:
            text = f"校准已保存 · {calibration.get('created', '')}"
        if hasattr(self, "calibration_label"):
            self.calibration_label.setText(text)
        if hasattr(self, "calibration_badge"):
            self.calibration_badge.setText("已保存校准" if calibration and calibration.get("values") == self._calibration_values() and calibration.get("profile") == PROCESSING_VERSION else "需要校准")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in (".mp3", ".wav", ".mp4") for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop) and isinstance(watched, QWidget) and watched.window() is self:
            mime = event.mimeData()
            files = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in (".mp3", ".wav", ".mp4")] if mime.hasUrls() else []
            if files:
                if event.type() == QEvent.Type.Drop:
                    self._import_paths(files)
                    self.change_page(1)
                    self._sound_tab(0)
                event.acceptProposedAction()
                return True
        return super().eventFilter(watched, event)

    def dropEvent(self, event):
        filenames = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in (".mp3", ".wav", ".mp4")]
        if filenames:
            self._import_paths(filenames)
            self.change_page(1)
            self._sound_tab(0)
            event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent):
        self._closing = True
        self.hotkey_service.close()
        self.library_cleanup_timer.stop()
        self.library_jobs.clear()
        QApplication.instance().removeEventFilter(self)
        self.search_cancel.set()
        self.misc_cancel.set()
        self._cancel_pack_task()
        self.controller.shutdown()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "rail_layout"):
            return
        compact = self.height() < 700
        self.voice_layout.setSpacing(5 if compact else 9)
        self.voice_layout.setContentsMargins(20 if compact else 24, 10 if compact else 16, 20 if compact else 24, 10 if compact else 14)
        self.favorites_scroll.setMinimumHeight(68 if compact else 76)
        self.favorites_scroll.setMaximumHeight(78 if compact else 100)
        self.editor.setMinimumHeight(90 if compact else 100)
        self.rail_layout.setSpacing(5 if compact else 10)
        self.rail_layout.setContentsMargins(18, 10 if compact else 22, 18, 10 if compact else 16)
        self.queue_list.setMinimumHeight(60 if compact else 90)
