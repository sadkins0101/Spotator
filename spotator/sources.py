# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings for the spot feeds (DX cluster and RBN) and the map's spot filters.

Kept in the same INI file as the rest of Spotator's settings, under [cluster],
[rbn] and [spots]. The defaults, and the fields, follow AetherSDR's SpotHub
Cluster and RBN tabs. "Copy from AetherSDR" reads AetherSDR's own settings,
read-only, so the two programs can start out pointing at the same servers.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from . import settings

CLUSTER = "Cluster"
RBN = "RBN"
FEEDS = (CLUSTER, RBN)

# AetherSDR's defaults (src/gui/DxClusterDialog.cpp). AetherSDR has no list of
# clusters; Spotator adds some public ones below its default (SERVERS).
CLUSTER_HOST = "dxc.nc7j.com"
CLUSTER_PORT = 7300
CLUSTER_COLOR = "#D2B48C"
RBN_HOST = "telnet.reversebeacon.net"
RBN_PORT = 7000
"""CW and RTTY spots. reversebeacon.net's "Telnet servers" page: port 7001 carries FT8 spots."""
RBN_FT8_PORT = 7001
RBN_COLOR = "#4488FF"
RBN_RATE = 10
MAX_HISTORY = 10


@dataclass(frozen=True)
class Server:
    host: str
    port: int
    note: str
    """Who runs it, or what it carries, for the drop-down."""
    rbn: bool = False
    """A cluster that carries RBN (skimmer) spots, once asked to (a startup command)."""

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def label(self) -> str:
        return f"{self.address}  ({self.note}{'; carries RBN' if self.rbn else ''})"


# Public servers offered in the drop-downs, AetherSDR's defaults first. On
# 2026-12-12 each answered a bare TCP connect with a login prompt (nothing was
# sent). Lists like this go stale: a server here that doesn't answer is just a
# server that's down, and anyone can type their own.
#
# "carries RBN" is from the DXLab wiki's "DXClusters Known to Convey RBN Spots"
# (dxlabsuite.com/dxlabwiki/CollectingSpotsRBN, edited 2025-01-19) and RBN's
# "Where to Get RBN Spots - For Users" (2022-01-10), which also lists the FT8
# ones. Whether RBN spots flow from each was not checked: that needs a login.
_RBN_CLUSTERS = (
    Server("dxc.ve7cc.net", 23, "VE7CC, CC Cluster; FT8 too", rbn=True),
    Server("w3lpl.net", 7373, "W3LPL, AR-Cluster; skimmer spots off until set/skimmer", rbn=True),
    Server("dxc.n2ki.com", 7300, "N2KI, DX Spider", rbn=True),
    Server("dxc.wa9pie.net", 8000, "WA9PIE, DX Spider", rbn=True),
    Server("dxc.k0xm.net", 7300, "K0XM, CC Cluster; FT8 too", rbn=True),
    Server("dxspots.com", 23, "AE5E, CC Cluster", rbn=True),
    Server("k2can.us", 7373, "K2CAN, CC Cluster; FT8 too", rbn=True),
    Server("k9lc.ddns.net", 7300, "K9LC, CC Cluster; FT8 too", rbn=True),
    Server("w3gq.no-ip.com", 7373, "W3GQ, Terrell NC (CDXA), CC Cluster", rbn=True),
    Server("dxc.w4mya.us", 7373, "W4MYA, CC Cluster; FT8 too", rbn=True),
    Server("dxc.wd4ixd.net", 7373, "WD4IXD, CC Cluster", rbn=True),
    Server("dxc.km8v.com", 7373, "KM8V, DX Spider", rbn=True),
    Server("n6ws.ddns.net", 7300, "N6WS, DX Spider", rbn=True),
    Server("s50dxs.s53m.com", 8000, "S50DXS, Slovenia, DX Spider", rbn=True),
)
SERVERS: dict[str, tuple[Server, ...]] = {
    CLUSTER: (
        Server(CLUSTER_HOST, CLUSTER_PORT, "NC7J, AetherSDR's default"),
        *_RBN_CLUSTERS,
        Server("dxc.w1nr.net", 7300, "W1NR, Hudson MA (YCCC)"),
        Server("dxc.ai9t.com", 7300, "AI9T, Marshall IL, CC Cluster"),
        Server("dxspider.co.uk", 7300, "DX Spider, UK"),
        Server("dxfun.com", 8000, "DXFun"),
    ),
    RBN: (
        Server(RBN_HOST, RBN_PORT, "CW and RTTY, AetherSDR's default"),
        Server(RBN_HOST, RBN_FT8_PORT, "FT8"),
        *_RBN_CLUSTERS,
    ),
}


def is_skimmer(spotter: str) -> bool:
    """RBN's skimmers spot as CALL-#, through RBN itself or through a cluster."""
    return spotter.strip().endswith("-#")


def parse_address(text: str, default_port: int) -> tuple[str, int] | None:
    """A server as typed, "host" or "host:port", as (host, port). None when there is
    no host, or the part after the colon isn't a port number."""
    text = text.strip()
    host, colon, port = text.rpartition(":")
    if not colon:
        return (text, default_port) if text else None
    host = host.strip()
    if not host or ":" in host or not port.strip().isdigit() or not 1 <= int(port) <= 65535:
        return None
    return host, int(port)

BANDS: tuple[tuple[str, float, float], ...] = (
    # name, low kHz, high kHz
    ("160m", 1800, 2000),
    ("80m", 3500, 4000),
    ("60m", 5250, 5450),
    ("40m", 7000, 7300),
    ("30m", 10100, 10150),
    ("20m", 14000, 14350),
    ("17m", 18068, 18168),
    ("15m", 21000, 21450),
    ("12m", 24890, 24990),
    ("10m", 28000, 29700),
    ("6m", 50000, 54000),
    ("2m", 144000, 148000),
)
OTHER_BAND = "Other"
BAND_NAMES = tuple(b[0] for b in BANDS) + (OTHER_BAND,)

# The keys in AetherSDR's settings, for "Copy from AetherSDR".
AETHER_KEYS = (
    "DxClusterHost", "DxClusterPort", "DxClusterCallsign", "DxClusterStartupCommands",
    "DxClusterSpotColor", "RbnHost", "RbnPort", "RbnCallsign", "RbnStartupCommands",
    "RbnRateLimit", "RbnSpotColor", "GoCluster",
)


def band_of(freq_khz: float) -> str:
    for name, low, high in BANDS:
        if low <= freq_khz <= high:
            return name
    return OTHER_BAND


@dataclass
class FeedSettings:
    feed: str
    host: str
    port: int
    color: str
    callsign: str = ""
    ssid: int = 0
    """0 for none; otherwise the login is CALL-n, so a second login with the
    same call (AetherSDR's, say) doesn't knock the other one off."""
    auto_connect: bool = False
    startup_commands: str = ""
    """One command per line, sent after every login."""
    hide_unverified: bool = False
    rate_limit: int = RBN_RATE
    """Spots per second taken from this feed (RBN only; the cluster is never limited)."""
    history: list[str] = field(default_factory=list)
    """Servers used before, as "host:port", newest first."""

    @property
    def login(self) -> str:
        call = self.callsign.strip().upper()
        return f"{call}-{self.ssid}" if call and self.ssid else call

    def commands(self) -> list[str]:
        return [line.strip() for line in self.startup_commands.splitlines() if line.strip()]

    def remember(self, host: str, port: int) -> None:
        host = host.strip()
        if host:
            address = f"{host}:{port}"
            self.history = [address] + [h for h in self.history if h.lower() != address.lower()]
            del self.history[MAX_HISTORY:]


def default_feed(feed: str) -> FeedSettings:
    if feed == RBN:
        return FeedSettings(RBN, RBN_HOST, RBN_PORT, RBN_COLOR)
    return FeedSettings(CLUSTER, CLUSTER_HOST, CLUSTER_PORT, CLUSTER_COLOR)


@dataclass
class SpotFilter:
    show_cluster: bool = True
    show_rbn: bool = True
    hidden_bands: set[str] = field(default_factory=set)
    max_age_min: int = 30
    """Spots older than this leave the map."""
    refine: bool = True
    """Look spots on the map up in the callbook, one at a time and slowly, for a better position."""

    def shows(self, source: str, band: str) -> bool:
        if source == RBN and not self.show_rbn:
            return False
        if source == CLUSTER and not self.show_cluster:
            return False
        return band not in self.hidden_bands


def _group(feed: str) -> str:
    return "rbn" if feed == RBN else "cluster"


def _flag(value: object, default: bool) -> bool:
    if value is None:
        return default
    return str(value).lower() in ("true", "1")


def _int(value: object, default: int, low: int, high: int) -> int:
    try:
        v = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return v if low <= v <= high else default


def load_feed(feed: str) -> FeedSettings:
    s = settings.store()
    d = default_feed(feed)
    g = _group(feed)
    history = s.value(f"{g}/history", "")
    return FeedSettings(
        feed=feed,
        host=str(s.value(f"{g}/host", d.host) or d.host),
        port=_int(s.value(f"{g}/port", d.port), d.port, 1, 65535),
        color=str(s.value(f"{g}/color", d.color) or d.color),
        callsign=str(s.value(f"{g}/callsign", "") or ""),
        ssid=_int(s.value(f"{g}/ssid", 0), 0, 0, 99),
        auto_connect=_flag(s.value(f"{g}/auto_connect"), False),
        startup_commands=str(s.value(f"{g}/startup_commands", "") or ""),
        hide_unverified=_flag(s.value(f"{g}/hide_unverified"), False),
        rate_limit=_int(s.value(f"{g}/rate_limit", RBN_RATE), RBN_RATE, 1, 100),
        history=[h for h in str(history or "").split("\n") if h][:MAX_HISTORY],
    )


def save_feed(f: FeedSettings) -> None:
    s = settings.store()
    g = _group(f.feed)
    s.setValue(f"{g}/host", f.host)
    s.setValue(f"{g}/port", f.port)
    s.setValue(f"{g}/color", f.color)
    s.setValue(f"{g}/callsign", f.callsign)
    s.setValue(f"{g}/ssid", f.ssid)
    s.setValue(f"{g}/auto_connect", "true" if f.auto_connect else "false")
    s.setValue(f"{g}/startup_commands", f.startup_commands)
    s.setValue(f"{g}/hide_unverified", "true" if f.hide_unverified else "false")
    s.setValue(f"{g}/rate_limit", f.rate_limit)
    s.setValue(f"{g}/history", "\n".join(f.history))
    s.sync()


def load_filter() -> SpotFilter:
    s = settings.store()
    hidden = {b for b in str(s.value("spots/hidden_bands", "") or "").split(",") if b in BAND_NAMES}
    return SpotFilter(
        show_cluster=_flag(s.value("spots/show_cluster"), True),
        show_rbn=_flag(s.value("spots/show_rbn"), True),
        hidden_bands=hidden,
        max_age_min=_int(s.value("spots/max_age_min", 30), 30, 1, 24 * 60),
        refine=_flag(s.value("spots/refine"), True),
    )


def save_filter(f: SpotFilter) -> None:
    s = settings.store()
    s.setValue("spots/show_cluster", "true" if f.show_cluster else "false")
    s.setValue("spots/show_rbn", "true" if f.show_rbn else "false")
    s.setValue("spots/hidden_bands", ",".join(b for b in BAND_NAMES if b in f.hidden_bands))
    s.setValue("spots/max_age_min", f.max_age_min)
    s.setValue("spots/refine", "true" if f.refine else "false")
    s.sync()


# ── AetherSDR's settings, read-only ──

def aethersdr_dir() -> Path:
    """Where AetherSDR keeps its settings (src/core/SettingsPaths.cpp): $AETHER_SETTINGS_DIR,
    else the generic config folder + /AetherSDR (~/Library/Preferences on a Mac,
    ~/.config on Linux, %LOCALAPPDATA% on Windows)."""
    override = os.environ.get("AETHER_SETTINGS_DIR", "")
    if override:
        return Path(override)
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericConfigLocation)
    return Path(base) / "AetherSDR"


def _read_db(db: Path) -> dict[str, str] | None:
    """The keys from a copy of AetherSDR.db (and its -wal, if AetherSDR is running),
    so nothing is opened, locked or created in AetherSDR's own folder."""
    with tempfile.TemporaryDirectory(prefix="spotator-aether-") as tmp:
        copy = Path(tmp) / "AetherSDR.db"
        try:
            shutil.copyfile(db, copy)
            wal = db.with_name(db.name + "-wal")
            if wal.is_file():
                shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
        except OSError:
            return None
        conn = None
        try:
            conn = sqlite3.connect(copy, timeout=2.0)
            marks = ",".join("?" * len(AETHER_KEYS))
            rows = conn.execute(f"SELECT key, value FROM app_settings WHERE key IN ({marks})",
                                AETHER_KEYS).fetchall()
        except sqlite3.Error:
            return None
        finally:
            if conn is not None:
                conn.close()
    return {str(k): str(v) for k, v in rows}


def read_aethersdr(folder: Path | None = None) -> dict[str, str]:
    """AetherSDR's cluster and RBN settings: from its database (AetherSDR.db), else
    the older AetherSDR.settings XML. Empty when neither is there or readable.
    Read-only: the database is read from a copy."""
    folder = folder or aethersdr_dir()
    db = folder / "AetherSDR.db"
    if db.is_file():
        values = _read_db(db)
        if values is not None:
            return values
    xml_path = folder / "AetherSDR.settings"
    if xml_path.is_file():
        try:
            root = ET.parse(xml_path).getroot()
        except (ET.ParseError, OSError):
            return {}
        if root.tag != "Settings":
            return {}
        return {child.tag: (child.text or "") for child in root if child.tag in AETHER_KEYS}
    return {}


def apply_aethersdr(values: dict[str, str], feed: FeedSettings) -> list[str]:
    """Copies what AetherSDR has for this feed into `feed`. Returns the names of
    the fields copied. Auto-connect is left alone: that's a choice for Spotator."""
    prefix = "Rbn" if feed.feed == RBN else "DxCluster"
    copied = []
    host = values.get(f"{prefix}Host", "").strip()
    if host:
        feed.host = host
        copied.append("server")
    port = _int(values.get(f"{prefix}Port"), 0, 1, 65535)
    if port:
        feed.port = port
        copied.append("port")
    call = values.get(f"{prefix}Callsign", "").strip().upper()
    if not call and feed.feed == RBN:
        call = values.get("DxClusterCallsign", "").strip().upper()  # AetherSDR's RBN tab does the same
    if call:
        feed.callsign = call
        copied.append("callsign")
    commands = values.get(f"{prefix}StartupCommands", "")
    if commands.strip():
        feed.startup_commands = commands
        copied.append("startup commands")
    color = values.get(f"{prefix}SpotColor", "").strip()
    if color.startswith("#") and len(color) in (7, 9):
        feed.color = color
        copied.append("colour")
    if feed.feed == RBN:
        rate = _int(values.get("RbnRateLimit"), 0, 1, 100)
        if rate:
            feed.rate_limit = rate
            copied.append("rate limit")
    try:
        hide = json.loads(values.get("GoCluster", "") or "{}").get("hideUnverified", {})
        key = "rbn" if feed.feed == RBN else "cluster"
        if isinstance(hide, dict) and key in hide:
            feed.hide_unverified = bool(hide[key])
            copied.append("hide unverified")
    except (ValueError, AttributeError):
        pass
    return copied


def aethersdr_hint() -> str:
    """Where Copy from AetherSDR looks, for its tooltip."""
    folder = aethersdr_dir()
    home = str(Path.home())
    text = str(folder)
    if sys.platform != "win32" and text.startswith(home):
        text = "~" + text[len(home):]
    return text
