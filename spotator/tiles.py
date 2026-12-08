# SPDX-License-Identifier: GPL-3.0-or-later
"""OpenStreetMap street tiles for the local zoom, cached on disk.

Following OSM's tile usage policy (https://operations.osmfoundation.org/policies/tiles/):
an identifying User-Agent, honour the cache, no prefetching, and show
"© OpenStreetMap contributors". Tiles are only ever asked for around home at
local zoom, at most 2 at a time, so the load is a few dozen tiles, then the cache.
"""

from __future__ import annotations

import math
from collections import OrderedDict

from PySide6.QtCore import QObject, QStandardPaths, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkDiskCache,
    QNetworkReply,
    QNetworkRequest,
)

from . import __version__

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
ATTRIBUTION = "© OpenStreetMap contributors"
USER_AGENT = f"Spotator/{__version__} (+https://github.com/sadkins0101/Spotator)"
TILE_PX = 256
MAX_ZOOM = 18
MAX_IN_FLIGHT = 2
MEMORY_TILES = 256


def lonlat_to_tile(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Web Mercator tile coordinates (fractional) of a point at a zoom."""
    lat = max(-85.05112878, min(85.05112878, lat))
    n = 2.0 ** zoom
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n
    return x, y


def km_per_pixel(lat: float, zoom: float) -> float:
    """Ground size of one tile pixel at a latitude: 40,075 km / (256 * 2^zoom) * cos(lat)."""
    return 40075.016686 * math.cos(math.radians(lat)) / (TILE_PX * 2.0 ** zoom)


CACHE_DIR: str | None = None
"""Where tiles are kept on disk; None for the system's cache folder. Tests point it elsewhere."""


class TileCache(QObject):
    tileReady = Signal()
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._net = QNetworkAccessManager(self)
        disk = QNetworkDiskCache(self)
        base = CACHE_DIR or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
        disk.setCacheDirectory(f"{base}/osm-tiles")
        disk.setMaximumCacheSize(200 * 1024 * 1024)
        self._net.setCache(disk)
        self._memory: OrderedDict[tuple[int, int, int], QPixmap] = OrderedDict()
        self._wanted: list[tuple[int, int, int]] = []
        self._in_flight: dict[tuple[int, int, int], QNetworkReply] = {}
        self._failed: set[tuple[int, int, int]] = set()

    def tile(self, z: int, x: int, y: int) -> QPixmap | None:
        """A tile if cached in memory; otherwise None, and it is fetched (tileReady follows)."""
        n = 2 ** z
        key = (z, x % n, y)
        if not 0 <= y < n:
            return None
        pix = self._memory.get(key)
        if pix is not None:
            self._memory.move_to_end(key)
            return pix
        if key not in self._in_flight and key not in self._failed and key not in self._wanted:
            self._wanted.append(key)
        return None

    def begin_frame(self) -> None:
        """Call before asking for a frame's tiles: requests from older frames not yet sent are dropped."""
        self._wanted.clear()

    def end_frame(self) -> None:
        self._pump()

    def _pump(self) -> None:
        while self._wanted and len(self._in_flight) < MAX_IN_FLIGHT:
            key = self._wanted.pop(0)
            z, x, y = key
            req = QNetworkRequest(QUrl(TILE_URL.format(z=z, x=x, y=y)))
            req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, USER_AGENT)
            req.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                             QNetworkRequest.CacheLoadControl.PreferCache)
            reply = self._net.get(req)
            self._in_flight[key] = reply
            reply.finished.connect(lambda key=key, reply=reply: self._on_finished(key, reply))

    def _on_finished(self, key: tuple[int, int, int], reply: QNetworkReply) -> None:
        self._in_flight.pop(key, None)
        if reply.error() == QNetworkReply.NetworkError.NoError:
            pix = QPixmap()
            if pix.loadFromData(bytes(reply.readAll().data())):
                self._memory[key] = pix
                while len(self._memory) > MEMORY_TILES:
                    self._memory.popitem(last=False)
                self.tileReady.emit()
            else:
                self._failed.add(key)
        else:
            self._failed.add(key)
            self.failed.emit(reply.errorString())
        reply.deleteLater()
        self._pump()
