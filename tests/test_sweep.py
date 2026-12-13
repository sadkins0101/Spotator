# SPDX-License-Identifier: GPL-3.0-or-later
import random

import pytest

from spotator import sweep
from spotator.sweep import (
    ACW,
    ANY_WAY,
    CW,
    Arrived,
    Failed,
    Pass,
    PassData,
    PassWatch,
    Send,
    SliceMeters,
    Track,
    analyze,
    chain,
    circular_distance,
    plan_full_circle,
    plan_sector,
)


# ── planning ──


def test_short_chains_are_one_turn():
    assert chain(100, 150, CW) == (150,)
    assert chain(100, 10, ACW) == (10,)
    assert chain(350, 20, CW) == (20,)  # through north
    assert chain(0, 150, CW) == (150,)


def test_long_chains_are_split_into_steps_of_at_most_90():
    assert chain(180, 180, CW, full=True) == (270, 0, 90, 180)
    assert chain(180, 180, ACW, full=True) == (90, 0, 270, 180)
    assert chain(0, 180, ACW) == (270, 180)
    wps = chain(10, 350, CW)  # 340° clockwise
    assert wps[-1] == 350
    prev = 10
    for wp in wps:
        assert 0 < (wp - prev) % 360 <= 90
        prev = wp


def _ahead_when_sent(start: int, p: Pass) -> list[float]:
    """How far ahead each waypoint is, the way the pass goes, at the moment PassWatch sends it."""
    cum = sweep.cumulative(start, p)
    out = [cum[0]]
    for i in range(1, len(cum)):
        sent_at = cum[i - 1] - sweep.LEAD_DEG
        out.append(cum[i] - max(0.0, sent_at))
    return out


@pytest.mark.parametrize("heading", range(0, 360, 7))
def test_no_turn_is_ever_180_or_more_ahead(heading):
    """The controller picks the way round, so every M must be less than 180° ahead the way we want."""
    plans = [plan_full_circle(heading)] + [plan_sector(heading, w) for w in (10, 45, 90, 120, 170)]
    for plan in plans:
        at = heading
        for p in plan.passes:
            if p.direction != ANY_WAY:
                for ahead in _ahead_when_sent(at, p):
                    assert 0 < ahead < 180 - 20, (plan, p, ahead)
            at = p.end


def test_sector_plan():
    plan = plan_sector(100, 45)
    assert plan.span == (55, 145)
    assert [(p.direction, p.waypoints, p.measure) for p in plan.passes] == [
        (ACW, (55,), False), (CW, (145,), True), (ACW, (55,), True)]
    assert plan.describe() == "Sector 055°–145° (±45° around 100°)"
    assert plan_sector(10, 30).span == (340, 40)  # across north
    assert plan_sector(10, 500).span == ((10 - sweep.SECTOR_MAX) % 360, (10 + sweep.SECTOR_MAX) % 360)
    assert plan_sector(10, 1).span == (0, 20)  # clamped to SECTOR_MIN


def test_full_circle_starts_from_the_anticlockwise_end():
    # Plainly on the anticlockwise half: straight there.
    plan = plan_full_circle(300)
    assert [(p.direction, p.waypoints, p.measure) for p in plan.passes] == [
        (ACW, (180,), False),
        (CW, (270, 0, 90, 180), True),
        (ACW, (90, 0, 270, 180), True)]
    assert plan.span is None and plan.full_circle
    assert plan_full_circle(0).passes[0].waypoints == (270, 180)
    # Clockwise half or the overlap: to north first, by whichever way the controller picks.
    for heading in (90, 150, 200, 224):
        first = plan_full_circle(heading).passes[0]
        assert (first.direction, first.waypoints, first.measure) == (ANY_WAY, (0,), False), heading
    # Already at north: no needless 1° move (the ARCO might ignore it and look stuck).
    assert plan_full_circle(1).passes[0].direction == ACW
    assert plan_full_circle(359).passes[0].direction == ACW


def test_estimates_follow_the_measured_turn_times():
    assert 40 < plan_sector(100, 45).estimate_s() < 60
    assert 100 < plan_full_circle(300).estimate_s() < 140


# ── watching a pass ──


def drive(watch: PassWatch, readings, until: float, step: float = 0.1):
    """Feed (time, heading) readings and check() every step; returns the actions with their times."""
    actions = []
    readings = list(readings)
    t = 0.0
    while t <= until:
        while readings and readings[0][0] <= t:
            rt, az = readings.pop(0)
            watch.heading(az, rt)
        a = watch.check(t)
        if a is not None:
            actions.append((round(t, 1), a))
            if isinstance(a, Send):
                watch.sent(t)
            if isinstance(a, Arrived | Failed):
                break
        t = round(t + step, 6)
    return actions


def ramp(start: float, direction: int, length: float, t0: float = 1.5, speed: float = 10.0, poll: float = 0.5):
    """Readings for a steady turn: start delay t0, then `speed` °/s, polled every `poll` s, then rest."""
    out, t = [], 0.0
    while t < t0 + length / speed + 8:
        moved = min(length, max(0.0, (t - t0) * speed))
        out.append((t, int(round(start + direction * moved)) % 360))
        t = round(t + poll, 6)
    return out


def test_a_full_circle_pass_sends_each_waypoint_ahead_of_time_and_arrives():
    p = Pass(CW, (270, 0, 90, 180), True, "")
    w = PassWatch(p, 180, 0.0)
    actions = drive(w, ramp(180, CW, 360), 60)
    sends = [a.heading for _, a in actions if isinstance(a, Send)]
    assert sends == [0, 90, 180]
    t_end, last = actions[-1]
    assert isinstance(last, Arrived) and last.heading == 180
    assert t_end >= 1.5 + 36 + sweep.REST_S


def test_wrong_way_fails():
    """An end stop makes the ARCO go the long way: the heading moves against the pass."""
    p = Pass(CW, (270,), True, "")
    w = PassWatch(p, 180, 0.0)
    actions = drive(w, ramp(180, ACW, 200), 30)
    assert isinstance(actions[-1][1], Failed)
    assert "wrong way" in actions[-1][1].text
    assert actions[-1][0] < 3.0  # caught within a degree or few


def test_a_last_degree_creeping_in_after_the_turnaround_is_not_wrong():
    p = Pass(ACW, (100,), True, "")
    w = PassWatch(p, 150, 0.0)
    readings = [(0.5, 151), (1.0, 151)] + [(t, a) for t, a in ramp(151, ACW, 51, t0=1.5) if t >= 1.5]
    actions = drive(w, readings, 30)
    assert isinstance(actions[-1][1], Arrived), actions


def test_past_the_end_fails():
    p = Pass(CW, (120,), True, "")
    w = PassWatch(p, 100, 0.0)
    actions = drive(w, ramp(100, CW, 60), 30)
    assert isinstance(actions[-1][1], Failed) and "past 120°" in actions[-1][1].text


def test_no_motion_and_stopping_short_fail():
    p = Pass(CW, (150,), True, "")
    w = PassWatch(p, 100, 0.0)
    actions = drive(w, [(t / 2, 100) for t in range(40)], 20)
    assert actions[-1][0] == pytest.approx(sweep.NO_MOTION_S, abs=0.11)
    assert "No movement" in actions[-1][1].text

    w = PassWatch(p, 100, 0.0)
    readings = [(t, a) for t, a in ramp(100, CW, 20)]  # stops at 120, short of 150
    actions = drive(w, readings, 30)
    assert "stopped at 120°, short of 150°" in actions[-1][1].text


def test_any_way_pass_only_cares_where_it_ends():
    p = Pass(ANY_WAY, (0,), False, "")
    w = PassWatch(p, 200, 0.0)
    actions = drive(w, ramp(200, ACW, 200), 40)  # the long way round
    assert isinstance(actions[-1][1], Arrived) and actions[-1][1].heading == 0


# ── readings ──


def test_track_interpolates_through_north_and_not_across_long_gaps():
    tr = Track([(0.0, 350), (1.0, 0), (2.0, 10), (6.0, 20)])
    assert tr.at(0.5) == pytest.approx(355)
    assert tr.at(1.5) == pytest.approx(5)
    assert tr.at(4.0) is None  # 4 s between polls
    assert tr.at(-1) is None and tr.at(7) is None
    assert tr.at(2.0) == pytest.approx(10)
    assert Track([(1.0, 0), (0.0, 350)]).at(0.5) == pytest.approx(355)  # out-of-order input


def pattern(heading: float, best: float) -> float:
    d = circular_distance(heading, best)
    main = -3 * (d / 30) ** 2 if d <= 60 else -40
    back = -15 - 3 * ((180 - d) / 30) ** 2 if d >= 120 else -40
    return -70 + max(main, back, -28)


def sweep_points(lo: float, length: float, direction: int, best: float, lag_deg: float, noise: float, rng):
    """(heading, dBm) as placed: the meter lags, so the placed heading runs lag_deg ahead of the true one."""
    pts = []
    for i in range(int(length / 2) + 1):
        true = (lo + direction * i * 2) % 360
        placed = (true + direction * lag_deg) % 360
        pts.append((placed, pattern(true, best) + rng.uniform(-noise, noise)))
    return pts


def test_two_way_average_cancels_the_lag():
    rng = random.Random(7)
    best = 123
    cw = sweep_points(60, 140, CW, best, 6, 1.0, rng)
    acw = sweep_points(200, 140, ACW, best, 6, 1.0, rng)
    one_way = analyze(cw, [], (60, 200))
    assert circular_distance(one_way.best, best) >= 4  # one way alone is off by the lag
    res = analyze(cw, acw, (60, 200))
    assert circular_distance(res.best, best) <= 2
    assert res.both_ways and not res.at_edge
    assert res.peak_dbm == pytest.approx(-70, abs=1.5)
    assert res.readings == len(cw) + len(acw)


def test_full_circle_reports_the_far_side_and_wraps_through_north():
    rng = random.Random(3)
    best = 356
    cw = sweep_points(180, 360, CW, best, 4, 0.5, rng)
    acw = sweep_points(180, 360, ACW, best, 4, 0.5, rng)
    res = analyze(cw, acw, None)
    assert circular_distance(res.best, best) <= 2
    assert res.back_db == pytest.approx(15, abs=2.5)
    assert len(res.average) == 72


def test_a_peak_at_the_sector_edge_is_flagged():
    rng = random.Random(1)
    cw = sweep_points(100, 60, CW, 170, 0, 0.2, rng)
    acw = sweep_points(160, 60, ACW, 170, 0, 0.2, rng)
    res = analyze(cw, acw, (100, 160))
    assert res.at_edge


def test_no_readings_no_best():
    res = analyze([], [], (0, 90))
    assert res.best is None and res.peak_dbm is None and not res.both_ways


def test_place_drops_readings_outside_the_polls():
    d = PassData(CW, headings=[(1.0, 100), (2.0, 110)], meter=[(0.5, -80), (1.5, -70), (2.5, -60)])
    assert sweep.place(d) == [(pytest.approx(105), -70)]


# ── slices ──


def test_slice_meters_labels_and_freshness():
    m = SliceMeters()
    m.meter(0, -73, 10.0)
    m.meter(1, -100, 10.0)
    assert m.heard(11.0) == [0, 1]
    assert m.label(0) == "Receiver 0"
    m.active(1, "B")
    assert m.label(1) == "Slice B (focused in AetherSDR)"
    assert m.fresh(0, 11.9) and not m.fresh(0, 12.1)
    assert m.heard(25.0) == []
    m.active(0, "B")  # relabeled: B is now trx 0
    assert m.letters == {0: "B"}
