# SPDX-License-Identifier: GPL-3.0-or-later
"""DX cluster and RBN marks on the map."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent

from spotator import geo
from spotator.mapview import GHOST_ALPHA, MapView, SpotMark, cluster_tip
from spotator.spotfeed import ClusterMark

HOME = geo.grid_to_latlon("FN31pr")
LEVELS = [40.0, 400.0, 2400.0, 6400.0, geo.ANTIPODE_KM]
NOW = 1_000_000.0


def mark(call, lat, lon, approx=False, when=NOW, color="#FF0000", basis="grid FN42 (from the spot's comment)"):
    return ClusterMark(call, lat, lon, when, "RBN", color, approx, 14025.0, "20m", basis, "W3LPL-#", "CW 20 dB")


def make_view():
    view = MapView(None)
    view.resize(600, 600)
    view.set_levels(LEVELS)
    view.set_home(*HOME, "FN31pr")
    view.set_level(3)  # 6,400 km
    view._now = lambda: NOW
    return view


def render(view) -> QImage:
    image = QImage(view.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    view.render(image)
    return image


def point(view, m) -> QPointF:
    centre, _r, scale = view._geometry()
    return view._to_screen(centre, scale, *view._xy(m.lat, m.lon))


def click(view, pos):
    view.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, pos, view.mapToGlobal(pos),
                                     Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                     Qt.KeyboardModifier.NoModifier))


def test_filled_where_placed_hollow_where_only_the_country_is_known():
    view = make_view()
    placed = mark("K1ABC", 42.0, -80.0)
    rough = mark("VE3ABC", 46.0, -66.0, approx=True, basis="centre of Canada (from the callsign prefix)")
    view.set_cluster_spots([placed, rough])
    image = render(view)
    p = point(view, placed)
    assert QColor(image.pixel(int(p.x()), int(p.y()))).red() > 200
    r = point(view, rough)
    centre_pixel = QColor(image.pixel(int(r.x()), int(r.y())))
    assert centre_pixel.red() < 200 or centre_pixel.green() > 100  # hollow: no red dot in the middle
    ring = [QColor(image.pixel(int(r.x() + dx), int(r.y() + dy)))
            for dx, dy in ((5, 0), (-5, 0), (0, 5), (0, -5), (4, 3), (-4, -3), (3, -4), (-3, 4))]
    assert any(c.red() > 180 and c.green() < 120 for c in ring)


def test_clicking_a_mark_asks_for_a_lookup_with_its_frequency():
    view = make_view()
    m = mark("K1ABC", 42.0, -80.0)
    view.set_cluster_spots([m])
    picked = []
    view.clusterSpotPicked.connect(lambda call, hz: picked.append((call, hz)))
    headings = []
    view.headingPicked.connect(headings.append)
    p = point(view, m)
    click(view, QPointF(p.x() + 3, p.y() - 2))
    assert picked == [("K1ABC", 14_025_000)] and headings == []


def test_a_call_in_the_history_is_the_history_spot_not_a_cluster_mark():
    view = make_view()
    m = mark("K1ABC", 42.0, -80.0)
    view.set_cluster_spots([m])
    view.set_spots([SpotMark("K1ABC", 42.0, -80.0, NOW)])
    picks, cluster_picks = [], []
    view.spotPicked.connect(picks.append)
    view.clusterSpotPicked.connect(lambda c, hz: cluster_picks.append(c))
    click(view, point(view, m))
    assert picks == ["K1ABC"] and cluster_picks == []
    assert view.cluster_at(point(view, m)) is None


def test_marks_beyond_the_ring_are_left_off():
    view = make_view()
    view.set_level(1)  # 400 km
    far = mark("JA1ABC", 35.7, 139.7)
    view.set_cluster_spots([far])
    centre, r_px, scale = view._geometry()
    assert view._cluster_inside(centre, r_px, scale) == []
    assert not render(view).isNull()


def test_marks_fade_with_age():
    view = make_view()
    view.set_spot_fade(600)
    assert view.cluster_alpha(mark("A", 0, 0, when=NOW)) == 1.0
    assert view.cluster_alpha(mark("A", 0, 0, when=NOW - 600)) == pytest.approx(GHOST_ALPHA)
    view.set_spot_fade(0)
    assert view.cluster_alpha(mark("A", 0, 0, when=NOW - 6000)) == 1.0


def test_the_tooltip_says_how_rough_the_position_is():
    rough = mark("VE3ABC", 46.0, -66.0, approx=True, when=NOW - 180,
                 basis="centre of Canada (from the callsign prefix)")
    tip = cluster_tip(rough, NOW)
    assert tip.splitlines()[0] == "VE3ABC  ·  14,025.0 kHz (20m)  ·  RBN, 3 min ago"
    assert "de W3LPL-#: CW 20 dB" in tip
    assert "Position: centre of Canada" in tip and "may be far from here" in tip
    assert "only a callbook position gives a heading" in tip
    assert "far from here" not in cluster_tip(mark("K1ABC", 42.0, -80.0), NOW)


def test_many_marks_render_quickly_enough():
    view = make_view()
    view.set_level(4)
    marks = [mark(f"K{i}ABC", -60 + (i % 120), -180 + (i * 7) % 360, approx=i % 3 == 0) for i in range(600)]
    view.set_cluster_spots(marks)
    assert not render(view).isNull()


def test_the_tooltip_never_renders_markup_from_the_cluster(monkeypatch):
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QToolTip

    view = make_view()
    m = ClusterMark("K1ABC", 42.0, -80.0, NOW, "Cluster", "#FF0000", False, 14025.0, "20m",
                    "grid FN42", "W3LPL", "<b>loud</b> <img src='x'>")
    view.set_cluster_spots([m])
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, text, w=None: shown.append(text))
    p = point(view, m)
    view.event(QHelpEvent(QEvent.Type.ToolTip, QPoint(int(p.x()), int(p.y())), view.mapToGlobal(QPoint(0, 0))))
    assert shown and "&lt;b&gt;loud&lt;/b&gt;" in shown[0] and "<img" not in shown[0]
