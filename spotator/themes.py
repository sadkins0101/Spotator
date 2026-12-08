# SPDX-License-Identifier: GPL-3.0-or-later
"""Map colour themes.

Each theme keeps the same meanings: the rotator's heading is the warm accent,
the heading in the Turn box the cool one, and the selected spot the bright
one. Night keeps every colour red and dim, to spare eyes adapted to the dark.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication


@dataclass(frozen=True)
class MapTheme:
    key: str
    name: str
    bg: str
    sea: str
    coast: str
    lake: str
    border: str
    state: str
    place: str
    country: str
    ring: str
    compass: str
    heading: str
    target: str
    spot: str
    selected: str
    sun: str
    """The marker where the Sun is overhead."""
    night: str
    """The greyline's shade; its strength is the user's opacity setting."""
    day: str
    """A faint lift on the sunlit side, where night shading alone barely shows."""
    day_lift: float
    """The lift's strength as a share of the night's; 0 for none."""
    tile_veil: tuple[int, int, int, int]
    """Laid over street tiles (RGBA) so the compass and spots read on them."""

    def color(self, name: str) -> QColor:
        return QColor(getattr(self, name))


DARK = MapTheme(
    key="dark", name="Dark",
    bg="#0d1117", sea="#0f2233", coast="#6fa8dc", lake="#4f86b8", border="#a3acb6",
    state="#4d5863", place="#aab4be", country="#7d8b99", ring="#2c3e50", compass="#c9d1d9",
    heading="#ff9f1c", target="#4dd0e1", spot="#b0bec5", selected="#f0c419",
    sun="#ffe066", night="#000814", day="#a8cdf0", day_lift=0.22, tile_veil=(0, 0, 0, 70),
)

LIGHT = MapTheme(
    key="light", name="Light",
    bg="#eef1f5", sea="#f9f6ee", coast="#2f6690", lake="#4a86b4", border="#5c6670",
    state="#aab3bd", place="#3d4650", country="#6b7480", ring="#b9c4d0", compass="#1f2933",
    heading="#e8590c", target="#0b7285", spot="#5c6670", selected="#b07d00",
    sun="#f08c00", night="#1c2541", day="#ffffff", day_lift=0.0, tile_veil=(255, 255, 255, 40),
)

NIGHT = MapTheme(
    key="night", name="Night (red)",
    bg="#000000", sea="#160404", coast="#7a1c1c", lake="#5c1515", border="#6e2020",
    state="#3a0f0f", place="#8c2b2b", country="#702222", ring="#3a1010", compass="#b23b3b",
    heading="#ff3b2f", target="#d9534f", spot="#8c3030", selected="#ff8a65",
    sun="#c0392b", night="#000000", day="#3a0808", day_lift=0.0, tile_veil=(0, 0, 0, 175),
)

THEMES: tuple[MapTheme, ...] = (DARK, LIGHT, NIGHT)
SYSTEM = "system"
"""Follows the system's light or dark appearance."""
CHOICES: tuple[tuple[str, str], ...] = ((SYSTEM, "Match the system"),) + tuple((t.key, t.name) for t in THEMES)
DEFAULT = DARK.key


def system_is_dark() -> bool:
    app = QGuiApplication.instance()
    if app is None:
        return True
    return QGuiApplication.styleHints().colorScheme() != Qt.ColorScheme.Light


def resolve(key: str) -> MapTheme:
    """The theme for a setting: "system" picks Dark or Light; an unknown key gives Dark."""
    if key == SYSTEM:
        return DARK if system_is_dark() else LIGHT
    return next((t for t in THEMES if t.key == key), DARK)
