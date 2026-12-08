# SPDX-License-Identifier: GPL-3.0-or-later
"""The Yaesu GS-232A protocol: commands to bytes, replies to values.

This module only turns commands into bytes and bytes into replies. It does
no I/O, keeps no state and reads no clock, so it can be tested without
hardware.

Safety is enforced here, in the encoder, not by convention elsewhere:

* Commands that could change the unit's calibration or mode, or load and run
  stored sequences, are FORBIDDEN. A :class:`Command` holding one cannot be
  built, and :func:`encode` checks again before returning any bytes.
* Commands that can move the rotator (or change how it moves) are MOTION and
  are only encoded when the caller passes ``allow_motion=True``.
* Unrecognised commands (such as ``Q``) need ``allow_unknown=True``.
* Stop commands (``S``, ``A``, ``E``) are always allowed: they are the safety net.

Reply formats follow the GS-232A spec (``+0aaa``, ``+0aaa+0eee``); the
GS-232B style (``AZ=aaa  EL=eee``) is accepted too, for other controllers.
No reply terminator is assumed: replies may end in CR, LF, CR LF, or nothing
at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "AZIMUTH_MAX",
    "ELEVATION_MAX",
    "FORBIDDEN_CHARS",
    "TERMINATORS",
    "Command",
    "CommandClass",
    "CommandError",
    "ForbiddenCommandError",
    "InvalidCommandError",
    "MotionNotAllowedError",
    "Reply",
    "ReplyKind",
    "UnknownCommandNotAllowedError",
    "all_stop",
    "classify",
    "decode_reply",
    "describe_terminator",
    "elevate_down",
    "elevate_up",
    "encode",
    "goto_az_el",
    "goto_azimuth",
    "read_az_el",
    "read_azimuth",
    "read_elevation",
    "request_help",
    "rotate_ccw",
    "rotate_cw",
    "set_speed",
    "split_terminator",
    "stop_azimuth",
    "stop_elevation",
]

AZIMUTH_MAX = 450  # GS-232A supports 450-degree rotators
ELEVATION_MAX = 180

# ---------------------------------------------------------------------------
# Command classification
# ---------------------------------------------------------------------------

# No command this module encodes contains any of these characters, so
# a plain "appears anywhere" check is both simpler and stricter than parsing.
# It also catches lowercase variants and attempts to hide one inside another
# command (for example "C O").
FORBIDDEN_CHARS = frozenset(
    "O"  # O / O2: azimuth / elevation offset calibration
    "F"  # F / F2: azimuth / elevation full-scale calibration
    "Z"  # Z: toggles a rotator mode (360/450 or north/south centre, by model)
    "T"  # T: starts a stored timed sequence
    "N"  # N: stored-sequence count / trace
    "P"  # P36 / P45 (GS-232B): set 360/450 mode
    ","  # "M aaa,aaa,...": loads a timed multi-point sequence
)

READ_COMMANDS = frozenset({"C", "C2", "B", "H", "H2", "H3"})
STOP_COMMANDS = frozenset({"S", "A", "E"})
# R L: rotate CW/CCW. U D: elevation up/down. M W: go to az / az+el. X: speed.
MOTION_CHARS = frozenset("RLUDMWX")


class CommandClass(Enum):
    READ = "read"
    """Read-only query: C, C2, B, H, H2, H3."""
    STOP = "stop"
    """S (all stop), A (stop azimuth), E (stop elevation). Always allowed."""
    MOTION = "motion"
    """Can move the rotator or change how it moves. Needs allow_motion."""
    UNKNOWN = "unknown"
    """Not a recognised command, e.g. "Q". Needs allow_unknown."""
    FORBIDDEN = "forbidden"
    """Calibration, mode or stored-sequence command. Never sent."""


class CommandError(ValueError):
    """Base class for every refusal to build or encode a command."""


class InvalidCommandError(CommandError):
    """Malformed command text or an out-of-range argument."""


class ForbiddenCommandError(CommandError):
    """A calibration, mode or stored-sequence command. These are never encoded."""


class MotionNotAllowedError(CommandError):
    """A motion command was encoded without allow_motion=True."""


class UnknownCommandNotAllowedError(CommandError):
    """An unrecognised command was encoded without allow_unknown=True."""


def _validate_text(text: str) -> None:
    if not isinstance(text, str):
        raise InvalidCommandError(f"command must be str, got {type(text).__name__}")
    for ch in text:
        # Printable ASCII only. Rejecting CR/LF and other control characters
        # stops a second command being smuggled in, e.g. "C\rR".
        if not (0x20 <= ord(ch) <= 0x7E):
            raise InvalidCommandError(
                f"command {text!r} contains non-printable or non-ASCII character {ch!r}"
            )


def classify(text: str) -> CommandClass:
    """Classify raw command text (without terminator) by how safe it is to send.

    Raises :class:`InvalidCommandError` if the text has control or non-ASCII
    characters. Matching is case-insensitive. Only exact matches count as READ
    or STOP; anything else containing a motion letter counts as MOTION, so
    sloppy or padded text errs on the side of needing ``allow_motion``.
    """
    _validate_text(text)
    upper = text.upper()
    if any(ch in FORBIDDEN_CHARS for ch in upper):
        return CommandClass.FORBIDDEN
    if upper in READ_COMMANDS:
        return CommandClass.READ
    if upper in STOP_COMMANDS:
        return CommandClass.STOP
    if any(ch in MOTION_CHARS for ch in upper):
        return CommandClass.MOTION
    return CommandClass.UNKNOWN


@dataclass(frozen=True)
class Command:
    """A GS-232A command, without its terminator.

    A Command holding a forbidden command cannot be built.
    """

    text: str

    def __post_init__(self) -> None:
        if classify(self.text) is CommandClass.FORBIDDEN:
            raise ForbiddenCommandError(
                f"refusing {self.text!r}: calibration, mode and stored-sequence "
                "commands are never sent"
            )

    @property
    def cls(self) -> CommandClass:
        return classify(self.text)

    def __str__(self) -> str:
        return self.text


def _check_angle(value: int, name: str, maximum: int) -> int:
    # bool is a subclass of int; reject it so goto_azimuth(True) can't mean 1.
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidCommandError(f"{name} must be an int, got {value!r}")
    if not 0 <= value <= maximum:
        raise InvalidCommandError(f"{name} {value} is outside 0..{maximum}")
    return value


# --- Read-only -------------------------------------------------------------


def read_azimuth() -> Command:
    """``C``: report azimuth. Expected reply ``+0aaa``."""
    return Command("C")


def read_az_el() -> Command:
    """``C2``: report azimuth and elevation. Expected reply ``+0aaa+0eee``."""
    return Command("C2")


def read_elevation() -> Command:
    """``B``: report elevation. Expected reply ``+0eee``."""
    return Command("B")


def request_help() -> Command:
    """``H``: help text, if the unit implements it."""
    return Command("H")


# --- Stop (always allowed) -------------------------------------------------


def all_stop() -> Command:
    """``S``: stop all rotation."""
    return Command("S")


def stop_azimuth() -> Command:
    """``A``: stop azimuth rotation."""
    return Command("A")


def stop_elevation() -> Command:
    """``E``: stop elevation rotation."""
    return Command("E")


# --- Motion (needs allow_motion) -------------------------------------------


def rotate_cw() -> Command:
    """``R``: start rotating clockwise until stopped."""
    return Command("R")


def rotate_ccw() -> Command:
    """``L``: start rotating counter-clockwise until stopped."""
    return Command("L")


def elevate_up() -> Command:
    """``U``: start raising elevation until stopped."""
    return Command("U")


def elevate_down() -> Command:
    """``D``: start lowering elevation until stopped."""
    return Command("D")


def goto_azimuth(azimuth: int) -> Command:
    """``Maaa``: turn to an azimuth (0..450 degrees)."""
    return Command(f"M{_check_angle(azimuth, 'azimuth', AZIMUTH_MAX):03d}")


def goto_az_el(azimuth: int, elevation: int) -> Command:
    """``Waaa eee``: turn to an azimuth (0..450) and elevation (0..180)."""
    az = _check_angle(azimuth, "azimuth", AZIMUTH_MAX)
    el = _check_angle(elevation, "elevation", ELEVATION_MAX)
    return Command(f"W{az:03d} {el:03d}")


def set_speed(level: int) -> Command:
    """``X1``..``X4``: rotation speed, 1 = slowest."""
    if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 4:
        raise InvalidCommandError(f"speed level must be an int 1..4, got {level!r}")
    return Command(f"X{level}")


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

TERMINATORS: dict[str, bytes] = {"CR": b"\r", "LF": b"\n", "CRLF": b"\r\n"}
_VALID_TERMINATORS = frozenset(TERMINATORS.values())


def _normalize_terminator(terminator: str | bytes) -> bytes:
    term = terminator.encode("ascii") if isinstance(terminator, str) else bytes(terminator)
    if term not in _VALID_TERMINATORS:
        raise InvalidCommandError(
            f"send terminator must be CR, LF or CR LF, got {terminator!r}"
        )
    return term


def encode(
    command: Command | str,
    terminator: str | bytes = b"\r",
    *,
    allow_motion: bool = False,
    allow_unknown: bool = False,
) -> bytes:
    """Encode a command plus terminator into the bytes to put on the wire.

    Raises a :class:`CommandError` subclass rather than encode anything that is
    forbidden, or that is motion or unknown without the matching ``allow_*``
    flag. The class is worked out again from the text here, so a Command that
    was tampered with after construction is still caught.
    """
    text = command.text if isinstance(command, Command) else command
    cls = classify(text)
    if cls is CommandClass.FORBIDDEN:
        raise ForbiddenCommandError(
            f"refusing {text!r}: calibration, mode and stored-sequence commands are never sent"
        )
    if cls is CommandClass.MOTION and not allow_motion:
        raise MotionNotAllowedError(f"{text!r} can move the rotator; allow_motion is required")
    if cls is CommandClass.UNKNOWN and not allow_unknown:
        raise UnknownCommandNotAllowedError(
            f"{text!r} is not a recognised GS-232A command; allow_unknown is required"
        )
    return text.encode("ascii") + _normalize_terminator(terminator)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

_TERMINATOR_CHARS = b"\r\n"
_TERMINATOR_NAMES = {ord("\r"): "CR", ord("\n"): "LF"}


def split_terminator(raw: bytes) -> tuple[bytes, bytes]:
    """Split one framed reply into ``(body, terminator)``.

    The terminator is the whole trailing run of CR/LF bytes, so ``b"\\r\\n"``,
    ``b"\\n\\r"`` and ``b"\\r\\r"`` are all reported exactly as received. A
    reply with no trailing CR/LF has terminator ``b""``.
    """
    raw = bytes(raw)
    body = raw.rstrip(_TERMINATOR_CHARS)
    return body, raw[len(body):]


def describe_terminator(terminator: bytes) -> str:
    """Name a terminator for reports, e.g. ``b"\\r\\n"`` -> ``"CR LF"``, ``b""`` -> ``"none"``."""
    if not terminator:
        return "none"
    return " ".join(_TERMINATOR_NAMES.get(b, f"0x{b:02X}") for b in terminator)


class ReplyKind(Enum):
    AZIMUTH = "azimuth"
    ELEVATION = "elevation"
    AZ_EL = "az_el"
    ERROR = "error"
    """The unit rejected the command, e.g. ``?>``."""
    EMPTY = "empty"
    """Nothing but a terminator, or no bytes at all."""
    OTHER = "other"
    """A non-empty reply this module does not interpret. See ``raw``."""


@dataclass(frozen=True)
class Reply:
    kind: ReplyKind
    raw: bytes
    """Exactly the bytes passed in, terminator included."""
    terminator: bytes
    azimuth: int | None = None
    elevation: int | None = None
    dialect: str | None = None
    """``"gs232a"`` for ``+0aaa`` style, ``"gs232b"`` for ``AZ=aaa`` style, else None."""

    @property
    def body(self) -> str:
        """The reply without its terminator, decoded leniently for display."""
        return split_terminator(self.raw)[0].decode("ascii", errors="replace")


_NUM = r"[+-]?\d{1,4}"
_SIGNED_NUM = r"[+-]\d{1,4}"
# Spaces/tabs only, never \s: a CR or LF inside a body means two replies ran
# together, and must not be read as one az+el reply.
_GAP = r"[ \t]*"
# "+0aaa" or "+0aaa+0eee". The second value needs its sign, because the sign
# is the only thing separating the two numbers.
_A_SINGLE = re.compile(rf"({_NUM})")
_A_PAIR = re.compile(rf"({_NUM}){_GAP}({_SIGNED_NUM})")
# "AZ=aaa", "EL=eee" or "AZ=aaa  EL=eee"
_B_STYLE = re.compile(
    rf"(?:AZ{_GAP}={_GAP}({_NUM}))?{_GAP}(?:EL{_GAP}={_GAP}({_NUM}))?", re.IGNORECASE
)

_POSITION_QUERIES = frozenset({"C", "C2", "B"})


def _kind_for(azimuth: int | None, elevation: int | None) -> ReplyKind:
    if azimuth is not None and elevation is not None:
        return ReplyKind.AZ_EL
    return ReplyKind.AZIMUTH if azimuth is not None else ReplyKind.ELEVATION


def decode_reply(command: Command | str, raw: bytes) -> Reply:
    """Decode one framed reply to ``command``.

    ``raw`` is a single reply, terminator included (or not, if the controller
    sends none). Splitting a byte stream into replies is the caller's job
    (``ReplySplitter`` in ``rotator_link.py``): if ``raw`` holds two replies
    run together, this returns ``OTHER`` and does not guess.

    Positions are only read from replies to C, C2 and B. ``+0aaa`` alone means
    elevation for B and azimuth for C or C2; the number itself can't say which.
    Values are reported as received, without range checks, so callers see
    exactly what the controller said.
    """
    text_cmd = (command.text if isinstance(command, Command) else command).upper()
    raw = bytes(raw)
    body_bytes, terminator = split_terminator(raw)
    # Leading CR/LF is tolerated (e.g. a late LF from the previous reply);
    # CR/LF *inside* the body still means two replies and yields OTHER.
    body = body_bytes.decode("ascii", errors="replace").strip(" \t\0\r\n")

    def reply(kind: ReplyKind, **kw: object) -> Reply:
        return Reply(kind=kind, raw=raw, terminator=terminator, **kw)  # type: ignore[arg-type]

    if not body:
        return reply(ReplyKind.EMPTY)
    if body.startswith("?"):
        return reply(ReplyKind.ERROR)
    if text_cmd not in _POSITION_QUERIES:
        return reply(ReplyKind.OTHER)

    if m := _A_PAIR.fullmatch(body):
        az, el = int(m.group(1)), int(m.group(2))
        return reply(ReplyKind.AZ_EL, azimuth=az, elevation=el, dialect="gs232a")
    if m := _A_SINGLE.fullmatch(body):
        value = int(m.group(1))
        if text_cmd == "B":
            return reply(ReplyKind.ELEVATION, elevation=value, dialect="gs232a")
        return reply(ReplyKind.AZIMUTH, azimuth=value, dialect="gs232a")
    if (m := _B_STYLE.fullmatch(body)) and (m.group(1) or m.group(2)):
        az = int(m.group(1)) if m.group(1) else None
        el = int(m.group(2)) if m.group(2) else None
        return reply(_kind_for(az, el), azimuth=az, elevation=el, dialect="gs232b")
    return reply(ReplyKind.OTHER)
