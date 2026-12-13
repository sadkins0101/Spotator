# SPDX-License-Identifier: GPL-3.0-or-later
"""Spot-source settings, and reading AetherSDR's own settings without touching them."""

from __future__ import annotations

import os
import sqlite3

import pytest

from spotator import sources
from spotator.sources import CLUSTER, RBN, band_of


def test_defaults_follow_aethersdr():
    c, r = sources.load_feed(CLUSTER), sources.load_feed(RBN)
    assert (c.host, c.port, c.color, c.auto_connect) == ("dxc.nc7j.com", 7300, "#D2B48C", False)
    assert (r.host, r.port, r.color, r.rate_limit) == ("telnet.reversebeacon.net", 7000, "#4488FF", 10)
    assert c.callsign == "" and c.login == ""


def test_feed_round_trip_and_login_with_ssid():
    f = sources.load_feed(CLUSTER)
    f.host, f.port, f.callsign, f.ssid = "cluster.example.net", 7373, "n0call", 2
    f.auto_connect, f.hide_unverified = True, True
    f.startup_commands = "set/skimmer\n\n  sh/dx 5  \n"
    f.remember("cluster.example.net", 7373)
    f.remember("other.example.net", 7300)
    f.remember("CLUSTER.example.net", 7373)
    sources.save_feed(f)
    g = sources.load_feed(CLUSTER)
    assert (g.host, g.port, g.ssid, g.auto_connect, g.hide_unverified) == ("cluster.example.net", 7373, 2, True, True)
    assert g.login == "N0CALL-2"
    assert g.commands() == ["set/skimmer", "sh/dx 5"]
    assert g.history == ["CLUSTER.example.net:7373", "other.example.net:7300"]
    g.ssid = 0
    assert g.login == "N0CALL"
    assert sources.load_feed(RBN).callsign == ""  # the feeds are separate


def test_the_server_lists_start_with_aethersdrs_defaults():
    for feed in (CLUSTER, RBN):
        first = sources.SERVERS[feed][0]
        d = sources.default_feed(feed)
        assert (first.host, first.port) == (d.host, d.port)
        assert "AetherSDR's default" in first.note
        addresses = [s.address for s in sources.SERVERS[feed]]
        assert len(addresses) == len(set(addresses))
    rbn = sources.SERVERS[RBN]
    assert [(s.host, s.port) for s in rbn[:2]] == [(sources.RBN_HOST, 7000), (sources.RBN_HOST, 7001)]
    carriers = [s for s in sources.SERVERS[CLUSTER] if s.rbn]
    assert list(rbn[2:]) == carriers and len(carriers) == 14
    assert all("carries RBN" in s.label for s in carriers)
    assert not sources.SERVERS[CLUSTER][0].rbn  # NC7J is on neither list


def test_a_skimmer_spots_as_call_hash():
    assert sources.is_skimmer("K1TTT-#") and sources.is_skimmer(" KM3T-# ")
    assert not sources.is_skimmer("W3LPL") and not sources.is_skimmer("N0CALL-2")


@pytest.mark.parametrize("typed, expected", [
    ("cluster.example.net", ("cluster.example.net", 7300)),
    ("  cluster.example.net:7373 ", ("cluster.example.net", 7373)),
    ("192.0.2.7:23", ("192.0.2.7", 23)),
    ("", None),
    (":7300", None),
    ("cluster.example.net:", None),
    ("cluster.example.net:telnet", None),
    ("cluster.example.net:70000", None),
    ("2001:db8::1", None),
])
def test_a_typed_server_is_host_or_host_and_port(typed, expected):
    assert sources.parse_address(typed, 7300) == expected


def test_hand_edited_nonsense_falls_back_to_defaults():
    s = sources.settings.store()
    s.setValue("cluster/port", "70000")
    s.setValue("rbn/rate_limit", "lots")
    assert sources.load_feed(CLUSTER).port == 7300
    assert sources.load_feed(RBN).rate_limit == 10


def test_filter_round_trip():
    f = sources.load_filter()
    assert f.shows(CLUSTER, "20m") and f.shows(RBN, "Other") and f.refine
    f.show_rbn = False
    f.hidden_bands = {"40m", "6m"}
    f.max_age_min = 15
    sources.save_filter(f)
    g = sources.load_filter()
    assert not g.shows(RBN, "20m") and g.shows(CLUSTER, "20m")
    assert not g.shows(CLUSTER, "40m") and g.max_age_min == 15


@pytest.mark.parametrize("khz, band", [
    (1840, "160m"), (3525.5, "80m"), (7074, "40m"), (14025, "20m"), (18100, "17m"),
    (28074, "10m"), (50313, "6m"), (144174, "2m"), (472, "Other"), (14400, "Other"),
])
def test_bands(khz, band):
    assert band_of(khz) == band


# ── AetherSDR's settings ──

AETHER = {
    "DxClusterHost": "cluster.example.net",
    "DxClusterPort": "7373",
    "DxClusterCallsign": "n0call",
    "DxClusterStartupCommands": "set/skimmer",
    "DxClusterSpotColor": "#112233",
    "RbnPort": "7001",
    "RbnRateLimit": "25",
    "GoCluster": '{"hideUnverified":{"cluster":true,"rbn":false}}',
    "SomethingElse": "not read",
}


def _make_db(folder, values, wal=False):
    conn = sqlite3.connect(folder / "AetherSDR.db")
    if wal:
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;")
    conn.executemany("INSERT INTO app_settings VALUES (?, ?)", list(values.items()))
    conn.commit()
    return conn


def _snapshot(folder):
    return {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in folder.iterdir()}


def test_reads_aethersdr_database_without_touching_its_folder(tmp_path):
    conn = _make_db(tmp_path, AETHER, wal=True)  # left open, as when AetherSDR is running
    before = _snapshot(tmp_path)
    values = sources.read_aethersdr(tmp_path)
    assert _snapshot(tmp_path) == before
    conn.close()
    assert "SomethingElse" not in values
    assert values["DxClusterHost"] == "cluster.example.net"

    c, r = sources.default_feed(CLUSTER), sources.default_feed(RBN)
    assert sources.apply_aethersdr(values, c) == ["server", "port", "callsign", "startup commands",
                                                    "colour", "hide unverified"]
    assert (c.host, c.port, c.callsign, c.color, c.hide_unverified) == (
        "cluster.example.net", 7373, "N0CALL", "#112233", True)
    assert not c.auto_connect  # never copied
    copied = sources.apply_aethersdr(values, r)
    assert "callsign" in copied and r.callsign == "N0CALL"  # the cluster call, as AetherSDR's RBN tab does
    assert (r.host, r.port, r.rate_limit, r.hide_unverified) == ("telnet.reversebeacon.net", 7001, 25, False)


def test_reads_the_older_xml_file(tmp_path):
    (tmp_path / "AetherSDR.settings").write_text(
        "<Settings><DxClusterHost>xml.example.net</DxClusterHost><RbnCallsign>N0CALL</RbnCallsign>"
        "<AutoConnect>True</AutoConnect></Settings>")
    assert sources.read_aethersdr(tmp_path) == {"DxClusterHost": "xml.example.net", "RbnCallsign": "N0CALL"}


def test_nothing_there_or_unreadable(tmp_path):
    assert sources.read_aethersdr(tmp_path) == {}
    (tmp_path / "AetherSDR.db").write_bytes(b"not a database")
    (tmp_path / "AetherSDR.settings").write_text("<Wrong/>")
    assert sources.read_aethersdr(tmp_path) == {}


def test_settings_dir_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AETHER_SETTINGS_DIR", os.fspath(tmp_path))
    assert sources.aethersdr_dir() == tmp_path
    _make_db(tmp_path, {"RbnHost": "rbn.example.net"}).close()
    assert sources.read_aethersdr() == {"RbnHost": "rbn.example.net"}
