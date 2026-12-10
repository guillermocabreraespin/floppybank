#!/usr/bin/env python3
"""Genera los PNG y el .ico desde logo.svg. Requiere PySide6 (solo para compilar).

El .ico lleva mapas de bits clásicos en los tamaños pequeños porque Windows XP no
entiende los iconos comprimidos en PNG.
"""
import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

ASSETS = Path(__file__).resolve().parent.parent / "src" / "fbsimple" / "assets"


def render(renderer: QSvgRenderer, size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    return image


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(data)


def dib_bytes(image: QImage) -> bytes:
    """Entrada de icono clásica: BGRA de abajo arriba y máscara de 1 bit."""
    w, h = image.width(), image.height()
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = bytearray()
    mask = bytearray()
    row_mask = ((w + 31) // 32) * 4
    for y in range(h - 1, -1, -1):
        bits = bytearray(row_mask)
        for x in range(w):
            argb = image.pixel(x, y)
            pixels += struct.pack("<I", argb)
            if (argb >> 24) < 128:
                bits[x // 8] |= 0x80 >> (x % 8)
        mask += bits
    return header + bytes(pixels) + bytes(mask)


def main() -> int:
    QGuiApplication(sys.argv)
    renderer = QSvgRenderer(str(ASSETS / "logo.svg"))
    if not renderer.isValid():
        raise SystemExit("logo.svg no es válido")
    for size in (32, 48, 64, 128, 256):
        render(renderer, size).save(str(ASSETS / f"logo{size}.png"))
    entries = [(s, dib_bytes(render(renderer, s))) for s in (16, 24, 32, 48)]
    entries.append((256, png_bytes(render(renderer, 256))))
    out = bytearray(struct.pack("<HHH", 0, 1, len(entries)))
    offset = 6 + 16 * len(entries)
    for size, data in entries:
        b = 0 if size == 256 else size
        out += struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _, data in entries:
        out += data
    (ASSETS / "logo.ico").write_bytes(bytes(out))
    print("Iconos creados en", ASSETS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
