# SPDX-License-Identifier: GPL-3.0-or-later
import random
import re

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
    RangeTracker,
    Send,
    SliceMeters,
    Track,
    analyze,
    chain,
    circular_distance,
    pass_length,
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


def shape(plan):
    return [(p.direction, p.waypoints, p.measure) for p in plan.passes]


def test_a_full_circle_starts_from_the_nearer_end():
    # Plainly on the anticlockwise half: straight to the anticlockwise end.
    plan = plan_full_circle(300)
    assert shape(plan) == [
        (ACW, (180,), False),
        (CW, (270, 0, 90, 180), True),
        (ACW, (90, 0, 270, 180), True)]
    assert plan.span is None and plan.full_circle
    assert plan.passes[1].label == "Sweeping clockwise, a full circle"
    assert plan.passes[2].label == "Sweeping back anticlockwise"
    assert plan_full_circle(0).passes[0].waypoints == (270, 180)  # a tie: the anticlockwise end
    # Plainly on the clockwise half: to the clockwise end, and the first sweep goes anticlockwise.
    assert shape(plan_full_circle(90)) == [
        (CW, (180,), False),
        (ACW, (90, 0, 270, 180), True),
        (CW, (270, 0, 90, 180), True)]
    # In the overlap with nothing to say which side: to north first, by whichever way the controller picks.
    for heading in (150, 200, 224):
        first = plan_full_circle(heading).passes[0]
        assert (first.direction, first.waypoints, first.measure) == (ANY_WAY, (0,), False), heading
    # Known (the tracker saw it get there): from the nearer end, no trip to north.
    assert shape(plan_full_circle(200, candidates=[200]))[0] == (ACW, (180,), False)
    assert shape(plan_full_circle(200, candidates=[200]))[1][0] == ACW
    assert shape(plan_full_circle(200, candidates=[-160]))[1][0] == CW
    # Already at north: no needless 1° move (the ARCO might ignore it and look stuck).
    assert plan_full_circle(1).passes[0].direction == CW
    assert plan_full_circle(359).passes[0].direction == ACW


# ── the rotator's range ──


def test_positions_on_the_range():
    assert sweep.positions(100) == [100]
    assert sweep.positions(200) == [-160, 200]  # the overlap: either side
    assert sweep.positions(130) == [-230, 130]  # just past the nominal stop, allowed for
    assert sweep.positions(130, limit=sweep.RANGE_DEG) == [130]
    assert sweep.heading_at(-160) == 200 and sweep.heading_at(225) == 225


def test_the_tracker_learns_the_side_and_follows_it():
    t = RangeTracker()
    t.update(200)
    assert t.candidates == [-160, 200] and t.known is None
    for h in (190, 160, 130):  # anticlockwise, still in reach of both sides
        t.update(h)
    assert t.known is None
    t.update(120)  # out past the anticlockwise stop's reach: only the clockwise side fits
    assert t.known == 120
    for h in range(125, 360 + 35, 5):  # on round through north, tracked all the way
        t.update(h % 360)
    assert t.known == 30  # 030°, past north

    t = RangeTracker()
    t.update(200)
    for h in range(195, -80, -5):  # the long way round, anticlockwise: only one side has the room
        t.update(h % 360)
    assert t.known == -75

    t.update(255)  # a jump that can't be followed (missed polls): start again from the heading
    assert t.known == -105
    t.reset()
    assert t.candidates == [] and t.candidates_for(200) == [-160, 200]
    t.update(200)
    t.update(150)
    assert t.candidates_for(150) == [-210, 150]
    assert t.candidates_for(40) == [40]  # not the latest heading: what the heading alone allows


# ── planning a sector ──


def test_sector_arcs():
    assert sweep.sector_arcs(55, 90) == (sweep.Arc(55, 90, (55,)),)
    assert sweep.sector_arcs(135, 90) == (sweep.Arc(135, 90, (-225, 135)),)  # just fits either side
    assert sweep.sector_arcs(180, 360) == (sweep.Arc(180, 360, (-180,)),)  # a full circle
    # ±60° around south: wider than the overlap, so two parts, one from each side.
    assert sweep.sector_arcs(120, 120) == (sweep.Arc(120, 105, (120,)), sweep.Arc(135, 105, (-225,)))


def walk(plan, start):
    """Where the rotator goes on its range for this plan, from a start position, as the ARCO would take it.

    Checks every turn is less than 160° ahead when sent; returns every position
    passed and, per direction, the headings measured.
    """
    m, at = start, plan.start_heading
    trail = [m]
    measured = {CW: set(), ACW: set()}
    for p in plan.passes:
        if p.direction == ANY_WAY:
            m = min(sweep.positions(p.end, limit=sweep.RANGE_DEG), key=lambda c: abs(c - m))
        else:
            for ahead in _ahead_when_sent(at, p):
                assert 0 < ahead < 180 - 20, (plan, p, ahead)
            length = pass_length(at, p)
            if p.measure:
                for k in range(int(length) + 1):
                    measured[p.direction].add(round(m + p.direction * k) % 360)
            m += p.direction * length
        trail.append(m)
        at = p.end
    return trail, measured


@pytest.mark.parametrize("centre", range(0, 360, 15))
@pytest.mark.parametrize("half", (10, 45, 60, 90, 170))
def test_every_sector_is_swept_both_ways_without_meeting_a_stop(centre, half):
    for heading in (0, 100, 150, 180, 210, 260):
        for side in sweep.positions(heading, limit=sweep.RANGE_DEG):
            for known in (True, False):
                plan = plan_sector(heading, half, centre=centre, candidates=[side] if known else None)
                trail, measured = walk(plan, side)
                assert all(abs(m) <= sweep.RANGE_DEG for m in trail), (heading, side, known, trail)
                lo = (centre - half) % 360
                wanted = {(lo + k) % 360 for k in range(2 * half + 1)}
                assert wanted <= measured[CW] and wanted <= measured[ACW], (heading, side, known)


def test_the_reported_heading_is_the_middle_wc6h():
    """Antenna at 210°, WC6H reported at 274°: ±45° covers 229°-319°, wherever the antenna starts."""
    plan = plan_sector(210, 45, centre=274, candidates=[210], reference=274, reference_name="WC6H")
    assert plan.span == (229, 319)
    assert plan.describe() == "Sector 229°–319° (±45° around 274°)"
    assert plan.reference == 274 and plan.reference_name == "WC6H"
    # On the clockwise side at 210°, it can't go on clockwise past the stop: round through north instead.
    assert shape(plan) == [
        (ACW, (126, 43, 319), False), (ACW, (229,), True), (CW, (319,), True)]
    # On the anticlockwise side, 229° is just ahead.
    assert shape(plan_sector(210, 45, centre=274, candidates=[-150])) == [
        (CW, (229,), False), (CW, (319,), True), (ACW, (229,), True)]
    # Not knowing which: to 319°, the end only one side reaches, by whichever way the controller picks.
    assert shape(plan_sector(210, 45, centre=274)) == [
        (ANY_WAY, (319,), False), (ACW, (229,), True), (CW, (319,), True)]
    # The estimate counts the move out to the sector.
    assert plan.estimate_s() > plan_sector(274, 45).estimate_s() + 20


def test_turning_to_the_reported_heading_first():
    """Antenna at 210°, a spot reported at 275°: a plain turn there, a reading at rest, then ±45° both ways."""
    plan = plan_sector(210, 45, centre=275, candidates=[210], reference=275, reference_name="WC6H",
                       turn_first=True)
    assert plan.turns_first and plan.span == (230, 320)
    first = plan.passes[0]
    assert (first.direction, first.waypoints, first.measure, first.reference) == (ANY_WAY, (275,), False, True)
    assert first.label == "Turning to the reported heading 275° (WC6H)" and first.settle_s == sweep.SETTLE_S
    # The controller turns there its own way, round to -85: then out to one edge, across, and back.
    assert shape(plan)[1:] == [(ACW, (230,), False), (CW, (320,), True), (ACW, (230,), True)]
    assert plan.describe() == "Turn to the reported 275° (WC6H), then sector 230°–320° (±45° around it)"
    assert plan.estimate_s() > plan_sector(210, 45, centre=275, candidates=[210]).estimate_s() - 60
    # From either side, unknown: the plain turn settles it (275° only reads one way).
    assert shape(plan_sector(210, 45, centre=275, reference=275, turn_first=True))[1:] == shape(plan)[1:]


def test_a_sector_across_the_stops_is_swept_in_two_parts():
    plan = plan_sector(100, 60, centre=180, candidates=[100])
    assert len(plan.arcs) == 2
    assert plan.describe() == "Sector 120°–240° (±60° around 180°), in two parts either side of the end stops"
    assert [p.label for p in plan.passes] == [
        "Moving to the start, 120°",
        "Sweeping clockwise to 225°",
        "Sweeping back anticlockwise to 120°",
        "Moving round to the other side of the end stops, 240°",
        "Sweeping anticlockwise to 135°",
        "Sweeping back clockwise to 240°"]


def test_the_rest_is_planned_again_after_the_long_way_round():
    arcs = sweep.sector_arcs(155, 90)
    # Arrived at 245° (-115) the long way: sweep from here, both ways still to do.
    passes = sweep.plan_work(245, [-115], arcs, [(0, CW), (0, ACW)])
    assert [(p.direction, p.waypoints, p.measure) for p in passes] == [(ACW, (155,), True), (CW, (245,), True)]
    # Only the interrupted way left.
    assert [(p.direction, p.waypoints) for p in sweep.plan_work(155, [-205], arcs, [(0, CW)])] == [(CW, (245,))]
    assert sweep.plan_work(155, [-205], arcs, []) == ()


# ── deep sweep ──


def test_deep_rounds_widen_to_the_whole_sector():
    assert sweep.deep_rounds(45) == (15, 30, 45)
    assert sweep.deep_rounds(10) == (7, 10)  # never narrower than ±5°
    assert sweep.deep_rounds(170) == (57, 113, 170)


def test_a_deep_sweep_turns_to_the_reported_heading_then_widens_from_it():
    kw = dict(centre=275, candidates=[-160], reference=275, reference_name="WC6H", turn_first=True)
    deep = plan_sector(200, 45, deep=True, **kw)
    plain = plan_sector(200, 45, **kw)
    assert deep.deep and deep.rounds == (15, 30, 45) and not plain.deep
    assert deep.span == plain.span == (230, 320)
    assert [(p.direction, p.waypoints, p.measure) for p in deep.passes] == [
        (ANY_WAY, (275,), False),
        (ACW, (260,), False), (CW, (290,), True), (ACW, (260,), True),
        (ACW, (245,), False), (CW, (305,), True), (ACW, (245,), True),
        (ACW, (230,), False), (CW, (320,), True), (ACW, (230,), True)]
    assert [p.label for p in deep.passes[1:5]] == [
        "Moving to the start, 260°",
        "±15° (1 of 3): sweeping clockwise to 290°",
        "±15° (1 of 3): sweeping back anticlockwise to 260°",
        "Widening to ±30° (2 of 3): moving to 245°"]
    assert deep.describe() == ("Turn to the reported 275° (WC6H), then a deep sweep: ±15°, ±30° then ±45° "
                               "around it (230°–320°)")
    assert 1.8 < deep.estimate_s() / plain.estimate_s() < 2.5  # "about twice as long"
    assert deep.gate_db == sweep.GATE_DB and plain.gate_db is None
    assert deep.reference_s == sweep.REFERENCE_DEEP_S and plain.reference_s == sweep.REFERENCE_S
    assert plan_sector(100, 30, deep=True).describe() == "Deep sweep: ±10°, ±20° then ±30° around 100° (070°–130°)"


def test_a_deep_sweep_across_the_stops_finishes_each_round_before_the_next():
    plan = plan_sector(0, 90, centre=180, candidates=[0], deep=True)
    assert [a.round for a in plan.arcs] == [0, 1, 1, 2, 2]  # ±30° fits on one side; ±60° and ±90° don't
    rounds = [plan.arcs[p.arc].round for p in plan.passes if p.measure]
    assert rounds == sorted(rounds) and set(rounds) == {0, 1, 2}
    assert plan.describe().endswith(", in two parts either side of the end stops")


def test_after_the_long_way_round_a_deep_sweep_still_goes_narrowest_first():
    arcs = plan_sector(275, 45, deep=True).arcs
    # Round 2's sweep back and all of round 3 left, at 305° on the anticlockwise side.
    passes = sweep.plan_work(305, [-55], arcs, [(1, ACW), (2, CW), (2, ACW)])
    assert [(p.direction, p.waypoints, p.measure, p.arc) for p in passes] == [
        (ACW, (245,), True, 1), (ACW, (230,), False, None), (CW, (320,), True, 2), (ACW, (230,), True, 2)]


def test_which_passes_may_meet_a_stop():
    p = Pass(CW, (160,), True, "")
    assert not sweep.might_meet_stop([100], 100, p)
    assert sweep.might_meet_stop([-160, 200], 200, Pass(CW, (245,), True, ""))  # +200 can't go on
    assert not sweep.might_meet_stop([-160], 200, Pass(CW, (245,), True, ""))
    assert not sweep.might_meet_stop([0], 0, Pass(ANY_WAY, (200,), False, ""))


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
            if isinstance(a, Arrived | Failed | sweep.Rerouted):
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


def test_wrong_way_with_no_stop_in_the_way_fails():
    """The front panel or another program: the heading moves against the pass."""
    p = Pass(CW, (270,), True, "")
    w = PassWatch(p, 180, 0.0)
    actions = drive(w, ramp(180, ACW, 200), 30)
    assert isinstance(actions[-1][1], Failed)
    assert "wrong way" in actions[-1][1].text and "no end stop in the way" in actions[-1][1].text
    assert actions[-1][0] < 3.0  # caught within a degree or few


def detour_readings(start, way, length, speed=10.0, back_after=None):
    """The long way round: `length` degrees going `way`; optionally turning back after back_after degrees."""
    readings = ramp(start, way, length, speed=speed)
    if back_after is not None:
        t_turn = 1.5 + back_after / speed
        at = (start + way * back_after) % 360
        readings = [(t, a) for t, a in readings if t <= t_turn] + \
                   [(t, a) for t, a in ramp(at, -way, 60, t0=0.5, speed=speed)
                    for t in [t + t_turn] if t > t_turn]
    return readings


def test_the_long_way_round_is_followed_to_the_waypoint():
    """At 155° on the clockwise side, M245 can't go on clockwise past the stop: the ARCO goes 270° the other way."""
    w = PassWatch(Pass(CW, (245,), True, ""), 155, 0.0, detour_ok=True)
    actions = drive(w, ramp(155, ACW, 270), 60)
    kinds = [type(a).__name__ for _, a in actions]
    assert kinds == ["Detour", "Rerouted"], actions
    assert actions[0][1].target == 245 and actions[0][0] < 3.0
    assert actions[1][1].heading == 245 and actions[1][0] >= 1.5 + 27 + sweep.REST_S
    assert w.detouring


@pytest.mark.parametrize("readings, why", [
    (detour_readings(155, ACW, 270, back_after=60), "turned back at"),
    ([(t, a) for t, a in ramp(155, ACW, 100)], "stopped at 055° while going the long way round to 245°"),
    (ramp(155, ACW, 270, speed=3.0), "took over"),
    (ramp(155, ACW, 300), "went past 245°"),
])
def test_a_long_way_round_that_doesnt_behave_like_one_fails(readings, why):
    w = PassWatch(Pass(CW, (245,), True, ""), 155, 0.0, detour_ok=True)
    actions = drive(w, readings, 120)
    assert isinstance(actions[0][1], sweep.Detour)
    assert isinstance(actions[-1][1], Failed) and why in actions[-1][1].text, actions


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


def test_the_best_heading_against_the_reported_one():
    rng = random.Random(4)
    cw = sweep_points(215, 140, CW, 258, 4, 0.5, rng)
    acw = sweep_points(355, 140, ACW, 258, 4, 0.5, rng)
    res = analyze(cw, acw, (215, 355))
    assert circular_distance(res.best, 258) <= 2
    text = sweep.compare(res, 295, "WC6H")
    assert re.fullmatch(r"Best 2[56]\d°, 3\d° anticlockwise of the reported 295° \(WC6H\), "
                        r"[3-5] dB stronger than at 295°\.", text), text
    # A reading at rest at the reported heading counts too, averaged with its bin.
    level_295 = res.peak_dbm - 12
    text = sweep.compare(res, 295, "WC6H", at_reference=level_295)
    assert re.fullmatch(r"Best 2[56]\d°, 3\d° anticlockwise of the reported 295° \(WC6H\), "
                        r"[6-9] dB stronger than at 295°\.", text), text
    assert sweep.compare(res, res.best, "WC6H") == f"That's the reported {res.best:03d}° (WC6H)."
    near = sweep.compare(res, 264)
    assert near.startswith("The reported 264° is as good:") and "within the readings' scatter" in near
    assert sweep.compare(res, 100) == "The reported 100° wasn't swept, so it can't be compared."
    assert sweep.compare(analyze([], [], (0, 90)), 45) is None
    assert sweep.bin_noise(res.average) < 1.0


def test_a_level_leaves_out_the_gaps_when_asked():
    assert sweep.level([-80.0, -110.0, -82.0]) == pytest.approx(-90.667, abs=0.01)
    assert sweep.level([-80.0, -110.0, -82.0], 6) == pytest.approx(-81)
    assert sweep.level([-105.0, -104.0], 6) == pytest.approx(-104.5)  # never heard: the noise floor


def test_a_deep_sweeps_gated_levels_arent_fooled_by_a_signal_that_comes_and_goes():
    """Every pass crosses the beam half in gaps (the noise floor), like CW: the plain mean shrinks the beam
    and the gap to the reported heading; the gated level gets both right."""

    def narrow(heading: float) -> float:  # 30° wide at -3 dB, best at 258°
        return -70 - 3 * (circular_distance(heading, 258) / 15) ** 2

    def keyed(lo: int, length: int, direction: int, phase: int, rng) -> list[tuple[float, float]]:
        pts = []
        for i in range(length // 2 + 1):
            h = (lo + direction * i * 2) % 360
            on = (i + phase) % 8 < 4
            pts.append((h, narrow(h) + rng.uniform(-0.5, 0.5) if on else -105 + rng.uniform(-1, 1)))
        return pts

    rng = random.Random(2)
    cw: list[tuple[float, float]] = []
    acw: list[tuple[float, float]] = []
    for n, half in enumerate((15, 30, 45)):
        cw += keyed(275 - half, 2 * half, CW, 6 * n, rng)
        acw += keyed(275 + half, 2 * half, ACW, 6 * n + 3, rng)
    plain = analyze(cw, acw, (230, 320))
    gated = analyze(cw, acw, (230, 320), gate_db=sweep.GATE_DB)
    assert plain.peak_dbm < -75 and plain.width_deg < 15  # dragged down, and the beam looks narrow
    assert circular_distance(gated.best, 258) <= 2
    assert gated.peak_dbm == pytest.approx(-70, abs=1)
    assert gated.width_deg == pytest.approx(30, abs=3)
    assert "7 dB stronger than at 275°" in sweep.compare(plain, 275, "WC6H")
    text = sweep.compare(gated, 275, "WC6H", gate_db=sweep.GATE_DB)
    assert re.fullmatch(r"Best 25\d°, 1\d° anticlockwise of the reported 275° \(WC6H\), 4 dB stronger "
                        r"than at 275°\.", text), text
    # The reading at rest there, caught in a gap, doesn't pull the reported heading's level down.
    assert sweep.compare(gated, 275, "WC6H", at_reference=-105, gate_db=sweep.GATE_DB) == text


def test_the_change_from_where_the_sweep_started():
    rng = random.Random(4)
    cw = sweep_points(215, 140, CW, 258, 4, 0.5, rng)
    acw = sweep_points(355, 140, ACW, 258, 4, 0.5, rng)
    res = analyze(cw, acw, (215, 355))
    c = sweep.change_from(res, 295)
    assert c.start == 295 and c.best == res.best and c.offset_deg < -30 and not c.same and not c.as_good
    assert c.gain_db == pytest.approx(c.best_dbm - c.start_dbm)
    headline, detail = sweep.describe_change(c, " (reported for WC6H)")
    assert re.fullmatch(r"\+[3-5]\.\d dB at 2[56]\d°", headline), headline
    assert re.fullmatch(r"Against -7\d dBm at the starting heading 295° \(reported for WC6H\); "
                        r"3\d° anticlockwise of it\.", detail), detail
    assert sweep.change_from(res, 100) is None  # not swept, and no reading there
    assert sweep.change_from(res, 100, at_start=-90.0).start_dbm == -90.0
    near = sweep.change_from(res, 264)
    assert near.as_good and describe_detail(near).endswith("That's within the readings' scatter, so 264° is as good.")
    same = sweep.change_from(res, res.best)
    assert same.same and sweep.describe_change(same)[0] == f"{res.best:03d}° is the best"


def describe_detail(c):
    return sweep.describe_change(c)[1]


def record(reported: int, best: int, turn_offset: int = 0, call: str = "W1CALL") -> sweep.Record:
    return sweep.Record(1.0, call, reported, best, 3.0, True, turn_offset)


def test_sweep_records_survive_a_round_trip_and_a_bad_one_is_left_out():
    records = [record(275, 258), record(40, 25, turn_offset=-5)]
    assert sweep.records_from_json(sweep.records_to_json(records)) == records
    assert records[0].rotator_offset == -17 and records[1].rotator_offset == -20
    assert sweep.records_from_json("") == [] and sweep.records_from_json("not json") == []
    assert sweep.records_from_json('[{"when": 1}, 5, {"when": 2, "call": "K1A", "reported": 10, "best": 5, '
                                   '"gain_db": 1, "deep": false}]') == [sweep.Record(2.0, "K1A", 10, 5, 1.0, False)]
    many = [record(i % 360, i % 360) for i in range(sweep.HISTORY_MAX + 5)]
    assert len(sweep.records_from_json(sweep.records_to_json(many))) == sweep.HISTORY_MAX


def test_a_turn_offset_is_suggested_once_most_sweeps_from_several_directions_agree():
    assert sweep.offset_advice([]) is None
    one = sweep.offset_advice([record(275, 258)])
    assert one.suggest is None and one.text == (
        "Turn offset: over 1 sweep so far, the best heading was typically 17° anticlockwise of the reported one. "
        "One is suggested once 5 sweeps from directions at least 60° apart mostly agree.")
    # Five, but all from about the same direction: it could be the path.
    narrow = sweep.offset_advice([record(270 + i, 253 + i) for i in range(5)])
    assert narrow.suggest is None and narrow.span_deg < 60
    # Five from all round, four of them about 17° anticlockwise: suggest -17°.
    spread = [record(275, 258), record(40, 22), record(120, 104), record(200, 182), record(330, 340)]
    advice = sweep.offset_advice(spread)
    assert advice.suggest == -17 and advice.agree == 4 and advice.typical_deg == -17
    assert advice.short == "Turn offset: 5 sweeps agree on -17°."
    assert one.short == "Turn offset: 1 of 5 sweeps, best typically 17° anticlockwise."
    assert narrow.short == "Turn offset: 5 sweeps, all from about one direction."
    assert advice.text == ("Turn offset: over 5 sweeps from directions up to 160° apart, the best heading was "
                           "typically 17° anticlockwise of the reported one, 4 within 10° of that. "
                           "Suggested: -17° in Spotator.")
    assert "adds it to every turn" in advice.detail and "changing it starts the count again" in advice.detail
    assert "If your controller has a heading offset of its own, you could set it there instead" in advice.detail
    # They don't mostly agree: no suggestion.
    scattered = [record(275, 258), record(40, 60), record(120, 104), record(200, 230), record(330, 300)]
    advice = sweep.offset_advice(scattered)
    assert advice.suggest is None and "don't mostly agree, so none is suggested" in advice.text
    assert "the paths" in advice.detail
    small = [record(r.reported, (r.reported + 2) % 360) for r in spread]
    assert sweep.offset_advice(small).text.endswith("That's close enough: none needed.")
    # Clockwise: +20°.
    assert sweep.offset_advice([record(r.reported, (r.reported + 20) % 360) for r in spread]).suggest == 20


def test_with_a_turn_offset_in_use_only_the_sweeps_made_with_it_check_it():
    before = [record(r, (r - 17) % 360) for r in (275, 40, 120, 200, 330)]
    # Just taken: the sweeps that found it don't check it.
    fresh = sweep.offset_advice(before, current=-17)
    assert fresh.sweeps == 0 and fresh.suggest is None
    assert fresh.text == "Checking the -17° turn offset: no sweeps with it yet. Each sweep around a spot checks it."
    # One sweep with it, best at the reported heading: it holds so far.
    one = sweep.offset_advice(before + [record(275, 276, turn_offset=-17)], current=-17)
    assert one.sweeps == 1 and one.suggest is None
    assert one.text == ("Checking the -17° turn offset: over 1 sweep with it so far, the best heading was typically "
                        "1° clockwise of the reported one. It holds so far.")
    # One sweep 8° off: too soon to say.
    off = sweep.offset_advice([record(275, 283, turn_offset=-17)], current=-17)
    assert off.suggest is None and off.text.endswith(
        "A change is suggested once 5 sweeps from directions at least 60° apart mostly agree.")
    # Five with it from all round, best at the reported heading: it holds.
    holds = [record(r, (r + d) % 360, turn_offset=-17) for r, d in ((275, 1), (40, -2), (120, 0), (200, 2), (330, -1))]
    advice = sweep.offset_advice(before + holds, current=-17)
    assert advice.suggest is None and advice.typical_deg == -17 and advice.text.endswith("It holds.")
    assert advice.text.startswith("Checking the -17° turn offset: over 5 sweeps with it from directions up to 160° "
                                  "apart, the best heading was typically the reported one, 5 within 10° of that.")
    # The antenna slipped: five with it, best 8° clockwise of reported. -17 + 8 = -9.
    slipped = [record(r, (r + 8) % 360, turn_offset=-17) for r in (275, 40, 120, 200, 330)]
    advice = sweep.offset_advice(before + slipped, current=-17)
    assert advice.suggest == -9 and advice.text.endswith("Suggested: -9° in Spotator, in place of -17°.")
    assert advice.short == "Turn offset -17° in use: 5 sweeps with it agree on -9° now."
    assert fresh.short == "Turn offset -17° in use: no sweeps with it yet."
    assert one.short == "Turn offset -17° in use: holds so far (1 of 5 sweeps)."
    # ... or all the way back: take it off.
    back = [record(r, (r + 17) % 360, turn_offset=-17) for r in (275, 40, 120, 200, 330)]
    advice = sweep.offset_advice(back, current=-17)
    assert advice.suggest == 0 and advice.text.endswith("Suggested: no turn offset (0°), in place of -17°.")
    # They don't agree: no change.
    mixed = [record(r, (r + d) % 360, turn_offset=-17) for r, d in ((275, 15), (40, -12), (120, 0), (200, 25),
                                                                     (330, -20))]
    assert sweep.offset_advice(mixed, current=-17).text.endswith("They don't mostly agree, so no change is suggested.")
    # Taken off again: only the sweeps made without one count.
    assert sweep.offset_advice(holds, current=0).text == "Turn offset: none in use, and no sweeps made without one yet."
    assert sweep.offset_advice(before + holds, current=0).suggest == -17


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
