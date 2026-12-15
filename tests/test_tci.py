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


def test_smeter_and_focus_are_read():
    from spotator.tci import ActiveSlice, Meter, parse_events

    events = parse_events("rx_smeter:0,-73;rx_smeter:1,-101.5;active_slice:1,B;clicked_on_spot:K5CALL,14074000;")
    assert events == [Meter(0, -73.0), Meter(1, -101.5), ActiveSlice(1, "B"), SpotClick("K5CALL", 14074000)]
    # Other TCI servers add the channel: the main receiver only.
    assert parse_events("rx_smeter:0,0,-80;rx_smeter:0,1,-90;") == [Meter(0, -80.0)]
    assert parse_events("active_slice:2;") == [ActiveSlice(2, "")]
    assert parse_spot_clicks("rx_smeter:0,-73;") == []


def test_slice_frequencies_are_read():
    from spotator.tci import ActiveSlice, SliceTuned, parse_events

    # AetherSDR's burst on connecting: VFO A and B of each slice, then which is focused.
    burst = "vfo:0,0,14025000;vfo:0,1,14027000;dds:0,14050000;vfo:1,0,7030000;active_slice:1,B;ready;"
    assert parse_events(burst) == [SliceTuned(0, 14_025_000), SliceTuned(1, 7_030_000), ActiveSlice(1, "B")]
    assert parse_events("vfo:0,0,10368100000;") == [SliceTuned(0, 10_368_100_000)]  # 10 GHz, past 32 bits
    for bad in ("vfo:0,0;", "vfo:0,0,0;", "vfo:0,0,-5;", "vfo:x,0,14025000;", "vfo:0,0,14.025;",
                "vfo:0,0,1402500²;", "vfo:0;", "vfo:;"):
        assert parse_events(bad) == [], bad


def test_malformed_meters_are_ignored():
    from spotator.tci import parse_events

    for bad in ("rx_smeter:0;", "rx_smeter:x,-73;", "rx_smeter:0,abc;", "rx_smeter:0,nan;",
                "rx_smeter:0,inf;", "rx_smeter:0,-250;", "rx_smeter:¹,-73;", "rx_smeter:0,-７３;",
                "active_slice:;", "active_slice:a,B;"):
        assert parse_events(bad) == [], bad
    assert parse_events("active_slice:0,<b>;") == [parse_events("active_slice:0;")[0]]  # odd letter dropped


def test_listener_reports_meters_with_their_arrival_time_and_sends_nothing():
    received: list[str] = []
    sent_all = threading.Event()

    def handler(ws):
        ws.send("protocol:ExpertSDR3,2.0;device:AetherSDR;active_slice:0,A;ready;")
        for v in (-80, -79, -78):
            ws.send(f"rx_smeter:0,{v};rx_smeter:1,-100;")
        sent_all.set()
        try:
            while True:
                received.append(ws.recv(timeout=5))
        except Exception:
            pass

    with serve(handler, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        listener = TciListener(clock=lambda: 1234.5)
        meters: list[tuple[int, float, float]] = []
        focus: list[tuple[int, str]] = []
        listener.meterRead.connect(lambda trx, dbm, t: meters.append((trx, dbm, t)))
        listener.activeSlice.connect(lambda trx, letter: focus.append((trx, letter)))
        listener.start(f"ws://127.0.0.1:{port}")
        try:
            assert wait_until(lambda: len(meters) >= 6, 5000)
            assert [m for m in meters if m[0] == 0] == [(0, -80.0, 1234.5), (0, -79.0, 1234.5), (0, -78.0, 1234.5)]
            assert focus == [(0, "A")]
            wait_until(lambda: False, 200)
            assert received == []
        finally:
            listener.stop()
            server.shutdown()


def test_tune_sends_one_vfo_command_and_nothing_once_disconnected():
    received: list[str] = []

    def handler(ws):
        ws.send("protocol:ExpertSDR3,2.0;device:AetherSDR;ready;")
        try:
            while True:
                received.append(ws.recv(timeout=5))
        except Exception:
            pass

    with serve(handler, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        listener = TciListener()
        states: list[bool] = []
        listener.connectedChanged.connect(states.append)
        assert not listener.tune(0, 14_025_000)  # not connected yet: nothing queued for later
        listener.start(f"ws://127.0.0.1:{port}")
        try:
            assert wait_until(lambda: states == [True], 5000)
            assert listener.tune(1, 14_025_000)
            assert wait_until(lambda: received == ["vfo:1,0,14025000;"], 3000)
            assert not listener.tune(-1, 14_025_000) and not listener.tune(0, 0)
        finally:
            listener.stop()
            server.shutdown()
        assert not listener.tune(0, 7_030_000)
        wait_until(lambda: False, 300)
        assert received == ["vfo:1,0,14025000;"]
