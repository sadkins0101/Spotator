# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs a beam sweep: drives the rotator pass by pass and collects S-meter readings.

The plan and every judgment come from sweep.py; this only wires them to the
rotator link and the TCI meter readings. Safety:

- A sweep starts only when start() is called (the Start button).
- abort() sends S. Stop, Esc, closing the sweep window, quitting, Settings
  replacing the connection, a pass going wrong, or the S-meter going quiet all
  end in abort(). The link's `closing` signal comes before it flushes and
  closes the socket, so the S goes out on the old connection.
- Spotator's own Stop and Turn end a sweep too: Stop has already sent S, and a
  Turn is the operator's new instruction, so the sweep just steps aside. So
  does a newer spot click starting its own sweep (take_over): its first turn
  takes over from the old one.
- A lost connection can't carry an S: the sweep ends and says so.

Every heading read, sweeping or not, goes to a RangeTracker, so a sweep can be
planned for the side of the overlap the rotator is on. Headings are the link's,
with the turn offset taken off, so the end stops are at `stop`: the
controller's STOP_HEADING less the offset. A new offset ends a sweep. When the controller
goes the long way round anyway, the sweep follows it (sweep.PassWatch), drops
what it read on the way, and plans the rest again from where it arrives, at
most once for each pass and MAX_DETOURS times in all.

A deep sweep (plan.deep) reads the reported heading for longer and takes its
levels with plan.gate_db (sweep.level), leaving out the gaps in a signal that
comes and goes; its rounds, narrowest first, are in the plan itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from . import sweep
from .rotator_link import RotatorLink


class Sweeper(QObject):
    statusChanged = Signal(str)
    runningChanged = Signal(bool)
    finished = Signal(str)

    TICK_MS = 100

    def __init__(self, link: RotatorLink, parent: QObject | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self.link = link
        self.clock = clock
        self.meters = sweep.SliceMeters()
        self.plan: sweep.Plan | None = None
        self.trx: int | None = None
        self.result: sweep.Result | None = None
        """The finished (or stopped) sweep's result, kept for the plot and Turn to best."""
        self.change: sweep.Change | None = None
        self.turn_offset = 0
        self.warnings: list[str] = []
        """What a finished sweep's result should be read with: a peak maybe outside it, a detour."""
        """The link's turn offset when the sweep started (a new one ends it, so it holds throughout)."""
        """A finished sweep's best heading against where it started (plan.initial); None if stopped."""
        self.status = ""
        self._running = False
        self._own = False
        self._index = 0
        self._watch: sweep.PassWatch | None = None
        self._passes: list[sweep.Pass] = []
        self._work: list[tuple[int, int]] = []
        """(arc, direction) still to measure."""
        self._detours = 0
        self._detoured: set[tuple[int | None, int]] = set()
        self.position = sweep.RangeTracker(self.stop)
        """Which side of the overlap the rotator is on, from every heading read."""
        self.reference_dbm: float | None = None
        """The signal read at the reported heading, at rest, before the sweep (plans that turn there first)."""
        self._reference_until: float | None = None
        self._reference_readings: list[float] = []
        self._seen: int | None = None
        self._still_since = clock()
        self._data: list[sweep.PassData] = []
        self._last_meter = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        link.headingRead.connect(self._on_heading)
        link.connectedChanged.connect(self._on_connected)
        link.turnSent.connect(self._on_turn_sent)
        link.stopSent.connect(self._on_stop_sent)
        link.closing.connect(self._on_closing)
        link.offsetChanged.connect(self._on_offset)

    @property
    def running(self) -> bool:
        return self._running

    @property
    def stop(self) -> int:
        """Where the end stops are, in the link's headings (the turn offset taken off)."""
        return (sweep.STOP_HEADING - self.link.offset) % 360

    # ── inputs ──
    def meter(self, trx: int, dbm: float, t: float) -> None:
        self.meters.meter(trx, dbm, t)
        if self._running and trx == self.trx:
            self._last_meter = t
            if self._reference_until is not None:
                self._reference_readings.append(dbm)
            elif self._measuring():
                self._data[-1].meter.append((t, dbm))

    def active_slice(self, trx: int, letter: str) -> None:
        self.meters.active(trx, letter)

    # ── control ──
    def candidates(self, heading: int) -> list[int]:
        """Where the rotator may be on its range, for planning a sweep from this heading."""
        return self.position.candidates_for(heading)

    def why_not(self, trx: int | None, running_ok: bool = False) -> str | None:
        """Why a sweep on this slice can't start now, or None if it can.
        running_ok: one running is no reason (it will be taken over)."""
        if self._running and not running_ok:
            return "A sweep is already running."
        if not self.link.connected:
            return "The rotator isn't connected."
        if self.link.heading is None:
            return "Waiting for the rotator's heading."
        if trx is None:
            return "No S-meter readings from AetherSDR yet: is TCI connected?"
        if not self.meters.fresh(trx, self.clock()):
            return f"No recent S-meter readings for {self.meters.label(trx)}."
        return None

    def start(self, plan: sweep.Plan, trx: int) -> bool:
        if self.why_not(trx) is not None:
            return False
        self.plan, self.trx, self.result, self.change = plan, trx, None, None
        self.turn_offset = self.link.offset
        self.warnings = []
        self._data = []
        self._index = 0
        self._passes = list(plan.passes)
        self._work = []
        for p in plan.passes:
            if p.measure and p.arc is not None and (p.arc, p.direction) not in self._work:
                self._work.append((p.arc, p.direction))
        self._detours = 0
        self._detoured = set()
        self.reference_dbm = None
        self._reference_until = None
        self._reference_readings = []
        self._running = True
        self._last_meter = self.clock()
        self.link.set_fast_poll(True)
        self.runningChanged.emit(True)
        self._begin_pass()
        if self._running:
            self._timer.start(self.TICK_MS)
        return self._running

    def abort(self, reason: str) -> None:
        """Stops the rotator (S) and ends the sweep."""
        if not self._running:
            return
        self._own = True
        try:
            sent = self.link.stop()
        finally:
            self._own = False
        self._end(f"Stopped: {reason}" + ("" if sent else " (no Stop could be sent: the rotator isn't connected)"))

    def take_over(self, reason: str) -> None:
        """Ends the running sweep without a Stop: a new sweep's first turn follows at once."""
        if self._running:
            self._end(f"Stopped: {reason}.")

    def live(self) -> sweep.Result | None:
        """The readings so far, for a plot that fills in as the sweep goes."""
        if self._running:
            return self._analyze()
        return self.result

    # ── passes ──
    def _begin_pass(self) -> None:
        assert self.plan is not None
        p = self._passes[self._index]
        heading = self.link.heading
        if heading is None:
            self.abort("lost the rotator's heading")
            return
        now = self.clock()
        if p.reference and sweep.circular_distance(heading, p.end) <= sweep.ON_TARGET_DEG:
            # Already pointed there: no turn, only the wait for rest and the reading.
            self._watch = sweep.PassWatch(p, heading, now, still_since=self._still_since)
            self._say(f"Already at the reported heading {p.end:03d}°{self._name()}…")
            return
        detour_ok = sweep.might_meet_stop(self.candidates(heading), heading, p, self.plan.stop)
        self._watch = sweep.PassWatch(p, heading, now, detour_ok)
        if p.measure:
            self._data.append(sweep.PassData(p.direction))
            self._data[-1].headings.append((now, heading))
        self._say(p.label + "…")
        self._send(p.waypoints[0])

    def _send(self, heading: int) -> None:
        self._own = True
        try:
            ok = self.link.turn_to(heading)
        finally:
            self._own = False
        if not ok:
            self.abort(f"the rotator didn't take the turn to {heading:03d}°")
            return
        if self._watch is not None:
            self._watch.sent(self.clock())

    def _measuring(self) -> bool:
        return (self._running and self.plan is not None and bool(self._data)
                and self._watch is not None and not self._watch.detouring
                and self._passes[self._index].measure)

    def _tick(self) -> None:
        if not self._running or self._watch is None or self.plan is None:
            return
        now = self.clock()
        reading = self._measuring() or self._reference_until is not None
        if reading and now - self._last_meter > sweep.METER_STALE_S:
            self.abort(f"no S-meter readings for {sweep.METER_STALE_S:.0f} s (is AetherSDR's TCI still on?)")
            return
        if self._reference_until is not None:
            if now >= self._reference_until:
                self._end_reference()
            return
        measuring = self._measuring()
        action = self._watch.check(now)
        if isinstance(action, sweep.Send):
            self._send(action.heading)
        elif isinstance(action, sweep.Failed):
            self.abort(action.text)
        elif isinstance(action, sweep.Detour):
            self._on_detour(action, measuring)
        elif isinstance(action, sweep.Rerouted):
            self._replan()
        elif isinstance(action, sweep.Arrived):
            p = self._passes[self._index]
            if p.reference:
                self._reference_until = now + self.plan.reference_s
                self._reference_readings = []
                self._last_meter = max(self._last_meter, now)
                self._say(f"At the reported heading {p.end:03d}°{self._name()}: reading the signal there…")
                return
            if p.measure and (p.arc, p.direction) in self._work:
                self._work.remove((p.arc, p.direction))
            self._next_pass()

    def _next_pass(self) -> None:
        self._index += 1
        if self._index < len(self._passes):
            self._begin_pass()
        else:
            self._finish()

    def _end_reference(self) -> None:
        readings = self._reference_readings
        self._reference_until = None
        if not readings:
            self.abort("no S-meter readings at the reported heading")
            return
        assert self.plan is not None
        self.reference_dbm = sweep.level(readings, self.plan.gate_db)
        self._next_pass()

    def _name(self) -> str:
        name = self.plan.reference_name if self.plan is not None else ""
        return f" ({name})" if name else ""

    def _on_detour(self, action: sweep.Detour, measuring: bool) -> None:
        p = self._passes[self._index]
        key = (p.arc, p.direction)
        if (p.measure and key in self._detoured) or self._detours >= sweep.MAX_DETOURS:
            self.abort("the rotator went the long way round again, so its end stops aren't where "
                       "Spotator expects (a 450° range with the stops near south). A full circle may still work")
            return
        self._detours += 1
        if p.measure:
            self._detoured.add(key)
        if measuring and self._data:
            self._data.pop()  # this pass is done again once the rotator is round
        self._say(f"An end stop is in the way, so the rotator is going the long way round to "
                  f"{action.target:03d}°. Readings from this turn are left out; the sweep carries on from there…")

    def _replan(self) -> None:
        """After the long way round: the side of the overlap is known now, so plan what's left from here."""
        assert self.plan is not None
        heading = self.link.heading
        if heading is None:
            self.abort("lost the rotator's heading")
            return
        self._passes = list(sweep.plan_work(heading, self.candidates(heading), self.plan.arcs, self._work,
                                            self.plan.stop))
        self._index = 0
        if self._passes:
            self._begin_pass()
        else:
            self._finish()

    def _finish(self) -> None:
        result = self._analyze()
        if result.best is None:
            self._end("Done, but no S-meter reading could be placed on a heading.")
            return
        text = f"Done. Best heading {result.best:03d}°, {result.peak_dbm:.0f} dBm"
        if result.back_db is not None:
            text += f"; the far side is {result.back_db:.0f} dB down"
        if result.width_deg is not None:
            text += f"; -3 dB beamwidth {result.width_deg:.0f}°"
        text += "."
        assert self.plan is not None
        if self.plan.reference is not None:
            versus = sweep.compare(result, self.plan.reference, self.plan.reference_name, self.reference_dbm,
                                   gate_db=self.plan.gate_db)
            if versus:
                text += " " + versus
        if result.at_edge:
            self.warnings.append("The beam doesn't fall away on both sides inside the sector, so the peak may be "
                                 "outside it: try a wider sweep.")
            text += " " + self.warnings[-1]
        self.change = sweep.change_from(result, self.plan.initial,
                                        self.reference_dbm if self.plan.turns_first else None,
                                        gate_db=self.plan.gate_db)
        if self._detours:
            self.warnings.append("The rotator went the long way round at an end stop" +
                                 (" once" if self._detours == 1 else f" {self._detours} times") +
                                 "; the sweep carried on.")
            text += " " + self.warnings[-1]
        self._end(text)

    def _end(self, text: str) -> None:
        if self._data:
            self.result = self._analyze()
        self._running = False
        self._watch = None
        self._reference_until = None
        self._timer.stop()
        self.link.set_fast_poll(False)
        self._say(text)
        self.runningChanged.emit(False)
        self.finished.emit(text)

    def _analyze(self) -> sweep.Result:
        cw: list[tuple[float, float]] = []
        acw: list[tuple[float, float]] = []
        for d in self._data:
            (cw if d.direction == sweep.CW else acw).extend(sweep.place(d))
        if self.plan is None:
            return sweep.analyze(cw, acw)
        return sweep.analyze(cw, acw, self.plan.span, gate_db=self.plan.gate_db)

    def _say(self, text: str) -> None:
        self.status = text
        self.statusChanged.emit(text)

    # ── the link ──
    def _on_heading(self, azimuth: int, t: float) -> None:
        self.position.update(azimuth)
        if azimuth != self._seen:
            self._seen, self._still_since = azimuth, t
        if not self._running or self._watch is None:
            return
        self._watch.heading(azimuth, t)
        if self._measuring():
            self._data[-1].headings.append((t, azimuth))

    def _on_turn_sent(self, _azimuth: int) -> None:
        if self._running and not self._own:
            self._end("Stopped: another turn took over the rotator.")

    def _on_stop_sent(self) -> None:
        if self._running and not self._own:
            self._end("Stopped.")

    def _on_offset(self, _degrees: int) -> None:
        """Every heading moved: what the tracker knew, and a running sweep's plan, no longer fit."""
        self.abort("the turn offset changed")
        self.position = sweep.RangeTracker(self.stop)

    def _on_closing(self) -> None:
        self.abort("the rotator connection is closing")

    def _on_connected(self, on: bool) -> None:
        self.position.reset()  # whatever turned it meanwhile, nobody saw
        if not on and self._running:
            self._end("Stopped: lost the rotator. No Stop could be sent, so it may finish its current "
                      "leg on its own.")
