# SPDX-License-Identifier: GPL-3.0-or-later
"""Spots to map marks: positions, repeats, filters, ageing, RBN's rate limit,
and the slow callbook lookups. A fake callbook runner and clock; no network."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Signal

from spotator import geo, sources
from spotator.callbook import NO_CALLBOOK, Location, LookupResult
from spotator.dxspot import parse_spot_line
from spotator.sources import CLUSTER, RBN
from spotator.lookupcache import DAY_S
from spotator.spotfeed import (
    CALLBOOK,
    GRID,
    PREFIX,
    REFINE_GAP_S,
    REFINE_PER_DAY,
    REFINE_PER_HOUR,
    LIVE,
    LIVE_S,
    OFF,
    WAITING,
    Light,
    SpotFeed,
    position_from_spot,
    spot_grid,
)
from test_cluster import FakeNode

HOME = geo.grid_to_latlon("FN31pr")


def line(call: str, khz: float = 14025.0, comment: str = "CW 20 dB 25 WPM CQ", spotter: str = "W3LPL-#") -> str:
    return f"DX de {spotter}:{khz:>11.1f}  {call:<12} {comment:<30} 1824Z"


def spot(call: str, khz: float = 14025.0, comment: str = "CW 20 dB 25 WPM CQ", spotter: str = "W3LPL"):
    s = parse_spot_line(line(call, khz, comment, spotter))
    assert s is not None
    return s


class FakeRunner(QObject):
    finished = Signal(int, object)

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.saved: dict[str, LookupResult] = {}
        """Answers the callbook has saved: peek() gives them without a lookup."""

    def peek(self, call: str) -> LookupResult | None:
        return self.saved.get(call)

    def submit(self, call: str) -> int:
        self.asked.append(call)
        return 1000 + len(self.asked)

    def answer(self, call: str, lat: float | None = None, lon: float | None = None,
               warnings: tuple[str, ...] = ()) -> None:
        seq = 1000 + self.asked.index(call) + 1
        loc = Location(lat, lon, "QRZ", f"lat/lon {lat}, {lon}", None) if lat is not None else None
        self.finished.emit(seq, LookupResult(call, loc, warnings))


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def feed_factory():
    made = []

    def make(home=HOME, radius_km=geo.ANTIPODE_KM):
        runner, clock = FakeRunner(), Clock()
        view = {"home": home, "radius": radius_km}
        feed = SpotFeed(runner, lambda: (view["home"], view["radius"]), clock=clock)
        for timer in (feed._rate, feed._publish, feed._refine):
            timer.stop()  # the tests drive them
        feed.runner, feed.clock, feed.view = runner, clock, view
        made.append(feed)
        return feed

    yield make
    for feed in made:
        feed.shutdown()


# ── where a spot goes ──


def test_grid_sources_in_order():
    s = parse_spot_line("DX de W1ABC:     14074.00  K1XYZ       FT8 -12 dB             > FN31 V 1830Z", True)
    assert spot_grid(s) == ("FN31", "from the cluster")
    s = parse_spot_line("DX de KM3T-#:     14074.0  W1AW        FT8 +3 dB              = fn42 ? 2359Z", True)
    assert spot_grid(s) == ("fn42", "worked out by the cluster")
    assert spot_grid(spot("K1ABC", 50313, "EN61<ES>FN42 tnx")) == ("FN42", "from the spot's propagation report")
    assert spot_grid(spot("K1ABC", 14074, "FT8 -10 dB FN42")) == ("FN42", "from the spot's comment")
    assert spot_grid(spot("K1ABC", 14074, "JN58 to FN42")) is None  # two grids: whose is whose?
    assert spot_grid(spot("K1ABC", 14074, "FN42ab")) == ("FN42ab", "from the spot's comment")
    assert spot_grid(spot("K1ABC", 14074, "CQ DX up 2")) is None


def test_positions():
    p = position_from_spot(spot("K1ABC", 14074, "FT8 -10 dB FN42"))
    assert p.precision == GRID and "FN42" in p.basis
    assert (p.lat, p.lon) == pytest.approx(geo.grid_to_latlon("FN42"))
    p = position_from_spot(spot("JA1ABC"))
    assert p.precision == PREFIX and p.basis == "centre of Japan (from the callsign prefix)"
    assert position_from_spot(spot("QQ1ABC")) is None  # no country: not drawn at all


# ── marks ──


def test_marks_carry_colour_source_and_roughness(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    feed.add(RBN, spot("K1ABC", 14074, "FT8 -10 dB FN42"), feed.clock.t + 1)
    feed.add(CLUSTER, spot("QQ1ABC"), feed.clock.t)
    marks = feed.marks()
    assert [m.call for m in marks] == ["JA1ABC", "K1ABC"]  # oldest first; no place for QQ1ABC
    ja, k1 = marks
    assert ja.approx and ja.color == "#D2B48C" and ja.source == CLUSTER and ja.band == "20m"
    assert not k1.approx and k1.color == "#4488FF" and k1.freq_khz == 14074


def test_a_repeat_refreshes_and_another_band_adds(feed_factory):
    feed = feed_factory()
    first = feed.clock.t
    feed._on_spot(CLUSTER, spot("JA1ABC", 14025))
    feed.clock.t += 30
    feed._on_spot(CLUSTER, spot("JA1ABC", 14026))
    entry = feed.spots["JA1ABC"]
    assert list(entry.bands) == ["20m"] and entry.bands["20m"].when == first + 30
    assert entry.bands["20m"].freq_khz == 14026
    feed.clock.t += 1
    feed._on_spot(CLUSTER, spot("JA1ABC", 7025))
    assert set(entry.bands) == {"20m", "40m"}
    assert feed.marks()[0].band == "40m"  # the newest


def test_a_grid_is_never_replaced_by_a_country_centre(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("K1ABC", 14074, "FT8 -10 dB FN42"), feed.clock.t)
    feed.add(CLUSTER, spot("K1ABC", 7074, "CQ"), feed.clock.t)
    assert feed.positions["K1ABC"].precision == GRID


def test_filters_by_source_and_band(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC", 14025), feed.clock.t)
    feed.add(RBN, spot("JA1ABC", 7025), feed.clock.t + 5)
    feed.add(RBN, spot("DL1ABC", 7025), feed.clock.t)
    assert feed.marks()[-1].band == "40m"
    feed.filter.show_rbn = False
    marks = feed.marks()
    assert [m.call for m in marks] == ["JA1ABC"] and marks[0].band == "20m"
    feed.filter.show_rbn = True
    feed.filter.hidden_bands = {"40m"}
    assert [m.call for m in feed.marks()] == ["JA1ABC"]


def test_only_one_bands_spots(feed_factory):
    feed = feed_factory()
    got = []
    feed.marksChanged.connect(got.append)
    feed.add(CLUSTER, spot("JA1ABC", 14025), feed.clock.t)
    feed.add(CLUSTER, spot("JA1ABC", 7025), feed.clock.t + 5)  # on both: the newer is 40m
    feed.add(RBN, spot("DL1ABC", 7030), feed.clock.t)
    feed.add(CLUSTER, spot("VK6ABC", 21030), feed.clock.t)
    feed.set_only_band("20m")
    assert [(m.call, m.band, m.freq_khz) for m in got[-1]] == [("JA1ABC", "20m", 14025)]  # at once, its 20m spot
    assert feed._candidates() == ["JA1ABC"]  # only what's shown is looked up
    feed.set_only_band("40m")
    assert {(m.call, m.band) for m in got[-1]} == {("JA1ABC", "40m"), ("DL1ABC", "40m")}
    n = len(got)
    feed.set_only_band("40m")  # no change: nothing redrawn
    assert len(got) == n
    feed.filter.hidden_bands = {"40m"}  # turned off in Spot sources: still off
    assert feed.marks() == []
    feed.filter.hidden_bands = set()
    feed.set_only_band(None)
    assert {m.call for m in got[-1]} == {"JA1ABC", "DL1ABC", "VK6ABC"}  # the others were kept


def test_old_spots_leave_the_map(feed_factory):
    feed = feed_factory()
    feed.filter.max_age_min = 10
    feed.add(CLUSTER, spot("JA1ABC", 14025), feed.clock.t)
    feed.add(CLUSTER, spot("DL1ABC", 14025), feed.clock.t + 300)
    feed.clock.t += 601
    got = []
    feed.marksChanged.connect(got.append)
    feed._tick()
    assert "JA1ABC" not in feed.spots and [m.call for m in got[-1]] == ["DL1ABC"]
    feed.clock.t += 300
    feed._tick()
    assert not feed.spots and got[-1] == []


def test_rbn_is_taken_at_its_rate_limit(feed_factory):
    feed = feed_factory()
    feed.feeds[RBN].rate_limit = 10
    for i in range(25):
        feed._on_spot(RBN, spot(f"K{i}ABC", spotter="K1TTT-#"))
    feed._on_spot(RBN, spot("K0ABC", spotter="K1TTT-#"))  # still queued, so not a repeat yet: queued again
    assert not feed.spots
    feed._drain_rbn()
    assert len(feed.spots) == 10
    feed._drain_rbn()
    feed._drain_rbn()
    assert len(feed.spots) == 25 and not feed._rbn_queue
    feed._on_spot(RBN, spot("K3ABC", spotter="K1TTT-#"))  # a repeat now: refreshed, not queued
    assert not feed._rbn_queue


def test_a_skimmer_spot_counts_as_rbn_whichever_tab_it_came_in_on(feed_factory):
    feed = feed_factory()
    feed._on_spot(CLUSTER, spot("JA1ABC", spotter="K1TTT-#"))  # a cluster that carries RBN
    assert "JA1ABC" not in feed.spots  # queued, at RBN's rate limit
    feed._drain_rbn()
    assert feed.spots["JA1ABC"].bands["20m"].source == RBN
    feed._on_spot(CLUSTER, spot("DL1ABC"))
    assert feed.spots["DL1ABC"].bands["20m"].source == CLUSTER
    feed._on_spot(RBN, spot("VK2ABC"))  # a person's spot, from a cluster used on the RBN tab
    feed._drain_rbn()
    assert "VK2ABC" not in feed.spots


def test_two_tabs_never_log_in_to_one_server_with_one_call(feed_factory):
    node = FakeNode()
    try:
        feed = feed_factory()
        for name in (CLUSTER, RBN):
            f = feed.feeds[name]
            f.host, f.port, f.callsign = "127.0.0.1", node.port, "N0CALL"
        assert feed.connect_feed(CLUSTER) is None
        why = feed.connect_feed(RBN)
        assert why is not None and "The Cluster tab is logged in to this server as N0CALL" in why
        assert not feed.clients[RBN].wanted
        feed.feeds[RBN].ssid = 2  # N0CALL-2 may
        assert feed.connect_feed(RBN) is None and feed.clients[RBN].wanted
    finally:
        feed.shutdown()
        node.close()


def test_nonsense_calls_are_dropped(feed_factory):
    feed = feed_factory()
    feed._on_spot(CLUSTER, spot("NOCALL"))
    feed._on_spot(CLUSTER, spot("12345"))
    assert not feed.spots


def test_clear_forgets_spots_but_not_callbook_positions(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    feed._refine_one()
    feed.runner.answer("JA1ABC", 35.0, 139.0)
    feed.clear()
    assert not feed.spots and not feed.marks()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    assert feed.positions["JA1ABC"].precision == CALLBOOK


# ── callbook lookups ──


def test_lookups_go_one_at_a_time_rough_ones_and_newest_first(feed_factory):
    feed = feed_factory()
    t = feed.clock.t
    feed.add(CLUSTER, spot("K1ABC", 14074, "FT8 -10 dB FN42"), t + 3)  # has a grid
    feed.add(CLUSTER, spot("JA1ABC"), t + 1)
    feed.add(CLUSTER, spot("DL1ABC"), t + 2)
    feed._refine_one()
    feed._refine_one()  # one already in flight: waits
    assert feed.runner.asked == ["DL1ABC"]
    feed.runner.answer("DL1ABC", 52.5, 13.4)
    assert feed.positions["DL1ABC"].precision == CALLBOOK
    assert not feed.marks()[1].approx
    feed.clock.t += REFINE_GAP_S
    feed._refine_one()
    feed.runner.answer("JA1ABC")  # no location: stays rough, never asked again
    feed.clock.t += REFINE_GAP_S
    feed._refine_one()
    feed.runner.answer("K1ABC", 42.0, -71.0)
    feed.clock.t += REFINE_GAP_S
    feed._refine_one()
    assert feed.runner.asked == ["DL1ABC", "JA1ABC", "K1ABC"]
    assert feed.positions["JA1ABC"].precision == PREFIX


def test_map_lookups_keep_their_distance(feed_factory):
    feed = feed_factory()
    for call in ("JA1ABC", "DL1ABC"):
        feed.add(CLUSTER, spot(call), feed.clock.t)
    feed._refine_one()
    feed.runner.answer(feed.runner.asked[0])
    feed.clock.t += REFINE_GAP_S - 1
    feed._refine_one()
    assert len(feed.runner.asked) == 1 and feed.waiting_for() == "the next in 1 s"
    feed.clock.t += 1
    feed._refine_one()
    assert len(feed.runner.asked) == 2


@pytest.mark.parametrize("window, cap", [(3600, REFINE_PER_HOUR), (DAY_S, REFINE_PER_DAY)])
def test_map_lookups_stop_at_the_hours_and_the_days_budget(feed_factory, window, cap):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    feed.filter.max_age_min = 3 * 24 * 60
    # Every lookup counts, clicked ones too, from this run or an earlier one.
    for i in range(cap):
        feed.clock.t = 1_000_000.0 - window + 60 + i * ((window - 120) / cap)
        feed._cache.note_question()
    feed.clock.t = 1_000_000.0
    feed._refine_one()
    assert feed.runner.asked == []
    assert f"Map lookups are waiting: {cap} lookups in the last" in feed.lookup_status()
    assert "Spots you click are always looked up" in feed.lookup_status()
    feed.clock.t += 61  # the oldest falls out of the window
    feed._refine_one()
    assert feed.runner.asked == ["JA1ABC"]


def test_saved_answers_go_on_the_map_at_once_without_a_lookup(feed_factory):
    feed = feed_factory()
    calls = [f"JA{i}ABC" for i in range(1, 9)]
    for call in calls:
        feed.add(CLUSTER, spot(call), feed.clock.t)
        feed.runner.saved[call] = LookupResult(call, Location(35.0, 139.0, "QRZ", "grid PM95", "PM95"), ())
    feed.runner.saved["JA5ABC"] = LookupResult("JA5ABC", None, ("QRZ gives only the country.",))
    feed._refine_one()
    assert feed.runner.asked == []  # nobody was asked
    assert feed._cache.questions_since(3600) == 0
    assert all(feed.positions[c].precision == CALLBOOK for c in calls if c != "JA5ABC")
    assert feed.positions["JA5ABC"].precision == PREFIX
    feed.runner.saved.clear()
    feed.add(CLUSTER, spot("DL1ABC"), feed.clock.t)
    feed._refine_one()
    assert feed.runner.asked == ["DL1ABC"]  # only the one with nothing saved


def test_only_spots_inside_the_map_are_looked_up(feed_factory):
    feed = feed_factory(radius_km=2000)
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)  # Japan: off a 2,000 km map of New England
    feed.add(CLUSTER, spot("K1ABC", 14074, "FT8 -10 dB FN42"), feed.clock.t)
    feed._refine_one()
    assert feed.runner.asked == ["K1ABC"]
    feed.view["home"] = None  # no home: nothing to choose by
    feed.runner.answer("K1ABC")
    feed.view["radius"] = geo.ANTIPODE_KM
    feed._refine_one()
    assert feed.runner.asked == ["K1ABC"]


def test_lookups_off_or_no_callbook(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    feed.filter.refine = False
    feed._refine_one()
    assert feed.runner.asked == []
    feed.filter.refine = True
    feed._refine_one()
    feed.runner.answer("JA1ABC", warnings=(NO_CALLBOOK,))
    feed._refine_one()
    assert feed.runner.asked == ["JA1ABC"]  # paused for a while
    feed.clock.t += 61
    feed._refine_one()
    assert feed.runner.asked == ["JA1ABC", "JA1ABC"]


def test_the_main_windows_lookups_are_left_alone(feed_factory):
    feed = feed_factory()
    feed.add(CLUSTER, spot("JA1ABC"), feed.clock.t)
    feed.runner.finished.emit(1, LookupResult("JA1ABC", Location(1.0, 2.0, "QRZ", "x", None), ()))
    assert feed.positions["JA1ABC"].precision == PREFIX


# ── connecting ──


def test_nothing_connects_without_auto_connect_and_a_callsign(feed_factory):
    feed = feed_factory()
    feed.start()
    assert not any(c.wanted for c in feed.clients.values())
    assert feed.connect_feed(CLUSTER) == "No callsign: enter yours first"
    f = feed.feeds[CLUSTER]
    f.auto_connect = True
    feed.start()
    assert not feed.clients[CLUSTER].wanted  # still no callsign
    f.callsign, f.host, f.port = "N0CALL", "127.0.0.1", 9
    statuses = []
    feed.statusChanged.connect(statuses.append)
    feed.start()
    assert feed.clients[CLUSTER].wanted and not feed.clients[RBN].wanted
    assert statuses and statuses[-1].startswith("Cluster: ")
    feed.disconnect_feed(CLUSTER)
    assert feed.status_text() == ""


def test_startup_commands_and_hide_unverified_reach_the_clients(feed_factory):
    feed = feed_factory()
    feed.feeds[RBN].startup_commands = "set/skimmer\n\nsh/dx 5"
    feed.feeds[RBN].hide_unverified = True
    feed.apply_settings()
    assert feed.clients[RBN].startup_commands == ["set/skimmer", "sh/dx 5"]
    assert feed.clients[RBN].hide_unverified and not feed.clients[CLUSTER].hide_unverified


def test_settings_load_at_start():
    f = sources.load_feed(CLUSTER)
    f.callsign = "N0CALL"
    sources.save_feed(f)
    feed = SpotFeed(FakeRunner(), lambda: (None, 1000.0))
    try:
        assert feed.feeds[CLUSTER].callsign == "N0CALL"
    finally:
        feed.shutdown()


# ── the main window's lights ──


def test_a_light_for_each_kind_of_spot(feed_factory):
    feed = feed_factory()
    cluster, rbn = feed.clients[CLUSTER], feed.clients[RBN]
    light = feed.light(CLUSTER)
    assert (light.state, light.text) == (OFF, "off")
    assert light.tip == "Cluster: not connected. Auto-connect is off: press Connect each time, or tick Auto-Connect."
    feed.feeds[CLUSTER].auto_connect = True
    assert feed.light(CLUSTER).tip.endswith("Auto-connect is on, but it needs a callsign and a server first.")
    feed.feeds[CLUSTER].callsign = "N0CALL"
    assert "Auto-connect is on, so it connects each time Spotator starts" in feed.light(CLUSTER).tip

    cluster._wanted, cluster.status = True, "Connecting to 127.0.0.1:7300…"
    assert feed.light(CLUSTER) == Light(WAITING, "connecting", "Cluster: Connecting to 127.0.0.1:7300…")
    cluster.status = "No answer from 127.0.0.1:7300; retrying in 10 s"
    assert feed.light(CLUSTER) == Light(WAITING, "retrying", "Cluster: No answer from 127.0.0.1:7300; retrying in 10 s.")
    cluster._set_connected(True)
    cluster.status = "Logged in to 127.0.0.1 as N0CALL"
    assert feed.light(CLUSTER) == Light(WAITING, "no spots yet", "Cluster: Logged in to 127.0.0.1 as N0CALL. No spots yet.")
    assert feed.light(RBN).state == OFF
    assert feed.light(RBN).tip.endswith("The Cluster connection isn't bringing RBN spots either.")

    feed._on_spot(CLUSTER, spot("DL1ABC"))
    assert feed.light(CLUSTER) == Light(LIVE, "live", "Cluster: live. The last spot came 0 s ago.")
    assert feed.light(RBN).state == OFF  # a person's spot isn't an RBN one
    feed._on_spot(CLUSTER, spot("JA1ABC", spotter="K1TTT-#"))  # a skimmer's, through a cluster that carries RBN
    assert feed.light(RBN) == Light(LIVE, "live", "RBN: live, through the Cluster connection. The last spot came 0 s ago.")
    feed.clock.t += 120
    assert feed.light(CLUSTER).tip == "Cluster: live. The last spot came 2 min ago."

    feed.clock.t += LIVE_S
    light = feed.light(CLUSTER)
    assert (light.state, light.text) == (WAITING, "quiet") and light.tip.endswith("No Cluster spots for 7 min.")
    assert feed.light(RBN).state == OFF
    feed.filter.show_cluster = False
    assert feed.light(CLUSTER).tip.endswith(" Cluster spots are hidden on the map (Spot sources → Map).")

    rbn._wanted = True
    rbn._set_connected(True)
    rbn.status = "Logged in to 127.0.0.1 as N0CALL-2"
    light = feed.light(RBN)
    assert (light.state, light.text) == (WAITING, "no spots yet")  # none on this tab yet
    assert "SET/SKIMMER" in light.tip
    feed._on_spot(RBN, spot("VK2ABC", spotter="W3LPL-#"))
    assert feed.light(RBN).tip == "RBN: live. The last spot came 0 s ago."
    feed.clock.t += 90
    feed._on_spot(RBN, spot("ZL1ABC", spotter="W3LPL-#"))
    feed.clock.t += LIVE_S - 30
    light = feed.light(RBN)
    assert (light.state, light.text) == (LIVE, "live")
    feed.clock.t += 60
    assert "No RBN spots for 6 min." in feed.light(RBN).tip
    feed._on_spot(CLUSTER, spot("G0ABC"))
    cluster._wanted = False
    cluster._set_connected(False)  # disconnected: off at once, however recent its last spot
    assert feed.light(CLUSTER).state == OFF
    hang_up(feed)


def test_a_dropped_connection_goes_amber_at_once_and_a_new_one_starts_again(feed_factory):
    feed = feed_factory()
    cluster, rbn = feed.clients[CLUSTER], feed.clients[RBN]
    cluster._wanted = True
    cluster._set_connected(True)
    cluster.status = "Logged in to 127.0.0.1 as N0CALL"
    feed._on_spot(CLUSTER, spot("DL1ABC"))
    feed.clock.t += 10
    assert feed.light(CLUSTER).state == LIVE
    # The server closes the connection: still wanted, and retrying.
    cluster._set_connected(False)
    cluster.status = "127.0.0.1 closed the connection; retrying in 5 s"
    assert feed.light(CLUSTER) == Light(WAITING, "retrying", "Cluster: 127.0.0.1 closed the connection; retrying in 5 s.")
    # Back up: no spots on this connection yet, though the last one came only 40 s ago.
    feed.clock.t += 30
    cluster._set_connected(True)
    cluster.status = "Logged in to 127.0.0.1 as N0CALL"
    light = feed.light(CLUSTER)
    assert (light.state, light.text) == (WAITING, "no spots yet")
    feed._on_spot(CLUSTER, spot("G0ABC"))
    assert feed.light(CLUSTER).state == LIVE

    # The RBN tab, moved from RBN's own server to a cluster never sent SET/SKIMMER, within 5 minutes.
    rbn._wanted = True
    rbn._set_connected(True)
    feed._on_spot(RBN, spot("VK2ABC", spotter="W3LPL-#"))
    assert feed.light(RBN).state == LIVE
    rbn._wanted = False
    rbn._set_connected(False)
    assert feed.light(RBN).state == OFF
    feed.clock.t += 60
    rbn._wanted = True
    rbn._set_connected(True)
    rbn.status = "Logged in to cluster.example.net as N0CALL-2"
    feed._on_spot(RBN, spot("JA1ABC"))  # a person's spot: the RBN tab keeps only skimmers'
    light = feed.light(RBN)
    assert (light.state, light.text) == (WAITING, "no spots yet") and "SET/SKIMMER" in light.tip
    hang_up(feed)


def hang_up(feed: SpotFeed) -> None:
    """Puts the faked connections down, so shutting down sends nothing on a socket that never opened."""
    for client in feed.clients.values():
        client._wanted = False
        client._set_connected(False)
