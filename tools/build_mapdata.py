# SPDX-License-Identifier: GPL-3.0-or-later
"""Build spotator/data/*.json.gz from Natural Earth (public domain).

Run by hand, not at app run time:

    .venv/bin/python tools/build_mapdata.py [--cache DIR] [--no-verify]

It downloads pinned GeoJSON files from the natural-earth-vector repository at
tag NE_TAG, checks each against its recorded SHA-256, and writes one small
gzipped JSON file per layer:

    lines layers  {"layer": ..., "source": url, "lines": [[lon, lat, lon, lat, ...], ...]}
    label layers  {"layer": ..., "source": url, "labels": [[name, lat, lon, rank], ...]}

Coordinates are rounded to 3 decimals (about 100 m), repeated points dropped,
and polygons split into their rings. Output is reproducible: gzip mtime is 0
and JSON keys are written in a fixed order.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sys
import tempfile
import urllib.request
from pathlib import Path

NE_TAG = "v5.1.2"
BASE_URL = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/{NE_TAG}/geojson/"

# layer -> (source file, SHA-256 of that file at NE_TAG)
LINE_SOURCES = {
    "coastline": "ne_50m_coastline.geojson",
    "lakes": "ne_50m_lakes.geojson",
    "borders": "ne_50m_admin_0_boundary_lines_land.geojson",
    "states": "ne_50m_admin_1_states_provinces_lines.geojson",
}
LABEL_SOURCES = {
    # 10m, not 50m: the 50m places file is too sparse at Local and State zoom;
    # 10m adds smaller towns.
    "places": "ne_10m_populated_places_simple.geojson",
    "countries": "ne_50m_admin_0_countries.geojson",
}
SHA256 = {
    "ne_50m_coastline.geojson": "271f1c4c1908312bac6b29d158ea1356544beafc129f260005300913aa5ea283",
    "ne_50m_lakes.geojson": "d350b75978b26fe839b797c2c529b2fb8f47fb3983c03f4964e36d5df9378a52",
    "ne_50m_admin_0_boundary_lines_land.geojson": "2faac4f6b34386f3d21b6e018cf151f241f00e5c936d44dd17d7d9bfb147fa48",
    "ne_50m_admin_1_states_provinces_lines.geojson": "72cca93c850d412628a5da4bc5ebfe21ba4d376eb34611bde6b623ee73f0fdcf",
    "ne_10m_populated_places_simple.geojson": "fd3fa867a320cbd5c5b6bb5bc550afeec2939fb2cef688e508007282a55ac42f",
    "ne_50m_admin_0_countries.geojson": "3e458fc036ad0a66411f2c1e6cac49c5d7bfb81cb1123bc513b22511a2b7fdeb",
}

# Simplification is applied only to layers listed here: drop points closer
# than MIN_SPACING_KM to the last kept point, always keeping both endpoints.
SIMPLIFY_LAYERS: frozenset[str] = frozenset()
MIN_SPACING_KM = 1.0

DATA_DIR = Path(__file__).resolve().parent.parent / "spotator" / "data"


def fetch(name: str, cache: Path, verify: bool) -> bytes:
    path = cache / name
    if not path.exists():
        url = BASE_URL + name
        print(f"downloading {url}", file=sys.stderr)
        with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 (fixed https URL)
            path.write_bytes(resp.read())
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    expected = SHA256.get(name, "")
    if verify and expected and digest != expected:
        raise SystemExit(f"{name}: SHA-256 {digest} does not match the pinned {expected}")
    if not expected:
        print(f"{name}: sha256 {digest} (not pinned)", file=sys.stderr)
    return data


def _round_ring(coords: list[list[float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for pt in coords:
        p = (round(pt[0], 3), round(pt[1], 3))
        if not out or out[-1] != p:
            out.append(p)
    return out


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians((a[1] + b[1]) / 2)
    dx = (b[0] - a[0]) * math.cos(lat) * 111.32
    dy = (b[1] - a[1]) * 110.57
    return math.hypot(dx, dy)


def _simplify(line: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(line) <= 2:
        return line
    kept = [line[0]]
    for p in line[1:-1]:
        if _km(kept[-1], p) >= MIN_SPACING_KM:
            kept.append(p)
    kept.append(line[-1])
    return kept


def _geometry_lines(geom: dict) -> list[list[list[float]]]:
    kind, coords = geom["type"], geom["coordinates"]
    if kind == "LineString":
        return [coords]
    if kind == "MultiLineString":
        return list(coords)
    if kind == "Polygon":
        return list(coords)
    if kind == "MultiPolygon":
        return [ring for poly in coords for ring in poly]
    return []


def build_lines(layer: str, raw: bytes) -> tuple[dict, int, int]:
    doc = json.loads(raw)
    lines: list[list[float]] = []
    points = 0
    for feat in doc["features"]:
        geom = feat.get("geometry")
        if not geom:
            continue
        for part in _geometry_lines(geom):
            line = _round_ring(part)
            if layer in SIMPLIFY_LAYERS:
                line = _simplify(line)
            if len(line) < 2:
                continue
            points += len(line)
            lines.append([v for p in line for v in p])
    url = BASE_URL + LINE_SOURCES[layer]
    return {"layer": layer, "source": url, "lines": lines}, len(lines), points


def _place_row(props: dict, geom: dict) -> list | None:
    name = props.get("name") or props.get("nameascii")
    lat, lon = props.get("latitude"), props.get("longitude")
    if lat is None or lon is None:
        lon, lat = geom["coordinates"][:2]
    rank = props.get("scalerank")
    if not name or rank is None:
        return None
    return [name, round(float(lat), 3), round(float(lon), 3), int(rank)]


def _country_row(props: dict, geom: dict) -> list | None:
    name = props.get("NAME")
    lon, lat = props.get("LABEL_X"), props.get("LABEL_Y")
    rank = props.get("LABELRANK")
    if not name or lon is None or lat is None or rank is None:
        return None
    return [name, round(float(lat), 3), round(float(lon), 3), int(rank)]


def build_labels(layer: str, raw: bytes) -> tuple[dict, int]:
    doc = json.loads(raw)
    row_of = _place_row if layer == "places" else _country_row
    rows = []
    for feat in doc["features"]:
        row = row_of(feat["properties"], feat.get("geometry") or {})
        if row is not None:
            rows.append(row)
    rows.sort(key=lambda r: (r[3], r[0], r[1], r[2]))
    url = BASE_URL + LABEL_SOURCES[layer]
    return {"layer": layer, "source": url, "labels": rows}, len(rows)


def write(layer: str, doc: dict, out_dir: Path) -> int:
    text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    path = out_dir / f"{layer}.json.gz"
    with path.open("wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0, compresslevel=9) as gz:
        gz.write(text)
    return path.stat().st_size


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", type=Path, help="keep downloads here (default: a temp dir)")
    ap.add_argument("--out", type=Path, default=DATA_DIR, help=f"output dir (default {DATA_DIR})")
    ap.add_argument("--no-verify", action="store_true", help="skip the SHA-256 check")
    args = ap.parse_args(argv)

    tmp = None
    cache = args.cache
    if cache is None:
        tmp = tempfile.TemporaryDirectory()
        cache = Path(tmp.name)
    cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)

    total = 0
    try:
        for layer, name in LINE_SOURCES.items():
            doc, n_lines, n_points = build_lines(layer, fetch(name, cache, not args.no_verify))
            size = write(layer, doc, args.out)
            total += size
            print(f"{layer:10s} {n_lines:6d} lines {n_points:8d} points {size:9,d} bytes")
        for layer, name in LABEL_SOURCES.items():
            doc, n = build_labels(layer, fetch(name, cache, not args.no_verify))
            size = write(layer, doc, args.out)
            total += size
            print(f"{layer:10s} {n:6d} labels {'':15s} {size:9,d} bytes")
    finally:
        if tmp is not None:
            tmp.cleanup()
    print(f"{'total':10s} {'':30s} {total:9,d} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
