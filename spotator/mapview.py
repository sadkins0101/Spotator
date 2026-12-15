# SPDX-License-Identifier: GPL-3.0-or-later
"""The map under the compass.

Azimuthal equidistant, centred on home, at every zoom: a straight line out of
the centre is a true beam heading, and the compass ring is the edge of the
view. At local zoom, OpenStreetMap street tiles (Web Mercator, matched at the
centre) are laid under the same compass; across a local radius the two
projections differ by well under 1%. Beyond that, Natural Earth outlines.

Over the map, optionally: the greyline (night shaded, easing through twilight),
the antenna's beam width as a wedge along the rotator's heading, and spots
that fade to ghosts as they age, the newest and the selected one kept solid.
Under those spots, smaller marks for the DX cluster and RBN feeds (spotfeed.py):
filled where a callbook or grid places them, hollow and dashed where only the
callsign's country does.
"""

from __future__ import annotations

import html
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QToolTip, QWidget

from . import geo, mapdata, sun, themes
from .settings import KM_PER_MILE, LEVEL_NAMES, TILES_MAX_KM
from .tiles import ATTRIBUTION, MAX_ZOOM, TILE_PX, TileCache, lonlat_to_tile

if TYPE_CHECKING:
    from .spotfeed import ClusterMark

# A jump this long between neighbouring points is the map tearing at the far
# side of the Earth, not a real line.
TEAR_KM = 1500.0
MARGIN_PX = 30
PICK_RADIUS_PX = 12
MIN_RADIUS_KM = 2.0
GHOST_ALPHA = 0.18
"""How faint the oldest spots get."""
TICK_MS = 15_000
"""Repaint this often while spots fade or the greyline moves."""
GREYLINE_CELLS = 128
"""The greyline is worked out on this many cells a side, then smoothed up."""
TILES_MAX_LAT = 85.0
"""No street tiles for a home nearer a pole than this: OSM's map ends at about 85°."""
MAX_TILES_PER_PAINT = 400
"""A safety limit: a normal Local view needs a few dozen tiles."""
MAX_CLUSTER_LABELS = 120
"""Calls written beside cluster marks, newest first, where they don't overlap."""
FLASH_S = 0.8
"""A clicked mark's ring spreads and fades over this long, so the click shows at once."""
FLASH_MS = 30


@dataclass(frozen=True)
class SpotMark:
    call: str
    lat: float
    lon: float
    when: float = 0.0
    """When it was clicked or looked up (time.time()); older spots fade."""


@dataclass
class _Layer:
    paths: list[tuple[QPainterPath, QRectF]]
    color: str
    """A theme colour name."""
    width: float


@dataclass(frozen=True)
class _Label:
    name: str
    x: float
    y: float
    rank: int


def _pen(color: QColor, width: float = 1.0, style: Qt.PenStyle = Qt.PenStyle.SolidLine) -> QPen:
    pen = QPen(color, width, style)
    pen.setCosmetic(True)
    return pen


def nice_step(radius: float, rings: int = 3) -> float:
    """A round ring spacing (1, 2, 2.5, 5 x 10^n) giving about `rings` rings inside `radius`."""
    raw = radius / rings
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def level_for(radius_km: float, levels_km: list[float]) -> int:
    """The zoom level whose radius is closest (in ratio) to `radius_km`."""
    return min(range(len(levels_km)), key=lambda i: abs(math.log(radius_km / levels_km[i])))


class MapView(QWidget):
    headingPicked = Signal(int)
    spotPicked = Signal(str)
    clusterSpotPicked = Signal(str, int)  # call, frequency in Hz
    radiusChanged = Signal(float)  # km

    def __init__(self, tiles: TileCache | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 320)
        self.setMouseTracking(True)  # for the highlight under the pointer
        self._tiles = tiles
        if tiles is not None:
            tiles.tileReady.connect(self.update)
        self._tiles_on = tiles is not None
        self._home: tuple[float, float, str] | None = None
        self._layers: list[_Layer] = []
        self._places: list[_Label] = []
        self._countries: list[_Label] = []
        self._levels_km = [40.0, 400.0, 2400.0, 6400.0, geo.ANTIPODE_KM]
        self._radius_km = self._levels_km[1]
        self._units = "mi"
        self._heading: int | None = None
        self._target: int | None = None
        self._spots: list[SpotMark] = []
        self._cluster: list[ClusterMark] = []
        self._only_band = ""
        """What the spots are limited to, for the caption: "20m"; "" for every band."""
        self._selected: str | None = None
        self._long_path = False
        self._cache: QPixmap | None = None
        self._cache_key: tuple | None = None
        self._wheel = 0
        self._theme = themes.DARK
        self._spot_colors: dict[str, str] = {}
        self._beam_deg: float | None = None
        self._fade_s = 0.0
        self._greyline_on = False
        self._greyline_opacity = 0.45
        self._greyline: QImage | None = None
        self._greyline_key: tuple | None = None
        self._sun: tuple[float, float] | None = None
        self._now = time.time
        """The clock, replaceable in tests."""
        self._tick = QTimer(self)
        self._tick.setInterval(TICK_MS)
        self._tick.timeout.connect(self.update)
        self._mouse: QPointF | None = None
        self._hover: tuple[str, str] | None = None
        """("spot" or "cluster", call) under the pointer."""
        self._flash: tuple[QPointF, QColor, float] | None = None
        """Where a mark was just clicked, its colour, and when (monotonic)."""
        self._flash_timer = QTimer(self)
        self._flash_timer.setInterval(FLASH_MS)
        self._flash_timer.timeout.connect(self._flash_step)

    # ── state ──
    def set_home(self, lat: float, lon: float, label: str) -> None:
        if self._home and self._home[:2] == (lat, lon):
            self._home = (lat, lon, label)
            return
        self._home = (lat, lon, label)
        self._project()
        self._invalidate()

    def clear_home(self) -> None:
        self._home = None
        self._layers, self._places, self._countries = [], [], []
        self._invalidate()

    def home(self) -> tuple[float, float, str] | None:
        return self._home

    def set_units(self, units: str) -> None:
        self._units = "km" if units == "km" else "mi"
        self._invalidate()

    def set_levels(self, levels_km: list[float]) -> None:
        self._levels_km = [min(max(MIN_RADIUS_KM, k), geo.ANTIPODE_KM) for k in levels_km]
        self.update()

    def set_tiles_enabled(self, on: bool) -> None:
        self._tiles_on = on and self._tiles is not None
        self._invalidate()

    def radius_km(self) -> float:
        return self._radius_km

    def set_radius_km(self, km: float) -> None:
        km = min(max(MIN_RADIUS_KM, km), geo.ANTIPODE_KM)
        if abs(km - self._radius_km) < 1e-6:
            return
        self._radius_km = km
        self._invalidate()
        self._update_hover()
        self.radiusChanged.emit(km)

    def level(self) -> int:
        return level_for(self._radius_km, self._levels_km)

    def set_level(self, index: int) -> None:
        index = max(0, min(len(self._levels_km) - 1, index))
        self.set_radius_km(self._levels_km[index])

    def step_level(self, delta: int) -> None:
        """Zoom out (+1) or in (-1) to the next level, from the level nearest the current radius."""
        current = self.level()
        here = self._levels_km[current]
        if delta > 0 and self._radius_km < here * 0.95:
            self.set_level(current)
        elif delta < 0 and self._radius_km > here * 1.05:
            self.set_level(current)
        else:
            self.set_level(current + delta)

    def set_heading(self, azimuth: int | None) -> None:
        self._heading = azimuth
        self.update()

    def set_target(self, azimuth: int | None) -> None:
        self._target = azimuth
        self.update()

    def set_spots(self, spots: list[SpotMark]) -> None:
        self._spots = sorted(spots, key=lambda s: s.when)  # oldest first, so the newest is on top
        self._update_tick()
        self._update_hover()
        self.update()

    def set_cluster_spots(self, marks: list[ClusterMark]) -> None:
        """The DX cluster and RBN spots, oldest first (SpotFeed.marks())."""
        self._cluster = list(marks)
        self._update_tick()
        self._update_hover()
        self.update()

    def set_only_band(self, name: str) -> None:
        """The one band whose spots are shown, for the caption; "" for every band."""
        if name != self._only_band:
            self._only_band = name
            self.update()

    def set_theme(self, theme: themes.MapTheme) -> None:
        if theme == self._theme:
            return
        self._theme = theme
        self._greyline_key = None
        self._invalidate()

    def theme(self) -> themes.MapTheme:
        return self._theme

    def set_spot_colors(self, spot: str = "", selected: str = "") -> None:
        """AetherSDR spots and the selected one, "#rrggbb"; "" for the theme's colour.
        Cluster and RBN marks carry their own colour (ClusterMark.color)."""
        colors = {name: c for name, c in (("spot", spot), ("selected", selected)) if c}
        if colors != self._spot_colors:
            self._spot_colors = colors
            self.update()

    def spot_color(self, name: str) -> QColor:
        """ "spot" or "selected": the user's colour, else the theme's."""
        chosen = self._spot_colors.get(name)
        return QColor(chosen) if chosen else self._theme.color(name)

    def set_greyline(self, on: bool, opacity: float | None = None) -> None:
        """Night shading, opacity 0-1 where the night is darkest."""
        self._greyline_on = on
        if opacity is not None:
            self._greyline_opacity = max(0.0, min(1.0, opacity))
        self._greyline_key = None
        self._update_tick()
        self.update()

    def greyline(self) -> tuple[bool, float]:
        return self._greyline_on, self._greyline_opacity

    def set_beam_width(self, degrees: float | None) -> None:
        """The antenna's beam width, drawn along the rotator's heading; None for the line alone."""
        self._beam_deg = degrees if degrees and degrees > 0 else None
        self.update()

    def set_spot_fade(self, seconds: float) -> None:
        """Older spots fade to a ghost over this long; 0 keeps them all solid."""
        self._fade_s = max(0.0, seconds)
        self._update_tick()
        self.update()

    def spot_alpha(self, spot: SpotMark) -> float:
        """1 for the newest and the selected spot; older ones fade to GHOST_ALPHA over the fade time."""
        if self._fade_s <= 0 or spot.call == self._selected or not self._spots:
            return 1.0
        if spot.when >= self._spots[-1].when:
            return 1.0
        t = min(1.0, max(0.0, self._now() - spot.when) / self._fade_s)
        return 1.0 - t * (1.0 - GHOST_ALPHA)

    def cluster_alpha(self, mark: ClusterMark) -> float:
        """Cluster marks fade by age alone, over the same time as the spots."""
        if self._fade_s <= 0:
            return 1.0
        t = min(1.0, max(0.0, self._now() - mark.when) / self._fade_s)
        return 1.0 - t * (1.0 - GHOST_ALPHA)

    def _update_tick(self) -> None:
        if self._greyline_on or (self._fade_s > 0 and (len(self._spots) > 1 or self._cluster)):
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def set_selected(self, call: str | None, long_path: bool = False) -> None:
        self._selected = call
        self._long_path = long_path
        self.update()

    def tiles_showing(self) -> bool:
        # OSM's map stops at about 85° north and south, and near a pole the tile
        # arithmetic below would ask for an endless number of tiles.
        return (self._tiles_on and self._home is not None and abs(self._home[0]) <= TILES_MAX_LAT
                and self._radius_km <= TILES_MAX_KM)

    # ── projection ──
    def _xy(self, lat: float, lon: float) -> tuple[float, float]:
        assert self._home is not None
        return geo.aeqd(self._home[0], self._home[1], lat, lon)

    def _project(self) -> None:
        assert self._home is not None
        styles = {
            "states": ("state", 1.0),
            "borders": ("border", 1.2),
            "lakes": ("lake", 1.0),
            "coastline": ("coast", 1.3),
        }
        self._layers = []
        for name, (color, width) in styles.items():
            paths: list[tuple[QPainterPath, QRectF]] = []
            for line in mapdata.polylines(name):
                path = QPainterPath()
                last: tuple[float, float] | None = None
                for lon, lat in line:
                    x, y = self._xy(lat, lon)
                    if last is None or math.hypot(x - last[0], y - last[1]) > TEAR_KM:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                    last = (x, y)
                if not path.isEmpty():
                    paths.append((path, path.boundingRect()))
            self._layers.append(_Layer(paths, color, width))
        self._places = [_Label(p.name, *self._xy(p.lat, p.lon), p.rank) for p in mapdata.labels("places")]
        self._countries = [_Label(c.name, *self._xy(c.lat, c.lon), c.rank) for c in mapdata.labels("countries")]

    # ── geometry ──
    def _geometry(self) -> tuple[QPointF, float, float]:
        """(centre, disc radius px, px per km)."""
        r_px = max(40.0, min(self.width(), self.height()) / 2.0 - MARGIN_PX)
        centre = QPointF(self.width() / 2.0, self.height() / 2.0)
        return centre, r_px, r_px / self._radius_km

    def _to_screen(self, centre: QPointF, scale: float, x: float, y: float) -> QPointF:
        return QPointF(centre.x() + x * scale, centre.y() - y * scale)

    def _invalidate(self) -> None:
        self._cache_key = None
        self.update()

    # ── painting ──
    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._theme
        p.fillRect(self.rect(), t.color("bg"))
        centre, r_px, scale = self._geometry()
        if self._home is None:
            p.setPen(t.color("compass"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       "Set your location in Settings:\na grid square (e.g. FN31pr) or coordinates.")
            return

        disc = QPainterPath()
        disc.addEllipse(centre, r_px, r_px)
        tiles = self.tiles_showing()
        p.drawPixmap(0, 0, self._base(centre, r_px, scale, labels=not tiles))
        if tiles:
            p.save()
            p.setClipPath(disc)
            self._paint_tiles(p, centre, r_px, scale)
            p.fillPath(disc, QColor(*t.tile_veil))  # so the compass reads over a light street map
            p.restore()

        p.save()
        p.setClipPath(disc)
        if self._greyline_on:
            self._paint_greyline(p, centre, r_px, scale)
        self._paint_beam(p, centre, r_px)
        self._paint_rings(p, centre, r_px, scale)
        self._paint_lines(p, centre, r_px, scale)
        self._paint_cluster(p, centre, r_px, scale)
        self._paint_spots(p, centre, r_px, scale)
        p.restore()
        self._paint_compass(p, centre, r_px)
        self._paint_captions(p, tiles)
        self._paint_flash(p)
        self._paint_hover(p, centre, r_px, scale)

    def _base(self, centre: QPointF, r_px: float, scale: float, labels: bool) -> QPixmap:
        dpr = self.devicePixelRatioF()
        key = (self.width(), self.height(), round(self._radius_km, 6), dpr, labels,
               self._home[:2] if self._home else None, self._theme.key)
        if self._cache is not None and key == self._cache_key:
            return self._cache
        pix = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        disc = QPainterPath()
        disc.addEllipse(centre, r_px, r_px)
        p.fillPath(disc, self._theme.color("sea"))
        p.setClipPath(disc)
        view = QRectF(-self._radius_km, -self._radius_km, 2 * self._radius_km, 2 * self._radius_km)
        p.save()
        p.translate(centre)
        p.scale(scale, -scale)
        for layer in self._layers:
            p.setPen(_pen(self._theme.color(layer.color), layer.width))
            for path, box in layer.paths:
                if box.intersects(view):
                    p.drawPath(path)
        p.restore()
        if labels:
            self._paint_labels(p, centre, r_px, scale)
        p.end()
        self._cache, self._cache_key = pix, key
        return pix

    def _paint_labels(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        r = self._radius_km
        taken: list[QRectF] = []

        def place(labels: list[_Label], max_rank: int, font: QFont, color: QColor, dot: bool) -> None:
            fm = QFontMetricsF(font)
            p.setFont(font)
            for lab in labels:
                if lab.rank > max_rank:
                    continue
                if math.hypot(lab.x, lab.y) > r * 0.97:
                    continue
                pt = self._to_screen(centre, scale, lab.x, lab.y)
                w = fm.horizontalAdvance(lab.name)
                box = QRectF(pt.x() + (4 if dot else -w / 2), pt.y() - fm.height() / 2, w, fm.height())
                if any(box.intersects(t) for t in taken):
                    continue
                taken.append(box.adjusted(-3, -2, 3, 2))
                if dot:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(color)
                    p.drawEllipse(pt, 2.0, 2.0)
                p.setPen(color)
                p.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, lab.name)

        small = QFont(self.font())
        small.setPointSizeF(max(8.0, small.pointSizeF() - 2))
        if r >= 1500:
            big = QFont(self.font())
            big.setBold(True)
            big.setCapitalization(QFont.Capitalization.AllUppercase)
            big.setPointSizeF(max(8.0, big.pointSizeF() - 2))
            place(self._countries, 2 if r > 9000 else 3 if r > 4000 else 5, big, self._theme.color("country"), dot=False)
        if r <= 3000:
            max_rank = 10 if r <= 150 else 7 if r <= 500 else 4 if r <= 1500 else 2
            place(self._places, max_rank, small, self._theme.color("place"), dot=True)

    def _paint_tiles(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        assert self._tiles is not None and self._home is not None
        lat, lon, _ = self._home
        km_per_px = 1.0 / scale
        zf = math.log2(40075.016686 * math.cos(math.radians(lat)) / (TILE_PX * km_per_px))
        z = max(0, min(MAX_ZOOM, round(zf)))
        k = 2.0 ** (zf - z)  # screen px per tile px
        tx, ty = lonlat_to_tile(lat, lon, z)
        size = TILE_PX * k
        x0 = math.floor(tx - r_px / size)
        x1 = math.floor(tx + r_px / size)
        y0 = math.floor(ty - r_px / size)
        y1 = math.floor(ty + r_px / size)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > MAX_TILES_PER_PAINT:
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self._tiles.begin_frame()
        for ty_i in range(y0, y1 + 1):
            for tx_i in range(x0, x1 + 1):
                pix = self._tiles.tile(z, tx_i, ty_i)
                if pix is None:
                    continue
                left = centre.x() + (tx_i - tx) * size
                top = centre.y() + (ty_i - ty) * size
                p.drawPixmap(QRectF(left, top, size, size), pix, QRectF(pix.rect()))
        self._tiles.end_frame()

    def _paint_rings(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        unit_km = KM_PER_MILE if self._units == "mi" else 1.0
        step = nice_step(self._radius_km / unit_km)
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 2))
        p.setFont(font)
        n = 1
        while n * step * unit_km < self._radius_km * 0.98:
            rr = n * step * unit_km * scale
            p.setPen(_pen(self._theme.color("ring"), 1.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(centre, rr, rr)
            p.setPen(self._theme.color("country"))
            value = n * step
            text = f"{value:,.0f}" if value >= 10 else f"{value:g}"
            angle = math.radians(20)
            p.drawText(QPointF(centre.x() + rr * math.sin(angle) + 3, centre.y() - rr * math.cos(angle)),
                       f"{text} {self._units}")
            n += 1

    def _ray_end(self, centre: QPointF, r_px: float, bearing: float) -> QPointF:
        a = math.radians(bearing)
        return QPointF(centre.x() + r_px * math.sin(a), centre.y() - r_px * math.cos(a))

    def _greyline_image(self) -> QImage:
        """Night shading over the disc's square, one cell per GREYLINE_CELLS; cached for a minute."""
        assert self._home is not None
        now = self._now()
        key = (int(now // 60), round(self._radius_km, 3), self._home[:2], self._theme.key,
               round(self._greyline_opacity, 3))
        if self._greyline is not None and key == self._greyline_key:
            return self._greyline
        self._sun = sun.subsolar_point(datetime.fromtimestamp(now, UTC))
        s = sun.unit_vector(*self._sun)
        lat0, lon0 = math.radians(self._home[0]), math.radians(self._home[1])
        home = (math.cos(lat0) * math.cos(lon0), math.cos(lat0) * math.sin(lon0), math.sin(lat0))
        north = (-math.sin(lat0) * math.cos(lon0), -math.sin(lat0) * math.sin(lon0), math.cos(lat0))
        east = (-math.sin(lon0), math.cos(lon0), 0.0)
        # A point at distance rho km on bearing theta from home has unit vector
        # cos(c)*home + sin(c)*(cos(theta)*north + sin(theta)*east), c = rho/R.
        # Its dot with the Sun's is sin(solar elevation).
        a = sum(h * v for h, v in zip(home, s, strict=True))
        b = sum(n * v for n, v in zip(north, s, strict=True))
        c_ = sum(e * v for e, v in zip(east, s, strict=True))
        shade, lift = QColor(self._theme.night), QColor(self._theme.day)
        nr, ng, nb = shade.redF(), shade.greenF(), shade.blueF()
        dr, dg, db = lift.redF(), lift.greenF(), lift.blueF()
        peak = 255.0 * self._greyline_opacity
        day_peak = peak * self._theme.day_lift
        n = GREYLINE_CELLS
        half = self._radius_km
        step = 2.0 * half / n
        radius = geo.EARTH_RADIUS_KM
        buf = bytearray(n * n * 4)
        i = 0
        for row in range(n):
            y = half - (row + 0.5) * step  # north is up
            for col in range(n):
                x = -half + (col + 0.5) * step
                rho = math.hypot(x, y)
                if rho < 1e-6:
                    sin_elev = a
                else:
                    ang = rho / radius
                    sin_elev = math.cos(ang) * a + math.sin(ang) * (y * b + x * c_) / rho
                dark = sun.darkness(sin_elev)
                night, day = dark * peak, (1.0 - dark) * day_peak  # premultiplied, side by side
                if night + day > 0.5:
                    buf[i] = int(nr * night + dr * day)
                    buf[i + 1] = int(ng * night + dg * day)
                    buf[i + 2] = int(nb * night + db * day)
                    buf[i + 3] = int(night + day)
                i += 4
        image = QImage(bytes(buf), n, n, n * 4, QImage.Format.Format_RGBA8888_Premultiplied).copy()
        self._greyline, self._greyline_key = image, key
        return image

    def _paint_greyline(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        image = self._greyline_image()
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(centre.x() - r_px, centre.y() - r_px, 2 * r_px, 2 * r_px), image)
        p.restore()
        if self._sun is None:
            return
        x, y = self._xy(*self._sun)
        if math.hypot(x, y) > self._radius_km * 0.97:
            return
        pt = self._to_screen(centre, scale, x, y)
        color = self._theme.color("sun")
        p.setPen(_pen(color, 1.5))
        p.setBrush(color)
        p.drawEllipse(pt, 4.0, 4.0)
        for k in range(8):  # rays
            ang = math.radians(k * 45)
            d = QPointF(math.sin(ang), -math.cos(ang))
            p.drawLine(pt + d * 6.5, pt + d * 9.5)

    def _paint_beam(self, p: QPainter, centre: QPointF, r_px: float) -> None:
        """The antenna's beam width, a soft wedge along the rotator's heading."""
        if self._heading is None or not self._beam_deg:
            return
        width = min(self._beam_deg, 359.0)
        rect = QRectF(centre.x() - r_px, centre.y() - r_px, 2 * r_px, 2 * r_px)
        wedge = QPainterPath()
        wedge.moveTo(centre)
        # Qt's angles run anticlockwise from 3 o'clock; a bearing runs clockwise from north.
        wedge.arcTo(rect, 90.0 - (self._heading - width / 2.0), -width)
        wedge.closeSubpath()
        base = self._theme.color("heading")
        glow = QRadialGradient(centre, r_px)
        for at, alpha in ((0.0, 95), (0.5, 60), (1.0, 38)):
            c = QColor(base)
            c.setAlpha(alpha)
            glow.setColorAt(at, c)
        p.fillPath(wedge, glow)
        edge = QColor(base)
        edge.setAlpha(110)
        p.setPen(_pen(edge, 1.0))
        for side in (-1, 1):
            p.drawLine(centre, self._ray_end(centre, r_px, self._heading + side * width / 2.0))

    def _paint_lines(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        t = self._theme
        if self._target is not None:
            p.setPen(_pen(t.color("target"), 2.0, Qt.PenStyle.DashLine))
            p.drawLine(centre, self._ray_end(centre, r_px, self._target))
        if self._heading is not None:
            p.setPen(_pen(t.color("heading"), 3.0))
            p.drawLine(centre, self._ray_end(centre, r_px, self._heading))
        p.setPen(_pen(t.color("compass"), 1.5))
        p.drawLine(centre + QPointF(-6, 0), centre + QPointF(6, 0))
        p.drawLine(centre + QPointF(0, -6), centre + QPointF(0, 6))

    def _spot_point(self, centre: QPointF, r_px: float, scale: float, spot: SpotMark) -> tuple[QPointF, bool]:
        x, y = self._xy(spot.lat, spot.lon)
        d = math.hypot(x, y)
        if d * scale <= r_px:
            return self._to_screen(centre, scale, x, y), True
        k = (r_px - 8) / (d * scale)
        return self._to_screen(centre, scale, x * k, y * k), False

    def _paint_spots(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        font = QFont(self.font())
        font.setBold(True)
        p.setFont(font)
        selected = None
        for spot in self._spots:
            if spot.call == self._selected:
                selected = spot
                continue
            self._paint_spot(p, centre, r_px, scale, spot, self._faded("spot", self.spot_alpha(spot)))
        if selected is not None:
            pt, inside = self._spot_point(centre, r_px, scale, selected)
            bearing = geo.bearing_of_xy(*self._xy(selected.lat, selected.lon))
            color = self.spot_color("selected")
            if self._long_path:
                p.setPen(_pen(color, 2.0, Qt.PenStyle.DashLine))
                p.drawLine(centre, self._ray_end(centre, r_px, (bearing + 180.0) % 360.0))
            p.setPen(_pen(color, 1.5, Qt.PenStyle.DotLine if self._long_path else Qt.PenStyle.SolidLine))
            p.drawLine(centre, pt)
            self._paint_spot(p, centre, r_px, scale, selected, color)

    def _cluster_inside(self, centre: QPointF, r_px: float, scale: float) -> list[tuple[ClusterMark, QPointF]]:
        """The cluster marks inside the disc, oldest first, with their screen points.
        A call in the spot history is drawn by _paint_spots instead."""
        mine = {s.call for s in self._spots}
        out = []
        for mark in self._cluster:
            if mark.call in mine:
                continue
            x, y = self._xy(mark.lat, mark.lon)
            if math.hypot(x, y) * scale > r_px - 2:
                continue
            out.append((mark, self._to_screen(centre, scale, x, y)))
        return out

    def _paint_cluster(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        if not self._cluster:
            return
        shown = self._cluster_inside(centre, r_px, scale)
        for mark, pt in shown:
            color = QColor(mark.color)
            color.setAlphaF(self.cluster_alpha(mark))
            if mark.approx:
                p.setPen(_pen(color, 1.2, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(pt, 5.0, 5.0)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(pt, 3.0, 3.0)
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 2))
        p.setFont(font)
        fm = QFontMetricsF(font)
        taken: list[QRectF] = []
        labelled = 0
        for mark, pt in reversed(shown):  # newest first
            if labelled >= MAX_CLUSTER_LABELS:
                break
            w, h = fm.horizontalAdvance(mark.call), fm.height()
            box = QRectF(pt.x() + 6, pt.y() - h / 2, w, h)
            if any(box.intersects(t) for t in taken):
                continue
            taken.append(box.adjusted(-2, -1, 2, 1))
            labelled += 1
            alpha = self.cluster_alpha(mark)
            halo = self._theme.color("bg")
            halo.setAlphaF(0.8 * alpha)
            p.setPen(halo)  # a thin outline, so a call reads over coastlines and other calls
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                p.drawText(box.translated(dx, dy), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           mark.call)
            color = QColor(mark.color)
            color.setAlphaF(alpha)
            p.setPen(color)
            p.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, mark.call)

    def cluster_at(self, pos: QPointF) -> ClusterMark | None:
        """The newest cluster mark within PICK_RADIUS_PX of a point on the widget."""
        if self._home is None or not self._cluster:
            return None
        centre, r_px, scale = self._geometry()
        for mark, pt in reversed(self._cluster_inside(centre, r_px, scale)):
            if math.hypot(pt.x() - pos.x(), pt.y() - pos.y()) <= PICK_RADIUS_PX:
                return mark
        return None

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            mark = self.cluster_at(QPointF(event.pos()))
            if mark is None:
                QToolTip.hideText()
                event.ignore()
            else:
                # Escaped: the comment comes from the cluster, and Qt would take "<b>…" as rich text.
                tip = html.escape(cluster_tip(mark, self._now())).replace("\n", "<br>")
                QToolTip.showText(event.globalPos(), f"<qt>{tip}</qt>", self)
            return True
        return super().event(event)

    def _faded(self, name: str, alpha: float) -> QColor:
        color = self.spot_color(name)
        color.setAlphaF(alpha)
        return color

    def _paint_spot(self, p: QPainter, centre: QPointF, r_px: float, scale: float,
                    spot: SpotMark, color: QColor) -> None:
        pt, inside = self._spot_point(centre, r_px, scale, spot)
        p.setPen(_pen(color, 1.5))
        p.setBrush(QBrush(color) if inside else Qt.BrushStyle.NoBrush)
        p.drawEllipse(pt, 4.5, 4.5)
        p.setPen(color)
        if inside:
            p.drawText(pt + QPointF(7, -6), spot.call)
            return
        # Beyond the ring: the marker sits on the edge, so the call goes inside it.
        text = f"{spot.call} ›"
        fm = QFontMetricsF(p.font())
        w, h = fm.horizontalAdvance(text), fm.height()
        dx, dy = pt.x() - centre.x(), pt.y() - centre.y()
        n = math.hypot(dx, dy) or 1.0
        back = math.hypot(w / 2, h / 2) + 8
        at = QPointF(pt.x() - dx / n * back, pt.y() - dy / n * back)
        p.drawText(QRectF(at.x() - w / 2, at.y() - h / 2, w, h), Qt.AlignmentFlag.AlignCenter, text)

    def _paint_compass(self, p: QPainter, centre: QPointF, r_px: float) -> None:
        compass = self._theme.color("compass")
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(_pen(compass, 1.5))
        p.drawEllipse(centre, r_px, r_px)
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 1))
        p.setFont(font)
        fm = QFontMetricsF(font)
        names = {0: "N", 90: "E", 180: "S", 270: "W"}
        for deg in range(0, 360, 5):
            a = math.radians(deg)
            s, c = math.sin(a), -math.cos(a)
            length = 10 if deg % 30 == 0 else 6 if deg % 10 == 0 else 3
            p.setPen(_pen(compass, 1.5 if deg % 30 == 0 else 1.0))
            p.drawLine(QPointF(centre.x() + r_px * s, centre.y() + r_px * c),
                       QPointF(centre.x() + (r_px - length) * s, centre.y() + (r_px - length) * c))
            if deg % 30 == 0:
                text = names.get(deg, str(deg))
                rr = r_px + 13
                pt = QPointF(centre.x() + rr * s, centre.y() + rr * c)
                w = fm.horizontalAdvance(text)
                p.setPen(self._theme.color("selected") if deg == 0 else compass)
                p.drawText(QRectF(pt.x() - w / 2 - 2, pt.y() - fm.height() / 2, w + 4, fm.height()),
                           Qt.AlignmentFlag.AlignCenter, text)
        if self._heading is not None:
            tip = self._ray_end(centre, r_px - 1, self._heading)
            a = math.radians(self._heading)
            back = QPointF(-math.sin(a), math.cos(a))
            side = QPointF(math.cos(a), math.sin(a))
            tri = QPolygonF([tip, tip + back * 14 + side * 7, tip + back * 14 - side * 7])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._theme.color("heading"))
            p.drawPolygon(tri)

    def _paint_captions(self, p: QPainter, tiles: bool) -> None:
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 2))
        p.setFont(font)
        p.setPen(self._theme.color("compass"))
        unit_km = KM_PER_MILE if self._units == "mi" else 1.0
        level = LEVEL_NAMES[self.level()] if len(self._levels_km) == len(LEVEL_NAMES) else ""
        home = self._home[2] if self._home else ""
        p.drawText(QPointF(8, 16), f"{level} · radius {self._radius_km / unit_km:,.0f} {self._units}")
        p.drawText(QPointF(8, 32), f"Home {home}")
        if self._cluster or self._only_band:
            approx = sum(1 for m in self._cluster if m.approx)
            text = f"{len(self._cluster) or 'No'} cluster/RBN spots"
            if self._only_band:
                text += f" on {self._only_band}"
            if approx:
                text += f" · {approx} hollow: placed by country only"
            p.drawText(QPointF(8, self.height() - 8), text)
        if tiles:
            fm = QFontMetricsF(font)
            w = fm.horizontalAdvance(ATTRIBUTION)
            p.drawText(QPointF(self.width() - w - 8, self.height() - 8), ATTRIBUTION)

    # ── input ──
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._home is None:
            return
        centre, r_px, _scale = self._geometry()
        pos = event.position()
        dx, dy = pos.x() - centre.x(), centre.y() - pos.y()
        if math.hypot(dx, dy) > r_px + MARGIN_PX:
            return
        hit = self._pick(pos)
        if hit is not None:
            kind, call, pt, color = hit
            self._flash = (pt, color, time.monotonic())
            self._flash_timer.start()
            self.update()
            if kind == "spot":
                self.spotPicked.emit(call)
            else:
                mark = self.cluster_at(pos)
                assert mark is not None
                self.clusterSpotPicked.emit(mark.call, round(mark.freq_khz * 1000))
            return
        if math.hypot(dx, dy) < 4:
            return
        self.headingPicked.emit(round(geo.bearing_of_xy(dx, dy)) % 360)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._mouse = event.position()
        self._update_hover()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._mouse = None
        self._update_hover()
        super().leaveEvent(event)

    # ── what's under the pointer ──
    def _pick(self, pos: QPointF) -> tuple[str, str, QPointF, QColor] | None:
        """The spot or mark a click at pos would take: ("spot" or "cluster", call, its point, its colour).
        History spots come first, as they're drawn on top."""
        if self._home is None:
            return None
        centre, r_px, scale = self._geometry()
        if math.hypot(pos.x() - centre.x(), pos.y() - centre.y()) > r_px + MARGIN_PX:
            return None
        for spot in reversed(self._spots):
            pt, _ = self._spot_point(centre, r_px, scale, spot)
            if math.hypot(pt.x() - pos.x(), pt.y() - pos.y()) <= PICK_RADIUS_PX:
                color = self.spot_color("selected" if spot.call == self._selected else "spot")
                return "spot", spot.call, pt, color
        for mark, pt in reversed(self._cluster_inside(centre, r_px, scale)):
            if math.hypot(pt.x() - pos.x(), pt.y() - pos.y()) <= PICK_RADIUS_PX:
                return "cluster", mark.call, pt, QColor(mark.color)
        return None

    def hovered(self) -> str | None:
        """The call of the spot or mark under the pointer, if any."""
        return self._hover[1] if self._hover else None

    def _update_hover(self) -> None:
        hit = self._pick(self._mouse) if self._mouse is not None else None
        key = (hit[0], hit[1]) if hit else None
        if hit:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        if key != self._hover:
            self._hover = key
            self.update()

    def _flash_step(self) -> None:
        if self._flash is None or time.monotonic() - self._flash[2] >= FLASH_S:
            self._flash = None
            self._flash_timer.stop()
        self.update()

    def _paint_flash(self, p: QPainter) -> None:
        if self._flash is None:
            return
        pt, color, at = self._flash
        k = min(1.0, max(0.0, (time.monotonic() - at) / FLASH_S))
        ring = QColor(color)
        ring.setAlphaF(1.0 - k)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(_pen(ring, 2.5))
        p.drawEllipse(pt, 7.0 + 18.0 * k, 7.0 + 18.0 * k)

    def _paint_hover(self, p: QPainter, centre: QPointF, r_px: float, scale: float) -> None:
        """A ring round the spot or mark under the pointer, and its call with what a click does."""
        if self._mouse is None or self._hover is None:
            return
        hit = self._pick(self._mouse)
        if hit is None:
            return
        kind, call, pt, color = hit
        detail = "click to look up"
        if kind == "cluster":
            mark = self.cluster_at(self._mouse)
            if mark is not None:
                detail = f"{mark.freq_khz / 1000:.3f} · {detail}"
        bg = self._theme.color("bg")
        halo = QColor(bg)
        halo.setAlphaF(0.85)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(_pen(halo, 4.5))
        p.drawEllipse(pt, 9.0, 9.0)
        p.setPen(_pen(color, 2.0))
        p.drawEllipse(pt, 9.0, 9.0)

        bold = QFont(self.font())
        bold.setBold(True)
        plain = QFont(self.font())
        fb, fp = QFontMetricsF(bold), QFontMetricsF(plain)
        gap = fp.horizontalAdvance("  ")
        w = fb.horizontalAdvance(call) + gap + fp.horizontalAdvance(detail) + 12
        h = max(fb.height(), fp.height()) + 6
        x = pt.x() + 14
        if x + w > self.width() - 4:
            x = pt.x() - 14 - w  # flip to the left near the right edge
        y = min(max(4.0, pt.y() - h / 2), self.height() - h - 4)
        box = QRectF(max(4.0, x), y, w, h)
        fill = QColor(bg)
        fill.setAlphaF(0.92)
        p.setPen(_pen(color, 1.2))
        p.setBrush(fill)
        p.drawRoundedRect(box, 5, 5)
        text = box.adjusted(6, 0, -6, 0)
        p.setFont(bold)
        p.setPen(color)
        p.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, call)
        p.setFont(plain)
        p.setPen(self._theme.color("compass"))
        p.drawText(text.adjusted(fb.horizontalAdvance(call) + gap, 0, 0, 0),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, detail)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._wheel += event.angleDelta().y()
        while abs(self._wheel) >= 120:
            step = -1 if self._wheel > 0 else 1  # wheel up = zoom in
            self._wheel += 120 * step
            self.step_level(step)
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._cache_key = None
        super().resizeEvent(event)


def cluster_tip(mark: ClusterMark, now: float) -> str:
    """A cluster mark's tooltip: what was heard, by whom, and how sure its position is."""
    minutes = max(0, round((now - mark.when) / 60))
    age = "just now" if minutes == 0 else f"{minutes} min ago"
    lines = [f"{mark.call}  ·  {mark.freq_khz:,.1f} kHz ({mark.band})  ·  {mark.source}, {age}"]
    heard = f"de {mark.spotter}" + (f": {mark.comment}" if mark.comment else "")
    lines.append(heard)
    lines.append(f"Position: {mark.basis}")
    if mark.approx:
        lines.append("Placed by its country only: it may be far from here.")
    lines.append("Click to look it up, as for a spot clicked in AetherSDR; the heading comes from the callbook.")
    return "\n".join(lines)
