# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window with the cluster and RBN feeds: a fake node on 127.0.0.1,
a fake QRZ and a simulated ARCO. No real servers."""

from __future__ import annotations

import sqlite3
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QMouseEvent
from conftest import wait_until
from test_app import fake_qrz, moves, rotator_window, window_factory  # noqa: F401 (fixtures)
from test_cluster import FakeNode
from websockets.sync.server import serve

from spotator import settings, sources, spotsources
from spotator.app import MainWindow, SettingsDialog
from spotator.callbook import Callbook, Credentials
from spotator.dxspot import parse_spot_line
from spotator.sources import CLUSTER, RBN
from spotator.tci import SliceTuned, SpotClick

SPOT = "DX de W3LPL-#:   14025.0  JA1ABC       CW    22 dB  25 WPM  CQ      1824Z"


@pytest.fixture
def node():
    n = FakeNode()
    yield n
    n.close()


def test_nothing_connects_at_start_and_both_lights_say_so(window_factory):  # noqa: F811
    w = window_factory()
    assert not any(c.wanted for c in w.feed.clients.values())
    for kind in (CLUSTER, RBN):
        light = w.lights[kind]
        assert light.text() == f"{kind}: off" and light.property("state") == "off"
        assert light.isVisibleTo(w)
        assert light.toolTip().startswith(f"{kind}: not connected. Auto-connect is off")
        assert light.toolTip().endswith(f"Click for Spot sources → {kind}.")
    w.lights[RBN].click()  # opens Spot sources at that tab
    assert w._sources.isVisible() and w._sources.tabs.currentWidget() is w._sources.feed_tabs[RBN]
    w.lights[CLUSTER].click()
    assert w._sources.tabs.currentWidget() is w._sources.feed_tabs[CLUSTER]
    w.sources_button.click()  # the button leaves the tab as it was
    assert w._sources.tabs.currentWidget() is w._sources.feed_tabs[CLUSTER]


def test_a_cluster_mark_clicked_is_looked_up_and_turns_like_an_aethersdr_click(rotator_window):  # noqa: F811
    w, sim = rotator_window(auto_turn=True)
    w.map.clusterSpotPicked.emit("G0CALL", 14_025_000)
    assert wait_until(lambda: "M052" in sim.commands(), 3000)
    assert w.heading_box.text() == "52" and w._entries["G0CALL"].clicked
    assert w.turn_note.text() == "Turned automatically to 052° for G0CALL, short path."
    assert w.recent_row(0)[4] == "14.025" and w.recent_row(0)[3] == "✓ 052°"


def test_a_cluster_mark_with_no_callbook_heading_never_turns(rotator_window):  # noqa: F811
    # Wherever the mark sits (its country's centre, say), only the lookup gives a heading.
    w, sim = rotator_window(auto_turn=True)
    w.map.clusterSpotPicked.emit("ZS6CALL", 14_025_000)
    assert wait_until(lambda: w._selected == "ZS6CALL" and not w._entries["ZS6CALL"].pending)
    assert "No heading for ZS6CALL, so the rotator will not turn." in w.warning.text()
    assert w.turn_note.text().startswith("Not turned automatically: no heading for ZS6CALL")
    wait_until(lambda: False, 300)
    assert not moves(sim)


def test_a_cluster_mark_clicked_waits_for_turn_when_auto_is_off(rotator_window):  # noqa: F811
    w, sim = rotator_window(auto_turn=False)
    w.map.clusterSpotPicked.emit("G0CALL", 14_025_000)
    assert wait_until(lambda: w.heading_box.text() == "52")
    wait_until(lambda: False, 300)
    assert not moves(sim)
    w.turn_button.click()
    assert wait_until(lambda: "M052" in sim.commands(), 3000)


def map_click(w, call):
    """A real mouse press on a looked-up spot's mark on the map."""
    centre, r_px, scale = w.map._geometry()
    spot = next(s for s in w.map._spots if s.call == call)
    pt, inside = w.map._spot_point(centre, r_px, scale, spot)
    assert inside
    w.map.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, pt, w.map.mapToGlobal(pt),
                                      Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                      Qt.KeyboardModifier.NoModifier))


def test_a_looked_up_spot_clicked_on_the_map_turns_with_auto_on(rotator_window):  # noqa: F811
    w, sim = rotator_window(auto_turn=False)
    w.map.set_level(4)  # World
    w._on_spot_click(SpotClick("G0CALL", 14_074_000))
    w._on_spot_click(SpotClick("JA1CALL", 21_074_000))
    assert wait_until(lambda: {s.call for s in w.map._spots} == {"G0CALL", "JA1CALL"})
    map_click(w, "G0CALL")  # auto off: selected, waits for Turn
    assert wait_until(lambda: w._selected == "G0CALL" and w.heading_box.text() == "52")
    wait_until(lambda: False, 300)
    assert not moves(sim)
    w.auto_turn.setChecked(True)
    map_click(w, "G0CALL")
    assert wait_until(lambda: "M052" in sim.commands(), 3000)
    assert w.turn_note.text() == "Turned automatically to 052° for G0CALL, short path."
    assert w.recent_row(0)[1] == "G0CALL"  # back to the top, as an AetherSDR click puts it


class FakeTune:
    def __init__(self, connected=True):
        self.connected = connected
        self.sent: list[tuple[int, int]] = []

    def __call__(self, trx, hz):
        if self.connected:
            self.sent.append((trx, hz))
        return self.connected


def test_a_map_click_tunes_aethersdrs_focused_slice(window_factory, monkeypatch):  # noqa: F811
    w = window_factory()
    tune = FakeTune()
    monkeypatch.setattr(w.tci, "tune", tune)
    w.map_tunes.setChecked(True)
    w.map.clusterSpotPicked.emit("G0CALL", 14_025_000)  # nothing known about the slices: slice A
    assert tune.sent == [(0, 14_025_000)]
    assert w.turn_note.text() == "Tuned slice A to 14.025 MHz for G0CALL."
    w._on_spot_click(SpotClick("JA1CALL", 21_074_000, trx=2))  # an AetherSDR click: AetherSDR tuned itself
    assert tune.sent == [(0, 14_025_000)]
    w.map.clusterSpotPicked.emit("DL1CALL", 7_030_000)  # the slice of the last AetherSDR click
    assert tune.sent[-1] == (2, 7_030_000)
    w.tci.activeSlice.emit(1, "B")  # AetherSDR 26.7.4+ says which slice is focused
    w.map.clusterSpotPicked.emit("VK2CALL", 14_200_000)
    assert tune.sent[-1] == (1, 14_200_000)
    assert wait_until(lambda: not w._entries["G0CALL"].pending)
    w.map.set_level(4)
    assert wait_until(lambda: any(s.call == "G0CALL" for s in w.map._spots))
    map_click(w, "G0CALL")  # a looked-up spot on the map tunes too, to its own frequency
    assert tune.sent[-1] == (1, 14_025_000)


def test_no_tune_when_its_off_and_a_note_when_tci_is_down(window_factory, monkeypatch):  # noqa: F811
    w = window_factory()
    tune = FakeTune()
    monkeypatch.setattr(w.tci, "tune", tune)
    assert not w.map_tunes.isChecked()  # off by default
    w.map.clusterSpotPicked.emit("G0CALL", 14_025_000)
    assert tune.sent == []
    assert w._entries["G0CALL"].clicked  # still looked up as a spot click
    w.map_tunes.setChecked(True)
    tune.connected = False
    w.map.clusterSpotPicked.emit("JA1CALL", 21_074_000)
    assert w.turn_note.text() == "AetherSDR wasn't tuned to JA1CALL: TCI isn't connected."


def test_map_clicks_tune_is_on_screen_in_the_map_menu_and_saved(window_factory):  # noqa: F811
    from spotator.app import SettingsDialog as Dialog

    assert not settings.load().map_tunes
    w = window_factory()
    action = w.map_tunes_action
    assert w.map_tunes.text() == "Map clicks tune AetherSDR" and w.map_tunes.isVisibleTo(w)
    assert action.text() == "Map Clicks Tune AetherSDR" and not action.isChecked()
    w.map_tunes.setChecked(True)
    assert action.isChecked() and settings.load().map_tunes
    assert w.turn_note.text() == "Spots clicked on the map now tune AetherSDR's focused slice too."
    action.setChecked(False)
    assert not w.map_tunes.isChecked() and not settings.load().map_tunes
    w.map_tunes.setChecked(True)
    dialog = Dialog(w.cfg)  # Settings leaves it as it is
    settings.save(dialog.result_settings())
    assert settings.load().map_tunes


def hear(w, *spots):
    for call, khz in spots:
        s = parse_spot_line(f"DX de W3LPL:{khz:>11.1f}  {call:<12} {'CW':<30} 1824Z")
        w.feed.add(CLUSTER, s, w.feed._now())
    w.feed._dirty = True
    w.feed._tick()


def shown(w):
    return sorted(m.call for m in w.map._cluster)


def test_only_the_active_bands_spots_follow_the_focused_slice(window_factory):  # noqa: F811
    w = window_factory()
    hear(w, ("JA1ABC", 14025), ("DL1ABC", 7025), ("VK6ABC", 14200))
    w.tci.sliceTuned.emit(SliceTuned(0, 14_074_000))
    w.tci.sliceTuned.emit(SliceTuned(1, 7_074_000))
    w.tci.activeSlice.emit(0, "A")
    assert not w.only_band.isChecked() and w.only_band.isVisibleTo(w)  # off by default: every band
    assert w.only_band.text() == "Only the active band's spots"
    assert shown(w) == ["DL1ABC", "JA1ABC", "VK6ABC"]
    w.only_band.setChecked(True)
    assert shown(w) == ["JA1ABC", "VK6ABC"] and w.only_band.text() == "Only the active band's spots (20m)"
    assert w.map._only_band == "20m"
    w.tci.activeSlice.emit(1, "B")  # another slice in focus
    assert shown(w) == ["DL1ABC"] and w.only_band.text().endswith("(40m)")
    w.tci.sliceTuned.emit(SliceTuned(0, 21_074_000))  # the other slice changes band: nothing to do with it
    assert shown(w) == ["DL1ABC"]
    w.tci.sliceTuned.emit(SliceTuned(1, 14_010_000))  # the focused one does
    assert shown(w) == ["JA1ABC", "VK6ABC"]
    w.tci.sliceTuned.emit(SliceTuned(1, 28_010_000))  # a band with no spots
    assert shown(w) == [] and w.band_warning.isHidden()  # nothing's turned off: no warning
    w.only_band.setChecked(False)
    assert shown(w) == ["DL1ABC", "JA1ABC", "VK6ABC"] and w.map._only_band == ""
    assert w.only_band.text() == "Only the active band's spots"


def test_only_the_active_bands_spots_without_a_focused_slice(window_factory):  # noqa: F811
    # AetherSDR before 26.7.4: the slice of the last click there, or slice A, as for tuning.
    w = window_factory()
    hear(w, ("JA1ABC", 14025), ("DL1ABC", 7025))
    w.only_band.setChecked(True)
    assert shown(w) == ["DL1ABC", "JA1ABC"]  # no frequency yet: every band, and it says why
    assert "isn't known" in w.band_note.text() and w.band_note.isVisibleTo(w)
    w.tci.sliceTuned.emit(SliceTuned(0, 14_074_000))
    w.tci.sliceTuned.emit(SliceTuned(2, 7_074_000))
    assert shown(w) == ["JA1ABC"] and w.band_note.text() == "" and not w.band_note.isVisibleTo(w)
    w._on_spot_click(SpotClick("G0CALL", 7_030_000, trx=2))
    assert shown(w) == ["DL1ABC"]
    w.tci.connectedChanged.emit(True)
    w.tci.connectedChanged.emit(False)  # AetherSDR gone: nobody knows the band now
    assert shown(w) == ["DL1ABC", "JA1ABC"] and "isn't known" in w.band_note.text()


def test_looked_up_spots_on_other_bands_leave_the_map_but_the_selected_one(window_factory):  # noqa: F811
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14_074_000))
    w._on_spot_click(SpotClick("JA1CALL", 21_074_000))
    assert wait_until(lambda: {s.call for s in w.map._spots} == {"G0CALL", "JA1CALL"})
    w.tci.sliceTuned.emit(SliceTuned(0, 14_010_000))
    w.only_band.setChecked(True)
    assert {s.call for s in w.map._spots} == {"G0CALL", "JA1CALL"}  # 15m, but selected
    w.recent.setCurrentCell(1, 1)
    assert w._selected == "G0CALL" and {s.call for s in w.map._spots} == {"G0CALL"}
    assert [w.recent_row(r)[1] for r in range(2)] == ["JA1CALL", "G0CALL"]  # the history keeps both
    w.only_band.setChecked(False)
    assert {s.call for s in w.map._spots} == {"G0CALL", "JA1CALL"}


def test_a_warning_when_the_active_band_is_turned_off_in_spot_sources(window_factory):  # noqa: F811
    w = window_factory()
    hear(w, ("JA1ABC", 14025))
    w.feed.filter.hidden_bands = {"20m"}
    w.tci.sliceTuned.emit(SliceTuned(0, 14_074_000))
    assert w.band_warning.isHidden()  # the option is off: as before
    w.only_band.setChecked(True)
    assert w.band_warning.isVisibleTo(w) and shown(w) == []
    assert "20m is turned off in Spot sources" in w.band_warning.text()
    w.band_warning.linkActivated.emit("map")
    tab = w._sources.map_tab
    assert w._sources.isVisible() and w._sources.tabs.currentWidget() is tab
    box = tab.bands["20m"]
    assert box.font().bold() and not tab.bands["40m"].font().bold()
    box.setChecked(True)  # ticked: the warning goes at once, and the spots come back
    assert w.band_warning.isHidden() and not box.font().bold()
    assert wait_until(lambda: shown(w) == ["JA1ABC"], 3000)
    tab.show_cluster.setChecked(False)
    assert w.band_warning.isHidden()  # RBN's still on
    tab.show_rbn.setChecked(False)
    assert "Cluster and RBN spots are both turned off" in w.band_warning.text() and w.band_warning.isVisibleTo(w)
    tab.show_rbn.setChecked(True)
    tab.bands["Other"].setChecked(False)
    assert w.band_warning.isHidden()
    w.tci.sliceTuned.emit(SliceTuned(0, 10_000_000))  # WWV: outside the bands
    assert "Other frequencies are turned off" in w.band_warning.text() and "<b>Other</b>" in w.band_warning.text()
    w.only_band.setChecked(False)
    assert w.band_warning.isHidden()


def test_only_the_active_bands_spots_is_in_the_map_menu_and_saved(window_factory):  # noqa: F811
    assert not settings.load().only_active_band
    w = window_factory()
    action = w.only_band_action
    assert action.text() == "Only the Active Band's Spots" and not action.isChecked()
    action.setChecked(True)
    assert w.only_band.isChecked() and settings.load().only_active_band
    dialog = SettingsDialog(w.cfg)  # Settings leaves it as it is
    settings.save(dialog.result_settings())
    assert settings.load().only_active_band
    w2 = MainWindow()
    try:
        assert w2.only_band.isChecked() and w2.only_band_action.isChecked()
        assert w2.band_note.text()  # on from the start, before AetherSDR has said anything
    finally:
        w2.close()


def test_the_band_comes_from_a_tci_server_on_connecting(window_factory):  # noqa: F811
    w = window_factory()
    hear(w, ("JA1ABC", 14025), ("DL1ABC", 7025))
    w.only_band.setChecked(True)
    received, go_on = [], threading.Event()

    def handler(ws):
        ws.send("vfo:0,0,14025000;vfo:0,1,7025000;vfo:1,0,21000000;active_slice:0,A;ready;")
        go_on.wait(5)
        ws.send("vfo:0,0,7030000;dds:0,7050000;")
        try:
            while True:
                received.append(ws.recv(timeout=5))
        except Exception:
            pass

    with serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        w.tci.start(f"ws://127.0.0.1:{server.socket.getsockname()[1]}")
        assert wait_until(lambda: shown(w) == ["JA1ABC"], 5000)
        go_on.set()
        assert wait_until(lambda: shown(w) == ["DL1ABC"], 5000)
        w.tci.stop()
        server.shutdown()
    assert received == []  # it only listens


def test_a_clicked_lookup_is_saved_reused_by_the_map_and_cleared_in_settings(window_factory):  # noqa: F811
    w = window_factory()
    assert w._make_callbook()._cache is w.lookup_cache  # one saved-lookup file for everything
    asked = []

    def counting_qrz(method, url, headers, body, timeout):
        asked.append(url)
        return fake_qrz(method, url, headers, body, timeout)

    w.runner.set_callbook(Callbook(Credentials("me", "pw"), None, fetch=counting_qrz, cache=w.lookup_cache))
    w._on_spot_click(SpotClick("G0CALL", 14_074_000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    first = len(asked)
    assert w.lookup_cache.count() == 1 and w.lookup_cache.questions_since(60) == 1
    w._on_spot_click(SpotClick("JA1CALL", 21_074_000))
    w._on_spot_click(SpotClick("G0CALL", 14_074_000))  # again: answered from what was saved
    assert wait_until(lambda: w.heading_box.text() == "52" and not w._entries["G0CALL"].pending)
    assert w.lookup_cache.questions_since(60) == 2 and len(asked) == first + 1  # only JA1CALL went out

    w.map.set_level(4)  # World: the spot is on the map
    w.feed.add(CLUSTER, parse_spot_line(SPOT.replace("JA1ABC", "G0CALL")), w.feed._now())
    w.feed._refine_one()
    assert w.feed.positions["G0CALL"].precision == "callbook" and not w.feed._pending
    assert "2 in the last hour" in w.feed.lookup_status() and "2 answers saved" in w.feed.lookup_status()

    dialog = SettingsDialog(w.cfg, w, None, w.lookup_cache)
    assert dialog.saved_lookups.text() == "2 calls" and dialog.clear_lookups.isEnabled()
    dialog.clear_lookups.click()
    assert w.lookup_cache.count() == 0 and dialog.saved_lookups.text() == "0 calls"
    assert not dialog.clear_lookups.isEnabled()


def test_feed_marks_reach_the_map(window_factory):  # noqa: F811
    w = window_factory()
    w.feed.add(CLUSTER, parse_spot_line(SPOT), w.feed._now())
    w.feed._tick()
    assert [m.call for m in w.map._cluster] == ["JA1ABC"] and w.map._cluster[0].approx


def test_map_spot_lookups_share_the_windows_callbook(window_factory):  # noqa: F811
    w = window_factory()
    w.feed.add(CLUSTER, parse_spot_line(SPOT.replace("JA1ABC", "JA1CALL")), w.feed._now())
    w.feed._refine_one()
    assert not w.feed._pending  # Japan is off the State-level map: not looked up
    w.map.set_level(4)  # World
    w.feed._refine_one()
    assert wait_until(lambda: w.feed.positions["JA1CALL"].precision == "callbook")
    assert w._entries == {}  # the history is left alone


@pytest.fixture
def warnings(monkeypatch):
    said = []
    monkeypatch.setattr(spotsources.QMessageBox, "warning",
                        staticmethod(lambda _parent, title, text: said.append((title, text))))
    return said


def test_connect_without_a_callsign_or_server_says_so(window_factory, warnings):  # noqa: F811
    w = window_factory()
    w._open_sources()
    for name in (CLUSTER, RBN):
        tab = w._sources.feed_tabs[name]
        tab.callsign.setText("")
        tab.connect_button.click()
        title, text = warnings[-1]
        assert title == "Callsign needed" and "Enter your callsign" in text
        assert ("RBN logs you in" if name == RBN else "The cluster logs you in") in text
        assert tab.status.text() == "No callsign" and not tab.client.wanted
    tab = w._sources.feed_tabs[CLUSTER]
    tab.callsign.setText("n0call")
    tab.server.setEditText("")
    tab.connect_button.click()
    assert warnings[-1][0] == "Server needed" and tab.status.text() == "No server"
    tab.server.setEditText("cluster.example.net:telnet")
    tab.connect_button.click()
    assert warnings[-1][0] == "Server" and "isn't a server address" in warnings[-1][1]
    assert len(warnings) == 4 and not tab.client.wanted


def test_spot_sources_window_connects_logs_in_and_saves(window_factory, node, warnings):  # noqa: F811
    w = window_factory()
    w._open_sources()
    tab = w._sources.feed_tabs[CLUSTER]
    tab.callsign.setText("")
    tab.connect_button.click()
    assert tab.status.text() == "No callsign" and warnings
    assert not tab.client.wanted

    tab.server.setEditText("127.0.0.1")
    tab.port.setValue(node.port)
    tab.callsign.setText("n0call")
    tab.ssid.setValue(2)
    tab.connect_button.click()
    assert wait_until(lambda: node.received == b"N0CALL-2\r\n")
    assert tab.connect_button.text() == "Disconnect"
    assert "Welcome to the test node" in tab.console.toPlainText()
    light = w.lights[CLUSTER]
    assert wait_until(lambda: light.text() == "Cluster: no spots yet")  # amber: logged in, nothing yet
    assert light.property("state") == "waiting" and "Logged in to 127.0.0.1 as N0CALL-2" in light.toolTip()
    saved = sources.load_feed(CLUSTER)
    assert (saved.host, saved.port, saved.callsign, saved.ssid) == ("127.0.0.1", node.port, "N0CALL", 2)
    assert saved.history[0] == f"127.0.0.1:{node.port}"
    assert sources.load_feed(RBN).callsign == ""

    tab.command.setText("sh/dx 5")
    tab.send.click()
    assert wait_until(lambda: node.received.endswith(b"sh/dx 5\r\n"))
    assert "> sh/dx 5" in tab.console.toPlainText()
    node.send((SPOT + "\r\n").encode())
    assert wait_until(lambda: "JA1ABC" in w.feed.spots)
    # A skimmer's spot (W3LPL-#): the RBN light goes green, through this cluster; the Cluster one waits for a
    # person's spot.
    rbn_light = w.lights[RBN]
    assert wait_until(lambda: rbn_light.text() == "RBN: live", 3000)
    assert "through the Cluster connection" in rbn_light.toolTip()
    assert light.text() == "Cluster: no spots yet"
    node.send(b"DX de K1ABC:     14200.0  JA2ABC       59 in CT                     1824Z\r\n")  # a person's
    assert wait_until(lambda: light.text() == "Cluster: live", 3000) and light.property("state") == "live"

    tab.connect_button.click()
    assert wait_until(lambda: node.received.endswith(b"bye\r\n"))
    assert tab.connect_button.text() == "Connect"
    assert wait_until(lambda: light.text() == "Cluster: off", 3000)
    assert rbn_light.text() == "RBN: off"  # its spots came through the cluster, now gone


def test_a_dropped_cluster_goes_amber_at_once(window_factory, node):  # noqa: F811
    w = window_factory()
    f = w.feed.feeds[CLUSTER]
    f.host, f.port, f.callsign = "127.0.0.1", node.port, "N0CALL"
    assert w.feed.connect_feed(CLUSTER) is None
    assert wait_until(lambda: node.received == b"N0CALL\r\n")
    node.send(b"DX de K1ABC:     14200.0  JA2ABC       59 in CT                     1824Z\r\n")
    light = w.lights[CLUSTER]
    assert wait_until(lambda: light.text() == "Cluster: live", 3000)
    node.hang_up()  # the server goes: Spotator keeps trying
    assert wait_until(lambda: light.text() == "Cluster: retrying", 3000)
    assert w.feed.clients[CLUSTER].wanted and "closed the connection; retrying in" in light.toolTip()
    w.feed.disconnect_feed(CLUSTER)
    assert wait_until(lambda: light.text() == "Cluster: off", 3000)


def test_the_server_list_offers_presets_and_takes_a_typed_host_and_port(window_factory, node, warnings):  # noqa: F811,E501
    w = window_factory()
    w._open_sources()
    tab = w._sources.feed_tabs[CLUSTER]
    combo = tab.server
    presets = sources.SERVERS[CLUSTER]
    assert combo.count() == len(presets)  # nothing used yet, so no separator
    assert combo.itemData(0) == "dxc.nc7j.com:7300" and "AetherSDR's default" in combo.itemText(0)
    assert (combo.currentText(), tab.port.value()) == ("dxc.nc7j.com", 7300)  # selected to start with

    # Picked from the list, the way Qt does it: the item's whole text lands in the
    # box, then activated() fires. The box keeps the host; the port goes to Port.
    w3lpl = next(i for i in range(combo.count()) if combo.itemData(i) == "w3lpl.net:7373")
    combo.setCurrentIndex(w3lpl)
    combo.activated.emit(w3lpl)
    assert (combo.currentText(), tab.port.value()) == ("w3lpl.net", 7373)

    # Typed as host:port: split when the box is left.
    combo.setEditText(f"127.0.0.1:{node.port}")
    combo.lineEdit().editingFinished.emit()
    assert (combo.currentText(), tab.port.value()) == ("127.0.0.1", node.port)

    # Typed as host:port and connected straight away: still split.
    tab.callsign.setText("n0call")
    combo.setEditText(f"127.0.0.1:{node.port}")
    tab.connect_button.click()
    assert wait_until(lambda: node.received == b"N0CALL\r\n")
    tab.connect_button.click()
    assert (combo.currentText(), tab.port.value()) == ("127.0.0.1", node.port)

    # The server used goes below the presets, after a separator.
    assert combo.count() == len(presets) + 2
    assert combo.itemData(len(presets) + 1) == f"127.0.0.1:{node.port}"
    assert "used before" in combo.itemText(len(presets) + 1)

    combo.setEditText("cluster.example.net:telnet")
    tab.connect_button.click()
    assert tab.status.text() == "Type the server as host, or host:port"
    assert not tab.client.wanted and warnings


def test_map_tab_filters_apply_at_once_and_are_saved(window_factory):  # noqa: F811
    w = window_factory()
    w._open_sources()
    tab = w._sources.map_tab
    tab.show_rbn.setChecked(False)
    tab.bands["40m"].setChecked(False)
    tab.max_age.setValue(12)
    tab.refine.setChecked(False)
    f = sources.load_filter()
    assert not f.show_rbn and f.hidden_bands == {"40m"} and f.max_age_min == 12 and not f.refine
    assert w.feed.filter is not None and not w.feed.filter.show_rbn


def test_copy_from_aethersdr_fills_in_but_does_not_connect(window_factory, tmp_path, monkeypatch):  # noqa: F811
    conn = sqlite3.connect(tmp_path / "AetherSDR.db")
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.executemany("INSERT INTO app_settings VALUES (?, ?)", [
        ("DxClusterHost", "cluster.example.net"), ("DxClusterPort", "7373"),
        ("DxClusterCallsign", "N0CALL"), ("RbnPort", "7001")])
    conn.commit()
    conn.close()
    monkeypatch.setenv("AETHER_SETTINGS_DIR", str(tmp_path))
    w = window_factory()
    w._open_sources()
    said = w._sources.copy_from_aethersdr()
    assert said == ["Cluster: server, port, callsign", "RBN: port, callsign"]
    tab = w._sources.feed_tabs[CLUSTER]
    assert (tab.server.currentText(), tab.port.value(), tab.callsign.text()) == ("cluster.example.net", 7373, "N0CALL")
    assert w._sources.feed_tabs[RBN].port.value() == 7001
    assert not any(c.wanted for c in w.feed.clients.values())
    assert sources.load_feed(CLUSTER).host == "cluster.example.net"


def test_copy_from_aethersdr_with_nothing_there(window_factory, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AETHER_SETTINGS_DIR", str(tmp_path))
    w = window_factory()
    w._open_sources()
    assert w._sources.copy_from_aethersdr() == []
    assert "Found no SpotHub settings" in w._sources.copy_note.text()


def test_auto_connect_at_start_and_bye_on_quit(node):
    cfg = settings.AppSettings(home="FN31pr", tci_url="ws://127.0.0.1:9", tiles=False, turn_hotkey="")
    settings.save(cfg)
    f = sources.load_feed(RBN)
    f.host, f.port, f.callsign, f.auto_connect = "127.0.0.1", node.port, "N0CALL", True
    sources.save_feed(f)
    w = MainWindow()
    try:
        w.runner.set_callbook(Callbook(Credentials("me", "pw"), None, fetch=fake_qrz))
        assert wait_until(lambda: node.received == b"N0CALL\r\n")
        assert not w.feed.clients[CLUSTER].wanted
    finally:
        w.close()
    assert wait_until(lambda: node.received.endswith(b"bye\r\n"))
