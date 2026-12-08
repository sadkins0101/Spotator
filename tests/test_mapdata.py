# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from importlib.resources import files

import pytest

from spotator import mapdata
from spotator.mapdata import LABEL_LAYERS, LAYERS, LINE_LAYERS


def _any_point_in(lines, lat_lo, lat_hi, lon_lo, lon_hi) -> bool:
    return any(lat_lo <= lat <= lat_hi and lon_lo <= lon <= lon_hi for line in lines for lon, lat in line)


def _lines_with_points_in(lines, lat_lo, lat_hi, lon_lo, lon_hi):
    return [line for line in lines if any(lat_lo <= lat <= lat_hi and lon_lo <= lon <= lon_hi for lon, lat in line)]


def test_layer_names():
    assert set(LAYERS) == set(LINE_LAYERS) | set(LABEL_LAYERS)
    assert LAYERS == ("coastline", "lakes", "borders", "states", "places", "countries")


@pytest.mark.parametrize("layer", LINE_LAYERS)
def test_line_layers_load_and_are_valid(layer):
    lines = mapdata.polylines(layer)
    assert len(lines) > 100
    for line in lines:
        assert len(line) >= 2
        for lon, lat in line:
            assert -180.0 <= lon <= 180.0
            assert -90.0 <= lat <= 90.0


@pytest.mark.parametrize("layer", LABEL_LAYERS)
def test_label_layers_load_and_are_valid(layer):
    rows = mapdata.labels(layer)
    assert len(rows) > 100
    for label in rows:
        assert label.name
        assert -180.0 <= label.lon <= 180.0
        assert -90.0 <= label.lat <= 90.0
        assert isinstance(label.rank, int)
    ranks = [label.rank for label in rows]
    assert ranks == sorted(ranks), "labels come most important first"


def test_unknown_layer_is_refused():
    with pytest.raises(ValueError):
        mapdata.polylines("rivers")
    with pytest.raises(ValueError):
        mapdata.labels("rivers")
    with pytest.raises(ValueError):
        mapdata.polylines("places")  # a label layer is not a line layer
    with pytest.raises(ValueError):
        mapdata.labels("coastline")


def test_results_are_cached():
    assert mapdata.polylines("lakes") is mapdata.polylines("lakes")
    assert mapdata.labels("places") is mapdata.labels("places")


def test_lake_erie_and_lake_champlain_are_present():
    lakes = mapdata.polylines("lakes")
    # Lake Erie: about 41.4-42.9 N, 83.5-78.8 W. Its outline has a point near the middle.
    assert _any_point_in(lakes, 41.3, 43.0, -83.6, -78.8)
    # Lake Champlain: narrow, so a good check that small lakes survive the conversion.
    champlain = _lines_with_points_in(lakes, 44.0, 45.1, -73.5, -73.1)
    assert champlain, "Lake Champlain's outline is missing"
    # It is a closed ring.
    assert any(line[0] == line[-1] for line in champlain)


def test_lake_rings_are_closed():
    assert all(line[0] == line[-1] for line in mapdata.polylines("lakes"))


def test_connecticut_massachusetts_state_line_is_present():
    # The Connecticut/Massachusetts border runs at about 42.03 N, from 73.5 W to 71.8 W.
    states = mapdata.polylines("states")
    assert _any_point_in(states, 41.98, 42.08, -73.4, -71.85)


def test_us_and_canada_have_state_lines():
    states = mapdata.polylines("states")
    assert _any_point_in(states, 30.0, 49.0, -125.0, -67.0)  # contiguous US
    assert _any_point_in(states, 49.5, 70.0, -140.0, -60.0)  # Canada


def test_coastline_reaches_the_uk():
    assert _any_point_in(mapdata.polylines("coastline"), 50.0, 58.7, -8.0, 1.8)


def test_borders_include_us_canada():
    # The 49th parallel, around 49.0 N between 123 W and 95 W.
    assert _any_point_in(mapdata.polylines("borders"), 48.9, 49.1, -123.0, -95.2)


def test_places_have_hartford_and_nearby_cities():
    places = {label.name: label for label in mapdata.labels("places")}
    hartford = places["Hartford"]
    assert 41.6 < hartford.lat < 41.9 and -72.8 < hartford.lon < -72.5
    for name in ("New Haven", "Waterbury", "Bridgeport", "Providence", "Worcester"):
        assert name in places, name


def test_countries_have_us_and_japan():
    countries = {label.name: label for label in mapdata.labels("countries")}
    us = countries["United States of America"]
    assert 30 < us.lat < 50 and -125 < us.lon < -70
    japan = countries["Japan"]
    assert 30 < japan.lat < 45 and 128 < japan.lon < 146
    assert us.rank <= 2 and japan.rank <= 2


def test_data_files_are_small():
    data = files("spotator").joinpath("data")
    total = sum(len(data.joinpath(f"{layer}.json.gz").read_bytes()) for layer in LAYERS)
    assert total < 3_000_000
