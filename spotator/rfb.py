# SPDX-License-Identifier: GPL-3.0-or-later
"""RFB (VNC) client protocol as a socket-free state machine.

Feed it whatever bytes arrived (any split, even one byte at a time); it returns
the bytes to send back and the events it decoded. RFB is RFC 6143.

Supported: versions 3.3, 3.7 and 3.8; security None (1) and VNC password (2);
Raw and CopyRect rectangles and the DesktopSize pseudo-encoding. The client
asks for 32-bit true colour with red at bit 16, green at 8 and blue at 0, so a
Raw rectangle's bytes go straight into a QImage Format_RGB32 (after the unused
byte is set to 0xFF).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import Enum, auto

from .vncauth import vnc_auth_response

SECURITY_NONE = 1
SECURITY_VNC = 2

ENCODING_RAW = 0
ENCODING_COPYRECT = 1
ENCODING_DESKTOP_SIZE = -223

BYTES_PER_PIXEL = 4
# Limits on what a server may make us allocate.
MAX_DIMENSION = 8192
MAX_TEXT = 1 << 20


# ── Events ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Connected:
    width: int
    height: int
    name: str


@dataclass(frozen=True)
class Resized:
    width: int
    height: int


@dataclass(frozen=True)
class RawRect:
    x: int
    y: int
    width: int
    height: int
    pixels: bytes
    """width * height * 4 bytes, rows top to bottom, in the pixel format we asked for."""


@dataclass(frozen=True)
class CopyRect:
    x: int
    y: int
    width: int
    height: int
    src_x: int
    src_y: int


@dataclass(frozen=True)
class UpdateDone:
    """The end of one FramebufferUpdate: every rectangle in it has been delivered."""


@dataclass(frozen=True)
class Bell:
    pass


@dataclass(frozen=True)
class Failed:
    reason: str


Event = Connected | Resized | RawRect | CopyRect | UpdateDone | Bell | Failed


# ── Client → server messages ────────────────────────────────────────────────


def set_pixel_format(big_endian: bool = False) -> bytes:
    pixel_format = struct.pack(
        ">BBBBHHHBBB3x", 32, 24, int(big_endian), 1, 255, 255, 255, 16, 8, 0
    )
    return struct.pack(">B3x", 0) + pixel_format


def set_encodings(encodings: tuple[int, ...] = (ENCODING_COPYRECT, ENCODING_RAW, ENCODING_DESKTOP_SIZE)) -> bytes:
    return struct.pack(f">BxH{len(encodings)}i", 2, len(encodings), *encodings)


def framebuffer_update_request(incremental: bool, x: int, y: int, width: int, height: int) -> bytes:
    return struct.pack(">BBHHHH", 3, int(incremental), x, y, width, height)


def _u16(value: int) -> int:
    return max(0, min(0xFFFF, int(value)))


def pointer_event(buttons: int, x: int, y: int) -> bytes:
    """Buttons: bit 0 left, bit 1 middle, bit 2 right."""
    return struct.pack(">BBHH", 5, buttons & 0xFF, _u16(x), _u16(y))


def key_event(down: bool, keysym: int) -> bytes:
    return struct.pack(">BBxxI", 4, int(down), keysym & 0xFFFFFFFF)


# ── The state machine ───────────────────────────────────────────────────────


class _State(Enum):
    VERSION = auto()
    SECURITY_TYPES = auto()  # 3.7 / 3.8: count, then a list
    SECURITY_33 = auto()  # 3.3: one u32 chosen by the server
    FAILURE_REASON = auto()  # a u32 length and text, then fail
    CHALLENGE = auto()
    SECURITY_RESULT = auto()
    SERVER_INIT = auto()
    NORMAL = auto()
    CLOSED = auto()


class RfbProtocol:
    """One RFB client connection. Create a new one for each connection."""

    def __init__(self, password: str = "", *, big_endian: bool = False) -> None:
        self._password = password
        self._big_endian = big_endian
        self._buf = bytearray()
        self._state = _State.VERSION
        self._minor = 8
        self._failure_prefix = ""
        self.width = 0
        self.height = 0
        self.name = ""
        # Within a FramebufferUpdate: rectangles still to read.
        self._rects_left = 0

    @property
    def connected(self) -> bool:
        return self._state is _State.NORMAL

    @property
    def closed(self) -> bool:
        return self._state is _State.CLOSED

    def feed(self, data: bytes) -> tuple[bytes, list[Event]]:
        """Take received bytes; return (bytes to send, events)."""
        out = bytearray()
        events: list[Event] = []
        if self._state is _State.CLOSED:
            return b"", events
        self._buf += data
        while self._state is not _State.CLOSED and self._step(out, events):
            pass
        return bytes(out), events

    # Each step consumes one complete unit and returns True, or returns
    # False when more bytes are needed.

    def _take(self, n: int) -> bytes | None:
        if len(self._buf) < n:
            return None
        chunk = bytes(self._buf[:n])
        del self._buf[:n]
        return chunk

    def _peek(self, n: int) -> bytes | None:
        return bytes(self._buf[:n]) if len(self._buf) >= n else None

    def _fail(self, events: list[Event], reason: str) -> bool:
        self._state = _State.CLOSED
        self._buf.clear()
        events.append(Failed(reason))
        return False

    def _step(self, out: bytearray, events: list[Event]) -> bool:
        state = self._state
        if state is _State.VERSION:
            return self._read_version(out, events)
        if state is _State.SECURITY_TYPES:
            return self._read_security_types(out, events)
        if state is _State.SECURITY_33:
            return self._read_security_33(out, events)
        if state is _State.FAILURE_REASON:
            return self._read_failure_reason(events)
        if state is _State.CHALLENGE:
            challenge = self._take(16)
            if challenge is None:
                return False
            out += vnc_auth_response(self._password, challenge)
            self._state = _State.SECURITY_RESULT
            return True
        if state is _State.SECURITY_RESULT:
            return self._read_security_result(out, events)
        if state is _State.SERVER_INIT:
            return self._read_server_init(out, events)
        if state is _State.NORMAL:
            return self._read_server_message(events)
        return False

    def _read_version(self, out: bytearray, events: list[Event]) -> bool:
        raw = self._take(12)
        if raw is None:
            return False
        try:
            text = raw.decode("ascii")
            if not (text.startswith("RFB ") and text[7] == "." and text.endswith("\n")):
                raise ValueError
            major, minor = int(text[4:7]), int(text[8:11])
        except (UnicodeDecodeError, ValueError):
            return self._fail(events, f"not a VNC server (it sent {raw!r})")
        if major < 3:
            return self._fail(events, f"VNC protocol {major}.{minor} is too old")
        if major > 3 or minor >= 8:
            self._minor = 8
        elif minor == 7:
            self._minor = 7
        else:
            self._minor = 3
        out += f"RFB 003.{self._minor:03d}\n".encode("ascii")
        self._state = _State.SECURITY_33 if self._minor == 3 else _State.SECURITY_TYPES
        return True

    def _read_security_types(self, out: bytearray, events: list[Event]) -> bool:
        head = self._peek(1)
        if head is None:
            return False
        count = head[0]
        if count == 0:
            del self._buf[:1]
            self._failure_prefix = "the server refused the connection"
            self._state = _State.FAILURE_REASON
            return True
        body = self._take(1 + count)
        if body is None:
            return False
        offered = list(body[1:])
        if SECURITY_NONE in offered:
            chosen = SECURITY_NONE
        elif SECURITY_VNC in offered:
            chosen = SECURITY_VNC
        else:
            return self._fail(
                events,
                f"the server offers security types {offered}; this viewer supports "
                "only None (1) and VNC password (2)",
            )
        out += bytes([chosen])
        if chosen == SECURITY_VNC:
            self._state = _State.CHALLENGE
        elif self._minor >= 8:
            self._state = _State.SECURITY_RESULT
        else:
            self._send_client_init(out)
        return True

    def _read_security_33(self, out: bytearray, events: list[Event]) -> bool:
        raw = self._take(4)
        if raw is None:
            return False
        (kind,) = struct.unpack(">I", raw)
        if kind == 0:
            self._failure_prefix = "the server refused the connection"
            self._state = _State.FAILURE_REASON
        elif kind == SECURITY_NONE:
            self._send_client_init(out)
        elif kind == SECURITY_VNC:
            self._state = _State.CHALLENGE
        else:
            return self._fail(events, f"the server wants security type {kind}, which this viewer lacks")
        return True

    def _read_failure_reason(self, events: list[Event]) -> bool:
        head = self._peek(4)
        if head is None:
            return False
        (length,) = struct.unpack(">I", head)
        if length > MAX_TEXT:
            return self._fail(events, self._failure_prefix)
        raw = self._take(4 + length)
        if raw is None:
            return False
        reason = raw[4:].decode("utf-8", errors="replace").strip()
        return self._fail(events, f"{self._failure_prefix}: {reason}" if reason else self._failure_prefix)

    def _read_security_result(self, out: bytearray, events: list[Event]) -> bool:
        raw = self._take(4)
        if raw is None:
            return False
        (result,) = struct.unpack(">I", raw)
        if result == 0:
            self._send_client_init(out)
            return True
        if self._minor >= 8:
            self._failure_prefix = "the password was refused"
            self._state = _State.FAILURE_REASON
            return True
        return self._fail(events, "the password was refused")

    def _send_client_init(self, out: bytearray) -> None:
        out += b"\x01"  # shared: don't disconnect other viewers
        self._state = _State.SERVER_INIT

    def _read_server_init(self, out: bytearray, events: list[Event]) -> bool:
        head = self._peek(24)
        if head is None:
            return False
        width, height = struct.unpack(">HH", head[:4])
        (name_length,) = struct.unpack(">I", head[20:24])
        if name_length > MAX_TEXT:
            return self._fail(events, "the server sent an oversized desktop name")
        raw = self._take(24 + name_length)
        if raw is None:
            return False
        if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION):
            return self._fail(events, f"the server's screen size {width}x{height} is out of range")
        self.width, self.height = width, height
        self.name = raw[24:].decode("utf-8", errors="replace")
        out += set_pixel_format(self._big_endian)
        out += set_encodings()
        out += framebuffer_update_request(False, 0, 0, width, height)
        self._state = _State.NORMAL
        events.append(Connected(width, height, self.name))
        return True

    def _read_server_message(self, events: list[Event]) -> bool:
        if self._rects_left:
            return self._read_rect(events)
        head = self._peek(1)
        if head is None:
            return False
        kind = head[0]
        if kind == 0:  # FramebufferUpdate
            raw = self._take(4)
            if raw is None:
                return False
            (count,) = struct.unpack(">H", raw[2:4])
            self._rects_left = count
            if count == 0:
                events.append(UpdateDone())
            return True
        if kind == 1:  # SetColourMapEntries: not used with true colour; skip
            head = self._peek(6)
            if head is None:
                return False
            (count,) = struct.unpack(">H", head[4:6])
            return self._take(6 + 6 * count) is not None
        if kind == 2:
            del self._buf[:1]
            events.append(Bell())
            return True
        if kind == 3:  # ServerCutText: skip
            head = self._peek(8)
            if head is None:
                return False
            (length,) = struct.unpack(">I", head[4:8])
            if length > MAX_TEXT:
                return self._fail(events, "the server sent oversized clipboard text")
            return self._take(8 + length) is not None
        return self._fail(events, f"the server sent unknown message type {kind}")

    def _read_rect(self, events: list[Event]) -> bool:
        head = self._peek(12)
        if head is None:
            return False
        x, y, w, h, encoding = struct.unpack(">HHHHi", head)
        if encoding == ENCODING_RAW:
            if x + w > self.width or y + h > self.height:
                return self._fail(events, f"the server sent a rectangle outside the screen ({x},{y} {w}x{h})")
            raw = self._take(12 + w * h * BYTES_PER_PIXEL)
            if raw is None:
                return False
            events.append(RawRect(x, y, w, h, raw[12:]))
        elif encoding == ENCODING_COPYRECT:
            raw = self._take(16)
            if raw is None:
                return False
            src_x, src_y = struct.unpack(">HH", raw[12:16])
            if (x + w > self.width or y + h > self.height
                    or src_x + w > self.width or src_y + h > self.height):
                return self._fail(events, "the server sent a copy outside the screen")
            events.append(CopyRect(x, y, w, h, src_x, src_y))
        elif encoding == ENCODING_DESKTOP_SIZE:
            del self._buf[:12]
            if not (0 < w <= MAX_DIMENSION and 0 < h <= MAX_DIMENSION):
                return self._fail(events, f"the server's new screen size {w}x{h} is out of range")
            self.width, self.height = w, h
            events.append(Resized(w, h))
        else:
            return self._fail(events, f"the server used encoding {encoding}, which was not asked for")
        self._rects_left -= 1
        if self._rects_left == 0:
            events.append(UpdateDone())
        return True
