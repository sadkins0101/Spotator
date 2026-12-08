# SPDX-License-Identifier: GPL-3.0-or-later
"""A fake GS-232A rotator controller over TCP, for tests.

It is not a faithful model of the microHAM ARCO or any other controller. Its
options (reply terminator, speed, start delay, move acknowledgements) let a
test produce the behaviours the client has to cope with.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

__all__ = ["Gs232aSimulator", "SimConfig", "Rotator"]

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


@dataclass
class Gs232aSimulator:
    config: SimConfig = field(default_factory=SimConfig)
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        c = self.config
        self.rotator = Rotator(c.azimuth, c.elevation, c.speed_deg_s, self.clock, c.start_delay_s)
        self.log: list[str] = []
        """Every command received, in order."""
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.base_events.Server | None = None
        self.lan_port: int | None = None

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, host, port)
        self.lan_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in list(self._writers):
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def commands(self) -> list[str]:
        return list(self.log)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        cfg = self.config
        self._writers.append(writer)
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
                        writer.write(reply.encode("ascii") + cfg.reply_terminator)
                    elif cfg.move_ack and command[:1] in MOVE_AND_STOP:
                        writer.write(b"\r")
                await writer.drain()
        except OSError:
            pass
        finally:
            if writer in self._writers:
                self._writers.remove(writer)
            writer.close()

    def _handle(self, cmd: str) -> str | None:
        self.log.append(cmd)
        rot = self.rotator
        az, el = rot.position()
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
