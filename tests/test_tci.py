# SPDX-License-Identifier: GPL-3.0-or-later
import threading

from conftest import wait_until
from websockets.sync.server import serve

from spotator.tci import ClickDeduper, SpotClick, TciListener, parse_spot_clicks


def test_both_click_forms():
    assert parse_spot_clicks("clicked_on_spot:k5call,14074000;") == [SpotClick("K5CALL", 14074000)]
    assert parse_spot_clicks("rx_clicked_on_spot:1,0,JA2CALL,7074000;") == [SpotClick("JA2CALL", 7074000, 1)]


def test_several_commands_and_noise():
    msg = "vfo:0,0,14074000;clicked_on_spot:G0CALL,14074000;\nmodulation:0,usb;rx_clicked_on_spot:0,0,G0CALL,14074000;"
    assert [c.call for c in parse_spot_clicks(msg)] == ["G0CALL", "G0CALL"]


def test_malformed_clicks_are_ignored():
    for msg in ("clicked_on_spot:;", "clicked_on_spot:K5CALL;", "clicked_on_spot:K5CALL,abc;",
                "clicked_on_spot:K5CALL,0;", "clicked_on_spot:,14074000;", "rx_clicked_on_spot:x,0,K5CALL,1;",
                "rx_clicked_on_spot:0,K5CALL,1;", "clicked_on_spot", "spot:K5CALL,cw,14074000,0,hi;",
                "clicked_on_spot:K5CALL," + "9" * 600 + ";"):
        assert parse_spot_clicks(msg) == [], msg


def test_deduper_passes_one_click_of_the_pair():
    d = ClickDeduper(window_s=2.0)
    a = SpotClick("K5CALL", 14074000)
    assert d.accept(a, 10.0)
    assert not d.accept(SpotClick("K5CALL", 14074000, 0), 10.01)
    assert d.accept(SpotClick("K5CALL", 7074000), 10.02)  # another frequency is another click
    assert d.accept(a, 10.03)
    assert d.accept(a, 12.5)  # clicked again later


def test_listener_reports_one_click_and_sends_nothing():
    received: list[str] = []
    sent_all = threading.Event()

    def handler(ws):
        ws.send("protocol:ExpertSDR3,2.0;device:AetherSDR;ready;")
        ws.send("clicked_on_spot:K5CALL,14074000;")
        ws.send("rx_clicked_on_spot:0,0,K5CALL,14074000;")
        ws.send("vfo:0,0,14074000;")
        sent_all.set()
        try:
            while True:
                received.append(ws.recv(timeout=5))
        except Exception:
            pass

    with serve(handler, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        listener = TciListener()
        clicks: list[SpotClick] = []
        states: list[bool] = []
        listener.spotClicked.connect(clicks.append)
        listener.connectedChanged.connect(states.append)
        listener.start(f"ws://127.0.0.1:{port}")
        try:
            assert wait_until(lambda: len(clicks) >= 1 and sent_all.is_set(), 5000)
            wait_until(lambda: False, 300)
            assert clicks == [SpotClick("K5CALL", 14074000)]
            assert states[0] is True
            assert received == []
        finally:
            listener.stop()
            server.shutdown()


def test_listener_reports_a_missing_server():
    listener = TciListener()
    statuses: list[str] = []
    listener.statusChanged.connect(statuses.append)
    listener.start("ws://127.0.0.1:9")
    try:
        assert wait_until(lambda: any("No TCI server" in s for s in statuses), 6000)
        assert any("Is TCI on in AetherSDR?" in s for s in statuses)
    finally:
        listener.stop()


def test_unicode_digits_are_not_a_frequency():
    """str.isdigit() passes "²", which int() refuses: one such click must not end the connection."""
    assert parse_spot_clicks("clicked_on_spot:W1CALL,14074000²;clicked_on_spot:K2CALL,7074000;") == [
        SpotClick("K2CALL", 7074000)]
    assert parse_spot_clicks("rx_clicked_on_spot:¹,0,W1CALL,14074000;") == []
