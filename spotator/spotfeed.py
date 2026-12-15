# SPDX-License-Identifier: GPL-3.0-or-later
"""Spots from a DX cluster and the Reverse Beacon Network, placed on the map.

Each spot goes on the map at the best position known for its call:

1. a callbook position (QRZ or HamQTH), from a slow background lookup;
2. a grid square the spot itself carries: GoCluster's DX grid column, the DX
   side of a propagation report ("EN61<ES>FN31"), or a lone grid in the comment;
3. the centre of the call's country from its prefix (cty.dat), drawn as a
   hollow, dashed marker because it can be a thousand miles out.

Where a mark sits never turns the rotator. A mark clicked on the map is a spot
click, as in AetherSDR: the main window looks the call up, and only the
callbook's answer gives a heading (and, with auto-turn on, turns).

Busy feeds send hundreds of spots a minute, so: repeats of a call on a band
within a minute only refresh it; RBN spots are taken at its rate limit; and
the callbook is asked gently. Saved answers (lookupcache) are used at once and
cost nobody anything. Otherwise only calls shown inside the map's current
radius are asked about, country-only and newest first, one at a time, at least
REFINE_GAP_S apart, and only while all lookups together (clicked ones too, this
run or an earlier one) stay under REFINE_PER_HOUR and REFINE_PER_DAY. A spot
the user clicks is always looked up.
"""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QTimer, Signal

from . import cty, geo
from .callbook import NO_CALLBOOK, LookupResult, LookupRunner
from .lookupcache import DAY_S, LookupCache
from .cluster import ClusterClient, accepts
from .dxspot import DxSpot
from .sources import (
    CLUSTER,
    FEEDS,
    RBN,
    FeedSettings,
    SpotFilter,
    band_of,
    is_skimmer,
    load_feed,
    load_filter,
)

CALLBOOK = "callbook"
GRID = "grid"
PREFIX = "prefix"

REPEAT_S = 60.0
"""A call heard again on the same band within this long only refreshes its time."""
RBN_QUEUE_MAX = 2000
REFINE_TICK_MS = 1000
REFINE_GAP_S = 20.0
"""At least this long between callbook questions for map spots."""
REFINE_PER_HOUR = 100
REFINE_PER_DAY = 500
"""Map spots wait while this many callbook questions (all lookups, clicked ones too)
went out in the last hour, or day."""
SAVED_PER_TICK = 200
"""Saved answers checked per tick, so a full map never stalls the window."""
REFINE_IDLE_S = 60.0
"""After a reply saying no callbook is set up, wait this long before asking again."""
MAX_MARKS = 600
"""The newest this many calls are drawn; older ones wait until newer ones age out."""
MAX_REMEMBERED = 5000
CONSOLE_LINES = 500
PUBLISH_MS = 1000
LIVE_S = 300.0
"""A kind of spot (Cluster or RBN) is live while one of its spots has come in this recently."""
LIVE, WAITING, OFF = "live", "waiting", "off"
"""The main window's light for each kind of spot: green, amber, red."""

_GRID_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Ra-r]{2}[0-9]{2}(?:[A-Xa-x]{2})?)(?![A-Za-z0-9])")
_PROP_REPORT = re.compile(
    r"(?<![A-Za-z0-9])[A-Ra-r]{2}[0-9]{2}(?:[A-Xa-x]{2})?\s*<[A-Za-z0-9]+>\s*([A-Ra-r]{2}[0-9]{2}(?:[A-Xa-x]{2})?)(?![A-Za-z0-9])")


@dataclass(frozen=True)
class Position:
    lat: float
    lon: float
    precision: str
    """CALLBOOK, GRID or PREFIX."""
    basis: str
    """Plain words, for the tooltip: "QRZ, grid FN31pr", "centre of Japan (from the callsign prefix)"."""


@dataclass
class Heard:
    """The latest spot of a call on one band."""

    source: str
    freq_khz: float
    when: float
    spotter: str
    comment: str
    snr: int | None


@dataclass
class FeedSpot:
    call: str
    bands: dict[str, Heard] = field(default_factory=dict)


@dataclass(frozen=True)
class Light:
    """How one kind of spot is doing, for the main window: state is LIVE, WAITING or OFF;
    text is a word or two beside the light; tip says it all, for its tooltip."""

    state: str
    text: str
    tip: str


@dataclass(frozen=True)
class ClusterMark:
    """One call on the map, as of its newest spot that passes the filters."""

    call: str
    lat: float
    lon: float
    when: float
    source: str
    color: str
    approx: bool
    """Placed by its country only: drawn hollow and dashed."""
    freq_khz: float
    band: str
    basis: str
    spotter: str
    comment: str


def _sentence(text: str) -> str:
    """A client's status as a sentence: "Connecting to x…" stays as it is; others get a full stop."""
    return text if text.endswith(("…", ".", "?", "!")) else text + "."


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds} s" if seconds < 90 else f"{round(seconds / 60)} min"


def spot_grid(spot: DxSpot) -> tuple[str, str] | None:
    """(grid, where it came from) for the DX station, when the spot carries one."""
    if spot.dx_grid:
        how = "worked out by the cluster" if spot.dx_grid.islower() else "from the cluster"
        return spot.dx_grid, how
    m = _PROP_REPORT.search(spot.comment)
    if m:
        return m.group(1), "from the spot's propagation report"
    grids = _GRID_TOKEN.findall(spot.comment)
    if len(grids) == 1:
        return grids[0], "from the spot's comment"
    return None


def position_from_spot(spot: DxSpot, table: cty.CtyTable | None = None) -> Position | None:
    """The best position the spot alone gives: its grid, else its country's centre."""
    found = spot_grid(spot)
    if found:
        grid, how = found
        try:
            norm = geo.normalize_grid(grid)
            lat, lon = geo.grid_to_latlon(norm)
            return Position(lat, lon, GRID, f"grid {norm} ({how})")
        except ValueError:
            pass
    entity = (table or cty.table()).entity(spot.dx_call)
    if entity is None:
        return None
    return Position(entity.lat, entity.lon, PREFIX, f"centre of {entity.name} (from the callsign prefix)")


class SpotFeed(QObject):
    marksChanged = Signal(list)  # list[ClusterMark]
    statusChanged = Signal(str)
    """One line for the main window: what each feed is doing, "" when both are off."""
    settingsChanged = Signal()
    """The filter or a feed's settings changed (Spot sources)."""

    def __init__(self, runner: LookupRunner, view: Callable[[], tuple[tuple[float, float] | None, float]],
                 parent: QObject | None = None, clock: Callable[[], float] = time.time,
                 cache: LookupCache | None = None) -> None:
        """view() gives (home (lat, lon) or None, map radius km), for choosing what to look up.
        cache: the callbook's saved answers, whose log of questions paces these lookups."""
        super().__init__(parent)
        self._runner = runner
        self._cache = cache if cache is not None else LookupCache(clock=clock)
        self._view = view
        self._now = clock
        self.feeds: dict[str, FeedSettings] = {f: load_feed(f) for f in FEEDS}
        self.filter: SpotFilter = load_filter()
        self.only_band: str | None = None
        """Show only this band's spots (the main window's "Only the active band's spots"); None for all."""
        self.clients: dict[str, ClusterClient] = {}
        self.console: dict[str, deque[str]] = {}
        for name in FEEDS:
            client = ClusterClient(name, self)
            client.spotReceived.connect(lambda spot, name=name: self._on_spot(name, spot))
            client.lineReceived.connect(lambda line, name=name: self.console[name].append(line))
            client.statusChanged.connect(self._publish_status)
            client.connectedChanged.connect(lambda on, name=name: self._on_connected(name, on))
            self.clients[name] = client
            self.console[name] = deque(maxlen=CONSOLE_LINES)
        self.spots: dict[str, FeedSpot] = {}
        self.last_spot: dict[tuple[str, str], float] = {}
        """(kind, tab) → when the latest spot of that kind (CLUSTER or RBN) came in on that tab."""
        self._up_since: dict[str, float] = {}
        """tab → when its current connection came up; absent while it's down."""
        self.positions: dict[str, Position] = {}
        self._asked: set[str] = set()
        self._unsaved: set[str] = set()
        """Calls with no saved answer when last checked: these need the network."""
        self._last_question = float("-inf")
        self._pending: dict[int, str] = {}
        self._rbn_queue: deque[tuple[DxSpot, float]] = deque(maxlen=RBN_QUEUE_MAX)
        self._refine_paused_until = 0.0
        self._dirty = False
        self._rate = QTimer(self)
        self._rate.setInterval(1000)
        self._rate.timeout.connect(self._drain_rbn)
        self._rate.start()
        self._publish = QTimer(self)
        self._publish.setInterval(PUBLISH_MS)
        self._publish.timeout.connect(self._tick)
        self._publish.start()
        self._refine = QTimer(self)
        self._refine.setInterval(REFINE_TICK_MS)
        self._refine.timeout.connect(self._refine_one)
        self._refine.start()
        runner.finished.connect(self._on_lookup)
        self.apply_settings()

    # ── settings and connections ──
    def apply_settings(self) -> None:
        for name, f in self.feeds.items():
            client = self.clients[name]
            client.hide_unverified = f.hide_unverified
            client.startup_commands = f.commands()
        self._dirty = True
        self.settingsChanged.emit()

    def set_only_band(self, band: str | None) -> None:
        """Show only one band's spots, or None for every band the filter shows. Spots on the other
        bands are still kept, so changing band shows the new one's at once."""
        if band != self.only_band:
            self.only_band = band
            self._dirty = True
            self._tick()

    def start(self) -> None:
        """Connects the feeds set to auto-connect that have a callsign."""
        for name, f in self.feeds.items():
            if f.auto_connect and f.login and f.host:
                self.connect_feed(name)

    def connect_feed(self, name: str) -> str | None:
        """Connects one feed with its saved settings. Returns why not, or None."""
        f = self.feeds[name]
        if not f.login:
            return "No callsign: enter yours first"
        if not f.host.strip():
            return "No server: pick or type one first"
        for other, client in self.clients.items():
            if other != name and client.wanted and client.host.lower() == f.host.strip().lower() \
                    and client.port == f.port and client.login.upper() == f.login.upper():
                return (f"The {other} tab is logged in to this server as {f.login}. A second login with "
                        "the same call can knock the first off: give this one an SSID, or let one "
                        "connection carry both.")
        self.apply_settings()
        self.clients[name].connect_to(f.host.strip(), f.port, f.login)
        return None

    def disconnect_feed(self, name: str) -> None:
        self.clients[name].disconnect_from()

    def shutdown(self) -> None:
        for timer in (self._rate, self._publish, self._refine):
            timer.stop()
        for client in self.clients.values():
            if client.wanted:
                client.disconnect_from()

    def status_text(self) -> str:
        parts = [f"{name}: {c.status}" for name, c in self.clients.items() if c.wanted]
        return " · ".join(parts)

    def light(self, kind: str) -> Light:
        """Whether spots of this kind (CLUSTER or RBN) are coming in: LIVE when one came in the last
        LIVE_S on a connection that's still up; WAITING while its tab connects, retries, or is up
        with none lately; OFF when nothing that could bring them is connected."""
        own, f = self.clients[kind], self.feeds[kind]
        now = self._now()
        heard = [(when, tab) for tab in FEEDS if (when := self._since_up(kind, tab)) is not None]
        if heard and now - max(heard)[0] <= LIVE_S:
            when, tab = max(heard)
            via = "" if tab == kind else f", through the {tab} connection"
            tip = f"{kind}: live{via}. The last spot came {_ago(now - when)} ago."
            return Light(LIVE, "live", tip + self._hidden(kind))
        if own.wanted:
            if own.connected:
                mine = self._since_up(kind, kind)
                text = "no spots yet" if mine is None else "quiet"
                tip = (f"{kind}: {_sentence(own.status)} " +
                       ("No spots yet." if mine is None else f"No {kind} spots for {_ago(now - mine)}."))
                if kind == RBN:
                    tip += " A cluster sends RBN spots only when asked (SET/SKIMMER, under Startup Commands)."
            else:
                text = "retrying" if "retrying" in own.status else "connecting"
                tip = f"{kind}: {_sentence(own.status)}"
            return Light(WAITING, text, tip + self._hidden(kind))
        if f.auto_connect and f.login and f.host.strip():
            auto = "Auto-connect is on, so it connects each time Spotator starts; press Connect to connect now."
        elif f.auto_connect:
            auto = "Auto-connect is on, but it needs a callsign and a server first."
        else:
            auto = "Auto-connect is off: press Connect each time, or tick Auto-Connect."
        tip = f"{kind}: not connected. {auto}"
        if kind == RBN and self.clients[CLUSTER].wanted:
            tip += " The Cluster connection isn't bringing RBN spots either."
        return Light(OFF, "off", tip)

    def _since_up(self, kind: str, tab: str) -> float | None:
        """When the latest spot of this kind came in on this tab, if its connection is up now and has
        been since then: a dropped connection, or a new one to another server, starts again."""
        when, up = self.last_spot.get((kind, tab)), self._up_since.get(tab)
        if when is None or up is None or not self.clients[tab].connected or when < up:
            return None
        return when

    def _on_connected(self, tab: str, on: bool) -> None:
        if on:
            self._up_since[tab] = self._now()
        else:
            self._up_since.pop(tab, None)

    def _hidden(self, kind: str) -> str:
        shown = self.filter.show_rbn if kind == RBN else self.filter.show_cluster
        return "" if shown else f" {kind} spots are hidden on the map (Spot sources → Map)."

    def _publish_status(self, *_args: object) -> None:
        self.statusChanged.emit(self.status_text())

    def clear(self) -> None:
        """Forget the spots on the map (not the callbook positions found so far)."""
        self.spots.clear()
        self._rbn_queue.clear()
        self._dirty = True
        self._tick()

    # ── incoming ──
    def _on_spot(self, feed: str, spot: DxSpot) -> None:
        """A skimmer's spot counts as RBN whichever tab it came in on: colour, filter and
        rate limit. The RBN tab keeps only those, so it can use a cluster that carries
        RBN; that cluster's other spots are the Cluster tab's to show."""
        if not accepts(spot):
            return
        source = RBN if is_skimmer(spot.spotter) else CLUSTER
        if feed == RBN and source != RBN:
            return
        now = self._now()
        self.last_spot[(source, feed)] = now
        if source == RBN:
            if not self._refresh_repeat(source, spot, now):
                self._rbn_queue.append((spot, now))
            return
        if not self._refresh_repeat(source, spot, now):
            self.add(source, spot, now)

    def _refresh_repeat(self, source: str, spot: DxSpot, now: float) -> bool:
        """A call heard again on a band it was heard on within REPEAT_S: refresh it, nothing more."""
        entry = self.spots.get(spot.dx_call.upper())
        heard = entry.bands.get(band_of(spot.freq_khz)) if entry else None
        if heard is None or heard.source != source or now - heard.when > REPEAT_S:
            return False
        heard.when, heard.freq_khz, heard.spotter = now, spot.freq_khz, spot.spotter
        self._dirty = True
        return True

    def _drain_rbn(self) -> None:
        for _ in range(min(self.feeds[RBN].rate_limit, len(self._rbn_queue))):
            spot, when = self._rbn_queue.popleft()
            self.add(RBN, spot, when)

    def add(self, source: str, spot: DxSpot, when: float) -> None:
        call = spot.dx_call.upper()
        entry = self.spots.setdefault(call, FeedSpot(call))
        entry.bands[band_of(spot.freq_khz)] = Heard(source, spot.freq_khz, when, spot.spotter,
                                                    spot.comment, spot.snr)
        have = self.positions.get(call)
        if have is None or have.precision != CALLBOOK:
            found = position_from_spot(spot)
            # A grid beats a country centre; a country centre never replaces a grid.
            if found is not None and (have is None or found.precision == GRID or have.precision == PREFIX):
                self.positions[call] = found
        self._dirty = True

    # ── the map ──
    def _tick(self) -> None:
        self._prune()
        if self._dirty:
            self._dirty = False
            self.marksChanged.emit(self.marks())

    def _prune(self) -> None:
        cutoff = self._now() - self.filter.max_age_min * 60.0
        for call in [c for c, e in self.spots.items()
                     if all(h.when < cutoff for h in e.bands.values())]:
            del self.spots[call]
            self._dirty = True
        for entry in self.spots.values():
            for band in [b for b, h in entry.bands.items() if h.when < cutoff]:
                del entry.bands[band]
        if len(self.positions) > MAX_REMEMBERED:
            keep = set(self.spots)
            for call in list(self.positions)[: len(self.positions) - MAX_REMEMBERED]:
                if call not in keep:
                    del self.positions[call]
        if len(self._asked) > MAX_REMEMBERED:
            self._asked &= set(self.spots)

    def _latest(self, entry: FeedSpot) -> tuple[str, Heard] | None:
        cutoff = self._now() - self.filter.max_age_min * 60.0
        shown = [(b, h) for b, h in entry.bands.items()
                 if h.when >= cutoff and self.filter.shows(h.source, b) and self.only_band in (None, b)]
        return max(shown, key=lambda bh: bh[1].when) if shown else None

    def marks(self) -> list[ClusterMark]:
        out = []
        for call, entry in self.spots.items():
            pos = self.positions.get(call)
            latest = self._latest(entry)
            if pos is None or latest is None:
                continue
            band, heard = latest
            out.append(ClusterMark(call, pos.lat, pos.lon, heard.when, heard.source,
                                   self.feeds[heard.source].color, pos.precision == PREFIX,
                                   heard.freq_khz, band, pos.basis, heard.spotter, heard.comment))
        out.sort(key=lambda m: m.when)
        return out[-MAX_MARKS:]

    # ── callbook refinement ──
    def _candidates(self) -> list[str]:
        home, radius_km = self._view()
        if home is None:
            return []
        ranked = []
        for call, entry in self.spots.items():
            pos = self.positions.get(call)
            if pos is None or pos.precision == CALLBOOK or call in self._asked:
                continue
            latest = self._latest(entry)
            if latest is None:
                continue
            if geo.distance_km(home[0], home[1], pos.lat, pos.lon) > radius_km:
                continue  # off the map
            ranked.append((pos.precision == PREFIX, latest[1].when, call))
        ranked.sort(reverse=True)  # country-centre ones first, newest first
        return [call for *_, call in ranked]

    def _refine_one(self) -> None:
        if not self.filter.refine or self._pending or self._now() < self._refine_paused_until:
            return
        need_network = []
        checked = 0
        for call in self._candidates():
            if call not in self._unsaved and checked < SAVED_PER_TICK:
                checked += 1
                saved = self._runner.peek(call)
                if saved is not None:
                    self._asked.add(call)
                    self._take(call, saved)
                    continue
                self._unsaved.add(call)
            if call in self._unsaved:
                need_network.append(call)
        if need_network and self.waiting_for() is None:
            call = need_network[0]
            self._asked.add(call)
            self._last_question = self._now()
            self._pending[self._runner.submit(call)] = call

    def waiting_for(self) -> str | None:
        """Why the next map lookup must wait, or None if it may go now."""
        gap = self._last_question + REFINE_GAP_S - self._now()
        if gap > 0:
            return f"the next in {gap:.0f} s"
        if self._cache.questions_since(3600) >= REFINE_PER_HOUR:
            return f"{REFINE_PER_HOUR} lookups in the last hour"
        if self._cache.questions_since(DAY_S) >= REFINE_PER_DAY:
            return f"{REFINE_PER_DAY} lookups in the last day"
        return None

    def lookup_status(self) -> str:
        """For the Map tab: how hard the callbooks have been asked, and what's saved."""
        hour, day = self._cache.questions_since(3600), self._cache.questions_since(DAY_S)
        text = (f"Callbook lookups, all kinds: {hour} in the last hour (map spots stop at "
                f"{REFINE_PER_HOUR}), {day} in the last day (stop at {REFINE_PER_DAY}). "
                f"{self._cache.count():,} answers saved.")
        why = self.waiting_for()
        if why and not why.startswith("the next"):
            text += f" Map lookups are waiting: {why}. Spots you click are always looked up."
        return text + (f" {self._cache.problem}" if self._cache.problem else "")

    def _on_lookup(self, seq: int, result: LookupResult) -> None:
        call = self._pending.pop(seq, None)
        if call is None:
            return  # a lookup the main window asked for
        self._unsaved.discard(call)
        if NO_CALLBOOK in result.warnings:
            self._asked.discard(call)
            self._refine_paused_until = self._now() + REFINE_IDLE_S
            return
        self._take(call, result)

    def _take(self, call: str, result: LookupResult) -> None:
        if result.location is not None:
            loc = result.location
            self.positions[call] = Position(loc.lat, loc.lon, CALLBOOK, f"{loc.source}, {loc.basis}")
            self._dirty = True

    def forget_lookups(self) -> None:
        """After the callbook settings change: calls not found before may be found now."""
        self._asked.clear()
        self._unsaved.clear()
        self._refine_paused_until = 0.0


__all__ = ["CLUSTER", "RBN", "SpotFeed", "ClusterMark", "Position", "position_from_spot", "spot_grid"]
