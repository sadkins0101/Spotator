# SPDX-License-Identifier: GPL-3.0-or-later
"""Sweeping each clicked spot, through the whole window: a spot click turns to its reported heading,
reads the signal there, then sweeps around it, on the ARCO-like simulator and a sped-up clock."""

import asyncio
import random
import threading

import pytest
from conftest import wait_until
from PySide6.QtCore import QTimer
from sim import Gs232aSimulator, SimConfig
from sweep_rig import ARCO, ScaledClock
from test_app import RECORDS, record, window_factory  # noqa: F401 (fixture)

from spotator import geo, settings, sweep
from spotator.tci import SpotClick

SCALE = 14
REPORTED = 275
TRUE_BEST = 258
NOISE_FLOOR = -105.0


def level(heading: float) -> float:
    """A beam 30° wide at -3 dB, best at TRUE_BEST: an installation a little off the great circle."""
    d = sweep.circular_distance(heading, TRUE_BEST)
    return -70 - min(25.0, 3 * (d / 15) ** 2)


@pytest.fixture
def sweeping(window_factory, monkeypatch):  # noqa: F811
    """make(azimuth, mech_start) → (window, sim): a window whose rotator, sweeper and meter run on one
    sped-up clock, with "Sweep each clicked spot" on."""
    lat, lon = geo.destination(*geo.grid_to_latlon("FN31pr"), REPORTED, 3800)
    monkeypatch.setitem(RECORDS, "W6CALL", record("W6CALL", round(lat, 4), round(lon, 4)))
    made = []

    def make(azimuth: float = 210.0, mech_start: float | None = None, gaps: tuple[float, float] | None = None,
             deep: bool = False):
        """gaps: (on, off) sim seconds, a signal that comes and goes like CW: the noise floor while off."""
        clock = ScaledClock(SCALE)
        loop = asyncio.new_event_loop()
        sim = Gs232aSimulator(SimConfig(**dict(ARCO, azimuth=azimuth, mech_start=mech_start)), clock=clock)
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        asyncio.run_coroutine_threadsafe(sim.start(), loop).result(5)
        settings.store().setValue("sweep/on_click", True)
        settings.store().setValue("sweep/deep", deep)
        w = window_factory()  # no rotator yet: its clock is set first
        link = w.rotator
        link._mono = clock
        link.POLL_IDLE_MS, link.POLL_TURNING_MS, link.POLL_SWEEP_MS = (max(5, int(ms / SCALE)) for ms in (1000, 500, 250))
        w.sweeper.clock = clock
        w.sweeper.TICK_MS = max(5, int(100 / SCALE))
        w.sweeper._still_since = clock()
        rng = random.Random(3)

        def read() -> None:
            now = clock()
            on = gaps is None or now % sum(gaps) < gaps[0]
            dbm = level(sim.rotator.heading()) if on else NOISE_FLOOR
            w.sweeper.meter(0, dbm + rng.uniform(-0.3, 0.3), now)

        meter = QTimer(w)
        meter.timeout.connect(read)
        meter.start(max(5, int(200 / SCALE)))
        w.sweeper.active_slice(0, "A")
        link.connect_to("127.0.0.1", sim.lan_port)
        assert wait_until(lambda: link.connected and link.heading == round(azimuth) % 360, 4000)
        assert wait_until(lambda: w.sweeper.meters.heard(clock()) == [0], 2000)
        w.statuses = []
        w.sweeper.statusChanged.connect(w.statuses.append)
        made.append((loop, thread, sim))
        return w, sim

    yield make
    for loop, thread, sim in made:
        asyncio.run_coroutine_threadsafe(sim.stop(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)


def turns(sim):
    return [c for c in sim.commands() if c != "C"]


def test_a_clicked_spot_is_turned_to_then_swept_around(sweeping):
    """Like WC6H: the antenna at 210°, a spot reported at 275°, the installation best at 258°."""
    w, sim = sweeping(azimuth=210, mech_start=210)
    w._on_spot_click(SpotClick("W6CALL", 14_025_000))
    assert wait_until(lambda: w.sweeper.running, 3000), w.turn_note.text()
    assert w.heading_box.text() == "275"
    assert w.turn_note.text().startswith("Sweeping around 275° for W6CALL")
    assert w._sweep_window is not None and w._sweep_window.isVisible()
    assert wait_until(lambda: not w.sweeper.running, int(200 / SCALE * 1000)), w.statuses
    # The plain turn to 275° first (the ARCO goes round the long way, past north), then 230°-320° both ways.
    assert turns(sim) == ["M275", "M230", "M320", "M230"]
    assert "Turning to the reported heading 275° (W6CALL)…" in w.statuses
    assert "At the reported heading 275° (W6CALL): reading the signal there…" in w.statuses
    assert w.sweeper.reference_dbm == pytest.approx(level(275), abs=1.5)
    status = w.sweeper.status
    assert status.startswith("Done. Best heading 2"), w.statuses
    res = w.sweeper.result
    assert sweep.circular_distance(res.best, TRUE_BEST) <= 3, res.best
    assert f"Best {res.best:03d}°, {REPORTED - res.best}° anticlockwise of the reported 275° (W6CALL)" in status
    assert " dB stronger than at 275°." in status
    assert "S" not in sim.commands()
    assert w.rotator.heading == 230  # it stays where the sweep ended; Turn to Best is the user's
    assert w._sweep_window.best_button.isEnabled()


def test_already_pointed_there_skips_the_turn(sweeping):
    w, sim = sweeping(azimuth=REPORTED)
    w._on_spot_click(SpotClick("W6CALL", 14_025_000))
    assert wait_until(lambda: "reading the signal there" in w.sweeper.status, 3000), w.statuses
    assert "Already at the reported heading 275° (W6CALL)…" in w.statuses
    assert turns(sim) == []  # read where it stands
    assert wait_until(lambda: turns(sim) == ["M230"], int(10 / SCALE * 1000) + 1000), turns(sim)
    w.sweeper.abort("test over")


def test_the_latest_click_wins(sweeping):
    w, sim = sweeping(azimuth=210, mech_start=210)
    w._on_spot_click(SpotClick("W6CALL", 14_025_000))
    assert wait_until(lambda: w.sweeper.running and w.rotator.heading not in (None, 210), 3000)
    w._on_spot_click(SpotClick("G0CALL", 14_074_000))  # heading 052°
    assert wait_until(lambda: "M052" in sim.commands(), 3000)
    assert w.sweeper.running and w.sweeper.plan.reference == 52 and w.sweeper.plan.reference_name == "G0CALL"
    assert "Stopped: a newer spot click, G0CALL, takes over." in w.statuses
    assert "S" not in sim.commands()  # the new turn takes over; no stop in between
    assert turns(sim) == ["M275", "M052"]
    w.sweeper.abort("test over")


def test_a_clicked_spot_with_no_heading_never_moves(sweeping):
    w, sim = sweeping(azimuth=210, mech_start=210)
    w._on_spot_click(SpotClick("ZS6CALL", 14_025_000))  # placed by country only: no heading
    assert wait_until(lambda: w.turn_note.text().startswith("Not swept: no heading for ZS6CALL"), 3000)
    wait_until(lambda: False, 300)
    assert not w.sweeper.running and turns(sim) == []


def test_with_the_box_off_a_click_turns_as_before(sweeping):
    w, sim = sweeping(azimuth=210, mech_start=210)
    settings.store().setValue("sweep/on_click", False)
    w.auto_turn.setChecked(True)
    w._on_spot_click(SpotClick("W6CALL", 14_025_000))
    assert wait_until(lambda: "M275" in sim.commands(), 3000)
    wait_until(lambda: False, 300)
    assert not w.sweeper.running and turns(sim) == ["M275"]


def test_a_deep_sweep_widens_from_the_reported_heading_and_isnt_fooled_by_gaps(sweeping):
    """A CW-like signal, on for a second and off for a second: the deep sweep crosses the middle most often
    and takes each heading's level while the signal was there."""
    w, sim = sweeping(azimuth=210, mech_start=-150, gaps=(1.0, 1.0), deep=True)
    assert w._sweeps_clicks()
    w._on_spot_click(SpotClick("W6CALL", 14_025_000))
    assert wait_until(lambda: w.sweeper.running, 3000), w.turn_note.text()
    assert w.sweeper.plan.deep and w.sweeper.plan.rounds == (15, 30, 45)
    assert wait_until(lambda: not w.sweeper.running, int(260 / SCALE * 1000)), w.statuses
    assert turns(sim) == ["M275", "M260", "M290", "M260", "M245", "M305", "M245", "M230", "M320", "M230"]
    assert "±15° (1 of 3): sweeping clockwise to 290°…" in w.statuses
    assert "Widening to ±45° (3 of 3): moving to 230°…" in w.statuses
    assert w.sweeper.reference_dbm == pytest.approx(level(REPORTED), abs=1.5)  # heard there, gaps left out
    res = w.sweeper.result
    assert w.sweeper.status.startswith("Done. Best heading 2"), w.statuses
    assert sweep.circular_distance(res.best, TRUE_BEST) <= 4, res.best
    assert res.peak_dbm == pytest.approx(-70, abs=1.5)  # the signal's level, not dragged down by the gaps
    assert "S" not in sim.commands()
