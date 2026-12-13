# SPDX-License-Identifier: GPL-3.0-or-later
"""Beam sweep: turn the antenna across a range while reading a signal, then find the best heading.

Pure: planning, the watch on each pass, heading interpolation, binning and the
best heading. Times are seconds on one monotonic clock; headings are degrees.

What it is built on (one microHAM ARCO, firmware 4.2.B, a 450° Yaesu rotator
centered on north; see the arco repo's docs/arco-gs232a-protocol.md, §3 and §7):

- The controller picks the way round, and GS-232A never says which side of the
  overlap the rotator is on. One M can't ask for the long way, so a pass is a
  chain of waypoints, each sent while it is less than 180° ahead in the wanted
  direction. If the rotator turns the other way anyway (an end stop, another
  program, the front panel), the pass fails and the sweep stops.
- The end stops are near south and the overlap (135°-225°) reads the same from
  both sides. So a full circle runs south to south through north, starting
  from the anticlockwise end.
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
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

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


# ── planning ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Pass:
    direction: int
    """CW, ACW or ANY_WAY."""
    waypoints: tuple[int, ...]
    """Headings 0-359 in order; the last is where the pass ends."""
    measure: bool
    label: str

    @property
    def end(self) -> int:
        return self.waypoints[-1]


@dataclass(frozen=True)
class Plan:
    kind: str
    """"sector" or "circle"."""
    start_heading: int
    passes: tuple[Pass, ...]
    span: tuple[int, int] | None
    """The swept sector as (anticlockwise edge, clockwise edge); None for a full circle."""

    @property
    def full_circle(self) -> bool:
        return self.span is None

    def describe(self) -> str:
        if self.span is None:
            return "Full circle"
        lo, hi = self.span
        half = int(round(cw_delta(lo, hi) / 2))
        return f"Sector {lo:03d}°–{hi:03d}° (±{half}° around {self.start_heading:03d}°)"

    def estimate_s(self) -> float:
        """Roughly how long the whole sweep takes, from the ARCO's measured turn times."""
        total = 0.0
        at = self.start_heading
        for p in self.passes:
            if p.direction == ANY_WAY:
                length = circular_distance(at, p.end)
            else:
                length = pass_length(at, p)
            total += TURN_OVERHEAD_S + length / CRUISE_DEG_S + REST_S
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


def plan_sector(heading: int, half_width: int) -> Plan:
    """±half_width around heading: out anticlockwise to one edge, then clockwise and back, measuring both."""
    half_width = max(SECTOR_MIN, min(SECTOR_MAX, int(half_width)))
    lo, hi = (heading - half_width) % 360, (heading + half_width) % 360
    passes = (
        Pass(ACW, chain(heading, lo, ACW), False, f"Moving to the start, {lo:03d}°"),
        Pass(CW, chain(lo, hi, CW), True, f"Sweeping clockwise to {hi:03d}°"),
        Pass(ACW, chain(hi, lo, ACW), True, f"Sweeping back anticlockwise to {lo:03d}°"),
    )
    return Plan("sector", heading, passes, (lo, hi))


def plan_full_circle(heading: int, stop: int = STOP_HEADING) -> Plan:
    """South to south through north, clockwise then back, from the anticlockwise end.

    The heading alone doesn't say which side of the overlap the rotator is on.
    Unless it is plainly on the anticlockwise half, it goes to the far side
    from the stops first (north on this station), by whichever way the
    controller picks, and works anticlockwise from there.
    """
    far = (stop + 180) % 360
    passes: list[Pass] = []
    at = heading
    if not OVERLAP_DEG <= cw_delta(stop, heading) <= 180 and circular_distance(heading, far) > ON_TARGET_DEG:
        passes.append(Pass(ANY_WAY, (far,), False, f"Moving to {far:03d}° first"))
        at = far
    passes.append(Pass(ACW, chain(at, stop, ACW), False, f"Moving to the start, {stop:03d}°"))
    passes.append(Pass(CW, chain(stop, stop, CW, full=True), True, "Sweeping clockwise, a full circle"))
    passes.append(Pass(ACW, chain(stop, stop, ACW, full=True), True, "Sweeping back anticlockwise"))
    return Plan("circle", heading, tuple(passes), None)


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


class PassWatch:
    """Follows one pass: says when to send the next waypoint, when it has ended, and when it went wrong.

    The caller sends the first waypoint itself, then calls sent(), heading()
    for every poll reply and check() regularly.
    """

    def __init__(self, p: Pass, start_heading: int, now: float) -> None:
        self.p = p
        self.index = 0
        self._last_az = start_heading
        self._progress = 0.0
        self._best = 0.0
        self._moved = False
        self._last_change = now
        self._sent_at = now
        self._cum = cumulative(start_heading, p) if p.direction != ANY_WAY else []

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
            if self.p.direction != ANY_WAY:
                self._progress += d * self.p.direction
                self._best = max(self._best, self._progress)
        self._last_az = azimuth

    def check(self, now: float) -> Send | Arrived | Failed | None:
        p, az = self.p, self._last_az
        if p.direction != ANY_WAY:
            way = "clockwise" if p.direction == CW else "anticlockwise"
            if self._best - self._progress > BACK_TOL_DEG:
                return Failed(f"The rotator turned the wrong way at {az:03d}° (this pass goes {way}): "
                              "an end stop, the front panel or another program")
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
            if still >= REST_S and now - self._sent_at >= REST_S:
                return Arrived(az)
            return None
        if still >= NO_MOTION_S and now - self._sent_at >= NO_MOTION_S:
            if self._moved:
                return Failed(f"The rotator stopped at {az:03d}°, short of {self.target:03d}°: "
                              "the front panel, another program or an end stop")
            return Failed(f"No movement {NO_MOTION_S:.0f} s after the turn to {self.target:03d}°: "
                          "check the rotator (the ARCO's 3dB BEAM option ignores small moves)")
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


def bin_means(points: list[tuple[float, float]], bin_deg: int = BIN_DEG) -> dict[int, float]:
    """The mean dBm in each bin, keyed by the bin's center heading."""
    sums: dict[int, list[float]] = {}
    for h, dbm in points:
        acc = sums.setdefault(nearest_bin(h, bin_deg), [0.0, 0])
        acc[0] += dbm
        acc[1] += 1
    return {k: s / n for k, (s, n) in sums.items()}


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
            span: tuple[int, int] | None = None, bin_deg: int = BIN_DEG) -> Result:
    cw_bins, acw_bins = bin_means(cw, bin_deg), bin_means(acw, bin_deg)
    if cw_bins and acw_bins:  # only bins heard both ways: one way alone carries the lag
        average = {k: (cw_bins[k] + acw_bins[k]) / 2 for k in set(cw_bins) & set(acw_bins)}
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
