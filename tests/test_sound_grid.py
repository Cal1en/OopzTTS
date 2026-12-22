import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from oopz_tts.models import AppPaths
from oopz_tts.storage import Storage
from oopz_tts.theme import STYLE_SHEET
from oopz_tts.widgets import SoundCard, SoundGrid
from oopz_tts.window import MainWindow


APP = QApplication.instance() or QApplication([])


def drop_card(grid, identifier, destination):
    mime = QMimeData()
    mime.setData(SoundCard.MIME_TYPE, identifier.encode())
    enter = QDragEnterEvent(destination, Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop = QDropEvent(QPointF(destination), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(grid.viewport(), enter)
    QApplication.sendEvent(grid.viewport(), drop)
    return drop


class SoundGridTests(unittest.TestCase):
    def setUp(self):
        self.grid = SoundGrid()
        self.grid.setStyleSheet(STYLE_SHEET)
        self.grid.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.grid.resize(640, 350)
        self.cards = []
        for index in range(9):
            card = SoundCard(f"测试音效 {index}", "游戏")
            card.set_drag_identifier(str(index))
            self.cards.append((str(index), card))
        self.grid.set_cards(self.cards)
        self.grid.show()
        APP.processEvents()

    def tearDown(self):
        self.grid.close()
        self.grid.deleteLater()
        APP.processEvents()

    def test_compact_cards_reflow_with_available_width(self):
        self.assertEqual(self.grid.columns, 3)
        self.assertTrue(all(card.height() == 76 for _, card in self.grid.cards))
        self.assertEqual(self.grid.grid.getItemPosition(3)[:2], (1, 0))
        self.grid.resize(420, 350)
        APP.processEvents()
        self.assertEqual(self.grid.columns, 2)
        self.assertEqual(self.grid.grid.getItemPosition(3)[:2], (1, 1))
        self.grid.resize(250, 350)
        APP.processEvents()
        self.assertEqual(self.grid.columns, 1)
        self.assertEqual(self.grid.horizontalScrollBar().maximum(), 0)

    def test_drop_reorders_without_playing_and_emits_visible_order(self):
        orders, plays = [], []
        self.grid.orderChanged.connect(orders.append)
        self.cards[0][1].playRequested.connect(lambda: plays.append(True))
        last = self.grid.cards[-1][1].geometry()
        destination = self.grid.content.mapTo(self.grid.viewport(), last.bottomRight() - QPoint(1, 1))
        dropped = drop_card(self.grid, "0", destination)
        self.assertTrue(dropped.isAccepted())
        self.assertEqual(orders, [[str(index) for index in range(1, 9)] + ["0"]])
        self.assertEqual(plays, [])
        self.grid.cards[-1][1].play_button.click()
        self.assertEqual(plays, [True])

    def test_unknown_drag_and_noop_do_not_change_order(self):
        orders = []
        self.grid.orderChanged.connect(orders.append)
        first = self.grid.cards[0][1].geometry().topLeft() + QPoint(2, 2)
        position = self.grid.content.mapTo(self.grid.viewport(), first)
        self.assertFalse(drop_card(self.grid, "missing", position).isAccepted())
        self.assertTrue(drop_card(self.grid, "0", position).isAccepted())
        self.assertEqual(orders, [])

    def test_drag_starts_from_card_without_starting_audio(self):
        card = self.cards[0][1]
        plays = []
        card.playRequested.connect(lambda: plays.append(True))
        press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(18, 12), QPointF(18, 12), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(75, 12), QPointF(75, 12), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        with patch("oopz_tts.widgets.QDrag") as create_drag:
            QApplication.sendEvent(card, press)
            QApplication.sendEvent(card, move)
        drag = create_drag.return_value
        mime = drag.setMimeData.call_args.args[0]
        self.assertEqual(bytes(mime.data(SoundCard.MIME_TYPE)), b"0")
        drag.exec.assert_called_once_with(Qt.DropAction.MoveAction)
        drag.deleteLater.assert_called_once()
        self.assertEqual(plays, [])

    def test_drag_near_edge_scrolls_to_more_sounds(self):
        self.grid.resize(420, 170)
        APP.processEvents()
        bar = self.grid.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.grid._drag_point = QPoint(100, self.grid.viewport().height() - 1)
        self.grid._auto_scroll()
        self.assertGreater(bar.value(), 0)
        self.grid._end_drag()
        self.assertFalse(self.grid._scroll_timer.isActive())


class SoundOrderWindowTests(unittest.TestCase):
    def test_filtered_drag_survives_restart_and_keeps_hidden_positions(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = AppPaths(Path(directory))
            storage = Storage(paths)
            storage.save_settings({"master_muted": True})
            source = Path(directory) / "tone.wav"
            with wave.open(str(source), "wb") as stream:
                stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                stream.writeframes(bytes(960))
            for index in range(5):
                storage.import_sound(source, name=f"sound {index}", group="显示" if index % 2 == 0 else "隐藏")
            original = storage.sounds
            window = MainWindow(storage, None, paths)
            window.setStyleSheet(STYLE_SHEET)
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.change_page(1)
            window.show()
            try:
                window.group_filter.setCurrentText("显示")
                APP.processEvents()
                grid = window.sound_grid
                first, last = grid.cards[0][0], grid.cards[-1][1]
                point = grid.content.mapTo(grid.viewport(), last.geometry().bottomRight() - QPoint(1, 1))
                self.assertTrue(drop_card(grid, first, point).isAccepted())
                self.assertIsNone(window.controller.active)
                result = Storage(paths).sounds
                self.assertEqual([item["id"] for item in result], [original[i]["id"] for i in [2, 1, 4, 3, 0]])
                with patch.object(storage, "reorder_sounds", side_effect=OSError("disk full")):
                    window.reorder_sounds([item["id"] for item in original])
                APP.processEvents()
                self.assertIn("保存失败", window.status_label.text())
                self.assertEqual([key for key, _ in window.sound_grid.cards], [original[i]["id"] for i in [2, 4, 0]])
            finally:
                window.close()
                window.controller.pool.waitForDone(1000)
                window.deleteLater()
                APP.processEvents()
