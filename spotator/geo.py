# SPDX-License-Identifier: GPL-3.0-or-later
"""Maidenhead locators and great-circle bearings. Pure: numbers in, numbers out.

The bearing is the initial great-circle heading from our station to theirs:
what a beam is pointed at. The long path is the same circle the other way
round, 180 degrees away.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Mean Earth radius (IUGG), km. Good to ~0.5% for a heading and a distance.
EARTH_RADIUS_KM = 6371.0088


class GridError(ValueError):
    """Not a Maidenhead locator."""


DIGITS = "0123456789"  # not str.isdigit(), which also passes "²"


def normalize_grid(grid: str) -> str:
    """``fn31PR`` -> ``FN31pr``. Raises GridError for anything that isn't 2, 4, 6 or 8 valid characters."""
    g = grid.strip()
    if len(g) not in (2, 4, 6, 8):
        raise GridError(f"{grid!r}: a locator has 2, 4, 6 or 8 characters")
    g = g[:2].upper() + g[2:4] + g[4:6].lower() + g[6:8]
    if not ("A" <= g[0] <= "R" and "A" <= g[1] <= "R"):
        raise GridError(f"{grid!r}: the field (first two letters) runs A to R")
    if len(g) >= 4 and not (g[2] in DIGITS and g[3] in DIGITS):
        raise GridError(f"{grid!r}: the square (characters 3-4) is two digits")
    if len(g) >= 6 and not ("a" <= g[4] <= "x" and "a" <= g[5] <= "x"):
        raise GridError(f"{grid!r}: the subsquare (characters 5-6) runs a to x")
    if len(g) == 8 and not (g[6] in DIGITS and g[7] in DIGITS):
        raise GridError(f"{grid!r}: the extended square (characters 7-8) is two digits")
    return g


def grid_to_latlon(grid: str) -> tuple[float, float]:
    """The centre of a locator, as (latitude, longitude) in degrees."""
    g = normalize_grid(grid)
    lon = -180.0 + (ord(g[0]) - ord("A")) * 20.0
    lat = -90.0 + (ord(g[1]) - ord("A")) * 10.0
    lon_size, lat_size = 20.0, 10.0
    if len(g) >= 4:
        lon += int(g[2]) * 2.0
        lat += int(g[3]) * 1.0
        lon_size, lat_size = 2.0, 1.0
    if len(g) >= 6:
        lon_size, lat_size = lon_size / 24.0, lat_size / 24.0
        lon += (ord(g[4]) - ord("a")) * lon_size
        lat += (ord(g[5]) - ord("a")) * lat_size
    if len(g) == 8:
        lon_size, lat_size = lon_size / 10.0, lat_size / 10.0
        lon += int(g[6]) * lon_size
        lat += int(g[7]) * lat_size
    return lat + lat_size / 2.0, lon + lon_size / 2.0


def initial_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle heading from point 1 to point 2, degrees clockwise from true north, 0 <= b < 360."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return _wrap(math.degrees(math.atan2(y, x)))


def _wrap(deg: float) -> float:
    """deg into 0 <= d < 360. A hair below 0 wraps to 360.0 in floats; that is 0."""
    d = deg % 360.0
    return 0.0 if d >= 360.0 else d


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle (short path) distance, km. Haversine."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class Path:
    """Where to point the beam, both ways round."""

    short_deg: float
    long_deg: float
    short_km: float
    long_km: float

    @property
    def short_heading(self) -> int:
        """The short-path heading as the whole degree a rotator is sent: 0..359."""
        return round(self.short_deg) % 360

    @property
    def long_heading(self) -> int:
        return round(self.long_deg) % 360


def path_between(lat1: float, lon1: float, lat2: float, lon2: float) -> Path:
    short = initial_bearing(lat1, lon1, lat2, lon2)
    km = distance_km(lat1, lon1, lat2, lon2)
    return Path(
        short_deg=short,
        long_deg=(short + 180.0) % 360.0,
        short_km=km,
        long_km=2 * math.pi * EARTH_RADIUS_KM - km,
    )


# ── Azimuthal equidistant projection ─────────────────────────────────────────
# Centred on home: a point's distance from the centre is its great-circle
# distance, and its direction from the centre is its beam heading. So every
# straight line out of home is a true heading, at any range; the outer edge
# (pi * R) is the far side of the Earth.

ANTIPODE_KM = math.pi * EARTH_RADIUS_KM


def aeqd(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """(x east, y north) in km of a point, on the azimuthal equidistant map centred at (lat0, lon0)."""
    d = distance_km(lat0, lon0, lat, lon)
    if d < 1e-9:
        return 0.0, 0.0
    b = math.radians(initial_bearing(lat0, lon0, lat, lon))
    return d * math.sin(b), d * math.cos(b)


def bearing_of_xy(x: float, y: float) -> float:
    """The heading, 0 <= b < 360, of a map point (x east, y north) from the centre."""
    return _wrap(math.degrees(math.atan2(x, y)))


def destination(lat: float, lon: float, bearing_deg: float, km: float) -> tuple[float, float]:
    """The point `km` along the great circle leaving (lat, lon) at `bearing_deg`."""
    p1, l1 = math.radians(lat), math.radians(lon)
    b = math.radians(bearing_deg)
    d = km / EARTH_RADIUS_KM
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def parse_location(text: str) -> tuple[float, float, str]:
    """A home location typed by the user: a locator (FN31pr) or "lat, lon" in decimal degrees.

    Returns (lat, lon, label). Raises ValueError with a plain-words reason.
    """
    t = text.strip()
    if not t:
        raise ValueError("enter a grid square (e.g. FN31pr) or coordinates (e.g. 41.71, -72.73)")
    if "," in t or " " in t.strip():
        parts = [p for p in t.replace(",", " ").split() if p]
        if len(parts) != 2:
            raise ValueError("coordinates are two numbers: latitude, longitude")
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except ValueError:
            raise ValueError("coordinates are two numbers: latitude, longitude") from None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError("latitude runs -90 to 90 and longitude -180 to 180")
        return lat, lon, f"{lat:.4f}, {lon:.4f}"
    try:
        g = normalize_grid(t)
    except GridError as exc:
        raise ValueError(str(exc)) from None
    if len(g) < 4:
        raise ValueError(f"{g} is a whole field, 20° by 10°: too coarse to aim from. "
                         "Give at least 4 characters (FN31), better 6 (FN31pr)")
    lat, lon = grid_to_latlon(g)
    return lat, lon, g
