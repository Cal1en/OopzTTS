"""Original, quiet industrial styling inspired by the Arknights website."""

from PySide6.QtWidgets import QLabel


STYLE_SHEET = """
* { font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; }
QWidget { color: #e8ecef; font-size: 12px; }
QMainWindow, QDialog { background: #111416; }
QWidget#appRoot { background: #11171c; }
QFrame#appHeader { background: #161e24; border-bottom: 1px solid #34434d; }
QFrame#navigation { background: #131b21; border-right: 1px solid #303e48; }
QFrame#rightRail { background: #151f27; border-left: 1px solid #354652; }
QFrame#footer { background: #131c23; border-top: 1px solid #344651; }
QStackedWidget#pages { background: #11191f; }
QFrame { border: none; }
QWidget#Sidebar, QFrame#Sidebar { background: #161a1d; border-right: 1px solid #30373c; }
QFrame#Panel, QFrame[role="panel"] { background: #191e22; border: 1px solid #30373c; }
QLabel { background: transparent; }
QLabel[role="eyebrow"] { color: #7e929e; font-family: "Segoe UI"; font-size: 10px; letter-spacing: 2px; }
QLabel[role="title"] { color: #f4f6f7; font-size: 25px; font-weight: 700; }
QLabel[role="heading"] { color: #f0f5f7; font-size: 22px; font-weight: 700; }
QLabel[role="brandMark"] { color: #091b24; background: #18d1ff; padding: 2px 9px; font-family: "Segoe UI"; font-size: 28px; font-weight: 700; }
QLabel[role="brand"] { color: #e7f1f7; font-family: "Segoe UI"; font-size: 13px; font-weight: 600; letter-spacing: 2px; }
QLabel[role="micro"] { color: #7390a1; font-family: "Segoe UI"; font-size: 10px; letter-spacing: 1px; }
QLabel[role="section"] { color: #eef1f3; font-size: 14px; font-weight: 600; }
QLabel[role="subtitle"], QLabel[role="muted"] { color: #93a0a9; }
QLabel[role="accent"] { color: #18d1ff; }
QLabel[role="mono"] { color: #99a8b2; font-family: "Cascadia Mono", "Consolas"; font-size: 10px; }
QLabel[role="warning"] { color: #ecc87b; }
QPushButton { background: #222a30; color: #dbe3e8; border: 1px solid #39454e; padding: 7px 12px; min-height: 18px; }
QPushButton:hover { background: #2b3740; border-color: #6c929f; color: #ffffff; }
QPushButton:pressed { background: #101f28; border-color: #18d1ff; }
QPushButton:focus { border-color: #18d1ff; }
QPushButton:disabled { background: #1b2024; color: #55616a; border-color: #2a3238; }
QPushButton[variant="primary"], QPushButton#PrimaryButton { background: #18d1ff; color: #071820; border-color: #18d1ff; font-weight: 600; }
QPushButton[variant="primary"]:hover, QPushButton#PrimaryButton:hover { background: #6de3ff; border-color: #6de3ff; }
QPushButton[variant="primary"]:disabled, QPushButton#PrimaryButton:disabled { background: #26424d; color: #8299a4; border-color: #355460; }
QPushButton[variant="danger"], QPushButton#StopButton { color: #ffb4a9; border-color: #78534f; background: #322421; }
QPushButton[variant="danger"]:hover, QPushButton#StopButton:hover { background: #56332c; border-color: #d48778; }
QPushButton[variant="ghost"] { background: transparent; border-color: transparent; color: #95a5af; }
QPushButton[variant="ghost"]:hover { background: #29333a; border-color: #3e525e; color: #e8ecef; }
QPushButton[variant="nav"] { text-align: left; background: transparent; border: none; border-left: 2px solid transparent; padding: 12px 14px; color: #9ca9b1; }
QPushButton[variant="nav"]:hover { background: #1e282f; color: #eaf0f3; }
QPushButton[variant="nav"]:checked { background: #213540; border-left-color: #18d1ff; color: #66e0ff; }
QFrame#navigation QPushButton[variant="nav"] { text-align: center; padding: 8px 4px; }
QPushButton[variant="phrase"] { text-align: left; padding: 7px 10px; background: #1b2a34; border-color: #385466; border-left: 2px solid #527b90; color: #c9e3f0; }
QPushButton[variant="phrase"]:hover { background: #254555; border-color: #568ca3; border-left-color: #18d1ff; color: #e7faff; }
QPushButton[variant="tab"] { background: transparent; border: none; border-bottom: 2px solid #334650; color: #7f9cab; padding: 8px 15px; }
QPushButton[variant="tab"]:hover { background: #1b303b; color: #c8edf9; }
QPushButton[variant="tab"]:checked { background: #17323f; color: #59dcff; border-bottom-color: #18d1ff; }
QPushButton:checked { border-color: #18d1ff; color: #6fe2ff; background: #163441; }
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: #10171c; color: #edf2f5; border: 1px solid #3a4852; padding: 8px; selection-background-color: #18d1ff; selection-color: #071820; }
QPlainTextEdit { font-size: 15px; padding: 12px; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #18d1ff; }
QLineEdit:disabled, QComboBox:disabled { color: #63717b; background: #181e22; }
QComboBox { padding-right: 25px; min-height: 18px; }
QComboBox::drop-down { border: none; width: 25px; }
QComboBox::down-arrow { image: none; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid #8bb4c4; width: 0; height: 0; }
QComboBox QAbstractItemView { background: #1b252d; color: #e6eef3; border: 1px solid #4a6878; selection-background-color: #21495c; }
QListWidget { background: #10171c; border: 1px solid #303d46; outline: none; }
QListWidget::item { padding: 9px; border-bottom: 1px solid #26323a; }
QListWidget::item:selected { background: #183e4e; color: #e7faff; }
QListWidget::item:hover { background: #22323c; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: #141b20; width: 7px; margin: 0; }
QScrollBar::handle:vertical { background: #43535f; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #6f98ab; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
QScrollBar:horizontal { background: #141b20; height: 7px; }
QScrollBar::handle:horizontal { background: #43535f; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QCheckBox { spacing: 8px; color: #c4d0d8; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid #536671; background: #111a20; }
QCheckBox::indicator:checked { background: #18d1ff; border: 3px solid #173a48; }
QSlider::groove:horizontal { background: #33434f; height: 3px; }
QSlider::handle:horizontal { background: #c4d8e2; border: 1px solid #e2f3fa; width: 12px; margin: -5px 0; }
QSlider::groove:vertical { background: #080d11; width: 5px; border-left: 1px solid #39454c; border-right: 1px solid #202b33; }
QSlider::handle:vertical { background: #c5d1d8; height: 20px; margin: 0 -8px; border-top: 2px solid #eff7fb; border-bottom: 3px solid #788994; }
QSlider::handle:vertical:hover { background: #6ee1fc; border-top-color: #a7edff; border-bottom-color: #32a7c3; }
QSlider::handle:vertical:pressed { background: #18d1ff; }
QToolTip { background: #e0eaf0; color: #16232b; border: 1px solid #18d1ff; padding: 6px; }
QStatusBar { background: #11181d; color: #8396a2; border-top: 1px solid #2d3a43; }
QTabWidget::pane { border: 1px solid #34434e; }
QTabBar::tab { background: #1b242b; color: #95a7b2; padding: 9px 15px; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { background: #20353f; color: #65ddfa; border-bottom-color: #18d1ff; }
QGroupBox { border: 1px solid #34434d; margin-top: 16px; padding-top: 13px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: #b9d3df; }
QFrame#SoundCard { background: #1b242b; border: 1px solid #35454f; border-left: 2px solid #405562; }
QFrame#SoundCard:hover { background: #21323c; border-color: #497184; border-left-color: #18d1ff; }
QFrame#SoundCard QPushButton { min-height: 16px; padding: 3px 6px; font-size: 11px; }
QFrame#SoundCard QLabel[role="section"] { font-size: 12px; }
QFrame#SoundCard QLabel[role="muted"] { font-size: 11px; }
QFrame#MixerStrip { background: #161f26; border-top: 2px solid #3a5666; }
QLabel#FaderTitle { color: #e2edf4; font-size: 12px; font-weight: 600; }
QLabel#FaderSubtitle { color: #6f91a3; font-family: "Segoe UI"; font-size: 9px; letter-spacing: 1px; }
QLabel#FaderValue { color: #7fe7ff; font-family: "Consolas"; font-size: 11px; }
QPushButton#MuteButton { min-height: 15px; padding: 2px 10px; color: #92a8b5; background: #202e38; border: 1px solid #3d5666; }
QPushButton#MuteButton:checked { color: #ffd1c5; background: #5b332c; border-color: #c78170; }
QSplitter::handle { background: #2c3c47; }
QProgressBar { border: none; background: #253642; color: transparent; }
QProgressBar::chunk { background: #18d1ff; }
QMenu { background: #1a2731; color: #d8e8f1; border: 1px solid #456173; padding: 4px; }
QMenu::item { padding: 7px 20px; }
QMenu::item:selected { background: #244b60; color: #a7eeff; }
"""


def make_label(text: str, role: str = "", parent=None) -> QLabel:
    label = QLabel(text, parent)
    if role:
        label.setProperty("role", role)
    return label
