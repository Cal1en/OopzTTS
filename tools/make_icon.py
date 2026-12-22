"""Render the V/ mark as a multi-resolution Windows icon without font files."""
from pathlib import Path
import struct

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPolygonF

def render(size):
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(QColor("#12171b"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 64.0, size / 64.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#18d1ff"))
    for path in (
        [(6, 17), (14, 17), (21, 39), (28, 17), (36, 17), (25, 48), (17, 48)],
        [(51, 14), (58, 14), (43, 51), (36, 51)],
    ):
        painter.drawPolygon(QPolygonF([QPointF(*p) for p in path]))
    painter.end()
    result = QByteArray()
    with_buffer = QBuffer(result)
    with_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(with_buffer, "PNG"):
        raise RuntimeError("Could not encode icon")
    with_buffer.close()
    return bytes(result)

def main():
    sizes = [16, 24, 32, 48, 64, 128, 256]
    chunks = [render(size) for size in sizes]
    directory = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + len(sizes) * 16
    for size, payload in zip(sizes, chunks):
        directory.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(payload), offset))
        offset += len(payload)
    Path(__file__).resolve().parents[1].joinpath("assets", "OopzTTS.ico").write_bytes(directory + b"".join(chunks))

if __name__ == "__main__":
    main()
