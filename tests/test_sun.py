# SPDX-License-Identifier: GPL-3.0-or-later
"""The Sun's position, against the 2024 solstices and equinox (times from the US Naval Observatory)."""

from datetime import UTC, datetime

import pytest

from spotator import sun


@pytest.mark.parametrize("when, declination", [
    (datetime(2024, 3, 20, 3, 6, tzinfo=UTC), 0.0),      # March equinox
    (datetime(2024, 6, 20, 20, 51, tzinfo=UTC), 23.44),  # June solstice
    (datetime(2024, 12, 21, 9, 20, tzinfo=UTC), -23.44),  # December solstice
])
def test_declination_at_equinox_and_solstices(when, declination):
    lat, _ = sun.subsolar_point(when)
    assert lat == pytest.approx(declination, abs=0.05)


def test_subsolar_longitude_follows_the_equation_of_time():
    # On 20 March the Sun runs about 7.5 minutes slow, so at 12:00 UTC it has
    # not yet reached Greenwich: it is overhead about 1.9° east.
    _, lon = sun.subsolar_point(datetime(2024, 3, 20, 12, 0, tzinfo=UTC))
    assert lon == pytest.approx(1.9, abs=0.3)


def test_subsolar_longitude_moves_west_15_degrees_an_hour():
    _, a = sun.subsolar_point(datetime(2024, 3, 20, 12, 0, tzinfo=UTC))
    _, b = sun.subsolar_point(datetime(2024, 3, 20, 13, 0, tzinfo=UTC))
    assert (a - b) % 360 == pytest.approx(15.0, abs=0.05)


def test_elevation_overhead_and_opposite():
    point = (10.0, 20.0)
    assert sun.solar_elevation(10.0, 20.0, point) == pytest.approx(90.0)
    assert sun.solar_elevation(-10.0, -160.0, point) == pytest.approx(-90.0)


def test_darkness_eases_from_day_to_night():
    import math

    def at(deg):
        return sun.darkness(math.sin(math.radians(deg)))

    assert at(10) == 0.0 and at(0) == 0.0
    assert at(-15) == 1.0
    steps = [at(d) for d in (-1, -3, -6, -9, -11)]
    assert steps == sorted(steps) and 0 < steps[0] < steps[-1] < 1
