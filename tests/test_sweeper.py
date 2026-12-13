# SPDX-License-Identifier: GPL-3.0-or-later
"""Beam sweeps end to end: the real link, listener and sweeper against the ARCO-like simulator and a fake AetherSDR."""

import re

from conftest import wait_until
from sweep_rig import Rig

from spotator import sweep
from spotator.rotator_link import RotatorLink
from spotator.sweeper import Sweeper


def only_c_m_s(commands: list[str]) -> bool:
    return all(c == "C" or c == "S" or re.fullmatch(r"M\d{3}", c) for c in commands)


def assert_every_turn_was_less_than_180_ahead(moves: list[tuple[str, int]]) -> None:
    for cmd, heading in moves:
        if cmd.startswith("M"):
            assert 0 < sweep.circular_distance(heading, int(cmd[1:])) < 180 - 20, (cmd, heading)


def test_a_sector_sweep_finds_the_beam_and_stays_put():
    with Rig(scale=10, best=115, azimuth=100) as rig:
        plan = sweep.plan_sector(100, 60)
        status = rig.run(plan, 110)
        res = rig.sweeper.result
        assert status.startswith("Done. Best heading"), rig.statuses
        assert res is not None and res.both_ways and not res.at_edge
        assert sweep.circular_distance(res.best, 115) <= 3, res.best
        assert res.width_deg is not None and 50 <= res.width_deg <= 70  # the pattern's is 60°
        assert len(res.average) >= 20
        assert only_c_m_s(rig.sim.commands())
        assert "S" not in rig.sim.commands()
        assert [c for c in rig.sim.commands() if c != "C"] == ["M040", "M160", "M040"]
        assert_every_turn_was_less_than_180_ahead(rig.sim.moves)
        rig.wait_sim(3)
        assert rig.link.heading == 40  # stays where the sweep ended
        assert not rig.sim.rotator.moving
        assert rig.tci.received == []  # nothing ever sent to AetherSDR


def test_a_beam_near_the_sector_edge_is_flagged():
    with Rig(scale=10, best=130, azimuth=100) as rig:
        status = rig.run(sweep.plan_sector(100, 45), 90)
        res = rig.sweeper.result
        assert sweep.circular_distance(res.best, 130) <= 4, res.best
        assert res.at_edge and res.width_deg is None
        assert "try a wider sweep" in status


def test_a_full_circle_from_the_far_side_of_the_overlap():
    """At 200° on the clockwise side, the rotator has to go round to north first."""
    with Rig(scale=14, best=300, azimuth=200, mech_start=200) as rig:
        plan = sweep.plan_full_circle(200)
        assert plan.passes[0].direction == sweep.ANY_WAY
        status = rig.run(plan, 260)
        res = rig.sweeper.result
        assert status.startswith("Done. Best heading"), rig.statuses
        assert sweep.circular_distance(res.best, 300) <= 3, res.best
        assert res.back_db is not None and 10 <= res.back_db <= 20
        swept = [p for _t, p in rig.sim.rotator.history]
        assert min(swept) <= -178 and max(swept) >= 178  # the whole circle, end stop to end stop
        assert [c for c in rig.sim.commands() if c != "C"] == [
            "M000", "M270", "M180", "M270", "M000", "M090", "M180", "M090", "M000", "M270", "M180"]
        # The first is the any-way move to north (from 200° the ARCO goes the long way, round its stop).
        assert_every_turn_was_less_than_180_ahead(rig.sim.moves[1:])


def test_a_front_panel_turn_mid_sweep_stops_it():
    with Rig(scale=10, best=130, azimuth=100) as rig:
        assert rig.sweeper.start(sweep.plan_sector(100, 40), 0)
        assert wait_until(lambda: "clockwise" in rig.sweeper.status and rig.link.heading > 70, 4000)
        rig.sim.rotator.goto(20)  # someone at the front panel sends it back
        assert wait_until(lambda: not rig.sweeper.running, 2000)
        assert "wrong way" in rig.sweeper.status
        assert rig.sim.commands()[-1] == "S" or wait_until(lambda: "S" in rig.sim.commands(), 1000)


def test_disconnecting_mid_sweep_sends_stop_first():
    with Rig(scale=10, azimuth=100) as rig:
        assert rig.sweeper.start(sweep.plan_sector(100, 30), 0)
        rig.wait_sim(4)
        rig.link.disconnect_from()
        assert not rig.sweeper.running
        assert "connection is closing" in rig.sweeper.status
        assert wait_until(lambda: "S" in rig.sim.commands(), 2000)


def test_spotators_own_stop_and_turn_end_a_sweep():
    with Rig(scale=10, azimuth=100) as rig:
        assert rig.sweeper.start(sweep.plan_sector(100, 30), 0)
        rig.wait_sim(3)
        assert rig.link.stop()  # the main window's Stop, or Esc
        assert not rig.sweeper.running and rig.sweeper.status == "Stopped."
        assert wait_until(lambda: "S" in rig.sim.commands(), 2000)
        assert rig.sim.commands().count("S") == 1
        rig.wait_sim(4)

        assert rig.sweeper.start(sweep.plan_sector(rig.link.heading, 30), 0)
        rig.wait_sim(3)
        assert rig.link.turn_to(10)  # the Turn button
        assert not rig.sweeper.running and "another turn" in rig.sweeper.status
        assert rig.sim.commands().count("S") == 1  # the operator's turn stands


def test_a_quiet_meter_stops_the_sweep():
    with Rig(scale=10, azimuth=100) as rig:
        assert rig.sweeper.start(sweep.plan_sector(100, 30), 0)
        assert wait_until(lambda: "clockwise" in rig.sweeper.status, 4000)
        rig.tci.quiet.set()
        assert wait_until(lambda: not rig.sweeper.running, 2000)
        assert "no S-meter readings" in rig.sweeper.status
        assert wait_until(lambda: "S" in rig.sim.commands(), 1000)


def test_a_rotator_that_never_moves_is_stopped():
    with Rig(scale=10, azimuth=100, speed_deg_s=0.0) as rig:
        assert rig.sweeper.start(sweep.plan_sector(100, 30), 0)
        assert wait_until(lambda: not rig.sweeper.running, 2000)
        assert "No movement 6 s after the turn to 070°" in rig.sweeper.status
        assert wait_until(lambda: "S" in rig.sim.commands(), 1000)


def test_a_sweep_needs_the_rotator_and_a_live_meter():
    link = RotatorLink()
    s = Sweeper(link, clock=lambda: 100.0)
    assert s.why_not(0) == "The rotator isn't connected."
    assert not s.start(sweep.plan_sector(100, 30), 0)
    link.connected = True
    assert s.why_not(0) == "Waiting for the rotator's heading."
    link.heading = 100
    assert "No S-meter readings" in s.why_not(None)
    s.meter(0, -80, 90.0)
    assert s.why_not(0) == "No recent S-meter readings for Receiver 0."
    s.meter(0, -80, 99.5)
    assert s.why_not(0) is None
