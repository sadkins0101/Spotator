# SPDX-License-Identifier: GPL-3.0-or-later
"""A fake GS-232A rotator controller over TCP, for tests.

It is not a faithful model of the microHAM ARCO or any other controller. Its
options (reply terminator, speed, start delay, move acknowledgements) let a
test produce the behaviours the client has to cope with.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

__all__ = ["ArcoRotator", "Gs232aSimulator", "SimConfig", "Rotator"]

MOVE_AND_STOP = set("SAERLUDMWX")


@dataclass
class SimConfig:
    reply_terminator: bytes = b"\r"
    speed_deg_s: float = 6.0
    azimuth: float = 180.0
    elevation: float = 0.0
    start_delay_s: float = 0.0
    """Time between a move command and the heading starting to change, as with
    a brake release and ramp. Measured on a microHAM ARCO (firmware 4.2.B): about 1.7 s."""
    move_ack: bool = False
    """Answer move and stop commands with a bare CR, as the ARCO (firmware 4.2.B) does
    (seen for M and S; assumed for the others)."""
    arco_motion: bool = False
    """Move like the measured ARCO instead (ArcoRotator): ramps, a 450° range and its own choice of route."""
    accel_deg_s2: float = 2.2
    stop_decel_deg_s2: float = 4.0
    mech_start: float | None = None
    """ArcoRotator: where it starts on its 450° range (-225 to 225), for a side of the overlap; else `azimuth`."""
    half_range: float = 225.0
    """ArcoRotator: how far it turns each way from north; 225 for 450°, 180 for a 360° rotator stopping at south."""
    late_every: int = 0
    """Hold every n-th C reply back by late_s, so later replies queue behind it, as over Wi-Fi."""
    late_s: float = 0.0


class Rotator:
    """Rotator state: moves toward a target at a fixed speed."""

    def __init__(self, az: float, el: float, speed: float, clock: Callable[[], float], start_delay: float = 0.0) -> None:
        self.clock = clock
        self.az, self.el = az, el
        self.speed = speed
        self.scale = 1.0
        self.start_delay = start_delay
        self.target_az: float | None = None
        self.target_el: float | None = None
        self._t = clock()
        self._hold_until = self._t

    def _advance(self) -> None:
        now = self.clock()
        step = self.speed * self.scale * max(0.0, now - max(self._t, self._hold_until))
        self._t = now

        def move(cur: float, tgt: float | None) -> tuple[float, float | None]:
            if tgt is None:
                return cur, None
            if abs(tgt - cur) <= step:
                return tgt, None
            return cur + step * (1 if tgt > cur else -1), tgt

        self.az, self.target_az = move(self.az, self.target_az)
        self.el, self.target_el = move(self.el, self.target_el)

    def position(self) -> tuple[int, int]:
        self._advance()
        return round(self.az), round(self.el)

    def goto(self, az: float | None = None, el: float | None = None) -> None:
        self._advance()
        if self.target_az is None and self.target_el is None:  # starting from rest
            self._hold_until = self.clock() + self.start_delay
        if az is not None:
            self.target_az = az
        if el is not None:
            self.target_el = el

    def stop(self, az: bool = True, el: bool = True) -> None:
        self._advance()
        if az:
            self.target_az = None
        if el:
            self.target_el = None

    @property
    def moving(self) -> bool:
        self._advance()
        return self.target_az is not None or self.target_el is not None


class ArcoRotator:
    """Moves like the measured microHAM ARCO with a 450° Yaesu rotator centred on north.

    - The rotator's mechanical angle runs from -225 to 225; C reads it mod 360.
    - M picks the nearer of the angles in range that read as the target: the
      short way round unless an end stop is in the way. M past 359 wraps.
    - From rest, motion starts after start_delay, ramps up to `speed` at
      `accel`, and slows to land on the target. A new M while moving keeps
      going (or slows and reverses). S slows to a stop at stop_decel.

    Thread-safe: a fake TCI server in another thread reads the heading.
    """

    LO, HI = -225.0, 225.0
    DT = 0.01

    def __init__(self, cfg: SimConfig, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.vmax = cfg.speed_deg_s
        self.accel = cfg.accel_deg_s2
        self.stop_decel = cfg.stop_decel_deg_s2
        self.start_delay = cfg.start_delay_s
        self.LO, self.HI = -cfg.half_range, cfg.half_range
        start = cfg.mech_start if cfg.mech_start is not None else cfg.azimuth
        if start > self.HI:
            start -= 360
        self.p = float(start)
        self.v = 0.0
        self.target: float | None = None
        self.stopping = False
        self.el = 0.0
        self._t = clock()
        self._hold_until = self._t
        self._lock = threading.RLock()
        self.history: list[tuple[float, float]] = []
        """(time, mechanical angle) after each advance, for tests."""

    def heading(self) -> float:
        with self._lock:
            self._advance()
            return self.p % 360

    def position(self) -> tuple[int, int]:
        with self._lock:
            self._advance()
            return round(self.p) % 360, 0

    def goto(self, az: float | None = None, el: float | None = None) -> None:
        if az is None:
            return
        with self._lock:
            self._advance()
            t = az % 360
            options = [c for c in (t - 360, t, t + 360) if self.LO <= c <= self.HI]
            if not options:
                return
            if self.v == 0 and self.target is None:
                self._hold_until = self.clock() + self.start_delay
            self.target = min(options, key=lambda c: abs(c - self.p))
            self.stopping = False

    def stop(self, az: bool = True, el: bool = True) -> None:
        with self._lock:
            self._advance()
            if az:
                self.target = None
                self.stopping = self.v != 0

    @property
    def moving(self) -> bool:
        with self._lock:
            self._advance()
            return self.target is not None or self.v != 0

    def _advance(self) -> None:
        now = self.clock()
        while self._t < now:
            dt = min(self.DT, now - self._t)
            self._t += dt
            if self._t < self._hold_until:
                continue
            self._step(dt)
        self.history.append((now, self.p))
        if len(self.history) > 20000:
            del self.history[:10000]

    def _step(self, dt: float) -> None:
        if self.target is None:
            if self.v != 0:  # stopping: slow to rest
                speed = max(0.0, abs(self.v) - self.stop_decel * dt)
                self.v = speed if self.v > 0 else -speed
                self.p += self.v * dt
            self.stopping = self.v != 0
        else:
            dist = self.target - self.p
            way = 1.0 if dist > 0 else -1.0
            if self.v * way < 0:  # moving away: slow down first
                speed = max(0.0, abs(self.v) - self.accel * dt)
                self.v = speed * (1.0 if self.v > 0 else -1.0)
            else:
                speed = abs(self.v)
                braking = speed * speed / (2 * self.accel)
                if abs(dist) <= braking + 0.05:
                    speed = max(0.6, speed - self.accel * dt)
                else:
                    speed = min(self.vmax, speed + self.accel * dt)
                self.v = speed * way
            new = self.p + self.v * dt
            if (self.target - new) * (self.target - self.p) <= 0 and self.v * way > 0:
                self.p, self.v, self.target = self.target, 0.0, None
                return
            self.p = new
        if not self.LO <= self.p <= self.HI:  # the end stop
            self.p = min(self.HI, max(self.LO, self.p))
            self.v, self.target = 0.0, None


@dataclass
class Gs232aSimulator:
    config: SimConfig = field(default_factory=SimConfig)
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        c = self.config
        if c.arco_motion:
            self.rotator: Rotator | ArcoRotator = ArcoRotator(c, self.clock)
        else:
            self.rotator = Rotator(c.azimuth, c.elevation, c.speed_deg_s, self.clock, c.start_delay_s)
        self._replies = 0
        self.log: list[str] = []
        """Every command received, in order."""
        self.moves: list[tuple[str, int]] = []
        """Each M and S received, with the heading when it came."""
        self._writers: list[asyncio.StreamWriter] = []
        self._tasks: set[asyncio.Task] = set()
        self._server: asyncio.base_events.Server | None = None
        self.lan_port: int | None = None

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, host, port)
        self.lan_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in list(self._writers):
            writer.close()
        for task in list(self._tasks):  # a held (late) reply may still be waiting
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def commands(self) -> list[str]:
        return list(self.log)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        cfg = self.config
        self._writers.append(writer)
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        buf = b""
        try:
            while data := await reader.read(1024):
                buf += data
                while (m := re.search(rb"[\r\n]", buf)) is not None:
                    line, buf = buf[: m.start()], buf[m.end():]
                    if not line.strip():
                        continue
                    command = line.decode("ascii", errors="replace").strip().upper()
                    reply = self._handle(command)
                    if reply is not None:
                        self._replies += 1
                        if cfg.late_every and self._replies % cfg.late_every == 0:
                            await asyncio.sleep(cfg.late_s)  # later commands wait behind it
                        writer.write(reply.encode("ascii") + cfg.reply_terminator)
                    elif cfg.move_ack and command[:1] in MOVE_AND_STOP:
                        writer.write(b"\r")
                await writer.drain()
        except OSError:
            pass
        finally:
            if writer in self._writers:
                self._writers.remove(writer)
            self._tasks.discard(task)
            writer.close()

    def _handle(self, cmd: str) -> str | None:
        self.log.append(cmd)
        rot = self.rotator
        az, el = rot.position()
        if cmd[:1] in ("M", "S"):
            self.moves.append((cmd, az))
        if cmd == "C":
            return f"+0{az:03d}"
        if cmd == "C2":
            return f"+0{az:03d}+0{el:03d}"
        if cmd == "B":
            return f"+0{el:03d}"
        if cmd == "S":
            rot.stop()
            return None
        if cmd == "A":
            rot.stop(el=False)
            return None
        if cmd == "E":
            rot.stop(az=False)
            return None
        if cmd == "R":
            rot.goto(az=450)
            return None
        if cmd == "L":
            rot.goto(az=0)
            return None
        if cmd == "U":
            rot.goto(el=180)
            return None
        if cmd == "D":
            rot.goto(el=0)
            return None
        if m := re.fullmatch(r"M(\d{3})", cmd):
            target = int(m.group(1))
            if target > 450:
                return "?>"
            rot.goto(az=target)
            return None
        if m := re.fullmatch(r"W(\d{3}) (\d{3})", cmd):
            a, e = int(m.group(1)), int(m.group(2))
            if a > 450 or e > 180:
                return "?>"
            rot.goto(az=a, el=e)
            return None
        if m := re.fullmatch(r"X([1-4])", cmd):
            rot.scale = int(m.group(1)) / 4
            return None
        if cmd == "H":
            return "GS-232A SIMULATOR (not a real controller)"
        return "?>"
