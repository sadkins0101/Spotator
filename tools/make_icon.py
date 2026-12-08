# SPDX-License-Identifier: GPL-3.0-or-later
"""Draws the app icon: a beam from home, on a great-circle map, pointing at a spot.

    python tools/make_icon.py            # writes spotator/data/icon.png (1024 px)
    python tools/make_icon.py --icns     # also spotator/data/icon.icns (macOS, via iconutil)

The colours are the map's own: orange for the rotator's heading, yellow for the
selected spot, cyan for home.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QBrush,
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

DATA = Path(__file__).resolve().parent.parent / "spotator" / "data"
BEARING = 52.0  # degrees from north, clockwise


def _point(c: QPointF, r: float, bearing: float) -> QPointF:
    a = math.radians(bearing)
    return QPointF(c.x() + r * math.sin(a), c.y() - r * math.cos(a))


def draw(size: int = 1024) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 1024, size / 1024)

    # The macOS icon grid: an 824 px rounded square in a 1024 canvas.
    tile = QRectF(100, 100, 824, 824)
    shape = QPainterPath()
    shape.addRoundedRect(tile, 185, 185)
    bg = QLinearGradient(0, 100, 0, 924)
    bg.setColorAt(0, QColor("#1b3350"))
    bg.setColorAt(1, QColor("#0a1320"))
    p.fillPath(shape, bg)
    p.setClipPath(shape)

    c = QPointF(512, 530)
    radius = 330.0

    # The map disc and its range rings.
    sea = QRadialGradient(c, radius)
    sea.setColorAt(0, QColor("#16314a"))
    sea.setColorAt(1, QColor("#0f2233"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(sea))
    p.drawEllipse(c, radius, radius)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#2f4a63"), 6))
    for r in (radius / 3, radius * 2 / 3):
        p.drawEllipse(c, r, r)
    p.setPen(QPen(QColor("#6fa8dc"), 10))
    p.drawEllipse(c, radius, radius)

    # Compass ticks: long at the cardinal points, short every 30°.
    for deg in range(0, 360, 30):
        cardinal = deg % 90 == 0
        p.setPen(QPen(QColor("#c9d1d9" if cardinal else "#7d8b99"), 12 if cardinal else 7,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(_point(c, radius - (46 if cardinal else 28), deg), _point(c, radius - 10, deg))

    # North marker: a small triangle above the ring.
    north = QPainterPath()
    north.moveTo(_point(c, radius + 56, 0))
    north.lineTo(_point(c, radius + 18, -7))
    north.lineTo(_point(c, radius + 18, 7))
    north.closeSubpath()
    p.fillPath(north, QColor("#c9d1d9"))

    # The beam: a soft orange wedge, the antenna's lobe.
    wedge = QPainterPath()
    wedge.moveTo(c)
    span = 34.0
    rect = QRectF(c.x() - radius, c.y() - radius, 2 * radius, 2 * radius)
    wedge.arcTo(rect, 90 - (BEARING - span / 2), -span)
    wedge.closeSubpath()
    lobe = QRadialGradient(c, radius)
    lobe.setColorAt(0.0, QColor(255, 159, 28, 210))
    lobe.setColorAt(0.75, QColor(255, 159, 28, 90))
    lobe.setColorAt(1.0, QColor(255, 159, 28, 20))
    p.fillPath(wedge, lobe)

    # The heading needle.
    tip = _point(c, radius * 0.80, BEARING)
    p.setPen(QPen(QColor("#ff9f1c"), 26, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(c, tip)

    # The spot: a yellow dot with a ring, at the needle's tip.
    spot = _point(c, radius * 0.80, BEARING)
    p.setPen(QPen(QColor("#f0c419"), 9))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(spot, 62, 62)
    p.setPen(QPen(QColor("#0a1320"), 8))
    p.setBrush(QColor("#f0c419"))
    p.drawEllipse(spot, 34, 34)

    # Home.
    p.setPen(QPen(QColor("#0a1320"), 8))
    p.setBrush(QColor("#4dd0e1"))
    p.drawEllipse(c, 30, 30)

    p.end()
    return img


def write_icns(png: Path, icns: Path) -> None:
    if not shutil.which("iconutil"):
        raise SystemExit("iconutil not found: .icns needs macOS")
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = base * scale
                name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
                draw(px).save(str(iconset / name))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)], check=True)


def main() -> int:
    _app = QGuiApplication(sys.argv[:1])
    png = DATA / "icon.png"
    draw(1024).save(str(png))
    print(f"wrote {png}")
    if "--icns" in sys.argv:
        icns = DATA / "icon.icns"
        write_icns(png, icns)
        print(f"wrote {icns}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
