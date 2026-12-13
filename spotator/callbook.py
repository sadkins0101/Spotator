# SPDX-License-Identifier: GPL-3.0-or-later
"""Where a station is: QRZ first, then HamQTH. No guessed headings.

A lookup gives a Location only when a callbook says where the station itself
is: a position the station set, a geocoded address, a ZIP code, or the
station's own grid locator. A state or country centre, a position of unknown
origin, or another call's home record (W1CALL's for W1CALL/P or VP2V/W1CALL)
gives no Location, only a warning, so the rotator is never turned on a guess.
A coarse position is passed back as `coarse`, for information only.

QRZ: the XML interface at xmldata.qrz.com (the same request flow as
AetherSDR's src/core/QrzClient.cpp). The `geoloc` values below follow QRZ's
XML specification; an unknown or missing `geoloc` is treated as "origin
unknown" and not used. The login sends the password as a query parameter over
HTTPS, as QRZ's examples do; it is never logged or shown.

HamQTH: the v2 JSON API (https://www.hamqth.com/developers.php). The
password goes in a POST body, never in a URL. The page asks apps to credit
"Data provided by HamQTH.com", hence the source name.

`Callbook.lookup` blocks; `LookupRunner` runs it on one worker thread.
"""

from __future__ import annotations

import json
import queue
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import certifi
from PySide6.QtCore import QObject, Qt, Signal

from .geo import GridError, grid_to_latlon, normalize_grid

if TYPE_CHECKING:
    from .lookupcache import LookupCache

QRZ_URL = "https://xmldata.qrz.com/xml/current/"
HAMQTH_LOGIN_URL = "https://www.hamqth.com/api/v2/login"
HAMQTH_CALLBOOK_URL = "https://www.hamqth.com/api/v2/callbook/"
HAMQTH_APP = "spotator"
QRZ = "QRZ"
HAMQTH = "HamQTH.com"

TIMEOUT_S = 15.0
MAX_REPLY_BYTES = 1 << 20
# Re-login this long before HamQTH's token runs out, not after.
TOKEN_MARGIN_S = 60.0

NO_CALLBOOK = "No callbook is set up: add QRZ or HamQTH in Settings."

# geoloc values that place the station itself, and how to say so.
_QRZ_PRECISE = {
    "user": "location set by the station",
    "geocode": "geocoded address",
    "grid": "the station's grid",
    "zip": "ZIP code centre",
}
# geoloc values that place only a region: information, never a heading.
_QRZ_COARSE = {
    "state": "state centre",
    "dxcc": "country centre",
}

_CALLSIGN = re.compile(r"[A-Z0-9/]{3,20}")


# ── Data ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class Location:
    lat: float
    lon: float
    source: str
    """"QRZ" or "HamQTH.com"."""
    basis: str
    """Plain words: what the position is, e.g. "grid FN31pr"."""
    grid: str | None


@dataclass(frozen=True)
class Station:
    """Who the record names: for display only, never used to aim."""

    call: str
    """The record's own call: W1CALL when VP2V/W1CALL was asked and the home record came back."""
    name: str
    """"" when the record has none."""
    place: str
    """"Leeds, West Yorkshire, England": the parts the record has, "" when none."""
    source: str


@dataclass(frozen=True)
class LookupResult:
    call: str
    """As asked, upper-case."""
    location: Location | None
    """None: no heading may be used."""
    warnings: tuple[str, ...]
    """Every reason a source gave no usable location, and any caution."""
    coarse: Location | None = None
    """A region-centre or unknown-origin position a source had. Information only, never used to turn."""
    station: Station | None = None
    """Name and place from the first record found, even one that gave no heading."""


class FetchError(Exception):
    """A network failure. The message names the host only: never a URL query, password or key."""


# ── Network ─────────────────────────────────────────────────────────────────

Fetch = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]

_opener: urllib.request.OpenerDirector | None = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Neither callbook API redirects, and following one would carry the HamQTH
    token's Authorization header to wherever it pointed. A 30x comes back as its status."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


def default_fetch(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    """One HTTPS request. Returns (status, body) for any HTTP status; raises FetchError on network failure."""
    global _opener
    if _opener is None:
        context = ssl.create_default_context(cafile=certifi.where())
        _opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), _NoRedirect)
    host = urllib.parse.urlsplit(url).netloc
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _opener.open(request, timeout=timeout) as reply:
            return reply.status, reply.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as e:
        try:
            data = e.read(MAX_REPLY_BYTES)
        except OSError:
            data = b""
        return e.code, data
    except urllib.error.URLError as e:
        raise FetchError(f"{host} unreachable: {_reason(e.reason)}") from None
    except (OSError, ValueError) as e:  # timeouts, resets, http.client errors
        raise FetchError(f"{host} unreachable: {_reason(e)}") from None


def _reason(reason: object) -> str:
    if isinstance(reason, BaseException):
        return type(reason).__name__ if not str(reason) else str(reason)
    return str(reason)


def is_callsign(text: str) -> bool:
    """Letters, digits and "/" only, 3-20 characters, with at least one letter and one digit."""
    t = text.strip().upper()
    return (
        bool(_CALLSIGN.fullmatch(t))
        and any(c.isalpha() for c in t)
        and any(c.isdigit() for c in t)
    )


# ── Parsing (pure) ──────────────────────────────────────────────────────────


@dataclass
class _QrzReply:
    key: str = ""
    error: str = ""
    message: str = ""
    record: dict[str, str] | None = None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_qrz(data: bytes) -> _QrzReply:
    reply = _QrzReply()
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        reply.error = "unreadable reply"
        return reply
    for block in root:
        name = _local(block.tag)
        if name == "Session":
            for child in block:
                text = (child.text or "").strip()
                tag = _local(child.tag)
                if tag == "Key":
                    reply.key = text
                elif tag == "Error":
                    reply.error = text
                elif tag == "Message":
                    reply.message = text
        elif name == "Callsign":
            reply.record = {_local(c.tag).lower(): (c.text or "").strip() for c in block}
    return reply


def _session_invalid(error: str) -> bool:
    e = error.lower()
    return "session" in e and ("timeout" in e or "invalid" in e)


def _float(text: object) -> float | None:
    try:
        value = float(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if value == value else None  # NaN


def _latlon(lat: object, lon: object) -> tuple[float, float] | None:
    la, lo = _float(lat), _float(lon)
    if la is None or lo is None or not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    return la, lo


def _square_grid(text: object) -> str | None:
    """A normalized locator of at least 4 characters, else None. A 2-character field is too coarse to aim with."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        g = normalize_grid(text)
    except GridError:
        return None
    return g if len(g) >= 4 else None


def _in_square(grid: str, lat: float, lon: float) -> bool:
    lon0 = -180.0 + (ord(grid[0]) - ord("A")) * 20.0 + int(grid[2]) * 2.0
    lat0 = -90.0 + (ord(grid[1]) - ord("A")) * 10.0 + int(grid[3]) * 1.0
    return lon0 <= lon < lon0 + 2.0 and lat0 <= lat < lat0 + 1.0


def _join(*parts: object) -> str:
    seen: list[str] = []
    for p in parts:
        t = p.strip() if isinstance(p, str) else ""
        if t and t not in seen:
            seen.append(t)
    return ", ".join(seen)


def _qrz_station(record: dict[str, str]) -> Station:
    name = record.get("name_fmt", "").strip() or " ".join(
        p.strip() for p in (record.get("fname", ""), record.get("name", "")) if p.strip())
    place = _join(record.get("addr2"), record.get("state"), record.get("country") or record.get("land"))
    return Station(record.get("call", "").upper(), name, place, QRZ)


def _hamqth_station(returned: str, data: dict) -> Station:
    name = data.get("name") if isinstance(data.get("name"), str) else ""
    if not name.strip() and isinstance(data.get("nick"), str):
        name = data["nick"]
    region = data.get("region") if isinstance(data.get("region"), dict) else {}
    place = _join(data.get("qth"), region.get("usState"), data.get("country"))
    return Station(returned, name.strip(), place, HAMQTH)


def _home_record(source: str, returned: str, asked: str) -> str:
    return f"{source} returned {returned}'s home record; {asked} may be operating elsewhere."


@dataclass
class _Verdict:
    location: Location | None = None
    coarse: Location | None = None
    warning: str | None = None
    station: Station | None = None


def _judge_qrz(asked: str, record: dict[str, str], message: str) -> _Verdict:
    verdict = _judge_qrz_location(asked, record, message)
    if record.get("call"):
        verdict.station = _qrz_station(record)
    return verdict


def _judge_qrz_location(asked: str, record: dict[str, str], message: str) -> _Verdict:
    returned = record.get("call", "").upper()
    if returned != asked:
        if not returned:
            return _Verdict(warning=f"QRZ's record for {asked} has no callsign, so it isn't used.")
        return _Verdict(warning=_home_record(QRZ, returned, asked))

    geoloc = record.get("geoloc", "").strip().lower()
    position = _latlon(record.get("lat"), record.get("lon"))
    grid = _square_grid(record.get("grid"))
    says = f" QRZ says: {message}" if message else ""

    if geoloc in _QRZ_PRECISE:
        basis = _QRZ_PRECISE[geoloc]
        if geoloc == "grid" and grid:
            basis = f"grid {grid}"
        if position:
            return _Verdict(location=Location(position[0], position[1], QRZ, basis, grid))
        if grid:
            lat, lon = grid_to_latlon(grid)
            return _Verdict(location=Location(lat, lon, QRZ, f"grid {grid}", grid))
        return _Verdict(warning=f"QRZ has no position for {asked}.{says}")

    if geoloc in _QRZ_COARSE:
        what = _QRZ_COARSE[geoloc]
        coarse = Location(position[0], position[1], QRZ, what, grid) if position else None
        return _Verdict(coarse=coarse, warning=f"QRZ has only the {what} for {asked}.{says}")

    if not position and not grid:
        return _Verdict(warning=f"QRZ has no location for {asked}.{says}")
    if position:
        coarse = Location(position[0], position[1], QRZ, "position of unknown origin", grid)
    else:
        lat, lon = grid_to_latlon(grid)  # type: ignore[arg-type]
        coarse = Location(lat, lon, QRZ, f"grid {grid}, of unknown origin", grid)
    why = f"an unknown origin ({geoloc!r})" if geoloc and geoloc != "none" else "no stated origin"
    if geoloc == "none":
        return _Verdict(coarse=coarse, warning=f"QRZ has no location for {asked}.{says}")
    return _Verdict(coarse=coarse, warning=f"QRZ's position for {asked} has {why}, so it isn't used.{says}")


def _judge_hamqth(asked: str, data: object) -> _Verdict:
    verdict = _judge_hamqth_location(asked, data)
    if isinstance(data, dict):
        returned = str(data.get("callsign") or "").strip().upper()
        if returned:
            verdict.station = _hamqth_station(returned, data)
    return verdict


def _judge_hamqth_location(asked: str, data: object) -> _Verdict:
    if not isinstance(data, dict):
        return _Verdict(warning=f"HamQTH's reply for {asked} couldn't be read.")
    returned = str(data.get("callsign") or "").strip().upper()
    if returned != asked:
        if not returned:
            return _Verdict(warning=f"HamQTH's record for {asked} has no callsign, so it isn't used.")
        return _Verdict(warning=_home_record(HAMQTH, returned, asked))
    place = data.get("location") if isinstance(data.get("location"), dict) else {}
    grid = _square_grid(place.get("grid"))
    if not grid:
        return _Verdict(warning=f"HamQTH has no locator for {asked}.")
    position = _latlon(place.get("lat"), place.get("lon"))
    if position and _in_square(grid, *position):
        return _Verdict(location=Location(position[0], position[1], HAMQTH, f"station position in grid {grid}", grid))
    lat, lon = grid_to_latlon(grid)
    return _Verdict(location=Location(lat, lon, HAMQTH, f"grid {grid}", grid))


# ── Callbook ────────────────────────────────────────────────────────────────


class _Unsure(Exception):
    """This source failed in a way that says nothing about the call (network, login, server error)."""


class Callbook:
    """QRZ, then HamQTH. Blocking; call `lookup` from one thread only."""

    def __init__(
        self,
        qrz: Credentials | None,
        hamqth: Credentials | None,
        *,
        fetch: Fetch = default_fetch,
        clock: Callable[[], float] = time.monotonic,
        agent: str = "Spotator/0.1",
        cache: LookupCache | None = None,
    ) -> None:
        """cache: answers saved between runs (lookupcache); None keeps them in memory only."""
        from .lookupcache import LookupCache  # it needs this module's result types

        self._qrz = qrz if qrz and qrz.username and qrz.password else None
        self._hamqth = hamqth if hamqth and hamqth.username and hamqth.password else None
        self._fetch = fetch
        self._clock = clock
        self._agent = agent
        self._cache = cache if cache is not None else LookupCache()
        self._books = "+".join(name for name, on in ((QRZ, self._qrz), (HAMQTH, self._hamqth)) if on)
        """Which callbooks answer: a saved "no position" counts only from the same ones."""
        self._qrz_key = ""
        self._token = ""
        self._token_until = float("-inf")

    def __repr__(self) -> str:
        return (
            f"Callbook(qrz={'on' if self._qrz else 'off'}, "
            f"hamqth={'on' if self._hamqth else 'off'}, cached={self._cache.count()})"
        )

    # Public

    def lookup(self, call: str) -> LookupResult:
        asked = call.strip().upper()
        if not is_callsign(asked):
            return LookupResult(asked, None, (f"{asked or 'An empty call'} is not a callsign, so it wasn't looked up.",))
        if not self._qrz and not self._hamqth:
            return LookupResult(asked, None, (NO_CALLBOOK,))

        cached = self._cache.get(asked, self._books)
        if cached is not None:
            return cached
        self._cache.note_question()

        warnings: list[str] = []
        coarse: Location | None = None
        location: Location | None = None
        station: Station | None = None
        sure = True
        for name, source in ((QRZ, self._lookup_qrz), (HAMQTH, self._lookup_hamqth)):
            if (name == QRZ and not self._qrz) or (name == HAMQTH and not self._hamqth):
                continue
            try:
                verdict = source(asked)
            except _Unsure as e:
                sure = False
                warnings.append(self._scrub(str(e)))
                continue
            except FetchError as e:
                sure = False
                warnings.append(self._scrub(f"{name}: {e}"))
                continue
            except Exception as e:  # a reply nobody expected: say so, and try the next source
                sure = False
                warnings.append(f"{name}: its reply could not be read ({type(e).__name__})")
                continue
            if verdict.warning:
                warnings.append(self._scrub(verdict.warning))
            coarse = coarse or verdict.coarse
            station = station or verdict.station
            if verdict.location:
                location = verdict.location
                break

        result = LookupResult(asked, location, tuple(warnings), None if location else coarse, station)
        if location or sure:
            self._cache.put(asked, self._books, result)
        return result

    def peek(self, call: str) -> LookupResult | None:
        """A saved answer for the call, without asking anyone; None if there's none."""
        asked = call.strip().upper()
        if not is_callsign(asked) or not self._books:
            return None
        return self._cache.get(asked, self._books)

    # QRZ

    def _qrz_get(self, query: dict[str, str]) -> _QrzReply:
        url = QRZ_URL + "?" + urllib.parse.urlencode(query)
        status, data = self._fetch("GET", url, {"User-Agent": self._agent}, None, TIMEOUT_S)
        if status != 200:
            raise _Unsure(f"QRZ answered HTTP {status}.")
        return _parse_qrz(data)

    def _qrz_login(self) -> None:
        assert self._qrz is not None
        self._qrz_key = ""
        reply = self._qrz_get({
            "username": self._qrz.username,
            "password": self._qrz.password,
            "agent": self._agent,
        })
        if not reply.key:
            raise _Unsure(f"QRZ login failed: {reply.error or 'no session key returned'}.")
        self._qrz_key = reply.key

    def _lookup_qrz(self, asked: str) -> _Verdict:
        for attempt in (1, 2):
            if not self._qrz_key:
                self._qrz_login()
            reply = self._qrz_get({"s": self._qrz_key, "callsign": asked})
            if reply.record is not None and reply.record.get("call"):
                if reply.key:
                    self._qrz_key = reply.key
                return _judge_qrz(asked, reply.record, reply.message)
            if "not found" in reply.error.lower():
                if reply.key:
                    self._qrz_key = reply.key
                return _Verdict(warning=f"QRZ has no record for {asked}.")
            if (not reply.key or _session_invalid(reply.error)) and attempt == 1:
                self._qrz_key = ""
                continue
            raise _Unsure(f"QRZ: {reply.error or 'no data returned'}.")
        raise _Unsure("QRZ: the session expired again right after logging in.")

    # HamQTH

    def _hamqth_login(self) -> None:
        assert self._hamqth is not None
        self._token, self._token_until = "", float("-inf")
        body = json.dumps({"callsign": self._hamqth.username, "password": self._hamqth.password}).encode()
        status, data = self._fetch(
            "POST",
            HAMQTH_LOGIN_URL,
            {"User-Agent": self._agent, "Content-Type": "application/json", "Accept": "application/json"},
            body,
            TIMEOUT_S,
        )
        if status == 401:
            raise _Unsure("HamQTH login failed: wrong callsign or password.")
        if status == 429:
            raise _Unsure("HamQTH refused the login for now after too many attempts; try again later.")
        if status != 200:
            raise _Unsure(f"HamQTH login answered HTTP {status}.")
        try:
            reply = json.loads(data)
            token = str(reply["token"])
            lifetime = float(reply.get("expiresIn", 3600))
        except (ValueError, KeyError, TypeError):
            raise _Unsure("HamQTH login reply couldn't be read.") from None
        if not token:
            raise _Unsure("HamQTH login returned no token.")
        self._token = token
        self._token_until = self._clock() + lifetime - TOKEN_MARGIN_S

    def _lookup_hamqth(self, asked: str) -> _Verdict:
        url = (
            HAMQTH_CALLBOOK_URL
            + urllib.parse.quote(asked, safe="")
            + "?"
            + urllib.parse.urlencode({"app": HAMQTH_APP})
        )
        for attempt in (1, 2):
            if not self._token or self._clock() >= self._token_until:
                self._hamqth_login()
            status, data = self._fetch(
                "GET",
                url,
                {"User-Agent": self._agent, "Accept": "application/json",
                 "Authorization": f"Bearer {self._token}"},
                None,
                TIMEOUT_S,
            )
            if status == 200:
                try:
                    reply = json.loads(data)
                except ValueError:
                    raise _Unsure(f"HamQTH's reply for {asked} couldn't be read.") from None
                return _judge_hamqth(asked, reply)
            if status == 404:
                return _Verdict(warning=f"HamQTH has no record for {asked}.")
            if status == 401 and attempt == 1:
                self._token, self._token_until = "", float("-inf")
                continue
            raise _Unsure(f"HamQTH answered HTTP {status}.")
        raise _Unsure("HamQTH: the token was refused again right after logging in.")

    # Secrets

    def _scrub(self, text: str) -> str:
        for secret in (
            self._qrz.password if self._qrz else "",
            self._hamqth.password if self._hamqth else "",
            self._qrz_key,
            self._token,
        ):
            if secret:
                for form in {secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret)}:
                    text = text.replace(form, "•••")
        return text


# ── Qt ──────────────────────────────────────────────────────────────────────


class LookupRunner(QObject):
    """Runs lookups one at a time on a worker thread.

    `finished` is always emitted from the event loop of the runner's thread,
    never inside submit(). The worker is a daemon, so quitting never waits for
    a slow callbook to time out.
    """

    finished = Signal(int, object)  # (seq, LookupResult)
    _ready = Signal(int, object)

    def __init__(self, callbook: Callbook, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._callbook = callbook
        self._seq = 0
        self._closed = threading.Event()
        self._jobs: queue.SimpleQueue[tuple[int, str, Callbook] | None] = queue.SimpleQueue()
        self._ready.connect(self.finished, Qt.ConnectionType.QueuedConnection)
        self._worker = threading.Thread(target=self._work, name="callbook", daemon=True)
        self._worker.start()

    def set_callbook(self, callbook: Callbook) -> None:
        self._callbook = callbook

    def peek(self, call: str) -> LookupResult | None:
        """A saved answer, at once and without the network; None if a lookup is needed."""
        return self._callbook.peek(call)

    def submit(self, call: str) -> int:
        self._seq += 1
        self._jobs.put((self._seq, call, self._callbook))
        return self._seq

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None and not self._closed.is_set():
            seq, call, callbook = job
            try:
                result = callbook.lookup(call)
            except Exception as error:  # a bug, not a lookup outcome; the type alone can't leak a secret
                result = LookupResult(call.strip().upper(), None, (f"The lookup failed ({type(error).__name__}).",))
            if self._closed.is_set():
                return
            try:
                self._ready.emit(seq, result)
            except RuntimeError:  # the runner was deleted: the app is quitting
                return

    def shutdown(self) -> None:
        self._closed.set()
        self._jobs.put(None)
