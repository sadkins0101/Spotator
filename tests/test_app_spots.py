# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window with the cluster and RBN feeds: a fake node on 127.0.0.1,
a fake QRZ and a simulated ARCO. No real servers."""

from __future__ import annotations

import sqlite3

import pytest
from conftest import wait_until
from test_app import fake_qrz, moves, rotator_window, window_factory  # noqa: F401 (fixtures)
from test_cluster import FakeNode

from spotator import settings, sources
from spotator.app import MainWindow
from spotator.callbook import Callbook, Credentials
from spotator.dxspot import parse_spot_line
from spotator.sources import CLUSTER, RBN

SPOT = "DX de W3LPL-#:   14025.0  JA1ABC       CW    22 dB  25 WPM  CQ      1824Z"


@pytest.fixture
def node():
    n = FakeNode()
    yield n
    n.close()


def test_nothing_connects_at_start_and_the_status_line_stays_hidden(window_factory):  # noqa: F811
    w = window_factory()
    assert not any(c.wanted for c in w.feed.clients.values())
    assert w.feed_status.isHidden()


def test_a_cluster_mark_is_looked_up_like_a_typed_call_and_never_turns(rotator_window):  # noqa: F811
    w, sim = rotator_window(auto_turn=True)
    w.map.clusterSpotPicked.emit("G0CALL", 14_025_000)
    assert wait_until(lambda: w.heading_box.text() == "52")
    entry = w._entries["G0CALL"]
    assert not entry.from_tci and not entry.auto_pending
    assert w.recent_row(0)[4] == "14.025"
    wait_until(lambda: False, 300)
    assert not moves(sim)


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


def test_spot_sources_window_connects_logs_in_and_saves(window_factory, node):  # noqa: F811
    w = window_factory()
    w._open_sources()
    tab = w._sources.feed_tabs[CLUSTER]
    tab.callsign.setText("")
    tab.connect_button.click()
    assert tab.status.text() == "Server and callsign are required"
    assert not tab.client.wanted

    tab.server.setEditText("127.0.0.1")
    tab.port.setValue(node.port)
    tab.callsign.setText("n0call")
    tab.ssid.setValue(2)
    tab.connect_button.click()
    assert wait_until(lambda: node.received == b"N0CALL-2\r\n")
    assert tab.connect_button.text() == "Disconnect"
    assert "Welcome to the test node" in tab.console.toPlainText()
    assert wait_until(lambda: "Cluster: Logged in" in w.feed_status.text())
    saved = sources.load_feed(CLUSTER)
    assert (saved.host, saved.port, saved.callsign, saved.ssid) == ("127.0.0.1", node.port, "N0CALL", 2)
    assert saved.history[0] == "127.0.0.1"
    assert sources.load_feed(RBN).callsign == ""

    tab.command.setText("sh/dx 5")
    tab.send.click()
    assert wait_until(lambda: node.received.endswith(b"sh/dx 5\r\n"))
    assert "> sh/dx 5" in tab.console.toPlainText()
    node.send((SPOT + "\r\n").encode())
    assert wait_until(lambda: "JA1ABC" in w.feed.spots)

    tab.connect_button.click()
    assert wait_until(lambda: node.received.endswith(b"bye\r\n"))
    assert tab.connect_button.text() == "Connect" and w.feed_status.isHidden()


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
