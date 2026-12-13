# SPDX-License-Identifier: GPL-3.0-or-later
"""A beam sweep against fakes: the ARCO-like simulator and an AetherSDR-like TCI server.

Everything runs on one sped-up clock, so a sweep that takes a minute on the
real rotator takes a few seconds here. Polls, ticks and the meter's 200 ms
period are scaled down to match, so they keep their real spacing in sim time.
"""

from __future__ import annotations

import asyncio
import random
import threading
import time
from collections import deque

from conftest import wait_until
from sim import Gs232aSimulator, SimConfig
from websockets.sync.server import serve

from spotator import sweep
from spotator.rotator_link import RotatorLink
from spotator.sweeper import Sweeper
from spotator.tci import TciListener

ARCO = dict(arco_motion=True, reply_terminator=b"\r\n", move_ack=True, speed_deg_s=9.8, start_delay_s=1.5)


class ScaledClock:
    def __init__(self, scale: float) -> None:
        self.scale = scale
        self.t0 = time.monotonic()

    def __call__(self) -> float:
        return (time.monotonic() - self.t0) * self.scale


def pattern(heading: float, best: float) -> float:
    """A Yagi-ish pattern, dB: 60° between the -3 dB points, the back lobe 15 dB down."""
    d = sweep.circular_distance(heading, best)
    main = -3 * (d / 30) ** 2 if d <= 60 else -40
    back = -15 - 3 * ((180 - d) / 30) ** 2 if d >= 120 else -40
    return max(main, back, -28)


class FakeTci:
    """Sends rx_smeter for trx 0 (the beam on a carrier at `best`) and trx 1 (flat), like AetherSDR.

    The level is taken from the heading `lag_s` ago, standing in for the
    meter's throttle and AGC. gaps: (on, off) sim seconds, a signal that comes
    and goes, like CW: while it's off, the meter reads the noise floor.
    """

    NOISE_FLOOR = -105

    def __init__(self, rotator, clock: ScaledClock, best: float, lag_s: float = 0.4, noise: float = 1.0,
                 gaps: tuple[float, float] | None = None) -> None:
        self.rotator, self.clock, self.best = rotator, clock, best
        self.lag_s, self.noise, self.gaps = lag_s, noise, gaps
        self.quiet = threading.Event()
        self.done = threading.Event()
        self.received: list[str] = []
        self._rng = random.Random(11)
        self._server = None

    def _handler(self, ws) -> None:
        ws.send("protocol:ExpertSDR3,2.0;device:AetherSDR;active_slice:0,A;ready;")
        history: deque[tuple[float, float]] = deque(maxlen=400)
        period = 0.2 / self.clock.scale
        while not self.done.is_set():
            now = self.clock()
            history.append((now, self.rotator.heading()))
            lagged = next((h for t, h in reversed(history) if t <= now - self.lag_s), history[0][1])
            level = -70 + pattern(lagged, self.best) + self._rng.uniform(-self.noise, self.noise)
            if self.gaps is not None and now % sum(self.gaps) >= self.gaps[0]:
                level = self.NOISE_FLOOR + self._rng.uniform(-self.noise, self.noise)
            if not self.quiet.is_set():
                try:
                    ws.send(f"rx_smeter:0,{int(round(level))};rx_smeter:1,-101;")
                except Exception:
                    return
            try:
                self.received.append(ws.recv(timeout=period))
            except TimeoutError:
                pass
            except Exception:
                return

    def __enter__(self) -> FakeTci:
        self._server = serve(self._handler, "127.0.0.1", 0)
        self.port = self._server.socket.getsockname()[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.done.set()
        self._server.shutdown()


class Rig:
    def __init__(self, scale: float = 10.0, best: float = 130.0, gaps: tuple[float, float] | None = None,
                 **sim_config) -> None:
        self.clock = ScaledClock(scale)
        cfg = dict(ARCO)
        cfg.update(sim_config)
        self.loop = asyncio.new_event_loop()
        self.sim = Gs232aSimulator(SimConfig(**cfg), clock=self.clock)
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.tci = FakeTci(self.sim.rotator, self.clock, best, gaps=gaps)
        self.scale = scale

    def __enter__(self) -> Rig:
        self.thread.start()
        asyncio.run_coroutine_threadsafe(self.sim.start(), self.loop).result(5)
        self.tci.__enter__()
        s = self.scale
        self.link = RotatorLink(clock=self.clock)
        self.link.POLL_IDLE_MS = max(5, int(1000 / s))
        self.link.POLL_TURNING_MS = max(5, int(500 / s))
        self.link.POLL_SWEEP_MS = max(5, int(250 / s))
        self.sweeper = Sweeper(self.link, clock=self.clock)
        self.sweeper.TICK_MS = max(5, int(100 / s))
        self.listener = TciListener(clock=self.clock)
        self.listener.meterRead.connect(self.sweeper.meter)
        self.listener.activeSlice.connect(self.sweeper.active_slice)
        self.statuses: list[str] = []
        self.sweeper.statusChanged.connect(self.statuses.append)
        self.link.connect_to("127.0.0.1", self.sim.lan_port)
        self.listener.start(f"ws://127.0.0.1:{self.tci.port}")
        assert wait_until(lambda: self.link.heading is not None and self.sweeper.why_not(0) is None, 6000), \
            self.sweeper.why_not(0)
        return self

    def __exit__(self, *exc) -> None:
        self.link.disconnect_from()
        self.listener.stop()
        self.tci.__exit__()
        asyncio.run_coroutine_threadsafe(self.sim.stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    def run(self, plan: sweep.Plan, sim_seconds: float, trx: int = 0) -> str:
        assert self.sweeper.start(plan, trx)
        assert wait_until(lambda: not self.sweeper.running, int(sim_seconds / self.scale * 1000))
        return self.sweeper.status

    def wait_sim(self, sim_seconds: float) -> None:
        wait_until(lambda: False, int(sim_seconds / self.scale * 1000))

    def mech(self) -> float:
        return self.sim.rotator.p
