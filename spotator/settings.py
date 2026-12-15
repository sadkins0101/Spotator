# SPDX-License-Identifier: GPL-3.0-or-later
"""What the user sets: QSettings for plain values, the OS keychain for passwords.

Nothing is stored with the program. Hosts, the home location and user names
live in the platform's settings store; passwords live in the keychain (macOS
Keychain, Windows Credential Locker, Secret Service on Linux).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import keyring
from keyring.errors import KeyringError
from PySide6.QtCore import QSettings

from . import antennas, themes
from .hotkey import DEFAULT_SEQUENCE
from .rotators import DEFAULT_MODEL, model

STORE_NAME = "spotator"
"""Names the settings file, the keychain service and the cache folder."""
KEYRING_SERVICE = STORE_NAME
KM_PER_MILE = 1.609344
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")

LEVEL_NAMES = ("Local", "State", "Country", "Country+", "World")
# Radius of each zoom level, km: 25, 250, 1,500 and 4,000 miles, and the far
# side of the Earth (pi * 6371 km).
DEFAULT_LEVELS_KM = tuple(m * KM_PER_MILE for m in (25, 250, 1500, 4000)) + (20015.1,)
# Street tiles are drawn up to this radius; beyond it the offline outlines.
TILES_MAX_KM = 120.0


@dataclass
class AppSettings:
    tci_url: str = "ws://localhost:50001"
    rotator: str = DEFAULT_MODEL
    """A key in rotators.MODELS."""
    rotator_host: str = ""
    rotator_port: int = model(DEFAULT_MODEL).default_port
    vnc_port: int = 5900
    home: str = ""
    units: str = "mi"  # "mi" or "km"
    tiles: bool = True
    levels_km: list[float] = field(default_factory=lambda: list(DEFAULT_LEVELS_KM))
    qrz_user: str = ""
    hamqth_user: str = ""
    auto_turn: bool = False
    """Turn as soon as a spot clicked in AetherSDR resolves to a heading."""
    turn_hotkey: str = DEFAULT_SEQUENCE
    """QKeySequence portable text; "" for none."""
    theme: str = themes.DEFAULT
    """A key in themes.THEMES, or themes.SYSTEM."""
    greyline: bool = True
    greyline_opacity: int = 50
    """Percent, where the night is darkest."""
    spot_fade_min: int = 30
    """Older spots fade to a ghost over this many minutes; 0 keeps them solid."""
    spot_color: str = ""
    """AetherSDR spots on the map, "#rrggbb"; "" for the map theme's colour."""
    selected_color: str = ""
    """The selected spot and its line, "#rrggbb"; "" for the map theme's colour."""
    antenna: str = antennas.DEFAULT
    """A key in antennas.ANTENNAS."""
    beam_deg: int = 60
    """The beam width for a Custom antenna."""
    lookup_days: int = 30
    """How long callbook answers are kept on this computer (lookupcache)."""
    turn_offset: int = 0
    """Added to every turn and taken off every heading read, so the beam points where the Turn box says
    (rotator_link). The beam sweeps suggest one."""
    map_tunes: bool = False
    """A spot clicked on Spotator's map tunes AetherSDR's focused slice to it, over TCI ("Map clicks tune
    AetherSDR", above the map)."""
    only_active_band: bool = False
    """The map shows only spots on the band AetherSDR's focused slice is tuned to."""

    def beam_width(self) -> int | None:
        return antennas.beam_width(self.antenna, self.beam_deg)

    def to_unit(self, km: float) -> float:
        return km / KM_PER_MILE if self.units == "mi" else km

    def from_unit(self, value: float) -> float:
        return value * KM_PER_MILE if self.units == "mi" else value

    def format_distance(self, km: float) -> str:
        return f"{self.to_unit(km):,.0f} {self.units}"


def store() -> QSettings:
    """An INI file in the user's config folder (tests point QSettings.setPath elsewhere)."""
    return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, STORE_NAME, STORE_NAME)


def load() -> AppSettings:
    s = store()
    d = AppSettings()

    def text(key: str, default: str) -> str:
        v = s.value(key, default)
        return str(v) if v is not None else default

    def number(key: str, default: int) -> int:
        try:
            return int(s.value(key, default))
        except (TypeError, ValueError):
            return default

    def port(key: str, default: int) -> int:
        v = number(key, default)
        return v if 1 <= v <= 65535 else default  # a hand-edited 70000 must not stop the app starting

    def color(key: str) -> str:
        v = text(key, "").strip()
        return v.lower() if _HEX_COLOR.fullmatch(v) else ""  # a hand-edited "red" means the theme's

    levels = []
    for i, default in enumerate(DEFAULT_LEVELS_KM):
        try:
            levels.append(max(1.0, float(s.value(f"map/level{i}_km", default))))
        except (TypeError, ValueError):
            levels.append(default)
    return AppSettings(
        tci_url=text("tci/url", d.tci_url),
        rotator=text("rotator/model", d.rotator),
        rotator_host=text("rotator/host", d.rotator_host),
        rotator_port=port("rotator/port", d.rotator_port),
        vnc_port=port("rotator/vnc_port", d.vnc_port),
        home=text("home/location", d.home),
        units="km" if text("map/units", d.units) == "km" else "mi",
        tiles=text("map/tiles", "true").lower() not in ("false", "0"),
        levels_km=levels,
        qrz_user=text("qrz/user", d.qrz_user),
        hamqth_user=text("hamqth/user", d.hamqth_user),
        auto_turn=text("rotator/auto_turn", "false").lower() in ("true", "1"),
        turn_hotkey=text("rotator/turn_hotkey", d.turn_hotkey),
        theme=text("map/theme", d.theme),
        greyline=text("map/greyline", "true").lower() not in ("false", "0"),
        greyline_opacity=max(10, min(90, number("map/greyline_opacity", d.greyline_opacity))),
        spot_fade_min=max(0, min(24 * 60, number("map/spot_fade_min", d.spot_fade_min))),
        spot_color=color("map/spot_color"),
        selected_color=color("map/selected_color"),
        antenna=text("antenna/type", d.antenna),
        beam_deg=max(antennas.MIN_DEG, min(antennas.MAX_DEG, number("antenna/beam_deg", d.beam_deg))),
        lookup_days=max(1, min(365, number("callbook/keep_days", d.lookup_days))),
        map_tunes=text("tci/map_click_tunes", "false").lower() in ("true", "1"),
        only_active_band=text("map/only_active_band", "false").lower() in ("true", "1"),
        turn_offset=max(-180, min(180, number("rotator/turn_offset", d.turn_offset))),
    )


def save(a: AppSettings) -> None:
    s = store()
    s.setValue("tci/url", a.tci_url)
    s.setValue("rotator/model", a.rotator)
    s.setValue("rotator/host", a.rotator_host)
    s.setValue("rotator/port", a.rotator_port)
    s.setValue("rotator/vnc_port", a.vnc_port)
    s.setValue("home/location", a.home)
    s.setValue("map/units", a.units)
    s.setValue("map/tiles", "true" if a.tiles else "false")
    for i, km in enumerate(a.levels_km):
        s.setValue(f"map/level{i}_km", float(km))
    s.setValue("qrz/user", a.qrz_user)
    s.setValue("hamqth/user", a.hamqth_user)
    s.setValue("rotator/auto_turn", "true" if a.auto_turn else "false")
    s.setValue("rotator/turn_hotkey", a.turn_hotkey)
    s.setValue("map/theme", a.theme)
    s.setValue("map/greyline", "true" if a.greyline else "false")
    s.setValue("map/greyline_opacity", a.greyline_opacity)
    s.setValue("map/spot_fade_min", a.spot_fade_min)
    s.setValue("map/spot_color", a.spot_color)
    s.setValue("map/selected_color", a.selected_color)
    s.setValue("antenna/type", a.antenna)
    s.setValue("antenna/beam_deg", a.beam_deg)
    s.setValue("callbook/keep_days", a.lookup_days)
    s.setValue("tci/map_click_tunes", "true" if a.map_tunes else "false")
    s.setValue("map/only_active_band", "true" if a.only_active_band else "false")
    s.setValue("rotator/turn_offset", a.turn_offset)
    s.sync()


# ── passwords ──

def _account(kind: str, user: str) -> str:
    return f"{kind}:{user}" if user else kind


def get_password(kind: str, user: str = "") -> str:
    """kind is "qrz", "hamqth" or "vnc". Empty when none is stored or the keychain is unavailable."""
    try:
        return keyring.get_password(KEYRING_SERVICE, _account(kind, user)) or ""
    except KeyringError:
        return ""


def set_password(kind: str, user: str, password: str) -> str | None:
    """Stores (or, when empty, deletes) a password. Returns an error to show, or None."""
    account = _account(kind, user)
    try:
        if password:
            keyring.set_password(KEYRING_SERVICE, account, password)
        elif keyring.get_password(KEYRING_SERVICE, account) is not None:
            keyring.delete_password(KEYRING_SERVICE, account)
    except KeyringError as exc:
        return f"The system keychain refused the {kind} password: {exc}"
    return None
