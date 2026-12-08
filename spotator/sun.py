# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the Sun is overhead, for the greyline. Pure: a time in, angles out.

The low-precision solar position from the Astronomical Almanac: good to
about 0.01° in declination and well under 1° in longitude for decades either
side of 2000, far finer than a twilight band
hundreds of kilometres wide.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

J2000 = datetime(2000, 1, 1, 12, tzinfo=UTC)

# The Sun's centre is this far below the horizon at sunrise and sunset
# (refraction plus its radius), and this far for the end of nautical twilight.
SUNSET_DEG = -0.833
NAUTICAL_DUSK_DEG = -12.0


def subsolar_point(when: datetime) -> tuple[float, float]:
    """(latitude, longitude) in degrees where the Sun is straight overhead at `when` (aware, any zone)."""
    n = (when - J2000).total_seconds() / 86400.0  # days since J2000.0
    mean_lon = math.radians((280.460 + 0.9856474 * n) % 360.0)
    anomaly = math.radians((357.528 + 0.9856003 * n) % 360.0)
    ecl_lon = mean_lon + math.radians(1.915) * math.sin(anomaly) + math.radians(0.020) * math.sin(2 * anomaly)
    obliquity = math.radians(23.439 - 0.0000004 * n)
    declination = math.asin(math.sin(obliquity) * math.sin(ecl_lon))
    right_ascension = math.atan2(math.cos(obliquity) * math.sin(ecl_lon), math.cos(ecl_lon))
    gmst_hours = (18.697374558 + 24.06570982441908 * n) % 24.0
    lon = math.degrees(right_ascension) - gmst_hours * 15.0
    lon = (lon + 180.0) % 360.0 - 180.0
    return math.degrees(declination), lon


def unit_vector(lat: float, lon: float) -> tuple[float, float, float]:
    la, lo = math.radians(lat), math.radians(lon)
    return math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)


def solar_elevation(lat: float, lon: float, sun: tuple[float, float]) -> float:
    """The Sun's height above the horizon at (lat, lon), degrees, ignoring refraction."""
    p, s = unit_vector(lat, lon), unit_vector(*sun)
    dot = max(-1.0, min(1.0, p[0] * s[0] + p[1] * s[1] + p[2] * s[2]))
    return math.degrees(math.asin(dot))


def darkness(sin_elevation: float) -> float:
    """0 in daylight, 1 once nautical twilight ends, easing smoothly through the greyline."""
    lo, hi = math.sin(math.radians(SUNSET_DEG)), math.sin(math.radians(NAUTICAL_DUSK_DEG))
    t = (lo - sin_elevation) / (lo - hi)
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)  # smoothstep
