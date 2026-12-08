# SPDX-License-Identifier: GPL-3.0-or-later
import math

import pytest

from spotator import geo


def test_grid_centres():
    lat, lon = geo.grid_to_latlon("FN31pr")  # ARRL HQ's square
    assert lat == pytest.approx(41.7292, abs=1e-3) and lon == pytest.approx(-72.7083, abs=1e-3)
    lat, lon = geo.grid_to_latlon("IO91wm")
    assert lat == pytest.approx(51.5208, abs=1e-3) and lon == pytest.approx(-0.125, abs=1e-3)
    assert geo.grid_to_latlon("IO91") == pytest.approx((51.5, -1.0))
    assert geo.grid_to_latlon("io91WM") == geo.grid_to_latlon("IO91wm")


@pytest.mark.parametrize("bad", ["", "F", "FN3", "ZZ00", "FN3A", "FN31zz", "FN31pr5", "FN31prAB",
                                 "FN3²", "FN31pr5²"])  # "²" passes str.isdigit()
def test_bad_grids(bad):
    with pytest.raises(geo.GridError):
        geo.normalize_grid(bad)


def test_bearings_and_distances():
    assert geo.initial_bearing(0, 0, 0, 90) == pytest.approx(90.0)
    assert geo.initial_bearing(0, 0, 10, 0) == pytest.approx(0.0)
    assert geo.initial_bearing(10, 0, 0, 0) == pytest.approx(180.0)
    assert geo.initial_bearing(0, 0, 0, -90) == pytest.approx(270.0)
    assert geo.distance_km(0, 0, 0, 90) == pytest.approx(math.pi / 2 * geo.EARTH_RADIUS_KM)


def test_path_from_fn31pr_to_london():
    lat, lon = geo.grid_to_latlon("FN31pr")
    path = geo.path_between(lat, lon, 51.5, -0.12)
    assert path.short_heading == 52
    assert path.long_heading == 232
    assert path.short_km == pytest.approx(5416, abs=5)
    assert path.short_km + path.long_km == pytest.approx(2 * math.pi * geo.EARTH_RADIUS_KM)


def test_heading_rounds_to_0_to_359():
    p = geo.Path(short_deg=359.7, long_deg=179.7, short_km=1, long_km=2)
    assert p.short_heading == 0 and p.long_heading == 180


def test_aeqd_keeps_heading_and_distance():
    lat0, lon0 = geo.grid_to_latlon("FN31pr")
    for lat, lon in [(51.5, -0.12), (35.68, 139.69), (-33.87, 151.21), (64.1, -21.9)]:
        x, y = geo.aeqd(lat0, lon0, lat, lon)
        assert math.hypot(x, y) == pytest.approx(geo.distance_km(lat0, lon0, lat, lon), rel=1e-9)
        assert geo.bearing_of_xy(x, y) == pytest.approx(geo.initial_bearing(lat0, lon0, lat, lon), abs=1e-6)
    assert geo.aeqd(lat0, lon0, lat0, lon0) == (0.0, 0.0)


def test_destination_round_trip():
    lat0, lon0 = 41.71, -72.73
    for bearing in (0, 45, 135, 250, 359):
        lat, lon = geo.destination(lat0, lon0, bearing, 3000)
        assert geo.distance_km(lat0, lon0, lat, lon) == pytest.approx(3000, rel=1e-6)
        b = geo.initial_bearing(lat0, lon0, lat, lon)
        assert 0.0 <= b < 360.0
        assert min(abs(b - bearing), 360 - abs(b - bearing)) == pytest.approx(0, abs=1e-6)


def test_parse_location():
    assert geo.parse_location("FN31PR")[2] == "FN31pr"
    lat, lon, label = geo.parse_location(" 41.71, -72.73 ")
    assert (lat, lon) == (41.71, -72.73) and label == "41.7100, -72.7300"
    assert geo.parse_location("41.71 -72.73")[:2] == (41.71, -72.73)
    for bad in ("", "91, 0", "0, 181", "1, 2, 3", "north", "FN31p", "FN"):  # FN: a whole field, too coarse
        with pytest.raises(ValueError):
            geo.parse_location(bad)


def test_a_hair_west_of_north_is_0_not_360():
    assert (-1e-15) % 360.0 == 360.0  # the float trap
    assert geo._wrap(-1e-15) == 0.0
    assert 0.0 <= geo.bearing_of_xy(-1e-15, 1.0) < 360.0
    assert 0.0 <= geo.initial_bearing(41.71, -72.73, *geo.destination(41.71, -72.73, 0, 3000)) < 360.0
