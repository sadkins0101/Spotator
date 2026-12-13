# SPDX-License-Identifier: GPL-3.0-or-later
"""A GS-232A rotator controller over TCP: read the heading, turn, stop.

On a microHAM ARCO (firmware 4.2.B), measured:
- `C` answers `+0aaa` CR LF; `M` and `S` answer a bare CR. So replies are cut
  at CR, and the LF that follows is dropped from the start of the next one.
- Headings read 0-359. The ARCO wraps M past 359 rather than refusing it, so
  only 0-359 is ever sent. It picks the way round itself.
- Motion starts 1.2-2.0 s after M, cruises at ~9.7°/s, stops on the target or
  1° past, and the last degree can creep up to ~2 s after it seems to rest.

Every reply is read by its content rather than paired with a command: a
heading-shaped reply can only answer C, and CR alone is an M/S acknowledgement.
So a late reply can't be mistaken for the answer to the next command.

For the beam sweep, each heading reply is also timed: replies come in order,
so the k-th one answers the k-th C still waiting, and the reading was taken
somewhere between that C going out and its reply coming back. The midpoint is
the best guess when Wi-Fi holds one up for seconds.

The turn offset (Settings → Rotator, suggested by the beam sweeps) is added
to every turn sent and taken off every heading read, so every heading this
class gives or takes is where the beam points. Only the bytes on the wire
are the controller's own headings (raw_heading).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket

from . import gs232a

MAX_REPLY_BYTES = 64


class ReplySplitter:
    """Cuts the controller's byte stream into replies at CR."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        frames: list[bytes] = []
        while True:
            cut = self._buf.find(b"\r")
            if cut < 0:
                break
            frames.append(bytes(self._buf[:cut]).lstrip(b"\n"))
            del self._buf[: cut + 1]
        if len(self._buf) > MAX_REPLY_BYTES:  # no CR in sight: not a reply we know
            self._buf.clear()
        return frames

    def clear(self) -> None:
        self._buf.clear()


@dataclass(frozen=True)
class Frame:
    kind: str  # "heading", "ack", "error", "other"
    azimuth: int | None = None
    text: str = ""


def read_frame(frame: bytes) -> Frame:
    reply = gs232a.decode_reply("C", frame + b"\r")
    if reply.kind is gs232a.ReplyKind.EMPTY:
        return Frame("ack")
    if reply.kind is gs232a.ReplyKind.ERROR:
        return Frame("error", text=reply.body)
    if reply.kind in (gs232a.ReplyKind.AZIMUTH, gs232a.ReplyKind.AZ_EL) and reply.azimuth is not None:
        return Frame("heading", azimuth=reply.azimuth)
    return Frame("other", text=reply.body)


def turn_bytes(azimuth: int) -> bytes:
    if not isinstance(azimuth, int) or isinstance(azimuth, bool) or not 0 <= azimuth <= 359:
        raise ValueError(f"heading {azimuth!r} is outside 0-359")
    return gs232a.encode(gs232a.goto_azimuth(azimuth), b"\r", allow_motion=True)


STOP_BYTES = gs232a.encode(gs232a.all_stop(), b"\r")
READ_BYTES = gs232a.encode(gs232a.read_azimuth(), b"\r")


def circular_distance(a: int, b: int) -> int:
    d = abs(a - b) % 360
    return min(d, 360 - d)


class TurnWatch:
    """Says how a turn we asked for went. Pure; times in ms.

    - Arrived: within `on_target_deg` of the target and unchanged for
      `rest_ms`: 3 s, because on the ARCO the last degree can arrive up to ~2 s
      after motion seems to stop.
    - Stopped short: moved, then unchanged for `rest_ms` away from the target
      (the front panel, another program, or an end stop).
    - No movement: no change `no_start_ms` after M (motion starts by ~2 s).
    """

    def __init__(self, on_target_deg: int = 2, rest_ms: int = 3000, no_start_ms: int = 8000) -> None:
        self.on_target_deg = on_target_deg
        self.rest_ms = rest_ms
        self.no_start_ms = no_start_ms
        self.target: int | None = None
        self._sent_ms = 0
        self._moved = False
        self._last_az: int | None = None
        self._last_change_ms = 0

    def start(self, target: int, heading: int | None, now_ms: int) -> None:
        self.target = target
        self._sent_ms = now_ms
        self._moved = False
        self._last_az = heading
        self._last_change_ms = now_ms

    def cancel(self) -> None:
        self.target = None

    def heading(self, azimuth: int, now_ms: int) -> None:
        if self._last_az is not None and azimuth != self._last_az:
            self._moved = True
            self._last_change_ms = now_ms
        self._last_az = azimuth

    def verdict(self, now_ms: int) -> tuple[str, str] | None:
        """("arrived"|"short"|"stuck", text) once the turn has ended, else None."""
        if self.target is None or self._last_az is None:
            return None
        az, target = self._last_az, self.target
        resting = now_ms - self._last_change_ms >= self.rest_ms
        if circular_distance(az, target) <= self.on_target_deg:
            if resting and now_ms - self._sent_ms >= self.rest_ms:
                self.target = None
                return "arrived", f"Arrived at {az}°"
            return None
        if self._moved and resting:
            self.target = None
            return "short", f"Stopped at {az}°, short of {target}°: the front panel, another program or an end stop"
        if not self._moved and now_ms - self._sent_ms >= self.no_start_ms:
            self.target = None
            return "stuck", f"No movement {self.no_start_ms // 1000} s after the turn to {target}°: check the rotator"
        return None


class RotatorLink(QObject):
    """One GS-232A connection to a rotator controller (the ARCO allows four)."""

    headingChanged = Signal(int)
    headingRead = Signal(int, float)  # every reply: heading, when it was read (clock seconds)
    connectedChanged = Signal(bool)
    statusChanged = Signal(str)
    motionChanged = Signal(str)  # "Turning to 245°…", "Arrived at 245°", …
    turnSent = Signal(int)
    stopSent = Signal()
    offsetChanged = Signal(int)
    closing = Signal()
    """About to close or replace the connection: the last chance to send a Stop on it."""

    POLL_IDLE_MS = 1000
    POLL_TURNING_MS = 500
    POLL_SWEEP_MS = 250
    REPLY_TIMEOUT_MS = 2000
    RECONNECT_MS = 5000
    SENT_MEMORY_S = 6.0
    """A C unanswered this long is taken as never answered (replies have come up to 4 s late)."""

    def __init__(self, parent: QObject | None = None, watch: TurnWatch | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._mono = clock
        self._reads_waiting: deque[float] = deque()
        self._fast = False
        self._host = ""
        self._port = 4001
        self._name = "rotator"
        self._hint = ""
        self._wanted = False
        self._splitter = ReplySplitter()
        self._watch = watch or TurnWatch()
        self._clock = QElapsedTimer()
        self._clock.start()
        self._read_sent_ms: int | None = None
        self.heading: int | None = None
        """Where the beam points: the controller's heading with the turn offset taken off."""
        self.raw_heading: int | None = None
        """The controller's own heading, as it reports it."""
        self.offset = 0
        """The turn offset: added to every turn sent, taken off every heading read."""
        self.connected = False

        self._socket = QTcpSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_disconnected)
        self._socket.errorOccurred.connect(self._on_error)
        self._socket.readyRead.connect(self._on_ready_read)

        self._poll = QTimer(self)
        self._poll.timeout.connect(self._on_poll)
        self._reconnect = QTimer(self)
        self._reconnect.setSingleShot(True)
        self._reconnect.timeout.connect(self._open)

    # ── control ──
    def describe(self, name: str, hint: str = "") -> None:
        """The model's name for the status line, and a hint for when connecting fails."""
        self._name, self._hint = name or "rotator", hint

    @property
    def wanted(self) -> bool:
        """Connected, or trying to (connect_to called, disconnect_from not)."""
        return self._wanted

    def where(self) -> str:
        """The status-line form, such as "microHAM ARCO at 192.0.2.10:4001"."""
        return f"{self._name} at {self._host}:{self._port}"

    def set_fast_poll(self, on: bool) -> None:
        """Poll every POLL_SWEEP_MS, moving or not (a beam sweep), or back to normal."""
        self._fast = on
        if self._poll.isActive():
            self._start_poll(self.POLL_TURNING_MS if self._watch.target is not None else self.POLL_IDLE_MS)

    def connect_to(self, host: str, port: int) -> None:
        self.closing.emit()
        self._host, self._port = host.strip(), port
        # Drop any old connection quietly: its disconnect must not start a retry
        # that would later fire on the new, healthy connection.
        self._wanted = False
        self._socket.flush()  # a Stop just written still goes out
        self._socket.abort()
        self._reconnect.stop()
        self._wanted = True
        self._open()

    def disconnect_from(self) -> None:
        """Closes the connection. A turn in progress carries on: the controller finishes it."""
        self.closing.emit()
        self._wanted = False
        self._reconnect.stop()
        self._poll.stop()
        self._socket.flush()  # a Stop or Turn just written still goes out
        self._socket.abort()
        self._set_connected(False)
        self.statusChanged.emit("Not connected")

    def set_offset(self, degrees: int) -> None:
        """The turn offset, -180 to 180. A new one changes the heading at once (headingChanged)."""
        degrees = max(-180, min(180, int(degrees)))
        if degrees == self.offset:
            return
        self.offset = degrees
        self._watch.cancel()  # a turn under way was watched in the old headings
        self.offsetChanged.emit(degrees)
        if self.raw_heading is not None:
            self.heading = (self.raw_heading - degrees) % 360
            self.headingChanged.emit(self.heading)

    def raw(self, azimuth: int) -> int:
        """The controller's heading for a beam heading."""
        return (azimuth + self.offset) % 360

    def turn_to(self, azimuth: int) -> bool:
        """Turns the beam to azimuth: the controller to azimuth plus the turn offset."""
        if not self.connected:
            return False
        if not 0 <= azimuth <= 359:
            raise ValueError(f"heading {azimuth!r} is outside 0-359")
        data = turn_bytes(self.raw(azimuth))
        self._socket.write(data)
        self._watch.start(azimuth, self.heading, self._now())
        self._start_poll(self.POLL_TURNING_MS)
        self.motionChanged.emit(f"Turning to {azimuth}°…")
        self.turnSent.emit(azimuth)
        return True

    def stop(self) -> bool:
        if not self.connected:
            return False
        self._socket.write(STOP_BYTES)
        self._watch.cancel()
        self._start_poll(self.POLL_IDLE_MS)
        where = f" at {self.heading}°" if self.heading is not None else ""
        self.motionChanged.emit(f"Stopped{where}: it coasts a few degrees")
        self.stopSent.emit()
        return True

    # ── socket ──
    def _open(self) -> None:
        if not self._wanted or self._socket.state() != QAbstractSocket.SocketState.UnconnectedState:
            return
        if not self._host:
            self.statusChanged.emit("Set the rotator's address in Settings")
            return
        self.statusChanged.emit(f"Connecting to {self.where()}…")
        self._splitter.clear()
        self._socket.connectToHost(self._host, self._port)

    def _on_connected(self) -> None:
        self._read_sent_ms = None
        self._reads_waiting.clear()
        self._set_connected(True)
        self.statusChanged.emit(f"Connected to {self.where()}")
        self._start_poll(self.POLL_IDLE_MS)
        self._on_poll()

    def _on_disconnected(self) -> None:
        self._poll.stop()
        self._set_connected(False)
        if self._wanted:
            self.statusChanged.emit(f"Lost the {self.where()}; retrying…")
            self._reconnect.start(self.RECONNECT_MS)

    def _on_error(self, _error: QAbstractSocket.SocketError) -> None:
        if not self._wanted or self._socket.state() == QAbstractSocket.SocketState.ConnectedState:
            return
        self._poll.stop()
        self._set_connected(False)
        hint = f" {self._hint}" if self._hint else ""
        self.statusChanged.emit(
            f"No {self.where()} ({self._socket.errorString()}); retrying in "
            f"{self.RECONNECT_MS // 1000} s.{hint}")
        if not self._reconnect.isActive():
            self._reconnect.start(self.RECONNECT_MS)

    def _on_ready_read(self) -> None:
        for raw in self._splitter.feed(bytes(self._socket.readAll().data())):
            frame = read_frame(raw)
            if frame.kind == "heading" and frame.azimuth is not None:
                self._read_sent_ms = None
                self._take_heading(frame.azimuth, self._read_time())
            elif frame.kind == "error":
                self.motionChanged.emit("The rotator refused a command (?>)")

    def _on_poll(self) -> None:
        now = self._now()
        verdict = self._watch.verdict(now)
        if verdict is not None:
            self.motionChanged.emit(verdict[1])
            self._start_poll(self.POLL_IDLE_MS)
        if not self.connected:
            return
        if self._read_sent_ms is not None and now - self._read_sent_ms < self.REPLY_TIMEOUT_MS:
            return  # one C at a time
        self._read_sent_ms = now
        self._reads_waiting.append(self._mono())
        self._socket.write(READ_BYTES)

    def _start_poll(self, ms: int) -> None:
        self._poll.start(min(ms, self.POLL_SWEEP_MS) if self._fast else ms)

    def _read_time(self) -> float:
        """When the heading just received was read: midway between its C and its reply."""
        now = self._mono()
        waiting = self._reads_waiting
        while waiting and now - waiting[0] > self.SENT_MEMORY_S:
            waiting.popleft()
        return (waiting.popleft() + now) / 2 if waiting else now

    def _take_heading(self, raw: int, read_at: float) -> None:
        self.raw_heading = raw
        azimuth = (raw - self.offset) % 360
        self._watch.heading(azimuth, self._now())
        self.headingRead.emit(azimuth, read_at)
        if azimuth != self.heading:
            self.heading = azimuth
            self.headingChanged.emit(azimuth)

    def _set_connected(self, on: bool) -> None:
        if not on:
            # What we knew no longer holds: the controller may finish a turn on
            # its own, and the next heading read is the truth.
            target = self._watch.target
            self._watch.cancel()
            self.heading = self.raw_heading = None
            if target is not None:
                self.motionChanged.emit(
                    f"The connection ended during the turn to {target}°: the controller finishes it on its own")
        if on != self.connected:
            self.connected = on
            self.connectedChanged.emit(on)

    def _now(self) -> int:
        return int(self._clock.elapsed())
