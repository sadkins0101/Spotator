# SPDX-License-Identifier: GPL-3.0-or-later
"""Spot clicks from a TCI server, such as AetherSDR's.

AetherSDR's TCI server (ws://localhost:50001 by default) tells every connected
client when the operator clicks a spot, in two forms, one after the other
(src/core/TciServer.cpp, broadcastSpotClicked):

    clicked_on_spot:CALL,FREQ_HZ;
    rx_clicked_on_spot:TRX,CHANNEL,CALL,FREQ_HZ;

A client needs no handshake to hear them: being connected is enough. For the
beam sweep it also reads two more that AetherSDR broadcasts to every client:

    rx_smeter:TRX,DBM;          each slice's S-meter, every 200 ms
    active_slice:TRX,LETTER;    the slice focused in AetherSDR (from 26.7.4)

The parsing here is pure. TciListener runs a websockets client in a thread and
hands what it hears to Qt as signals; it only listens and never sends a command.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

# A TCI command line is short. Anything longer is not one we read.
MAX_COMMAND_CHARS = 512


@dataclass(frozen=True)
class SpotClick:
    call: str
    freq_hz: int
    trx: int | None = None


@dataclass(frozen=True)
class Meter:
    """One S-meter reading: rx_smeter:TRX,DBM; (or TRX,CHANNEL,DBM; from other servers)."""

    trx: int
    dbm: float


@dataclass(frozen=True)
class ActiveSlice:
    """The slice focused in AetherSDR: active_slice:TRX,LETTER;"""

    trx: int
    letter: str


Event = SpotClick | Meter | ActiveSlice


def _parse_command(command: str) -> Event | None:
    name, sep, args = command.partition(":")
    if not sep:
        return None
    name = name.strip().lower()
    fields = [f.strip() for f in args.split(",")]
    if name == "rx_smeter":
        return _parse_meter(fields)
    if name == "active_slice":
        if not fields or not _digits(fields[0]):
            return None
        letter = fields[1] if len(fields) > 1 else ""
        letter = letter.upper() if letter.isascii() and letter.isalnum() and len(letter) <= 2 else ""
        return ActiveSlice(int(fields[0]), letter)
    if name == "clicked_on_spot" and len(fields) == 2:
        call, freq = fields
        trx = None
    elif name == "rx_clicked_on_spot" and len(fields) == 4:
        trx_text, _channel, call, freq = fields
        if not _digits(trx_text):
            return None
        trx = int(trx_text)
    else:
        return None
    call = call.upper()
    if not call or not _digits(freq) or int(freq) <= 0:
        return None
    return SpotClick(call=call, freq_hz=int(freq), trx=trx)


def _parse_meter(fields: list[str]) -> Meter | None:
    if len(fields) == 2:
        trx, value = fields
    elif len(fields) == 3 and fields[1] == "0":  # the main receiver only
        trx, _channel, value = fields
    else:
        return None
    if not _digits(trx) or not value.isascii():
        return None
    try:
        dbm = float(value)
    except ValueError:
        return None
    if not math.isfinite(dbm) or not -200.0 < dbm < 50.0:
        return None
    return Meter(int(trx), dbm)


def _digits(text: str) -> bool:
    """ASCII 0-9 only: str.isdigit() also passes "²", which int() refuses."""
    return text.isascii() and text.isdigit()


def parse_events(message: str) -> list[Event]:
    """Every spot click, S-meter reading and focus change in one TCI text message.

    A message may hold several ';'-ended commands; anything else is skipped.
    """
    events: list[Event] = []
    for command in message.split(";"):
        command = command.strip()
        if not command or len(command) > MAX_COMMAND_CHARS:
            continue
        event = _parse_command(command)
        if event is not None:
            events.append(event)
    return events


def parse_spot_clicks(message: str) -> list[SpotClick]:
    """Every spot click in one TCI text message."""
    return [e for e in parse_events(message) if isinstance(e, SpotClick)]


class ClickDeduper:
    """One click arrives twice (clicked_on_spot, then rx_clicked_on_spot). Pass it on once.

    The same call and frequency again within `window_s` is the same click. A
    real second click on the same spot after that is a new one.
    """

    def __init__(self, window_s: float = 2.0) -> None:
        self.window_s = window_s
        self._last: tuple[str, int] | None = None
        self._last_at = float("-inf")

    def accept(self, click: SpotClick, now_s: float) -> bool:
        key = (click.call, click.freq_hz)
        if key == self._last and now_s - self._last_at < self.window_s:
            return False
        self._last, self._last_at = key, now_s
        return True


# ── Qt ──────────────────────────────────────────────────────────────────────


class TciListener(QObject):
    """Stays connected to a TCI server and reports spot clicks and S-meter readings. Sends nothing.

    The socket lives in a worker thread; signals reach Qt receivers queued.
    Each meter reading carries the time it arrived, on `clock`, the same
    monotonic clock as the rotator's heading readings.
    """

    spotClicked = Signal(object)  # SpotClick
    meterRead = Signal(int, float, float)  # trx, dBm, time it arrived
    activeSlice = Signal(int, str)  # trx, letter
    statusChanged = Signal(str)
    connectedChanged = Signal(bool)

    BACKOFF_S = (2, 4, 8, 15, 30)
    OPEN_TIMEOUT_S = 5.0
    # Big enough for any text line; binary audio/IQ is never asked for.
    MAX_MESSAGE_BYTES = 1 << 20

    def __init__(self, parent: QObject | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status = "Not connected"

    def start(self, url: str) -> None:
        self.stop()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(url, self._stop), name="tci-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # No join: a connect in progress can take seconds to give up, and the GUI
        # must not wait for it. The thread is a daemon and says nothing once stopped.
        self._thread = None
        self._set_status("Not connected")

    def _run(self, url: str, stop: threading.Event) -> None:
        def say(text: str) -> None:
            if not stop.is_set():
                self._set_status(text)

        def connected(on: bool) -> None:
            if not stop.is_set():
                self.connectedChanged.emit(on)

        deduper = ClickDeduper()
        attempt = 0
        while not stop.is_set():
            say(f"Connecting to {url}…")
            try:
                with connect(url, open_timeout=self.OPEN_TIMEOUT_S,
                             max_size=self.MAX_MESSAGE_BYTES) as ws:
                    attempt = 0
                    say(f"Listening to {url}")
                    connected(True)
                    while not stop.is_set():
                        try:
                            message = ws.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        if isinstance(message, str):
                            self._hand_on(message, deduper, stop)
            except (OSError, TimeoutError, WebSocketException, ValueError) as exc:
                if stop.is_set():
                    break
                delay = self.BACKOFF_S[min(attempt, len(self.BACKOFF_S) - 1)]
                attempt += 1
                connected(False)
                say(f"No TCI server at {url} ({_why(exc)}); retrying in {delay} s. "
                    "Is TCI on in AetherSDR?")
                stop.wait(delay)
                continue
            connected(False)
            if not stop.is_set():
                say(f"TCI server at {url} closed the connection; reconnecting…")
                stop.wait(self.BACKOFF_S[0])

    def _hand_on(self, message: str, deduper: ClickDeduper, stop: threading.Event) -> None:
        now = self._clock()
        for event in parse_events(message):
            if stop.is_set():
                return
            if isinstance(event, Meter):
                self.meterRead.emit(event.trx, event.dbm, now)
            elif isinstance(event, ActiveSlice):
                self.activeSlice.emit(event.trx, event.letter)
            elif deduper.accept(event, time.monotonic()):
                self.spotClicked.emit(event)

    def _set_status(self, text: str) -> None:
        self.status = text
        self.statusChanged.emit(text)


def _why(exc: BaseException) -> str:
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    if isinstance(exc, TimeoutError):
        return "timed out"
    text = str(exc).strip()
    return text[:80] if text else type(exc).__name__
