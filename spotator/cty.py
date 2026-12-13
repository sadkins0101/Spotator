# SPDX-License-Identifier: GPL-3.0-or-later
#
# Ported to Python from AetherSDR (https://github.com/aethersdr/AetherSDR):
# src/core/CtyDatParser.{h,cpp}.
# Copyright (C) 2024-2026 AetherSDR Contributors
# Copyright (C) 2026 the Spotator contributors
# Both under the GNU General Public License, version 3 or later. See NOTICE.
"""Callsign prefix to country, from AD1C's cty.dat (country-files.com).

Only for placing a spot roughly on the map when nothing better is known: the
position is the centre of the DXCC entity, which for a big country is far from
the station. Never used to turn the rotator.

cty.dat format:
    Entity Name:  CQ:  ITU:  Continent:  lat:  lon:  tz:  PrimaryPrefix:
        alias1,alias2,=EXACT1,=EXACT2;
Zone overrides in () or [] on aliases are stripped; "=" marks an exact call.
Longitude is west-positive in the file; here it is east-positive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

CTY_PATH = Path(__file__).with_name("data") / "cty.dat"

_HEADER = re.compile(r"^([^:]+):\s*(\d+):\s*(\d+):\s*(\w+):\s*([\d.\-]+):\s*([\d.\-]+):\s*[\d.\-]+:\s*([^:]+):")
_OVERRIDES = re.compile(r"\(.*?\)|\[.*?\]|<.*?>|\{.*?\}|~.*?~")
_NOT_A_COUNTRY = {"P", "M", "MM", "AM", "QRP"}


@dataclass(frozen=True)
class Entity:
    prefix: str
    """The primary prefix, e.g. "G"."""
    name: str
    continent: str
    cq_zone: int
    itu_zone: int
    lat: float
    lon: float
    """East-positive."""


def _clean(token: str) -> str:
    return _OVERRIDES.sub("", token).strip().upper()


class CtyTable:
    def __init__(self, text: str) -> None:
        self._exact: dict[str, str] = {}
        self._prefixes: dict[str, str] = {}
        self._entities: dict[str, Entity] = {}
        self._max_len = 0
        self._parse(text.splitlines())

    def __len__(self) -> int:
        return len(self._entities)

    def _parse(self, lines: list[str]) -> None:
        current: Entity | None = None
        aliases: list[str] = []

        def commit() -> None:
            if current is None:
                return
            self._entities[current.prefix] = current
            self._add_prefix(current.prefix, current.prefix)
            for raw in "".join(aliases).replace(";", "").split(","):
                token = raw.strip()
                if not token:
                    continue
                if token.startswith("="):
                    exact = _clean(token[1:])
                    if exact:
                        self._exact[exact] = current.prefix
                else:
                    prefix = _clean(token)
                    if prefix:
                        self._add_prefix(prefix, current.prefix)

        for line in lines:
            if line and line[0] not in " \t":
                commit()
                current, aliases = None, []
                m = _HEADER.match(line)
                if not m:
                    continue
                try:
                    lat, lon = float(m.group(5)), -float(m.group(6))
                except ValueError:
                    continue
                current = Entity(m.group(7).strip().upper(), m.group(1).strip(), m.group(4).strip(),
                                 int(m.group(2)), int(m.group(3)), lat, lon)
            elif current is not None:
                aliases.append(line.strip())
        commit()

    def _add_prefix(self, prefix: str, primary: str) -> None:
        self._prefixes[prefix] = primary
        self._max_len = max(self._max_len, len(prefix))

    def _primary(self, call: str) -> str | None:
        cs = call.strip().upper()
        if not cs:
            return None
        if cs in self._exact:
            return self._exact[cs]
        base = cs
        if "/" in cs:
            parts = cs.split("/")
            # G3ABC/VK4: a short part after the slash that is a country prefix wins;
            # /P, /M, /MM, /AM and /QRP say nothing about the country.
            if len(parts) == 2 and parts[1] not in _NOT_A_COUNTRY and len(parts[1]) <= 4:
                found = self._primary(parts[1]) if parts[1] else None
                if found:
                    return found
            base = parts[0]
        for n in range(min(self._max_len, len(base)), 0, -1):
            found = self._prefixes.get(base[:n])
            if found:
                return found
        return None

    def entity(self, call: str) -> Entity | None:
        """The country a call belongs to, by exact match then longest prefix; None when unknown."""
        primary = self._primary(call)
        return self._entities.get(primary) if primary else None


@cache
def table() -> CtyTable:
    """The bundled cty.dat, read once. Empty if the file is missing."""
    try:
        text = CTY_PATH.read_text(encoding="latin-1")
    except OSError:
        text = ""
    return CtyTable(text)
