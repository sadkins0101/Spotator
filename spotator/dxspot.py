# SPDX-License-Identifier: GPL-3.0-or-later
#
# Ported to Python from AetherSDR (https://github.com/aethersdr/AetherSDR):
# src/core/DxSpot.h, src/core/DxSpotLineParser.{h,cpp} and the line handling
# in src/core/DxClusterClient.cpp.
# Copyright (C) 2024-2026 AetherSDR Contributors
# Copyright (C) 2026 the Spotator contributors
# Both under the GNU General Public License, version 3 or later. See NOTICE.
"""DX-cluster telnet lines: "DX de" spots, the login prompt, and line cleaning.

Pure functions, no sockets: cluster.py feeds them. Servers covered: DX Spider,
AR-Cluster, CC Cluster, GoCluster, and the Reverse Beacon Network's relays,
which send the same "DX de" lines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

GOCLUSTER_TAIL_LENGTH = 15
"""GoCluster spot/spot.go: the tail is the last 15 columns of every line,
whatever the operator's configured line length."""

MAX_READ_BUFFER = 16 * 1024 * 1024
"""A server that sends this much without a newline is broken or hostile: hang up."""

TELNET_IAC = 0xFF


@dataclass
class DxSpot:
    spotter: str
    """W3LPL, or a skimmer such as W3LPL-#."""
    freq_khz: float
    dx_call: str
    comment: str
    utc_hhmm: tuple[int, int] | None
    """The spot's time, hours and minutes UTC; None when the line had none."""
    snr: int | None = None
    """A skimmer-style report at the start of the comment ("CW 23 dB"); None when there is none."""
    dx_grid: str = ""
    """GoCluster only: the DX's 4-character grid; lower case when the cluster worked it out itself."""
    confidence: str = ""
    """GoCluster only: call confidence, one of ? S P V C B, or ""."""
    path_glyph: str = ""
    """GoCluster only: path prediction, one of > = < - #, or ""."""

    @property
    def freq_hz(self) -> int:
        return round(self.freq_khz * 1000)


_HHMM = re.compile(r"\d{4}")
_GRID4 = re.compile(r"[A-Ra-r]{2}[0-9]{2}")
_HEAD = re.compile(r"^DX\s+de\s+(\S+?):\s+(\d+\.?\d*)\s+(\S+)(.*)$", re.IGNORECASE)
# Standard format: DX de W3LPL:     14025.0  JA1ABC       CW big signal       1824Z
# Z ends it; anything after (a grid, a state, a stray BEL) is ignored.
_STANDARD = re.compile(r"^DX\s+de\s+(\S+?):\s+(\d+\.?\d*)\s+(\S+)\s+(.*?)\s+(\d{4})Z", re.IGNORECASE)
_SNR = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,7}\s+([+-]?\d{1,2})\s*dB\b", re.IGNORECASE)


def _hhmm(text: str) -> tuple[int, int] | None:
    if not _HHMM.fullmatch(text):
        return None
    hours, minutes = int(text[:2]), int(text[2:])
    if hours > 23 or minutes > 59:
        return None
    return hours, minutes


def is_gocluster_banner(line: str) -> bool:
    """A pre-login banner naming GoCluster. A false positive is harmless: the
    tail parse checks every column and falls back when they don't fit."""
    return "gocluster" in line.lower()


def extract_report_snr(comment: str) -> int | None:
    """The skimmer-style report that leads a comment: "CW 23 dB", "FT8 +12 dB".
    Only the token straight after the first word counts, so free text such as
    "20 dB over S9" is never read as one."""
    m = _SNR.match(comment)
    return int(m.group(1)) if m else None


def _split_gocluster_tail(line: str) -> tuple[str, str, str, str, tuple[int, int]] | None:
    """(head, grid, confidence, glyph, time) when the line ends in GoCluster's
    fixed "[ ][path][ ][grid4][ ][conf][ ]HHMMZ" tail; None when any column doesn't fit."""
    n = len(line)
    if n <= GOCLUSTER_TAIL_LENGTH:
        return None

    def from_end(i: int) -> str:
        return line[n - i]

    if (from_end(15) != " " or from_end(13) != " " or from_end(8) != " "
            or from_end(6) != " " or from_end(1).upper() != "Z"):
        return None
    glyph = from_end(14)
    if glyph not in " ><=-#":
        return None
    conf = from_end(7)
    if conf not in " ?SPVCB":
        return None
    grid = line[n - 12:n - 8]
    if grid != "    " and not _GRID4.fullmatch(grid):
        return None
    when = _hhmm(line[n - 5:n - 1])
    if when is None:
        return None
    return (line[:n - GOCLUSTER_TAIL_LENGTH], grid.strip(),
            "" if conf == " " else conf, "" if glyph == " " else glyph, when)


def _finish(spotter: str, freq: str, dx: str, raw_comment: str, when: tuple[int, int] | None,
            **gocluster: str) -> DxSpot | None:
    # Fixed-width servers pad inside the comment.
    comment = " ".join(raw_comment.split())
    try:
        khz = float(freq)
    except ValueError:
        return None
    if khz <= 0 or not dx:
        return None
    return DxSpot(spotter, khz, dx, comment, when, extract_report_snr(comment), **gocluster)


def parse_spot_line(raw_line: str, gocluster: bool = False) -> DxSpot | None:
    """A "DX de" spot line, or None. With gocluster set, GoCluster's tail is split
    off first, by position from the line end; a line that fails that check falls
    back to the generic layout."""
    # The tail is anchored to the last column: trailing whitespace would misplace it.
    line = raw_line.strip()
    if gocluster:
        tail = _split_gocluster_tail(line)
        if tail is not None:
            head, grid, conf, glyph, when = tail
            m = _HEAD.match(head)
            if m:
                return _finish(m.group(1), m.group(2), m.group(3), m.group(4), when,
                               dx_grid=grid, confidence=conf, path_glyph=glyph)
    m = _STANDARD.match(line)
    if not m:
        return None
    return _finish(m.group(1), m.group(2), m.group(3), m.group(4), _hhmm(m.group(5)))


def is_login_prompt(line: str) -> bool:
    """DX cluster servers vary: "login:", "call:", "callsign:", "Please enter your
    call", "your call>", "Enter your callsign"."""
    lower = line.lower()
    if lower.endswith(("login:", "call:", "callsign:")):
        return True
    return "enter your call" in lower or "your call" in lower


def strip_telnet_iac(buffer: bytearray) -> None:
    """Removes telnet IAC sequences (0xFF, command, option) in place. An IAC too
    near the end to be complete stays until more bytes arrive."""
    i = 0
    while i < len(buffer):
        if buffer[i] == TELNET_IAC and i + 2 < len(buffer):
            del buffer[i:i + 3]
        else:
            i += 1


def clean_line(raw: bytes) -> str:
    """One received line as text: Latin-1, trimmed, and without the control
    characters some servers add (BEL as a terminal alert, C1 controls). Tabs stay."""
    text = raw.decode("latin-1").strip()
    if any(_is_control(c) for c in text):
        # Trim again: "…1830Z <BEL>" leaves "…1830Z " once BEL is gone.
        text = "".join(c for c in text if not _is_control(c)).strip()
    return text


def _is_control(c: str) -> bool:
    u = ord(c)
    return c != "\t" and (u < 0x20 or 0x7F <= u <= 0x9F)
