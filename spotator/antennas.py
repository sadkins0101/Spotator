# SPDX-License-Identifier: GPL-3.0-or-later
"""Antenna types, for the beam-width wedge on the map.

The widths are typical azimuth half-power (-3 dB) beamwidths for HF designs
of each kind. A real antenna's depends on its spacing and band, so any width
can be set instead with "Custom".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Antenna:
    key: str
    name: str
    beam_deg: int | None
    """None: draw no wedge, only the heading line."""


ANTENNAS: tuple[Antenna, ...] = (
    Antenna("yagi2", "Yagi, 2 elements", 70),
    Antenna("yagi3", "Yagi, 3 elements", 60),
    Antenna("yagi4", "Yagi, 4 elements", 52),
    Antenna("yagi5", "Yagi, 5 elements", 46),
    Antenna("yagi6", "Yagi, 6 or more elements", 40),
    Antenna("hexbeam", "Hexbeam", 65),
    Antenna("moxon", "Moxon", 70),
    Antenna("custom", "Custom", None),
    Antenna("none", "None (heading line only)", None),
)
CUSTOM = "custom"
NONE = "none"
DEFAULT = "yagi3"
MIN_DEG, MAX_DEG = 10, 180


def antenna(key: str) -> Antenna:
    """The antenna stored under key; the default for an unknown key."""
    by_key = {a.key: a for a in ANTENNAS}
    return by_key.get(key, by_key[DEFAULT])


def beam_width(key: str, custom_deg: int) -> int | None:
    """The wedge's width in degrees for a setting, or None for no wedge."""
    if key == NONE:
        return None
    if key == CUSTOM:
        return max(MIN_DEG, min(MAX_DEG, custom_deg))
    return antenna(key).beam_deg
