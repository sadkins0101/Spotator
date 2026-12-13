# SPDX-License-Identifier: GPL-3.0-or-later
import math
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPixmap

from spotator import geo, themes
from spotator.mapview import GHOST_ALPHA, GREYLINE_CELLS, MapView, SpotMark, level_for, nice_step

HOME = geo.grid_to_latlon("FN31pr")
LEVELS = [40.0, 400.0, 2400.0, 6400.0, geo.ANTIPODE_KM]


def make_view(tiles=None):
    view = MapView(tiles)
    view.resize(600, 600)
    view.set_levels(LEVELS)
    view.set_home(*HOME, "FN31pr")
    return view


def render(view) -> QImage:
    image = QImage(view.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    view.render(image)
    return image


def click(view, x, y):
    pos = QPointF(x, y)
    view.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, pos, view.mapToGlobal(pos),
                                     Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                     Qt.KeyboardModifier.NoModifier))


def test_nice_steps_and_levels():
    assert nice_step(250) == 100
    assert nice_step(25) == 10
    assert nice_step(12437) == 5000
    assert level_for(400, LEVELS) == 1
    assert level_for(800, LEVELS) == 1
    assert level_for(1600, LEVELS) == 2


def test_renders_every_level_without_home_and_with_spots():
    view = MapView(None)
    view.resize(500, 400)
    assert not render(view).isNull()  # "set your location" message
    view = make_view()
    view.set_spots([SpotMark("G0CALL", 51.5, -0.12), SpotMark("W3CALL", 38.9, -77.04)])
    view.set_selected("G0CALL", long_path=True)
    view.set_heading(50)
    view.set_target(230)
    for i in range(len(LEVELS)):
        view.set_level(i)
        assert view.radius_km() == LEVELS[i]
        image = render(view)
        assert not image.isNull()
    # the heading needle is drawn: orange pixels along bearing 050 at half radius
    view.set_level(1)
    image = render(view)
    r = min(600, 600) / 2 - 30
    a = math.radians(50)
    x, y = 300 + 0.5 * r * math.sin(a), 300 - 0.5 * r * math.cos(a)
    c = QColor(image.pixel(int(x), int(y)))
    assert c.red() > 200 and 100 < c.green() < 200 and c.blue() < 80, c.name()


def test_clicks_pick_headings_and_spots():
    view = make_view()
    picked: list[int] = []
    spots: list[str] = []
    view.headingPicked.connect(picked.append)
    view.spotPicked.connect(spots.append)
    click(view, 300 + 100, 300)
    click(view, 300, 300 - 100)
    click(view, 300 - 70, 300 + 70)
    assert picked == [90, 0, 225]
    view.set_level(2)
    view.set_spots([SpotMark("W3CALL", 38.9, -77.04)])
    centre, r_px, scale = view._geometry()
    pt, inside = view._spot_point(centre, r_px, scale, SpotMark("W3CALL", 38.9, -77.04))
    assert inside
    click(view, pt.x() + 3, pt.y() - 2)
    assert spots == ["W3CALL"]


def test_far_spots_sit_on_the_ring_in_their_direction():
    view = make_view()
    view.set_level(0)
    centre, r_px, scale = view._geometry()
    pt, inside = view._spot_point(centre, r_px, scale, SpotMark("G0CALL", 51.5, -0.12))
    assert not inside
    dx, dy = pt.x() - centre.x(), centre.y() - pt.y()
    assert math.hypot(dx, dy) < r_px
    assert geo.bearing_of_xy(dx, dy) == geo.path_between(*HOME, 51.5, -0.12).short_deg or \
        abs(geo.bearing_of_xy(dx, dy) - geo.path_between(*HOME, 51.5, -0.12).short_deg) < 0.01


def test_level_steps_from_between_levels():
    view = make_view()
    view.set_level(1)
    view.step_level(-1)
    assert view.radius_km() == LEVELS[0]
    view.step_level(-1)
    assert view.radius_km() == LEVELS[0]
    view.set_radius_km(800)  # between State and Country, nearest State
    view.step_level(+1)
    assert view.radius_km() == LEVELS[2]
    view.set_radius_km(800)
    view.step_level(-1)
    assert view.radius_km() == LEVELS[1]
    view.set_level(4)
    view.step_level(+1)
    assert view.radius_km() == LEVELS[4]


class FakeTiles(QObject):
    tileReady = Signal()

    def __init__(self):
        super().__init__()
        self.asked: list[tuple[int, int, int]] = []
        self.pix = QPixmap(256, 256)
        self.pix.fill(QColor("#ff00ff"))

    def begin_frame(self):
        pass

    def end_frame(self):
        pass

    def tile(self, z, x, y):
        self.asked.append((z, x, y))
        return self.pix


def test_street_tiles_only_at_local_zoom():
    tiles = FakeTiles()
    view = make_view(tiles)
    view.set_level(0)
    assert view.tiles_showing()
    image = render(view)
    c = QColor(image.pixel(QPoint(320, 280)))
    assert c.red() > 150 and c.blue() > 150 and c.green() < 60, c.name()  # the (dimmed) tile
    zooms = {z for z, _, _ in tiles.asked}
    assert zooms == {9} or zooms == {10}, zooms  # ~40 km radius in 270 px
    tiles.asked.clear()
    view.set_level(1)
    assert not view.tiles_showing()
    render(view)
    assert tiles.asked == []
    view.set_level(0)
    view.set_tiles_enabled(False)
    assert not view.tiles_showing()


# ── Look: fading spots, greyline, beam, theme ──


def test_spots_fade_but_the_newest_and_selected_stay_solid():
    view = MapView()
    view.set_home(41.71, -72.73, "FN31pr")
    view.set_spot_fade(600)
    view._now = lambda: 10_000.0
    old, middle, newest = (SpotMark("OLD", 51.5, -0.1, 9_000.0), SpotMark("MID", 35.7, 139.7, 9_700.0),
                           SpotMark("NEW", -33.9, 18.4, 9_990.0))
    view.set_spots([newest, old, middle])
    assert [s.call for s in view._spots] == ["OLD", "MID", "NEW"]  # newest drawn last
    assert view.spot_alpha(newest) == 1.0
    assert view.spot_alpha(old) == pytest.approx(GHOST_ALPHA)
    assert GHOST_ALPHA < view.spot_alpha(middle) < 1.0
    view.set_selected("OLD")
    assert view.spot_alpha(old) == 1.0
    view.set_spot_fade(0)
    assert view.spot_alpha(middle) == 1.0


def test_spot_colours_can_be_chosen_and_otherwise_follow_the_theme():
    view = make_view()
    view.set_greyline(False)
    view.set_spots([SpotMark("G0CALL", 51.5, -0.1, 1.0)])
    view.set_selected("G0CALL")

    def count(name: str) -> int:
        image = render(view)
        return sum(image.pixelColor(x, y).name() == name
                   for x in range(0, image.width(), 2) for y in range(0, image.height(), 2))

    assert view.spot_color("selected").name() == themes.DARK.selected
    assert count("#ff00ff") == 0
    view.set_spot_colors(selected="#ff00ff")
    assert view.spot_color("selected").name() == "#ff00ff"
    assert view.spot_color("spot").name() == themes.DARK.spot  # not chosen: the theme's
    assert count("#ff00ff") > 20  # the spot and its line
    view.set_theme(themes.LIGHT)
    assert view.spot_color("selected").name() == "#ff00ff"  # kept in every theme
    view.set_spot_colors()
    assert view.spot_color("selected").name() == themes.LIGHT.selected


def _greyline_alpha_at_centre(view, when):
    view._now = lambda: when.timestamp()
    view._greyline_key = None
    image = view._greyline_image()
    return image.pixelColor(GREYLINE_CELLS // 2, GREYLINE_CELLS // 2).alpha()


def test_greyline_is_clear_at_noon_and_shaded_at_midnight():
    view = MapView()
    view.set_home(0.0, 0.0, "JJ00aa")
    view.set_theme(themes.LIGHT)  # night shading only
    view.set_greyline(True, 0.5)
    noon = _greyline_alpha_at_centre(view, datetime(2024, 3, 20, 12, 7, tzinfo=UTC))
    midnight = _greyline_alpha_at_centre(view, datetime(2024, 3, 20, 0, 7, tzinfo=UTC))
    assert noon == 0
    assert midnight == pytest.approx(0.5 * 255, abs=2)


def test_dark_theme_lifts_the_day_side_a_little():
    view = MapView()
    view.set_home(0.0, 0.0, "JJ00aa")
    view.set_greyline(True, 0.5)
    noon = _greyline_alpha_at_centre(view, datetime(2024, 3, 20, 12, 7, tzinfo=UTC))
    assert noon == pytest.approx(0.5 * themes.DARK.day_lift * 255, abs=2)


def test_greyline_follows_the_opacity_setting():
    view = MapView()
    view.set_home(0.0, 0.0, "JJ00aa")
    view.set_theme(themes.LIGHT)
    view.set_greyline(True, 0.8)
    assert _greyline_alpha_at_centre(view, datetime(2024, 3, 20, 0, 7, tzinfo=UTC)) == pytest.approx(204, abs=2)


def _pixel(view, bearing, fraction):
    import math

    image = render(view)
    centre, r_px, _ = view._geometry()
    a = math.radians(bearing)
    x = centre.x() + fraction * r_px * math.sin(a)
    y = centre.y() - fraction * r_px * math.cos(a)
    return image.pixelColor(int(x), int(y))


def test_beam_wedge_tints_around_the_heading_only():
    view = MapView()
    view.resize(500, 500)
    view.set_home(41.71, -72.73, "FN31pr")
    view.set_level(4)
    view.set_heading(90)
    plain_in, plain_out = _pixel(view, 110, 0.5), _pixel(view, 160, 0.5)
    view.set_beam_width(60)
    beam_in, beam_out = _pixel(view, 110, 0.5), _pixel(view, 160, 0.5)
    assert beam_in != plain_in      # 20° off the heading, inside a 60° beam
    assert beam_out == plain_out    # 70° off, outside it


def test_theme_changes_the_map_colours():
    view = MapView()
    view.resize(400, 400)
    view.set_home(41.71, -72.73, "FN31pr")
    assert render(view).pixelColor(2, 2).name() == themes.DARK.bg
    view.set_theme(themes.LIGHT)
    assert render(view).pixelColor(2, 2).name() == themes.LIGHT.bg


def test_no_street_tiles_for_a_home_near_a_pole():
    """Near a pole the tile arithmetic would ask for an endless number of tiles."""
    tiles = FakeTiles()
    view = make_view(tiles)
    view.set_home(-90.0, 0.0, "-90.0000, 0.0000")
    view.set_level(0)
    assert not view.tiles_showing()
    render(view)
    assert tiles.asked == []
