# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign prefix to country (cty.dat)."""

import pytest

from spotator import cty

SAMPLE = """\
England:                  14:  27:  EU:   52.77:     1.47:     0.0:  G:
    2E,G,M,=G0EXACT;
Christmas Island:         29:  54:  OC:  -10.48:  -105.63:    -7.0:  VK9X:
    VK9X,=VK9AA(29)[54];
Australia:                30:  55:  OC:  -23.70:  -132.33:   -10.0:  VK:
    AX,VK,VK4(30)[55];
United States:            05:  08:  NA:   37.60:    91.87:     5.0:  K:
    AA,K,N,W;
Broken line with no numbers
    ZZ;
"""


@pytest.fixture
def table():
    return cty.CtyTable(SAMPLE)


def test_longest_prefix_and_west_positive_longitude(table):
    e = table.entity("VK9XYZ")
    assert e is not None and e.name == "Christmas Island"
    assert e.lat == pytest.approx(-10.48) and e.lon == pytest.approx(105.63)
    us = table.entity("W1AW")
    assert us is not None and us.prefix == "K" and us.lon == pytest.approx(-91.87)
    assert table.entity("vk2abc").name == "Australia"  # case doesn't matter


def test_exact_calls_and_zone_overrides(table):
    assert table.entity("G0EXACT").name == "England"
    assert table.entity("VK9AA").name == "Christmas Island"  # "(29)[54]" stripped
    assert table.entity("VK4ABC").name == "Australia"


def test_slashes(table):
    assert table.entity("G3ABC/VK4").name == "Australia"  # operating from there
    assert table.entity("W1AW/P").name == "United States"  # portable says nothing about the country
    assert table.entity("W1AW/QRP").name == "United States"


def test_unknown_and_bad_lines(table):
    assert table.entity("ZZ1ABC") is None  # its header didn't parse, so it never counts
    assert table.entity("") is None
    assert table.entity("0") is None
    assert len(table) == 4


def test_bundled_file_loads():
    table = cty.table()
    assert len(table) > 300
    assert table.entity("JA1ABC").name == "Japan"
    assert table.entity("DL1ABC").continent == "EU"
