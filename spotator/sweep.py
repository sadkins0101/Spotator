# SPDX-License-Identifier: GPL-3.0-or-later
"""Beam sweep: turn the antenna across a range while reading a signal, then find the best heading.

Pure: planning, the watch on each pass, heading interpolation, binning and the
best heading. Times are seconds on one monotonic clock; headings are degrees.

What it is built on (one microHAM ARCO, firmware 4.2.B, a 450° Yaesu rotator
centered on north; see the arco repo's docs/arco-gs232a-protocol.md, §3 and §7):

- The controller picks the way round, and GS-232A never says which side of the
  overlap the rotator is on. One M can't ask for the long way, so a pass is a
  chain of waypoints, each sent while it is less than 180° ahead in the wanted
  direction.
- The end stops are near south and the overlap (135°-225°) reads the same from
  both sides. RangeTracker follows the headings to tell which side it's on;
  passes are planned on the rotator's own range, so they never meet a stop
  when it knows. A sector across the stops that's wider than the overlap is
  swept in two parts, one from each side.
- When it can't know, and the controller goes the long way round at a stop
  (the heading moves against the pass), that's a detour, not a fault: the
  readings from it are dropped, the rotator is let arrive, and the rest of the
  sweep is planned again from there, repeating the pass it interrupted. A turn
  the wrong way where no stop could be in the way (the front panel, another
  program), or a detour that doesn't behave like one, still stops the sweep.
- Motion starts 1.2-2.0 s after M, ramps for about 5 s at each end of a turn
  and cruises at ~9.7°/s. Moving continuously is far quicker than stepping.
- The heading comes from C polls; AetherSDR's S-meter (rx_smeter, every
  200 ms) arrives separately over TCI. Each meter reading gets the heading
  interpolated between the polls around it, then readings are binned by
  heading. Over Wi-Fi, poll replies can come late and bunched, so nothing
  assumes even spacing, and readings in a long gap between polls are dropped.
- Sweeping both ways and averaging cancels the lag between a reading and its
  heading (poll timing, the meter's throttle, AGC: 5° or more at speed) and
  halves the damage from QSB.
- A deep sweep is for a signal that comes and goes (CW, a contest station
  listening between calls), where a single crossing of the best heading can
  fall in a gap. It sweeps a narrow window around the middle first, then wider
  ones out to the whole sector, so the headings near the middle are crossed
  most often; and a heading's level is the mean of its readings within GATE_DB
  of its strongest, so the gaps don't pull it down.
"""

from __future__ import annotations

import bisect
import itertools
import json
import math
from dataclasses import dataclass, field, replace

CW, ACW = 1, -1
"""Clockwise (headings rising) and anticlockwise."""
ANY_WAY = 0
"""A pass that may go either way round: only where it ends matters."""

BIN_DEG = 5
STEP_DEG = 90
"""Waypoint spacing on a long pass."""
SINGLE_MAX_DEG = 150
"""A pass this long or shorter is a single M: well short of 180°, where the controller could pick either way."""
LEAD_DEG = 30
"""The next waypoint goes out this far before the current one, so the rotator never slows down for it."""
BACK_TOL_DEG = 5
"""Movement the wrong way tolerated before a pass fails (a last degree creeping in after the turnaround)."""
OVER_TOL_DEG = 8
"""Movement past the end of a pass tolerated before it fails (the ARCO stops on target or 1° past)."""
ON_TARGET_DEG = 2
REST_S = 2.0
"""Unchanged this long, on target, ends a pass."""
SETTLE_S = 3.0
"""Unchanged this long at the reported heading before reading the signal there: the ARCO can creep a
last degree after 2 s at rest."""
REFERENCE_S = 2.0
"""How long the signal is read at the reported heading, at rest, before the sweep."""
REFERENCE_DEEP_S = 4.0
"""The same for a deep sweep: longer, so a signal that comes and goes is heard there."""
GATE_DB = 6.0
"""Deep sweep: only the readings within this much of a heading's strongest give its level, so the
gaps between transmissions (CW key-up, a station listening) don't count."""
DEEP_STEPS = 3
"""A deep sweep widens in this many rounds: a third of the sector's half-width, two thirds, the whole."""
DEEP_MIN_DEG = 5
"""A deep sweep's narrowest round is at least ± this."""
NO_MOTION_S = 6.0
"""Unchanged this long, away from the target, fails a pass: motion starts by ~2 s after M."""
MAX_GAP_S = 3.0
"""A meter reading between two polls further apart than this has no trustworthy heading."""
METER_FRESH_S = 2.0
"""A sweep starts only on a slice whose S-meter was heard this recently."""
METER_STALE_S = 5.0
"""No S-meter reading this long during a measured pass stops the sweep."""
STOP_HEADING = 180
"""Where the end stops are: south, on a north-centered rotator."""
OVERLAP_DEG = 45
"""How far each side of the end stops the 450° overlap reaches."""
RANGE_DEG = 180 + OVERLAP_DEG
"""How far the rotator turns each way from the far side of its stops (north here): 225° on a 450° rotator."""
TRACK_TOL_DEG = 10
"""Room past the nominal stops when working out which side of the overlap the rotator is on."""
PLAN_MARGIN_DEG = 0
"""How far planned passes keep from the nominal stops."""
DETOUR_NEAR_DEG = 30
"""A turn the wrong way counts as the controller going the long way round only on a pass that
ends this close to an end stop, or past it, from some position the rotator may be at."""
DETOUR_MAX_S = 1.5 * (5.5 + 360 / 9.5)
"""The long way round taking longer than this (half as long again as a full turn) is a fault."""
MAX_DETOURS = 3
"""Times a sweep lets the rotator go the long way round, at most once for each pass."""
SECTOR_MIN, SECTOR_MAX, SECTOR_DEFAULT = 10, 170, 45
"""The half-width of a sector sweep, ° each side of the current heading."""
CRUISE_DEG_S = 9.5
TURN_OVERHEAD_S = 5.5
"""Time to turn ≈ TURN_OVERHEAD_S + length ÷ CRUISE_DEG_S (measured on the ARCO, turns of 80-260°)."""


def cw_delta(a: float, b: float) -> float:
    """Degrees clockwise from a to b, 0 up to 360."""
    return (b - a) % 360


def signed_delta(a: float, b: float) -> float:
    """The short way from a to b, in (-180, 180]: positive is clockwise."""
    d = (b - a) % 360
    return d - 360 if d > 180 else d


def circular_distance(a: float, b: float) -> float:
    return abs(signed_delta(a, b))


def nearest_bin(heading: float, bin_deg: int = BIN_DEG) -> int:
    return int(math.floor((heading % 360) / bin_deg + 0.5) * bin_deg) % 360


# ── where the rotator is on its range ────────────────────────────────────────
#
# Positions on the rotator's own range are in degrees from the far side of the
# end stops (north here), clockwise positive: -RANGE_DEG to RANGE_DEG. A
# heading in the overlap has two; GS-232A only ever reports the heading.


def far_heading(stop: int = STOP_HEADING) -> int:
    """The heading opposite the end stops: the middle of the rotator's range."""
    return (stop + 180) % 360


def positions(heading: float, limit: float = RANGE_DEG + TRACK_TOL_DEG, stop: int = STOP_HEADING) -> list[int]:
    """Every position on the range that reads as this heading: one, or two in the overlap."""
    base = int(round(signed_delta(far_heading(stop), heading)))
    return [m for m in (base - 360, base, base + 360) if -limit <= m <= limit]


def heading_at(position: float, stop: int = STOP_HEADING) -> int:
    return int(round(far_heading(stop) + position)) % 360


class RangeTracker:
    """Which side of the overlap the rotator is on, from the headings it has reported.

    Every candidate position moves with each change of heading; one that would
    have gone past an end stop is dropped. A move out of the overlap, or the
    long way round past it, leaves one. Start again after a disconnection:
    nobody knows what turned it meanwhile.
    """

    def __init__(self, stop: int = STOP_HEADING) -> None:
        self.stop = stop
        self.candidates: list[int] = []
        self.last: int | None = None

    def reset(self) -> None:
        self.candidates, self.last = [], None

    def update(self, heading: int) -> None:
        fresh = positions(heading, stop=self.stop)
        if self.last is not None and self.candidates:
            d = int(round(signed_delta(self.last, heading)))
            moved = [c + d for c in self.candidates]
            self.candidates = [c for c in moved if c in fresh] or fresh
        else:
            self.candidates = fresh
        self.last = heading

    def candidates_for(self, heading: int) -> list[int]:
        """The candidates if they are up to date with this heading, else what the heading alone allows."""
        if self.last == heading and self.candidates:
            return list(self.candidates)
        return positions(heading, stop=self.stop)

    @property
    def known(self) -> int | None:
        return self.candidates[0] if len(self.candidates) == 1 else None


# ── planning ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Pass:
    direction: int
    """CW, ACW or ANY_WAY."""
    waypoints: tuple[int, ...]
    """Headings 0-359 in order; the last is where the pass ends."""
    measure: bool
    label: str
    arc: int | None = None
    """For a measured pass, which of the plan's arcs it sweeps."""
    settle_s: float | None = None
    """How long at rest on arrival ends it; None for REST_S."""
    reference: bool = False
    """The turn to the reported heading: the signal is read there, at rest, for REFERENCE_S."""
    travel: float | None = None
    """An any-way turn's expected length, when the side of the overlap is known (for the estimate)."""

    @property
    def end(self) -> int:
        return self.waypoints[-1]


@dataclass(frozen=True)
class Arc:
    """A stretch to sweep both ways: `width` degrees clockwise from heading `lo`, placed on the range."""

    lo: int
    width: int
    starts: tuple[int, ...]
    """Where its anticlockwise end can sit on the range; two when it fits either side of the overlap."""
    round: int = 0
    """A deep sweep's round, narrowest first: each round is swept before the next one starts."""
    stage: str = ""
    """A deep sweep's round in the status line, e.g. "±15° (1 of 3)"; "" otherwise."""

    @property
    def hi(self) -> int:
        return (self.lo + self.width) % 360


@dataclass(frozen=True)
class Plan:
    kind: str
    """"sector" or "circle"."""
    start_heading: int
    passes: tuple[Pass, ...]
    span: tuple[int, int] | None
    """The swept sector as (anticlockwise edge, clockwise edge); None for a full circle."""
    arcs: tuple[Arc, ...] = ()
    centre: int | None = None
    """A sector's middle; the start heading if None."""
    reference: int | None = None
    """The reported heading (the Turn box) to compare the best one with, if any."""
    reference_name: str = ""
    """What the reference is, e.g. a callsign; "" for none."""
    rounds: tuple[int, ...] = ()
    """A deep sweep's half-widths, narrowest first; () for an ordinary sweep."""
    stop: int = STOP_HEADING
    """Where the end stops are, in the headings it was planned in (see Sweeper.stop)."""

    @property
    def full_circle(self) -> bool:
        return self.span is None

    @property
    def deep(self) -> bool:
        return bool(self.rounds)

    @property
    def gate_db(self) -> float | None:
        """For level(): a deep sweep leaves out the gaps in a signal that comes and goes."""
        return GATE_DB if self.deep else None

    @property
    def reference_s(self) -> float:
        return REFERENCE_DEEP_S if self.deep else REFERENCE_S

    @property
    def turns_first(self) -> bool:
        """Whether it starts by turning to the reported heading and reading the signal there."""
        return bool(self.passes) and self.passes[0].reference

    @property
    def initial(self) -> int:
        """The heading the sweep starts from: the reported one it turns to first, else the antenna's."""
        return self.centre if self.turns_first and self.centre is not None else self.start_heading

    def describe(self) -> str:
        if self.span is None:
            return "Full circle"
        lo, hi = self.span
        half = int(round(cw_delta(lo, hi) / 2))
        centre = self.start_heading if self.centre is None else self.centre
        name = f" ({self.reference_name})" if self.reference_name else ""
        if self.deep:
            widths = ", ".join(f"±{h}°" for h in self.rounds[:-1]) + f" then ±{self.rounds[-1]}°"
            if self.turns_first:
                text = (f"Turn to the reported {centre:03d}°{name}, then a deep sweep: {widths} around it "
                        f"({lo:03d}°–{hi:03d}°)")
            else:
                text = f"Deep sweep: {widths} around {centre:03d}° ({lo:03d}°–{hi:03d}°)"
        elif self.turns_first:
            text = f"Turn to the reported {centre:03d}°{name}, then sector {lo:03d}°–{hi:03d}° (±{half}° around it)"
        else:
            text = f"Sector {lo:03d}°–{hi:03d}° (±{half}° around {centre:03d}°)"
        if self.arcs and sum(a.round == self.arcs[-1].round for a in self.arcs) > 1:
            text += ", in two parts either side of the end stops"
        return text

    def estimate_s(self) -> float:
        """Roughly how long the whole sweep takes, from the ARCO's measured turn times."""
        total = 0.0
        at = self.start_heading
        for p in self.passes:
            if p.direction == ANY_WAY:
                length = p.travel if p.travel is not None else circular_distance(at, p.end)
            else:
                length = pass_length(at, p)
            total += TURN_OVERHEAD_S + length / CRUISE_DEG_S + (p.settle_s or REST_S)
            if p.reference:
                total += self.reference_s
            at = p.end
        return total


def chain(start: int, end: int, direction: int, full: bool = False) -> tuple[int, ...]:
    """Waypoints from start to end going one way; full makes start == end a whole circle.

    Each is at most STEP_DEG past the one before, so with LEAD_DEG the next
    waypoint is never 180° or more ahead when it is sent.
    """
    total = ((end - start) * direction) % 360
    if total == 0 and full:
        total = 360
    if total <= SINGLE_MAX_DEG:
        return (end % 360,)
    n = math.ceil(total / STEP_DEG)
    points = [(start + direction * round(total * i / n)) % 360 for i in range(1, n)]
    return tuple(points) + (end % 360,)


def pass_length(start: float, p: Pass) -> float:
    """Degrees a directional pass covers from where it starts to its end."""
    return cumulative(start, p)[-1]


def cumulative(start: float, p: Pass) -> list[float]:
    """Degrees from start to each waypoint, going the pass's way."""
    out: list[float] = []
    total, prev = 0.0, float(start)
    for wp in p.waypoints:
        step = ((wp - prev) * p.direction) % 360
        if step > 350:  # just behind (a degree of overshoot): not a whole lap ahead
            step -= 360
        total += step
        out.append(total)
        prev = wp
    return out


def _range_pass(frm: int, to: int, measure: bool, label: str, arc: int | None = None,
                stop: int = STOP_HEADING) -> Pass:
    """A pass between two positions on the range, the only way the rotator can go between them."""
    direction = CW if to > frm else ACW
    total = abs(to - frm)
    if total <= SINGLE_MAX_DEG:
        points = [to]
    else:
        n = math.ceil(total / STEP_DEG)
        points = [frm + direction * round(total * i / n) for i in range(1, n)] + [to]
    return Pass(direction, tuple(heading_at(m, stop) for m in points), measure, label, arc)


def sector_arcs(lo: int, width: int, stop: int = STOP_HEADING) -> tuple[Arc, ...]:
    """The sector as arcs that each fit on the range, keeping PLAN_MARGIN_DEG clear of the stops.

    One arc if it fits on one side of the overlap or the other. A sector across
    the stops that's wider than the overlap fits neither: it becomes two arcs,
    from its anticlockwise edge round to the clockwise stop, and from the
    anticlockwise stop on to its clockwise edge. They overlap near the stops.
    """
    limit = RANGE_DEG - PLAN_MARGIN_DEG
    starts = positions(lo, limit=limit, stop=stop)
    fits = tuple(a for a in starts if a + width <= limit)
    if fits:
        return (Arc(lo % 360, width, fits),)
    a = max(starts)
    rest_hi = a + width - 360
    return (Arc(lo % 360, limit - a, (a,)),
            Arc(heading_at(-limit, stop), rest_hi + limit, (-limit,)))


def plan_work(heading: int, candidates: list[int], arcs: tuple[Arc, ...],
              work: list[tuple[int, int]], stop: int = STOP_HEADING) -> tuple[Pass, ...]:
    """Passes that sweep each (arc, direction) in work, from heading.

    candidates are where the rotator may be on its range (RangeTracker). When
    it's known, every pass is planned on the range and never meets a stop.
    When it isn't, and the plans for each possibility differ, the first move
    goes to a heading outside the overlap by whichever way the controller
    picks, and the rest is planned from there.
    """
    if not work:
        return ()
    candidates = list(candidates) or positions(heading, stop=stop)
    if len(candidates) == 1:
        return _plan_from(candidates[0], arcs, work, stop)[0]
    plans = [_plan_from(c, arcs, work, stop) for c in candidates]
    shapes = {tuple((p.direction, p.waypoints, p.measure) for p in passes) for passes, _ in plans}
    if len(shapes) == 1:
        return plans[0][0]  # the same turns whichever side it's on
    usable = [start for _, start in plans if len(positions(heading_at(start, stop), stop=stop)) == 1]
    if usable:
        target = min(usable, key=lambda t: (sum(abs(c - t) for c in candidates), t))
        label = f"Moving to the start, {heading_at(target, stop):03d}°"
    else:
        target = 0
        label = f"Moving to {far_heading(stop):03d}° first"
    first = Pass(ANY_WAY, (heading_at(target, stop),), False, label)
    return (first,) + _plan_from(target, arcs, work, stop)[0]


def _plan_from(at: int, arcs: tuple[Arc, ...], work: list[tuple[int, int]],
               stop: int) -> tuple[tuple[Pass, ...], int]:
    """The shortest way to do the work from a known position, a deep sweep's narrowest round first;
    and where its first sweep starts."""
    passes: list[Pass] = []
    first_start: int | None = None
    pos = at
    for r in sorted({arcs[i].round for i, _ in work}):
        part = [(i, d) for i, d in work if arcs[i].round == r]
        more, start, pos = _plan_round(pos, arcs, part, stop, first=not passes)
        passes += more
        if first_start is None:
            first_start = start
    return tuple(passes), (first_start if first_start is not None else at)


def _plan_round(at: int, arcs: tuple[Arc, ...], work: list[tuple[int, int]], stop: int,
                first: bool) -> tuple[list[Pass], int, int]:
    """The shortest way to do one round's work: its passes, where its first sweep starts and where it ends."""
    needed: dict[int, list[int]] = {}
    for arc, direction in work:
        needed.setdefault(arc, [])
        if direction not in needed[arc]:
            needed[arc].append(direction)
    best: tuple | None = None
    for order in itertools.permutations(sorted(needed)):
        options = []
        for i in order:
            arc, dirs = arcs[i], needed[i]
            choices = []
            for a in arc.starts:
                lo_m, hi_m = a, a + arc.width
                if len(dirs) == 2:
                    choices += [(i, lo_m, hi_m, True), (i, hi_m, lo_m, True)]
                elif dirs[0] == CW:
                    choices.append((i, lo_m, hi_m, False))
                else:
                    choices.append((i, hi_m, lo_m, False))
            options.append(choices)
        for combo in itertools.product(*options):
            pos, cost, hi_first = at, 0.0, 0
            for _i, frm, to, back in combo:
                cost += abs(frm - pos) + abs(to - frm) * (2 if back else 1)
                pos = frm if back else to
                hi_first += frm > to
            key = (cost, hi_first, order, combo)
            if best is None or key < best[0]:
                best = (key, combo)
    assert best is not None
    passes: list[Pass] = []
    pos = at
    first_start: int | None = None
    for n, (i, frm, to, back) in enumerate(best[1]):
        stage = arcs[i].stage
        if abs(frm - pos) > ON_TARGET_DEG:
            h = heading_at(frm, stop)
            label = (f"Moving to the start, {h:03d}°" if n == 0 and first else
                     f"Widening to {stage}: moving to {h:03d}°" if n == 0 and stage else
                     f"Moving to {h:03d}°" if n == 0 else
                     f"Moving round to the other side of the end stops, {h:03d}°")
            passes.append(_range_pass(pos, frm, False, label, stop=stop))
        if first_start is None:
            first_start = frm
        width = abs(to - frm)
        for k, (a, b) in enumerate(((frm, to), (to, frm)) if back else ((frm, to),)):
            way = "clockwise" if b > a else "anticlockwise"
            again = "back " if k else ""
            label = (f"Sweeping {again}{way}, a full circle" if width >= 360 and not k else
                     f"Sweeping {again}{way}" if width >= 360 else
                     f"Sweeping {again}{way} to {heading_at(b, stop):03d}°")
            if stage:
                label = f"{stage}: s{label[1:]}"
            passes.append(_range_pass(a, b, True, label, i, stop))
        pos = frm if back else to
    return passes, (first_start if first_start is not None else at), pos


def _all_work(arcs: tuple[Arc, ...]) -> list[tuple[int, int]]:
    return [(i, d) for i in range(len(arcs)) for d in (CW, ACW)]


def deep_rounds(half_width: int) -> tuple[int, ...]:
    """A deep sweep's half-widths, narrowest first, ending with the whole sector: ±15°, ±30°, ±45° for ±45°."""
    out: list[int] = []
    for i in range(1, DEEP_STEPS + 1):
        h = int(round(half_width * i / DEEP_STEPS))
        if h >= DEEP_MIN_DEG and h not in out:
            out.append(h)
    return tuple(out)


def plan_sector(heading: int, half_width: int, centre: int | None = None,
                candidates: list[int] | None = None, stop: int = STOP_HEADING,
                reference: int | None = None, reference_name: str = "",
                turn_first: bool = False, deep: bool = False) -> Plan:
    """±half_width around centre (the heading if None), measured both ways, from heading.

    candidates: where the rotator may be on its range (RangeTracker); None for
    what the heading alone allows. turn_first: start with a plain turn to the
    centre (the reported heading), and read the signal there at rest, then
    sweep out to one edge, across to the other, and back. deep: sweep a narrow
    window around the centre first, then wider ones out to ±half_width, each
    both ways (deep_rounds).
    """
    half_width = max(SECTOR_MIN, min(SECTOR_MAX, int(half_width)))
    middle = heading if centre is None else int(centre) % 360
    lo, hi = (middle - half_width) % 360, (middle + half_width) % 360
    rounds = deep_rounds(half_width) if deep else ()
    if rounds:
        arcs: tuple[Arc, ...] = ()
        for r, h in enumerate(rounds):
            stage = f"±{h}° ({r + 1} of {len(rounds)})"
            arcs += tuple(replace(a, round=r, stage=stage) for a in sector_arcs((middle - h) % 360, 2 * h, stop))
    else:
        arcs = sector_arcs(lo, 2 * half_width, stop)
    found = candidates if candidates is not None else positions(heading, stop=stop)
    if turn_first:
        name = f" ({reference_name})" if reference_name else ""
        # A plain turn: the controller goes to the nearest position that reads as the centre.
        starts = found or positions(heading, stop=stop)
        ends = [min(positions(middle, limit=RANGE_DEG, stop=stop), key=lambda c, m=m: abs(c - m)) for m in starts]
        travel = sum(abs(e - m) for e, m in zip(ends, starts, strict=True)) / len(starts)
        turn = Pass(ANY_WAY, (middle,), False, f"Turning to the reported heading {middle:03d}°{name}",
                    settle_s=SETTLE_S, reference=True, travel=travel)
        there = sorted(set(ends))
        passes = (turn,) + plan_work(middle, there, arcs, _all_work(arcs), stop)
    else:
        passes = plan_work(heading, found, arcs, _all_work(arcs), stop)
    return Plan("sector", heading, passes, (lo, hi), arcs, middle, reference, reference_name, rounds, stop)


def plan_full_circle(heading: int, stop: int = STOP_HEADING, candidates: list[int] | None = None,
                     reference: int | None = None, reference_name: str = "") -> Plan:
    """South to south through north (on this station), clockwise and back, from whichever end is nearer.

    The heading alone doesn't say which side of the overlap the rotator is on;
    when nothing else does either, it goes to the far side from the stops
    first (north on this station), by whichever way the controller picks.
    """
    arcs = sector_arcs(stop, 360, stop)
    found = candidates if candidates is not None else positions(heading, stop=stop)
    passes = plan_work(heading, found, arcs, _all_work(arcs), stop)
    return Plan("circle", heading, passes, None, arcs, None, reference, reference_name, stop=stop)


def might_meet_stop(candidates: list[int], heading: int, p: Pass, stop: int = STOP_HEADING) -> bool:
    """Whether this pass, from some position the rotator may be at, ends near or past an end stop:
    where the controller may take the long way round."""
    if p.direction == ANY_WAY:
        return False
    reach = pass_length(heading, p)
    return any(abs(c + p.direction * reach) >= RANGE_DEG - DETOUR_NEAR_DEG
               for c in (candidates or positions(heading, stop=stop)))


# ── watching a pass ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Send:
    heading: int


@dataclass(frozen=True)
class Arrived:
    heading: int


@dataclass(frozen=True)
class Failed:
    text: str


@dataclass(frozen=True)
class Detour:
    """The controller is going the long way round to `target`: an end stop is in the way."""

    target: int


@dataclass(frozen=True)
class Rerouted:
    """The long way round has arrived: plan the rest from here."""

    heading: int


class PassWatch:
    """Follows one pass: says when to send the next waypoint, when it has ended, and when it went wrong.

    The caller sends the first waypoint itself, then calls sent(), heading()
    for every poll reply and check() regularly. With detour_ok, a turn the
    wrong way is taken as the controller going the long way round (Detour),
    then followed until it arrives (Rerouted) or stops looking like one (Failed).
    """

    def __init__(self, p: Pass, start_heading: int, now: float, detour_ok: bool = False,
                 still_since: float | None = None) -> None:
        """still_since: when the heading last changed, for a pass that sends nothing (already there)."""
        self.p = p
        self.index = 0
        self.detour_ok = detour_ok
        self.detouring = False
        self.rest_s = p.settle_s if p.settle_s is not None else REST_S
        self._last_az = start_heading
        self._progress = 0.0
        self._best = 0.0
        self._moved = False
        self._last_change = now if still_since is None else still_since
        self._sent_at = self._last_change
        self._cum = cumulative(start_heading, p) if p.direction != ANY_WAY else []
        self._round = 0.0
        """Degrees gone the long way since the turn back."""
        self._round_best = 0.0
        self._round_expected = 0.0

    @property
    def target(self) -> int:
        return self.p.waypoints[self.index]

    @property
    def progress(self) -> float:
        return self._progress

    def sent(self, now: float) -> None:
        self._sent_at = now

    def heading(self, azimuth: int, now: float) -> None:
        d = signed_delta(self._last_az, azimuth)
        if d:
            self._moved = True
            self._last_change = now
            if self.detouring:
                self._round -= d * self.p.direction
                self._round_best = max(self._round_best, self._round)
            elif self.p.direction != ANY_WAY:
                self._progress += d * self.p.direction
                self._best = max(self._best, self._progress)
        self._last_az = azimuth

    def check(self, now: float) -> Send | Arrived | Detour | Rerouted | Failed | None:
        p, az = self.p, self._last_az
        if self.detouring:
            return self._check_detour(now)
        if p.direction != ANY_WAY:
            way = "clockwise" if p.direction == CW else "anticlockwise"
            if self._best - self._progress > BACK_TOL_DEG:
                if self.detour_ok:
                    self.detouring = True
                    self._round = self._round_best = self._best - self._progress
                    self._round_expected = 360 - (self._cum[self.index] - self._best)
                    return Detour(self.target)
                return Failed(f"The rotator turned the wrong way at {az:03d}° (this pass goes {way}), "
                              "with no end stop in the way: the front panel or another program")
            total = self._cum[-1]
            if self._progress > total + OVER_TOL_DEG:
                return Failed(f"The rotator went past {p.end:03d}° to {az:03d}°: "
                              "the front panel or another program")
            if self.index < len(p.waypoints) - 1 and self._progress >= self._cum[self.index] - LEAD_DEG:
                self.index += 1
                return Send(p.waypoints[self.index])
            remaining = abs(total - self._progress)
        else:
            remaining = circular_distance(az, p.end)
        still = now - self._last_change
        if remaining <= ON_TARGET_DEG:
            if still >= self.rest_s and now - self._sent_at >= self.rest_s:
                return Arrived(az)
            return None
        if still >= NO_MOTION_S and now - self._sent_at >= NO_MOTION_S:
            if self._moved:
                return Failed(f"The rotator stopped at {az:03d}°, short of {self.target:03d}°: "
                              "the front panel, another program or an end stop")
            return Failed(f"No movement {NO_MOTION_S:.0f} s after the turn to {self.target:03d}°: "
                          "check the rotator (the ARCO's 3dB BEAM option ignores small moves)")
        return None

    def _check_detour(self, now: float) -> Rerouted | Failed | None:
        az, target = self._last_az, self.target
        if self._round_best - self._round > BACK_TOL_DEG:
            return Failed(f"The rotator turned back at {az:03d}° while going the long way round to "
                          f"{target:03d}°: the front panel or another program")
        if self._round > self._round_expected + OVER_TOL_DEG:
            return Failed(f"The rotator went past {target:03d}° on its way round, to {az:03d}°: "
                          "the front panel or another program")
        if now - self._sent_at > DETOUR_MAX_S:
            return Failed(f"The long way round to {target:03d}° took over {DETOUR_MAX_S:.0f} s: check the rotator")
        still = now - self._last_change
        if circular_distance(az, target) <= ON_TARGET_DEG:
            return Rerouted(az) if still >= REST_S else None
        if still >= NO_MOTION_S:
            return Failed(f"The rotator stopped at {az:03d}° while going the long way round to {target:03d}°: "
                          "the front panel, another program or an end stop")
        return None


# ── readings ─────────────────────────────────────────────────────────────────


@dataclass
class PassData:
    """What one measured pass heard: poll replies (t, heading) and meter readings (t, dBm)."""

    direction: int
    headings: list[tuple[float, int]] = field(default_factory=list)
    meter: list[tuple[float, float]] = field(default_factory=list)


class Track:
    """The heading over time from poll replies, unwrapped, so it can be read between polls."""

    def __init__(self, headings: list[tuple[float, int]]) -> None:
        points = sorted(headings, key=lambda r: r[0])
        self.times: list[float] = []
        self.angles: list[float] = []
        for t, az in points:
            if self.angles:
                angle = self.angles[-1] + signed_delta(self.angles[-1], az)
            else:
                angle = float(az)
            self.times.append(t)
            self.angles.append(angle)

    def at(self, t: float) -> float | None:
        """The heading (0-360) at t, between the polls around it; None outside them or across a long gap."""
        times = self.times
        if not times or t < times[0] or t > times[-1]:
            return None
        i = bisect.bisect_left(times, t)
        if times[i] == t:
            return self.angles[i] % 360
        t0, t1 = times[i - 1], times[i]
        if t1 - t0 > MAX_GAP_S:
            return None
        a0, a1 = self.angles[i - 1], self.angles[i]
        return (a0 + (a1 - a0) * (t - t0) / (t1 - t0)) % 360


def place(data: PassData) -> list[tuple[float, float]]:
    """Each meter reading with its heading: (heading, dBm)."""
    track = Track(data.headings)
    out: list[tuple[float, float]] = []
    for t, dbm in data.meter:
        h = track.at(t)
        if h is not None:
            out.append((h, dbm))
    return out


def level(values: list[float], gate_db: float | None = None) -> float:
    """The mean of some dBm readings; with gate_db, of only those within gate_db of the strongest:
    the level while the signal was there, for one that comes and goes."""
    if gate_db is not None:
        top = max(values)
        values = [v for v in values if v >= top - gate_db]
    return sum(values) / len(values)


def bin_means(points: list[tuple[float, float]], bin_deg: int = BIN_DEG,
              gate_db: float | None = None) -> dict[int, float]:
    """The level in each bin (level()), keyed by the bin's center heading."""
    groups: dict[int, list[float]] = {}
    for h, dbm in points:
        groups.setdefault(nearest_bin(h, bin_deg), []).append(dbm)
    return {k: level(values, gate_db) for k, values in groups.items()}


@dataclass(frozen=True)
class Result:
    cw: dict[int, float]
    acw: dict[int, float]
    average: dict[int, float]
    """Both ways averaged, over the bins both have; one way's own bins if only one way has readings."""
    best: int | None
    """The middle of the -3 dB points around the strongest reading; the vertex of a fit if a side never drops 3 dB."""
    peak_dbm: float | None
    width_deg: float | None
    """The -3 dB beamwidth, when both sides drop that far."""
    back_db: float | None
    """How far the far side is below the best heading (full circle only)."""
    at_edge: bool
    """The best heading is at the sector's edge, or the beam doesn't fall 3 dB inside the sector on one
    side: the real peak may be outside it."""
    both_ways: bool
    readings: int


def analyze(cw: list[tuple[float, float]], acw: list[tuple[float, float]],
            span: tuple[int, int] | None = None, bin_deg: int = BIN_DEG,
            gate_db: float | None = None) -> Result:
    """gate_db: a deep sweep's (level()). Then a bin heard both ways that one way caught in a gap
    takes the other way's level, not half of the gap's."""
    cw_bins, acw_bins = bin_means(cw, bin_deg, gate_db), bin_means(acw, bin_deg, gate_db)
    if cw_bins and acw_bins:  # only bins heard both ways: one way alone carries the lag
        average = {k: level([cw_bins[k], acw_bins[k]], gate_db) for k in set(cw_bins) & set(acw_bins)}
    else:
        average = dict(cw_bins or acw_bins)
    best = peak = back = width = None
    at_edge = False
    if average:
        smooth = _smooth(average, bin_deg)
        k = max(smooth, key=lambda b: (smooth[b], -b))
        edges = _half_power_edges(smooth, k, bin_deg)
        if edges is not None:
            left, right = edges
            best = int(round(k + (left + right) / 2)) % 360
            width = right - left
        else:
            offset = 0.0
            lv, rv = smooth.get((k - bin_deg) % 360), smooth.get((k + bin_deg) % 360)
            if lv is not None and rv is not None:
                curve = lv - 2 * smooth[k] + rv
                if curve < 0:
                    offset = max(-0.5, min(0.5, 0.5 * (lv - rv) / curve))
            best = int(round(k + offset * bin_deg)) % 360
        peak = max(average.values())
        if span is None:
            far = smooth.get(nearest_bin(best + 180, bin_deg))
            if far is not None:
                back = smooth[k] - far
        else:
            lo, hi = span
            at_edge = edges is None or min(circular_distance(best, lo), circular_distance(best, hi)) <= bin_deg
    return Result(cw_bins, acw_bins, average, best, peak, width, back, at_edge,
                  bool(cw_bins) and bool(acw_bins), len(cw) + len(acw))


def _half_power_edges(smooth: dict[int, float], k: int, bin_deg: int) -> tuple[float, float] | None:
    """Degrees from bin k to where the curve first falls 3 dB below it, on each side (left negative).

    None when a side runs out of readings, or doesn't fall 3 dB within 180°,
    before it gets there.
    """
    top = smooth[k]
    found: list[float] = []
    for way in (-1, 1):
        prev = top
        offset = 0
        edge = None
        while offset < 180:
            offset += bin_deg
            v = smooth.get((k + way * offset) % 360)
            if v is None:
                break
            if v <= top - 3:
                frac = (prev - (top - 3)) / (prev - v) if prev != v else 1.0
                edge = way * (offset - bin_deg + frac * bin_deg)
                break
            prev = v
        if edge is None:
            return None
        found.append(edge)
    return found[0], found[1]


@dataclass(frozen=True)
class Change:
    """The best heading against another one, such as where the sweep started."""

    start: int
    best: int
    start_dbm: float
    """The level at start: its bin's, with any reading taken there at rest."""
    best_dbm: float
    scatter_db: float
    """How far the binned levels scatter about their smoothed curve (bin_noise)."""

    @property
    def gain_db(self) -> float:
        return self.best_dbm - self.start_dbm

    @property
    def offset_deg(self) -> float:
        """From start to best, the short way: positive is clockwise."""
        return signed_delta(self.start, self.best)

    @property
    def same(self) -> bool:
        return abs(self.offset_deg) <= ON_TARGET_DEG

    @property
    def as_good(self) -> bool:
        """The gain is within the readings' scatter: start is as good."""
        return self.gain_db <= max(1.0, 2 * self.scatter_db)


def change_from(result: Result, start: int, at_start: float | None = None, bin_deg: int = BIN_DEG,
                gate_db: float | None = None) -> Change | None:
    """The best heading against start: the level at start is its bin's, combined with at_start (dBm
    read there at rest) when there is one (level(), with a deep sweep's gate_db). None without a best
    heading, or when start wasn't swept and has no reading."""
    if result.best is None or not result.average:
        return None
    smooth = _smooth(result.average, bin_deg)
    levels = [v for v in (smooth.get(nearest_bin(start, bin_deg)), at_start) if v is not None]
    if not levels:
        return None
    best_dbm = smooth.get(nearest_bin(result.best, bin_deg), max(smooth.values()))
    return Change(start % 360, result.best, level(levels, gate_db), best_dbm, bin_noise(result.average, bin_deg))


def compare(result: Result, reference: int, name: str = "", at_reference: float | None = None,
            bin_deg: int = BIN_DEG, gate_db: float | None = None) -> str | None:
    """The best heading against the reported one (a callbook's great-circle heading, say): how far
    apart, and how much stronger (change_from). None without a best heading."""
    if result.best is None or not result.average:
        return None
    reference %= 360
    what = f"the reported {reference:03d}°" + (f" ({name})" if name else "")
    c = change_from(result, reference, at_reference, bin_deg, gate_db)
    if c is None:
        return f"{what[0].upper()}{what[1:]} wasn't swept, so it can't be compared."
    if c.same:
        return f"That's {what}."
    if c.as_good:
        return (f"{what[0].upper()}{what[1:]} is as good: {c.best:03d}° is only {max(c.gain_db, 0.0):.1f} dB "
                "stronger, within the readings' scatter.")
    way = "clockwise" if c.offset_deg > 0 else "anticlockwise"
    return (f"Best {c.best:03d}°, {abs(c.offset_deg):.0f}° {way} of {what}, "
            f"{c.gain_db:.0f} dB stronger than at {reference:03d}°.")


def describe_change(c: Change, what: str = "") -> tuple[str, str]:
    """A finished sweep's result in two lines: a headline, and what it's against.
    what: says what the start is, e.g. " (reported for WC6H)"."""
    if c.same:
        return (f"{c.start:03d}° is the best",
                f"The best heading is the one the sweep started from{what}, at {c.best_dbm:.0f} dBm.")
    way = "clockwise" if c.offset_deg > 0 else "anticlockwise"
    detail = (f"Against {c.start_dbm:.0f} dBm at the starting heading {c.start:03d}°{what}; "
              f"{abs(c.offset_deg):.0f}° {way} of it.")
    if c.as_good:
        detail += f" That's within the readings' scatter, so {c.start:03d}° is as good."
    return f"{c.gain_db:+.1f} dB at {c.best:03d}°", detail


# ── the turn offset, from many sweeps ──────────────────────────────────────


HISTORY_MAX = 30
"""Sweeps kept for the turn offset."""
OFFSET_MIN_SWEEPS = 5
OFFSET_MIN_SPAN_DEG = 60
"""The reported headings must be at least this far apart: an offset that's the same every way round
is the rotator's; one that changes with direction is the paths' or the installation's."""
OFFSET_AGREE_DEG = 10
"""A sweep agrees with the typical offset when it's within this of it."""
OFFSET_MAJORITY = 2 / 3
"""This share of the sweeps must agree."""
OFFSET_MIN_DEG = 5
"""A change of turn offset smaller than this isn't worth suggesting."""


@dataclass(frozen=True)
class Record:
    """One finished sweep around a spot's reported heading, for the turn offset."""

    when: float
    call: str
    reported: int
    best: int
    """In Spotator's headings, with turn_offset taken off."""
    gain_db: float
    deep: bool
    turn_offset: int = 0
    """Spotator's turn offset during the sweep."""

    @property
    def rotator_offset(self) -> float:
        """Where the rotator's own heading was best, against the reported heading: the turn offset that
        would have made the best heading the reported one. Positive is clockwise."""
        return signed_delta(self.reported, self.best) + self.turn_offset


def records_to_json(records: list[Record]) -> str:
    return json.dumps([{"when": r.when, "call": r.call, "reported": r.reported, "best": r.best,
                        "gain_db": round(r.gain_db, 2), "deep": r.deep, "turn_offset": r.turn_offset}
                       for r in records[-HISTORY_MAX:]])


def records_from_json(text: object) -> list[Record]:
    """What records_to_json wrote; whatever can't be read is left out."""
    try:
        rows = json.loads(str(text)) if text else []
    except ValueError:
        return []
    out: list[Record] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            out.append(Record(float(row["when"]), str(row["call"]), int(row["reported"]) % 360,
                              int(row["best"]) % 360, float(row["gain_db"]), bool(row["deep"]),
                              int(row.get("turn_offset", 0))))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return out[-HISTORY_MAX:]


@dataclass(frozen=True)
class OffsetAdvice:
    sweeps: int
    typical_deg: float
    """The median of the sweeps' rotator_offset: positive is clockwise."""
    agree: int
    """How many sweeps are within OFFSET_AGREE_DEG of it."""
    span_deg: float
    """How far apart the reported headings are, at most."""
    suggest: int | None
    """The turn offset to use in Spotator; None to leave it as it is."""
    text: str
    """In full, for a tooltip."""
    detail: str
    """Why, for its tooltip."""
    short: str = ""
    """One line for the window."""


OFFSET_WHY = ("A best heading that's off the reported one by the same amount every way round points to the "
              "rotator, not the paths. A turn offset in Spotator adds it to every turn and takes it off the "
              "heading read back, so the beam points where the Turn box says. Only the sweeps made with the "
              "turn offset now in use count: with one in use, they check it, and changing it starts the count "
              "again. If your controller has a heading offset of its own, you could set it there instead, and "
              "leave Spotator's at 0.")


def offset_advice(records: list[Record], current: int = 0) -> OffsetAdvice | None:
    """Whether the sweeps made with the turn offset now in use (current) say it should change: with none,
    whether to add one; with one, whether it still holds. A change is suggested when most of
    OFFSET_MIN_SWEEPS or more, from directions OFFSET_MIN_SPAN_DEG apart, agree on one. None with no
    sweeps at all."""
    if not records:
        return None
    mine = [r for r in records if r.turn_offset == current]
    n = len(mine)
    in_use = f"Turn offset {current:+d}° in use" if current else "Turn offset"
    if not mine:
        text = (f"Checking the {current:+d}° turn offset: no sweeps with it yet. Each sweep around a spot "
                "checks it." if current else
                "Turn offset: none in use, and no sweeps made without one yet.")
        short = f"{in_use}: no sweeps with it yet." if current else "Turn offset: none, and no sweeps without one yet."
        return OffsetAdvice(0, float(current), 0, 0.0, None, text, OFFSET_WHY, short)
    # How far off the reported heading the best one was, with the offset in use.
    misses = sorted(signed_delta(r.reported, r.best) for r in mine)
    miss = misses[n // 2] if n % 2 else (misses[n // 2 - 1] + misses[n // 2]) / 2
    agree = sum(abs(m - miss) <= OFFSET_AGREE_DEG for m in misses)
    span = max((circular_distance(a.reported, b.reported) for a in mine for b in mine), default=0.0)
    fix = int(round(miss + current))
    close = abs(fix - current) < OFFSET_MIN_DEG
    way = "clockwise" if miss > 0 else "anticlockwise"
    found = ("the best heading was typically the reported one" if round(miss) == 0 else
             f"the best heading was typically {abs(miss):.0f}° {way} of the reported one")
    if n > 1:
        found += f", {agree} within {OFFSET_AGREE_DEG}° of that"
    sweeps = f"{n} sweep{'s' if n != 1 else ''}"
    lead = f"Checking the {current:+d}° turn offset: over {sweeps} with it" if current else \
        f"Turn offset: over {sweeps}"
    change = "A change" if current else "One"
    typically = "on the reported heading" if round(miss) == 0 else f"{abs(miss):.0f}° {way}"

    def advice(text: str, short: str, suggest: int | None = None, why: str = OFFSET_WHY) -> OffsetAdvice:
        return OffsetAdvice(n, miss + current, agree, span, suggest, text, why, f"{in_use}: {short}")

    if n < OFFSET_MIN_SWEEPS or span < OFFSET_MIN_SPAN_DEG:
        if n >= OFFSET_MIN_SWEEPS:
            short = f"{n} sweeps, all from about one direction."
        elif current and close:
            short = f"holds so far ({n} of {OFFSET_MIN_SWEEPS} sweeps)."
        else:
            short = f"{n} of {OFFSET_MIN_SWEEPS} sweeps, best typically {typically}."
        if current and close:
            return advice(f"{lead} so far, {found}. It holds so far.", short)
        return advice(f"{lead} so far, {found}. {change} is suggested once {OFFSET_MIN_SWEEPS} sweeps from "
                      f"directions at least {OFFSET_MIN_SPAN_DEG}° apart mostly agree.", short)
    head = f"{lead} from directions up to {span:.0f}° apart, {found}."
    if agree < OFFSET_MAJORITY * n:
        return advice(f"{head} They don't mostly agree, so {'no change' if current else 'none'} is suggested.",
                      f"{n} sweeps disagree, so {'no change' if current else 'none'} is suggested.",
                      why="Best headings that differ from one station to the next are more likely the paths or "
                          "the beam's width than the rotator.")
    if close:
        return advice(f"{head} It holds." if current else f"{head} That's close enough: none needed.",
                      f"holds over {n} sweeps." if current else f"{n} sweeps agree: none needed.")
    if not current:
        return advice(f"{head} Suggested: {fix:+d}° in Spotator.", f"{n} sweeps agree on {fix:+d}°.", fix)
    instead = "no turn offset (0°)" if fix == 0 else f"{fix:+d}° in Spotator"
    return advice(f"{head} Suggested: {instead}, in place of {current:+d}°.",
                  f"{n} sweeps with it agree on {fix:+d}° now.", fix)


def bin_noise(average: dict[int, float], bin_deg: int = BIN_DEG) -> float:
    """How far the binned averages scatter about their smoothed curve (RMS, dB)."""
    if len(average) < 3:
        return 0.0
    smooth = _smooth(average, bin_deg)
    return math.sqrt(sum((average[k] - smooth[k]) ** 2 for k in average) / len(average))


def _smooth(bins: dict[int, float], bin_deg: int) -> dict[int, float]:
    """A 1-2-1 average over neighboring bins, using whichever neighbors have readings."""
    out: dict[int, float] = {}
    for k, v in bins.items():
        total, weight = 2 * v, 2
        for n in ((k - bin_deg) % 360, (k + bin_deg) % 360):
            if n in bins:
                total += bins[n]
                weight += 1
        out[k] = total / weight
    return out


# ── which slice to read ──────────────────────────────────────────────────────


class SliceMeters:
    """The S-meter readings heard per TCI receiver (trx), and which one AetherSDR has focused."""

    FORGET_S = 10.0

    def __init__(self) -> None:
        self.last: dict[int, tuple[float, float]] = {}
        """trx → (dBm, time heard)."""
        self.letters: dict[int, str] = {}
        self.focused: int | None = None

    def meter(self, trx: int, dbm: float, t: float) -> None:
        self.last[trx] = (dbm, t)

    def active(self, trx: int, letter: str) -> None:
        self.focused = trx
        if letter:
            for k in [k for k, v in self.letters.items() if v == letter and k != trx]:
                del self.letters[k]  # the radio relabeled a slice
            self.letters[trx] = letter

    def heard(self, now: float) -> list[int]:
        return sorted(t for t, (_, at) in self.last.items() if now - at <= self.FORGET_S)

    def fresh(self, trx: int, now: float) -> bool:
        v = self.last.get(trx)
        return v is not None and now - v[1] <= METER_FRESH_S

    def label(self, trx: int) -> str:
        letter = self.letters.get(trx)
        name = f"Slice {letter}" if letter else f"Receiver {trx}"
        return name + (" (focused in AetherSDR)" if trx == self.focused else "")
