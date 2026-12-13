# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import threading

import pytest
from sim import Gs232aSimulator, SimConfig
from conftest import wait_until

from spotator.rotator_link import (
    STOP_BYTES,
    RotatorLink,
    Frame,
    ReplySplitter,
    TurnWatch,
    circular_distance,
    read_frame,
    turn_bytes,
)


def test_splitter_handles_crlf_bare_cr_and_split_reads():
    s = ReplySplitter()
    assert s.feed(b"+0093\r\n+00") == [b"+0093"]
    assert s.feed(b"94\r\n\r") == [b"+0094", b""]  # the M/S ack is a bare CR
    assert s.feed(b"+0095\r\n") == [b"+0095"]
    assert s.feed(b"x" * 100) == []  # no CR: dropped, not grown forever
    assert s.feed(b"\r") == [b""]


def test_frames_are_read_by_content():
    assert read_frame(b"+0093") == Frame("heading", azimuth=93)
    assert read_frame(b"+0093+0000") == Frame("heading", azimuth=93)
    assert read_frame(b"") == Frame("ack")
    assert read_frame(b"?>").kind == "error"
    assert read_frame(b"microHAM ARCO - for Help read manual").kind == "other"


def test_only_0_to_359_is_ever_sent():
    assert turn_bytes(0) == b"M000\r"
    assert turn_bytes(245) == b"M245\r"
    assert turn_bytes(359) == b"M359\r"
    for bad in (-1, 360, 450, True, 12.0):
        with pytest.raises(ValueError):
            turn_bytes(bad)  # type: ignore[arg-type]
    assert STOP_BYTES == b"S\r"


def test_circular_distance():
    assert circular_distance(359, 1) == 2
    assert circular_distance(0, 180) == 180
    assert circular_distance(90, 80) == 10


def feed(watch, samples):
    """samples: [(ms, heading)]; returns the first verdict and when."""
    for ms, az in samples:
        watch.heading(az, ms)
        v = watch.verdict(ms)
        if v:
            return ms, v
    return None


def test_arrival_waits_out_the_last_degree_creep():
    # Modelled on a real ARCO turn, M053 from 0: it read 53 at 11.0 s, crept to 54 at 13.03 s, then stayed still.
    w = TurnWatch()
    w.start(53, 0, 0)
    samples = [(2000, 1)] + [(2000 + i * 500, min(53, 1 + i * 3)) for i in range(1, 19)]
    samples += [(t, 53) for t in range(11500, 13030, 500)] + [(13030, 54)]
    samples += [(t, 54) for t in range(13500, 17000, 500)]
    ms, (kind, text) = feed(w, samples)
    assert kind == "arrived" and text == "Arrived at 54°"
    assert ms >= 16030


def test_stopped_short_and_never_started():
    w = TurnWatch()
    w.start(100, 292, 0)
    samples = [(t, 292) for t in range(0, 2000, 500)]
    samples += [(2000 + i * 500, (292 + i * 4) % 360) for i in range(1, 34)]  # to 92
    samples += [(t, 93) for t in range(19000, 23000, 500)]
    ms, (kind, text) = feed(w, samples)
    assert kind == "short" and "Stopped at 93°, short of 100°" in text

    w = TurnWatch()
    w.start(100, 50, 0)
    ms, (kind, _) = feed(w, [(t, 50) for t in range(0, 9000, 500)])
    assert kind == "stuck" and ms == 8000


def test_arrives_through_north():
    w = TurnWatch()
    w.start(2, 340, 0)
    samples = [(t, 340) for t in (0, 500, 1000, 1500)]
    samples += [(2000 + i * 500, (340 + i * 3) % 360) for i in range(1, 8)]  # 343 .. 1
    samples += [(t, 1) for t in range(6000, 10000, 500)]
    _, (kind, text) = feed(w, samples)
    assert kind == "arrived" and text == "Arrived at 1°"


class SimThread:
    def __init__(self, **config):
        self.loop = asyncio.new_event_loop()
        self.sim = Gs232aSimulator(SimConfig(**config))
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        asyncio.run_coroutine_threadsafe(self.sim.start(), self.loop).result(5)
        return self.sim

    def __exit__(self, *exc):
        asyncio.run_coroutine_threadsafe(self.sim.stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


ARCO_LIKE = dict(reply_terminator=b"\r\n", move_ack=True, speed_deg_s=60.0, azimuth=100.0, start_delay_s=0.2)


def test_link_reads_turns_and_stops_against_the_simulator():
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink(watch=TurnWatch(rest_ms=800))
        motions: list[str] = []
        link.motionChanged.connect(motions.append)
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected and link.heading == 100, 4000)
            assert link.turn_to(130)
            assert wait_until(lambda: "Arrived at 130°" in motions, 6000), motions
            assert link.heading == 130
            assert link.stop()
            wait_until(lambda: "S" in sim.commands(), 2000)
            assert set(sim.commands()) <= {"C", "M130", "S"}
            assert sim.commands().count("M130") == 1
        finally:
            link.disconnect_from()


def test_a_turn_offset_is_added_to_every_turn_and_taken_off_every_heading():
    """The rotator is best at 258° for a station reported at 275°: with a -17° offset, Spotator's 275°
    is the rotator's 258°."""
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink(watch=TurnWatch(rest_ms=800))
        motions: list[str] = []
        headings: list[int] = []
        offsets: list[int] = []
        link.motionChanged.connect(motions.append)
        link.headingChanged.connect(headings.append)
        link.offsetChanged.connect(offsets.append)
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected and link.heading == 100, 4000)
            link.set_offset(-17)
            assert offsets == [-17] and link.heading == 117 and link.raw_heading == 100  # at once
            assert headings[-1] == 117
            assert link.raw(275) == 258 and link.raw(5) == 348
            assert link.turn_to(275)
            assert wait_until(lambda: "Arrived at 275°" in motions, 8000), motions
            assert link.heading == 275 and link.raw_heading == 258
            assert "M258" in sim.commands() and "M275" not in sim.commands()
            link.set_offset(-17)  # the same again: nothing changes
            assert offsets == [-17]
            link.set_offset(400)
            assert link.offset == 180  # -180 to 180
            link.set_offset(0)
            assert link.heading == 258
        finally:
            link.disconnect_from()
        assert link.heading is None and link.raw_heading is None


def test_link_refuses_to_turn_when_not_connected():
    link = RotatorLink()
    assert not link.turn_to(100)
    assert not link.stop()


def test_reconnecting_while_connected_stays_connected():
    """A new address in Settings reconnects; the old connection's end must not start a
    retry that later knocks out the new one (that left Stop disabled)."""
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink()
        link.RECONNECT_MS = 200
        statuses: list[str] = []
        link.statusChanged.connect(statuses.append)
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected, 4000)
            link.connect_to("127.0.0.1", sim.lan_port)
            assert wait_until(lambda: link.connected, 4000)
            statuses.clear()
            wait_until(lambda: False, 1000)  # several retry periods
            assert link.connected
            assert not [s for s in statuses if s.startswith(("No ", "Lost "))], statuses
        finally:
            link.disconnect_from()


def test_a_turn_cut_off_by_disconnecting_is_not_judged_on_reconnect():
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink(watch=TurnWatch(rest_ms=800))
        motions: list[str] = []
        headings: list[int] = []
        link.motionChanged.connect(motions.append)
        link.headingChanged.connect(headings.append)
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected and link.heading == 100, 4000)
            assert link.turn_to(160)
            link.disconnect_from()
            assert link.heading is None
            assert any("connection ended during the turn to 160°" in m for m in motions), motions
            wait_until(lambda: False, 1500)  # the controller finishes the turn on its own
            motions.clear()
            headings.clear()
            link.connect_to("127.0.0.1", sim.lan_port)
            assert wait_until(lambda: headings == [160], 4000), headings
            wait_until(lambda: False, 1200)
            assert not [m for m in motions if m.startswith("Stopped")], motions
        finally:
            link.disconnect_from()


def test_every_reply_is_timed_between_its_poll_and_its_arrival():
    import time

    with SimThread(**ARCO_LIKE, late_every=3, late_s=0.4) as sim:
        link = RotatorLink()
        link.POLL_SWEEP_MS = 50
        link.REPLY_TIMEOUT_MS = 100  # a held reply gets a second C queued behind it, as over Wi-Fi
        reads: list[tuple[int, float, float]] = []
        link.headingRead.connect(lambda az, t: reads.append((az, t, time.monotonic())))
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected, 4000)
            link.set_fast_poll(True)
            assert wait_until(lambda: len(reads) >= 12, 6000)
            for _az, read_at, arrived in reads:
                assert read_at <= arrived
            late = [arrived - read_at for _, read_at, arrived in reads]
            assert max(late) >= 0.15  # a held reply is dated back toward its C
            assert sorted(r[1] for r in reads) == [r[1] for r in reads]  # in order
            link.set_fast_poll(False)
        finally:
            link.disconnect_from()


def test_fast_poll_while_idle():
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink()
        reads: list[int] = []
        link.headingRead.connect(lambda az, _t: reads.append(az))
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected, 4000)
            reads.clear()
            wait_until(lambda: False, 1100)
            slow = len(reads)
            link.set_fast_poll(True)
            reads.clear()
            wait_until(lambda: False, 1100)
            assert slow <= 2 and len(reads) >= 4, (slow, len(reads))
        finally:
            link.disconnect_from()


def test_a_stop_sent_on_closing_reaches_the_controller():
    with SimThread(**ARCO_LIKE) as sim:
        link = RotatorLink()
        events: list[str] = []
        link.closing.connect(lambda: (events.append("closing"), link.stop()))
        link.turnSent.connect(lambda az: events.append(f"turn {az}"))
        link.stopSent.connect(lambda: events.append("stop"))
        link.connect_to("127.0.0.1", sim.lan_port)
        try:
            assert wait_until(lambda: link.connected, 4000)
            events.clear()
            assert link.turn_to(150)
            link.disconnect_from()
            assert events == ["turn 150", "closing", "stop"]
            assert wait_until(lambda: "S" in sim.commands(), 2000), sim.commands()
            assert sim.commands().index("S") > sim.commands().index("M150")
        finally:
            link.disconnect_from()
