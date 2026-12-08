# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline map outlines and labels from Natural Earth (public domain).

The data files in ``spotator/data/`` are built by ``tools/build_mapdata.py``
and shipped with the package; nothing here touches the network. See
``data/NOTICE.md`` for the source and version.

Results are cached after the first load and shared between callers: treat
them as read-only.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

LINE_LAYERS: tuple[str, ...] = ("coastline", "lakes", "borders", "states")
LABEL_LAYERS: tuple[str, ...] = ("places", "countries")
LAYERS: tuple[str, ...] = LINE_LAYERS + LABEL_LAYERS


@dataclass(frozen=True)
class Label:
    name: str
    lat: float
    lon: float
    rank: int  # lower = more important


def _load(layer: str) -> dict:
    resource = files("spotator").joinpath("data", f"{layer}.json.gz")
    with resource.open("rb") as fh:
        return json.loads(gzip.decompress(fh.read()))


@cache
def polylines(layer: str) -> list[list[tuple[float, float]]]:
    """The lines of a layer, each a list of (lon, lat) in degrees.

    Polygons (lakes) come as their rings, so a closed ring ends where it starts.
    """
    if layer not in LINE_LAYERS:
        raise ValueError(f"{layer!r} is not a line layer; expected one of {LINE_LAYERS}")
    out: list[list[tuple[float, float]]] = []
    for flat in _load(layer)["lines"]:
        it = iter(flat)
        out.append(list(zip(it, it, strict=True)))
    return out


@cache
def labels(layer: str) -> list[Label]:
    """The label points of a layer, most important first (by rank, then name)."""
    if layer not in LABEL_LAYERS:
        raise ValueError(f"{layer!r} is not a label layer; expected one of {LABEL_LAYERS}")
    return [Label(name=n, lat=lat, lon=lon, rank=r) for n, lat, lon, r in _load(layer)["labels"]]
