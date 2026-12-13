# SPDX-License-Identifier: GPL-3.0-or-later
"""DX cluster and RBN marks on the map."""

from __future__ import annotations

import math

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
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
    assert "the heading comes from the callbook" in tip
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


def move(view, pos):
    view.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, pos, view.mapToGlobal(pos),
                                    Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                    Qt.KeyboardModifier.NoModifier))


def test_hovering_a_mark_rings_it_names_it_and_shows_a_hand():
    view = make_view()
    m = mark("K1ABC", 42.0, -80.0)
    view.set_cluster_spots([m])
    p = point(view, m)
    plain = render(view)
    move(view, QPointF(p.x() + 4, p.y() + 3))
    assert view.hovered() == "K1ABC"
    assert view.cursor().shape() == Qt.CursorShape.PointingHandCursor
    hovered = render(view)
    # The label sits to the right of the mark, beyond the call written there anyway.
    changed = sum(1 for x in range(int(p.x()) + 60, int(p.x()) + 200) for y in range(int(p.y()) - 6, int(p.y()) + 6)
                  if plain.pixel(x, y) != hovered.pixel(x, y))
    assert changed > 50
    move(view, QPointF(p.x() + 60, p.y() + 60))  # open map: a heading pick, not a mark
    assert view.hovered() is None and view.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_a_history_spot_is_hovered_before_a_mark_under_it():
    view = make_view()
    view.set_cluster_spots([mark("W1XYZ", 42.0, -80.0)])
    view.set_spots([SpotMark("K1ABC", 42.0, -80.0, NOW)])
    move(view, point(view, mark("K1ABC", 42.0, -80.0)))
    assert view.hovered() == "K1ABC"


def test_the_hover_follows_the_marks_under_a_still_pointer_and_ends_on_leaving():
    view = make_view()
    m = mark("K1ABC", 42.0, -80.0)
    view.set_cluster_spots([m])
    move(view, point(view, m))
    assert view.hovered() == "K1ABC"
    view.set_cluster_spots([])  # aged out under the pointer
    assert view.hovered() is None
    view.set_cluster_spots([m])
    assert view.hovered() == "K1ABC"
    view.leaveEvent(QEvent(QEvent.Type.Leave))
    assert view.hovered() is None and view.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_a_click_on_a_mark_flashes_at_once_then_the_flash_ends(monkeypatch):
    from spotator import mapview

    view = make_view()
    m = mark("K1ABC", 42.0, -80.0)
    view.set_cluster_spots([m])
    clock = [500.0]
    monkeypatch.setattr(mapview.time, "monotonic", lambda: clock[0])
    click(view, point(view, m))
    assert view._flash is not None and view._flash_timer.isActive()
    assert not render(view).isNull()
    clock[0] += mapview.FLASH_S
    view._flash_step()
    assert view._flash is None and not view._flash_timer.isActive()
    click(view, QPointF(point(view, m).x() + 80, point(view, m).y()))  # a heading pick: no flash
    assert view._flash is None


def test_the_label_stays_on_the_map_near_its_right_edge():
    view = make_view()
    view.set_level(4)  # the world, so a mark can sit near the right-hand edge
    centre, r_px, scale = view._geometry()
    # Find a place whose mark lands near the right edge.
    best = None
    for lon in range(-60, 181, 5):
        for lat in range(-60, 61, 5):
            pt = view._to_screen(centre, scale, *view._xy(lat, lon))
            if math.hypot(pt.x() - centre.x(), pt.y() - centre.y()) < r_px - 10 and (best is None or pt.x() > best[2]):
                best = (lat, lon, pt.x())
    m = mark("VK9XX", best[0], best[1])
    view.set_cluster_spots([m])
    p = point(view, m)
    move(view, p)
    assert view.hovered() == "VK9XX" and p.x() > view.width() - 120
    hovered = render(view)
    def red(x0, x1):
        return sum(1 for x in range(max(0, x0), min(view.width(), x1)) for y in range(int(p.y()) - 14, int(p.y()) + 14)
                   if QColor(hovered.pixel(x, y)).red() > 200 and QColor(hovered.pixel(x, y)).green() < 80)

    assert red(int(p.x()) - 300, int(p.x()) - 12) > 40  # the label, its border and call in red, flipped left
    assert red(int(p.x()) + 12, view.width()) < 10  # and nothing of it off to the right
