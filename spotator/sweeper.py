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
  Turn is the operator's new instruction, so the sweep just steps aside.
- A lost connection can't carry an S: the sweep ends and says so.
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
        self.status = ""
        self._running = False
        self._own = False
        self._index = 0
        self._watch: sweep.PassWatch | None = None
        self._data: list[sweep.PassData] = []
        self._last_meter = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        link.headingRead.connect(self._on_heading)
        link.connectedChanged.connect(self._on_connected)
        link.turnSent.connect(self._on_turn_sent)
        link.stopSent.connect(self._on_stop_sent)
        link.closing.connect(self._on_closing)

    @property
    def running(self) -> bool:
        return self._running

    # ── inputs ──
    def meter(self, trx: int, dbm: float, t: float) -> None:
        self.meters.meter(trx, dbm, t)
        if self._running and trx == self.trx:
            self._last_meter = t
            if self._measuring():
                self._data[-1].meter.append((t, dbm))

    def active_slice(self, trx: int, letter: str) -> None:
        self.meters.active(trx, letter)

    # ── control ──
    def why_not(self, trx: int | None) -> str | None:
        """Why a sweep on this slice can't start now, or None if it can."""
        if self._running:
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
        self.plan, self.trx, self.result = plan, trx, None
        self._data = []
        self._index = 0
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

    def live(self) -> sweep.Result | None:
        """The readings so far, for a plot that fills in as the sweep goes."""
        if self._running:
            return self._analyze()
        return self.result

    # ── passes ──
    def _begin_pass(self) -> None:
        assert self.plan is not None
        p = self.plan.passes[self._index]
        heading = self.link.heading
        if heading is None:
            self.abort("lost the rotator's heading")
            return
        now = self.clock()
        self._watch = sweep.PassWatch(p, heading, now)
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
                and self.plan.passes[self._index].measure)

    def _tick(self) -> None:
        if not self._running or self._watch is None or self.plan is None:
            return
        now = self.clock()
        if self._measuring() and now - self._last_meter > sweep.METER_STALE_S:
            self.abort(f"no S-meter readings for {sweep.METER_STALE_S:.0f} s (is AetherSDR's TCI still on?)")
            return
        action = self._watch.check(now)
        if isinstance(action, sweep.Send):
            self._send(action.heading)
        elif isinstance(action, sweep.Failed):
            self.abort(action.text)
        elif isinstance(action, sweep.Arrived):
            self._index += 1
            if self._index < len(self.plan.passes):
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
        if result.at_edge:
            text += " The beam doesn't fall away on both sides inside the sector, so the peak may be outside it: " \
                    "try a wider sweep."
        self._end(text)

    def _end(self, text: str) -> None:
        if self._data:
            self.result = self._analyze()
        self._running = False
        self._watch = None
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
        return sweep.analyze(cw, acw, self.plan.span if self.plan else None)

    def _say(self, text: str) -> None:
        self.status = text
        self.statusChanged.emit(text)

    # ── the link ──
    def _on_heading(self, azimuth: int, t: float) -> None:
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

    def _on_closing(self) -> None:
        self.abort("the rotator connection is closing")

    def _on_connected(self, on: bool) -> None:
        if not on and self._running:
            self._end("Stopped: lost the rotator. No Stop could be sent, so it may finish its current "
                      "leg on its own.")
