# SPDX-License-Identifier: GPL-3.0-or-later
"""Callbook: QRZ first, HamQTH as fallback, never a guessed heading. All network is faked."""

from __future__ import annotations

import json
import os
import urllib.parse
from dataclasses import dataclass

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from spotator.lookupcache import DAY_S, LookupCache  # noqa: E402
from spotator.callbook import (  # noqa: E402
    HAMQTH,
    NO_CALLBOOK,
    QRZ,
    Callbook,
    Credentials,
    FetchError,
    LookupResult,
    LookupRunner,
    is_callsign,
)

QRZ_PW = "qrz-Secret-pw"
HQ_PW = "hq-Secret-pw"
KEY1 = "2331uf894c4bd29f3923f3bacf02c532d7bd9"  # the example session key from QRZ's XML spec
KEY2 = "9999ab894c4bd29f3923f3bacf02c532d7bd9"
TOKEN1 = "4f9c0000tokenone0000e21a"
TOKEN2 = "4f9c1111tokentwo1111e21a"
SECRETS = (QRZ_PW, HQ_PW, KEY1, KEY2, TOKEN1, TOKEN2)


# ── Fake network ────────────────────────────────────────────────────────────


@dataclass
class Req:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None

    @property
    def query(self) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.url).query))

    @property
    def is_qrz(self) -> bool:
        return self.url.startswith("https://xmldata.qrz.com/")

    @property
    def is_hamqth_login(self) -> bool:
        return self.url == "https://www.hamqth.com/api/v2/login"

    @property
    def is_hamqth_lookup(self) -> bool:
        return self.url.startswith("https://www.hamqth.com/api/v2/callbook/")


class FakeFetch:
    """Serves scripted replies in order and records every request."""

    def __init__(self, *replies: tuple[int, bytes] | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[Req] = []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append(Req(method, url, dict(headers), body))
        assert self.replies, f"unexpected request {method} {url}"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def qrz_xml(*, key: str | None = KEY1, error: str = "", message: str = "", record: dict | None = None) -> tuple[int, bytes]:
    session = ""
    if key:
        session += f"<Key>{key}</Key>"
    if error:
        session += f"<Error>{error}</Error>"
    if message:
        session += f"<Message>{message}</Message>"
    callsign = ""
    if record is not None:
        callsign = "<Callsign>" + "".join(f"<{k}>{v}</{k}>" for k, v in record.items()) + "</Callsign>"
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<QRZDatabase version="1.34" xmlns="http://xmldata.qrz.com">'
        f"{callsign}<Session>{session}<Count>12</Count></Session></QRZDatabase>"
    )
    return 200, xml.encode()


def qrz_login(key: str = KEY1) -> tuple[int, bytes]:
    return qrz_xml(key=key)


def qrz_record(call: str, geoloc: str | None = "user", lat="41.710000", lon="-72.730000",
               grid="FN31pr", key: str = KEY1, message: str = "") -> tuple[int, bytes]:
    record = {"call": call, "fname": "Pat", "country": "United States"}
    if grid is not None:
        record["grid"] = grid
    if lat is not None:
        record["lat"] = lat
    if lon is not None:
        record["lon"] = lon
    if geoloc is not None:
        record["geoloc"] = geoloc
    return qrz_xml(key=key, record=record, message=message)


def hq_login(token: str = TOKEN1, expires: int = 3600) -> tuple[int, bytes]:
    return 200, json.dumps({"token": token, "expiresIn": expires}).encode()


def hq_record(call: str, lat=50.27, lon=14.55, grid="JO70GG") -> tuple[int, bytes]:
    location = {"lat": lat, "lon": lon, "grid": grid}
    return 200, json.dumps({"callsign": call, "country": "Czech Republic", "location": location}).encode()


def qrz_only(fetch, **kw) -> Callbook:
    return Callbook(Credentials("n0test", QRZ_PW), None, fetch=fetch, **kw)


def hamqth_only(fetch, **kw) -> Callbook:
    return Callbook(None, Credentials("N0TEST", HQ_PW), fetch=fetch, **kw)


def both(fetch, **kw) -> Callbook:
    return Callbook(Credentials("n0test", QRZ_PW), Credentials("N0TEST", HQ_PW), fetch=fetch, **kw)


def assert_no_secrets(*texts: str) -> None:
    for text in texts:
        for secret in SECRETS:
            assert secret not in text, f"secret leaked into {text!r}"


# ── is_callsign ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("call", ["N0CALL", "w1call", "VP2V/W1CALL", "W1CALL/P", "OK1CALL", "4X1AB", "N0CALL/M"])
def test_callsigns(call):
    assert is_callsign(call)


@pytest.mark.parametrize("call", ["", "AB", "CQ", "TEST", "1234", "N0 CALL", "N0CALL;", "<N0CALL>", "A" * 19 + "1" * 2])
def test_not_callsigns(call):
    assert not is_callsign(call)


# ── QRZ ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("geoloc", "basis"),
    [
        ("user", "location set by the station"),
        ("geocode", "geocoded address"),
        ("grid", "grid FN31pr"),
        ("zip", "ZIP code centre"),
    ],
)
def test_qrz_usable_geolocs_give_a_location(geoloc, basis):
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc=geoloc))
    result = qrz_only(fetch).lookup("k2call")
    assert result.call == "K2CALL"
    assert result.location is not None
    assert result.location.source == QRZ
    assert result.location.basis == basis
    assert (result.location.lat, result.location.lon) == (41.71, -72.73)
    assert result.location.grid == "FN31pr"
    assert result.warnings == ()
    assert result.coarse is None


def test_qrz_usable_geoloc_without_latlon_uses_the_grid_centre():
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc="grid", lat=None, lon=None, grid="FN31pr"))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is not None
    assert result.location.basis == "grid FN31pr"
    assert result.location.lat == pytest.approx(41.0 + 17.5 / 24)
    assert result.location.lon == pytest.approx(-74.0 + 15.5 / 12)


@pytest.mark.parametrize(("geoloc", "what"), [("dxcc", "country centre"), ("state", "state centre")])
def test_qrz_coarse_positions_are_information_only(geoloc, what):
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc=geoloc, lat="39.8", lon="-98.6", grid="EM19"))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None
    assert result.coarse is not None
    assert (result.coarse.lat, result.coarse.lon) == (39.8, -98.6)
    assert result.coarse.basis == what
    assert result.warnings == (f"QRZ has only the {what} for K2CALL.",)


@pytest.mark.parametrize("geoloc", [None, "", "somethingnew"])
def test_qrz_missing_or_unknown_geoloc_is_not_used(geoloc):
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc=geoloc))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None
    assert result.coarse is not None and "unknown origin" in result.coarse.basis
    assert len(result.warnings) == 1 and "isn't used" in result.warnings[0]


def test_qrz_geoloc_none_without_position():
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc="none", lat=None, lon=None, grid=None))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None and result.coarse is None
    assert result.warnings == ("QRZ has no location for K2CALL.",)


def test_qrz_limited_record_includes_the_server_message():
    message = "A subscription is required to access the complete record."
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL", geoloc=None, lat=None, lon=None, grid=None, message=message))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None
    assert result.warnings == (f"QRZ has no location for K2CALL. QRZ says: {message}",)


@pytest.mark.parametrize(("asked", "returned"), [("W1CALL/P", "W1CALL"), ("VP2V/W1CALL", "W1CALL")])
def test_qrz_home_record_for_another_call_is_not_used(asked, returned):
    fetch = FakeFetch(qrz_login(), qrz_record(returned, geoloc="user"))
    result = qrz_only(fetch).lookup(asked)
    assert result.location is None
    assert result.warnings == (f"QRZ returned {returned}'s home record; {asked} may be operating elsewhere.",)


def test_qrz_session_timeout_relogs_in_exactly_once_then_retries():
    fetch = FakeFetch(
        qrz_login(KEY1),
        qrz_xml(key=None, error="Session Timeout"),
        qrz_login(KEY2),
        qrz_record("K2CALL", key=KEY2),
    )
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is not None
    logins = [r for r in fetch.requests if "password" in r.query]
    lookups = [r for r in fetch.requests if "callsign" in r.query]
    assert len(logins) == 2
    assert [r.query["s"] for r in lookups] == [KEY1, KEY2]


def test_qrz_invalid_session_twice_gives_up_without_a_loop():
    fetch = FakeFetch(
        qrz_login(KEY1),
        qrz_xml(key=None, error="Invalid session key"),
        qrz_login(KEY2),
        qrz_xml(key=None, error="Invalid session key"),
    )
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None
    assert len(fetch.requests) == 4
    assert result.warnings == ("QRZ: Invalid session key.",)


def test_qrz_session_key_is_reused_across_lookups():
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL"), qrz_record("W3CALL"))
    book = qrz_only(fetch)
    book.lookup("K2CALL")
    book.lookup("W3CALL")
    assert sum("password" in r.query for r in fetch.requests) == 1


def test_qrz_login_request_carries_username_password_and_agent():
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL"))
    qrz_only(fetch, agent="Spotator/9.9").lookup("K2CALL")
    login, lookup = fetch.requests
    assert login.method == "GET"
    assert login.url.startswith("https://xmldata.qrz.com/xml/current/?")
    assert login.query == {"username": "n0test", "password": QRZ_PW, "agent": "Spotator/9.9"}
    assert lookup.query == {"s": KEY1, "callsign": "K2CALL"}
    assert all(r.headers["User-Agent"] == "Spotator/9.9" for r in fetch.requests)


def test_qrz_not_found():
    fetch = FakeFetch(qrz_login(), qrz_xml(error="Not found: K2CALL"))
    result = qrz_only(fetch).lookup("K2CALL")
    assert result.location is None
    assert result.warnings == ("QRZ has no record for K2CALL.",)


def test_qrz_namespaced_xml_parses():
    # A namespaced reply in the shape QRZ sends (as AetherSDR's own QRZ tests pin it), with geoloc added.
    xml = (
        b'<?xml version="1.0" encoding="utf-8"?>\n'
        b'<QRZDatabase version="1.34" xmlns="http://xmldata.qrz.com">\n'
        b"  <Callsign>\n    <call>W6CALL</call>\n    <grid>CM97</grid>\n"
        b"    <lat>37.300000</lat>\n    <lon>-121.900000</lon>\n    <geoloc>user</geoloc>\n  </Callsign>\n"
        b"  <Session>\n    <Key>2331uf894c4bd29f3923f3bacf02c532d7bd9</Key>\n  </Session>\n"
        b"</QRZDatabase>\n"
    )
    fetch = FakeFetch(qrz_login(), (200, xml))
    result = qrz_only(fetch).lookup("W6CALL")
    assert result.location is not None
    assert (result.location.lat, result.location.lon) == (37.3, -121.9)
    assert result.location.grid == "CM97"


def test_qrz_bad_login_warns_then_falls_back_to_hamqth():
    fetch = FakeFetch(
        qrz_xml(key=None, error="Username/password incorrect"),
        hq_login(),
        hq_record("OK1CALL"),
    )
    result = both(fetch).lookup("OK1CALL")
    assert result.location is not None and result.location.source == HAMQTH
    assert result.warnings == ("QRZ login failed: Username/password incorrect.",)


def test_qrz_http_error_is_not_cached():
    fetch = FakeFetch((503, b"busy"), qrz_login(), qrz_record("K2CALL"))
    book = qrz_only(fetch)
    first = book.lookup("K2CALL")
    assert first.location is None and first.warnings == ("QRZ answered HTTP 503.",)
    second = book.lookup("K2CALL")
    assert second.location is not None


# ── HamQTH ──────────────────────────────────────────────────────────────────


def test_hamqth_lookup_uses_position_inside_the_grid_square():
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL"))
    result = hamqth_only(fetch).lookup("ok1call")
    assert result.location is not None
    assert result.location.source == "HamQTH.com"
    assert (result.location.lat, result.location.lon) == (50.27, 14.55)
    assert result.location.basis == "station position in grid JO70gg"
    assert result.location.grid == "JO70gg"
    assert result.warnings == ()


def test_hamqth_grid_only_reply_uses_the_grid_centre():
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL", lat=None, lon=None, grid="JO70gg"))
    result = hamqth_only(fetch).lookup("OK1CALL")
    assert result.location is not None
    assert result.location.basis == "grid JO70gg"
    assert result.location.lat == pytest.approx(50.0 + 6.5 / 24)
    assert result.location.lon == pytest.approx(14.0 + 6.5 / 12)


def test_hamqth_position_outside_the_grid_square_falls_back_to_the_grid_centre():
    # A country-centre-like position that disagrees with the locator.
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL", lat=49.8, lon=15.5, grid="JO70gg"))
    result = hamqth_only(fetch).lookup("OK1CALL")
    assert result.location is not None
    assert result.location.basis == "grid JO70gg"
    assert result.location.lat == pytest.approx(50.0 + 6.5 / 24)


@pytest.mark.parametrize("grid", [None, "", "JO", "XX99", "nonsense"])
def test_hamqth_without_a_usable_locator_gives_no_location(grid):
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL", grid=grid))
    result = hamqth_only(fetch).lookup("OK1CALL")
    assert result.location is None
    assert result.warnings == ("HamQTH has no locator for OK1CALL.",)


def test_hamqth_home_record_for_a_portable_call_is_not_used():
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL"))
    result = hamqth_only(fetch).lookup("OK1CALL/P")
    assert result.location is None
    assert result.warnings == ("HamQTH.com returned OK1CALL's home record; OK1CALL/P may be operating elsewhere.",)


def test_hamqth_not_found():
    fetch = FakeFetch(hq_login(), (404, b'{"detail": "Callsign ZZ9ZZZ not found."}'))
    result = hamqth_only(fetch).lookup("ZZ9ZZZ")
    assert result.location is None
    assert result.warnings == ("HamQTH has no record for ZZ9ZZZ.",)


def test_hamqth_password_goes_in_the_post_body_never_a_url():
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL"))
    hamqth_only(fetch, agent="Spotator/9.9").lookup("OK1CALL")
    login, lookup = fetch.requests
    assert login.method == "POST" and login.is_hamqth_login
    assert login.headers["Content-Type"] == "application/json"
    assert json.loads(login.body) == {"callsign": "N0TEST", "password": HQ_PW}
    assert lookup.method == "GET"
    assert lookup.url == "https://www.hamqth.com/api/v2/callbook/OK1CALL?app=spotator"
    assert lookup.headers["Authorization"] == f"Bearer {TOKEN1}"
    assert lookup.body is None
    for r in fetch.requests:
        assert HQ_PW not in r.url
        assert r.headers["User-Agent"] == "Spotator/9.9"


def test_hamqth_portable_call_is_url_quoted():
    fetch = FakeFetch(hq_login(), hq_record("OK1CALL/P"))
    hamqth_only(fetch).lookup("OK1CALL/P")
    assert fetch.requests[1].url.startswith("https://www.hamqth.com/api/v2/callbook/OK1CALL%2FP?")


def test_hamqth_token_is_reused_then_renewed_before_it_expires():
    clock = Clock()
    fetch = FakeFetch(
        hq_login(TOKEN1, 3600), hq_record("OK1CALL"),
        hq_record("OK2CALL", grid="JO70aa", lat=None, lon=None),
        hq_login(TOKEN2, 3600), hq_record("OK3CALL", grid="JO70aa", lat=None, lon=None),
    )
    book = hamqth_only(fetch, clock=clock)
    book.lookup("OK1CALL")
    clock.t += 3600 - 61  # still inside the token's life, less the 60 s margin
    book.lookup("OK2CALL")
    clock.t += 2  # now inside the last minute: renew first
    book.lookup("OK3CALL")
    logins = [r for r in fetch.requests if r.is_hamqth_login]
    lookups = [r for r in fetch.requests if r.is_hamqth_lookup]
    assert len(logins) == 2
    assert [r.headers["Authorization"] for r in lookups] == [
        f"Bearer {TOKEN1}", f"Bearer {TOKEN1}", f"Bearer {TOKEN2}",
    ]


def test_hamqth_401_relogs_in_once():
    fetch = FakeFetch(hq_login(TOKEN1), (401, b""), hq_login(TOKEN2), hq_record("OK1CALL"))
    result = hamqth_only(fetch).lookup("OK1CALL")
    assert result.location is not None
    assert sum(r.is_hamqth_login for r in fetch.requests) == 2


def test_hamqth_401_twice_gives_up():
    fetch = FakeFetch(hq_login(TOKEN1), (401, b""), hq_login(TOKEN2), (401, b""))
    result = hamqth_only(fetch).lookup("OK1CALL")
    assert result.location is None
    assert len(fetch.requests) == 4
    assert result.warnings == ("HamQTH answered HTTP 401.",)


def test_hamqth_wrong_password_and_rate_limit():
    result = hamqth_only(FakeFetch((401, b""))).lookup("OK1CALL")
    assert result.warnings == ("HamQTH login failed: wrong callsign or password.",)
    result = hamqth_only(FakeFetch((429, b""))).lookup("OK1CALL")
    assert result.warnings == ("HamQTH refused the login for now after too many attempts; try again later.",)


# ── Order, cache, secrets ───────────────────────────────────────────────────


def test_no_callbook_configured():
    fetch = FakeFetch()
    for book in (Callbook(None, None, fetch=fetch), Callbook(Credentials("", ""), Credentials("x", ""), fetch=fetch)):
        result = book.lookup("K2CALL")
        assert result == LookupResult("K2CALL", None, (NO_CALLBOOK,))
    assert fetch.requests == []


def test_invalid_callsign_makes_no_request():
    fetch = FakeFetch()
    result = both(fetch).lookup("CQ")
    assert result.location is None
    assert result.warnings == ("CQ is not a callsign, so it wasn't looked up.",)
    assert fetch.requests == []


def test_qrz_success_does_not_ask_hamqth():
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL"))
    result = both(fetch).lookup("K2CALL")
    assert result.location is not None and result.location.source == QRZ
    assert not any(r.url.startswith("https://www.hamqth.com/") for r in fetch.requests)


def test_qrz_coarse_then_hamqth_success_keeps_the_qrz_warning():
    fetch = FakeFetch(qrz_login(), qrz_record("OK1CALL", geoloc="dxcc"), hq_login(), hq_record("OK1CALL"))
    result = both(fetch).lookup("OK1CALL")
    assert result.location is not None and result.location.source == HAMQTH
    assert result.coarse is None
    assert result.warnings == ("QRZ has only the country centre for OK1CALL.",)


def test_both_without_location_keeps_every_reason_and_the_coarse_position():
    fetch = FakeFetch(
        qrz_login(), qrz_record("K2CALL", geoloc="state", lat="39.0", lon="-105.5"),
        hq_login(), (404, b""),
    )
    result = both(fetch).lookup("K2CALL")
    assert result.location is None
    assert result.coarse is not None and result.coarse.basis == "state centre"
    assert result.warnings == ("QRZ has only the state centre for K2CALL.", "HamQTH has no record for K2CALL.")


def test_network_error_on_qrz_still_falls_back_to_hamqth():
    fetch = FakeFetch(FetchError("xmldata.qrz.com unreachable: timed out"), hq_login(), hq_record("OK1CALL"))
    result = both(fetch).lookup("OK1CALL")
    assert result.location is not None and result.location.source == HAMQTH
    assert result.warnings == ("QRZ: xmldata.qrz.com unreachable: timed out",)


def test_an_unexpected_error_on_qrz_still_falls_back_to_hamqth():
    fetch = FakeFetch(RecursionError("deeply nested reply"), hq_login(), hq_record("OK1CALL"))
    result = both(fetch).lookup("OK1CALL")
    assert result.location is not None and result.location.source == HAMQTH
    assert result.warnings == ("QRZ: its reply could not be read (RecursionError)",)


def test_saved_answers_for_found_and_not_found_then_they_expire():
    wall = Clock()
    cache = LookupCache(clock=wall)
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL"), qrz_xml(error="Not found: W0NONE"),
                      qrz_xml(error="Not found: W0NONE"), qrz_record("K2CALL"))
    book = qrz_only(fetch, cache=cache)
    first = book.lookup("K2CALL")
    assert book.lookup("k2call") == first and book.peek("K2CALL") == first
    missing = book.lookup("W0NONE")
    assert book.lookup("W0NONE") == missing
    assert len(fetch.requests) == 3 and cache.questions_since(60) == 2  # one per call, not per request
    wall.t += 8 * DAY_S  # a "not found" is asked again after a week
    book.lookup("W0NONE")
    book.lookup("K2CALL")
    assert len(fetch.requests) == 4
    wall.t += 23 * DAY_S  # a precise position, after a month
    assert book.peek("K2CALL") is None
    book.lookup("K2CALL")
    assert len(fetch.requests) == 5


def test_nothing_is_peeked_without_a_callbook_or_a_callsign():
    book = Callbook(None, None)
    assert book.peek("K2CALL") is None
    assert qrz_only(FakeFetch()).peek("not a call") is None


def test_network_and_auth_failures_are_not_cached():
    fetch = FakeFetch(
        FetchError("xmldata.qrz.com unreachable: timed out"),
        qrz_xml(key=None, error="Username/password incorrect"),
        qrz_login(), qrz_record("K2CALL"),
    )
    book = qrz_only(fetch)
    assert book.lookup("K2CALL").location is None
    assert book.lookup("K2CALL").location is None
    assert book.lookup("K2CALL").location is not None
    assert len(fetch.requests) == 4


def test_no_secret_in_warnings_or_reprs():
    # A server that echoes secrets back in its error text must not get them shown.
    fetch = FakeFetch(
        qrz_xml(key=None, error=f"Bad login for password {QRZ_PW}"),
        (200, json.dumps({"token": TOKEN1, "expiresIn": 3600}).encode()),
        (500, f"oops {TOKEN1}".encode()),
    )
    qrz = Credentials("n0test", QRZ_PW)
    hq = Credentials("N0TEST", HQ_PW)
    book = Callbook(qrz, hq, fetch=fetch)
    result = book.lookup("K2CALL")
    assert result.location is None
    assert_no_secrets(*result.warnings, repr(result), repr(book), repr(qrz), repr(hq))
    assert "•••" in result.warnings[0]


def test_fetch_error_names_the_host_only(monkeypatch):
    from spotator import callbook as cb

    class Broken:
        def open(self, *_a, **_k):
            raise OSError("connection reset")

    monkeypatch.setattr(cb, "_opener", Broken())
    with pytest.raises(FetchError) as info:
        cb.default_fetch("GET", f"https://xmldata.qrz.com/xml/current/?password={QRZ_PW}", {}, None, 1.0)
    assert str(info.value) == "xmldata.qrz.com unreachable: connection reset"
    assert_no_secrets(str(info.value))


def test_fetch_does_not_follow_a_redirect(monkeypatch):
    """A redirect would carry the HamQTH token's Authorization header along."""
    import http.server
    import threading

    from spotator import callbook as cb

    seen: list[tuple[str, str | None]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == "/api":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(cb, "_opener", None)
    try:
        status, _ = cb.default_fetch("GET", f"http://127.0.0.1:{server.server_port}/api",
                                     {"Authorization": "Bearer t0ken"}, None, 5.0)
    finally:
        server.shutdown()
        server.server_close()
    assert status == 302
    assert seen == [("/api", "Bearer t0ken")]


# ── LookupRunner ────────────────────────────────────────────────────────────


def test_lookup_runner_emits_finished_in_the_receiver_thread():
    from PySide6.QtCore import QCoreApplication, QEventLoop, QThread, QTimer

    app = QCoreApplication.instance() or QCoreApplication([])
    fetch = FakeFetch(qrz_login(), qrz_record("K2CALL"), qrz_record("W3CALL"))
    runner = LookupRunner(qrz_only(fetch))
    got: list[tuple[int, LookupResult, bool]] = []
    loop = QEventLoop()

    def on_finished(seq, result):
        got.append((seq, result, QThread.currentThread() is app.thread()))
        if len(got) == 2:
            loop.quit()

    runner.finished.connect(on_finished)
    seqs = [runner.submit("K2CALL"), runner.submit("W3CALL")]
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    runner.shutdown()
    assert seqs == [1, 2]
    assert [(s, r.call) for s, r, _ in got] == [(1, "K2CALL"), (2, "W3CALL")]
    assert all(r.location is not None for _, r, _ in got)
    assert all(in_main for _, _, in_main in got)


def test_lookup_runner_reports_a_crash_as_a_warning():
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

    QCoreApplication.instance() or QCoreApplication([])

    class Boom:
        def lookup(self, call):
            raise RuntimeError(f"secret {QRZ_PW}")

    runner = LookupRunner(Boom())  # type: ignore[arg-type]
    got = []
    loop = QEventLoop()
    runner.finished.connect(lambda seq, result: (got.append(result), loop.quit()))
    runner.submit("k2call")
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    runner.shutdown()
    assert got == [LookupResult("K2CALL", None, ("The lookup failed (RuntimeError).",))]


def test_runner_never_delivers_inside_submit():
    """A cached lookup is done before submit() returns; the result must still come later, via the event loop."""
    import threading

    from conftest import wait_until

    def fetch(method, url, headers, body, timeout):
        if "username=" in url:
            return 200, b'<QRZDatabase xmlns="http://xmldata.qrz.com"><Session><Key>k</Key></Session></QRZDatabase>'
        return 200, (b'<QRZDatabase xmlns="http://xmldata.qrz.com"><Callsign><call>G0CALL</call>'
                     b"<lat>51.5</lat><lon>-0.12</lon><geoloc>user</geoloc></Callsign>"
                     b"<Session><Key>k</Key></Session></QRZDatabase>")

    book = Callbook(Credentials("me", "pw"), None, fetch=fetch)
    book.lookup("G0CALL")  # now cached: the next lookup finishes at once
    runner = LookupRunner(book)
    got: list[tuple[int, str]] = []
    runner.finished.connect(lambda seq, result: got.append((seq, threading.current_thread().name)))
    for _ in range(20):
        seq = runner.submit("G0CALL")
        assert all(s != seq for s, _ in got), "delivered inside submit()"
    assert wait_until(lambda: len(got) == 20, 3000)
    assert {name for _, name in got} == {threading.main_thread().name}
    runner.shutdown()


# ── Station details (display only) ──────────────────────────────────────────


def test_qrz_station_uses_name_fmt_and_joins_the_place():
    record = {"call": "W1AW", "name_fmt": "Hiram P. Maxim", "fname": "Hiram", "name": "Maxim",
              "addr2": "Newington", "state": "CT", "country": "United States",
              "lat": "41.71", "lon": "-72.73", "geoloc": "user", "grid": "FN31pr"}
    fetch = FakeFetch(qrz_login(), qrz_xml(record=record))
    station = qrz_only(fetch).lookup("W1AW").station
    assert station is not None
    assert (station.call, station.name, station.place, station.source) == (
        "W1AW", "Hiram P. Maxim", "Newington, CT, United States", QRZ)


def test_qrz_station_falls_back_to_first_and_last_name_and_skips_empty_parts():
    record = {"call": "G0CALL", "fname": "Pat", "name": "Jones", "addr2": "",
              "country": "England", "lat": "51.5", "lon": "-0.12", "geoloc": "user"}
    fetch = FakeFetch(qrz_login(), qrz_xml(record=record))
    station = qrz_only(fetch).lookup("G0CALL").station
    assert (station.name, station.place) == ("Pat Jones", "England")


def test_qrz_station_is_kept_when_the_record_gives_no_heading():
    fetch = FakeFetch(qrz_login(), qrz_record("ZS6CALL", geoloc="dxcc", grid=None))
    result = qrz_only(fetch).lookup("ZS6CALL")
    assert result.location is None
    assert result.station is not None and result.station.name == "Pat"
    assert result.station.place == "United States"


def test_station_from_a_home_record_names_the_record_call():
    fetch = FakeFetch(qrz_login(), qrz_record("W1CALL"))
    result = qrz_only(fetch).lookup("VP2V/W1CALL")
    assert result.location is None
    assert result.station is not None and result.station.call == "W1CALL"


def test_hamqth_station_uses_name_qth_us_state_and_country():
    data = {"callsign": "K1CALL", "nick": "Al", "name": "Alan Brown", "qth": "Springfield",
            "country": "United States", "region": {"usState": "MA"},
            "location": {"lat": 42.1, "lon": -72.6, "grid": "FN32"}}
    fetch = FakeFetch(hq_login(), (200, json.dumps(data).encode()))
    station = hamqth_only(fetch).lookup("K1CALL").station
    assert (station.call, station.name, station.place, station.source) == (
        "K1CALL", "Alan Brown", "Springfield, MA, United States", HAMQTH)


def test_hamqth_station_uses_the_nick_when_the_name_is_hidden():
    data = {"callsign": "OK1CALL", "nick": "Jan", "name": None, "qth": "Melnik",
            "country": "Czech Republic", "region": None,
            "location": {"lat": 50.27, "lon": 14.55, "grid": "JO70GG"}}
    fetch = FakeFetch(hq_login(), (200, json.dumps(data).encode()))
    station = hamqth_only(fetch).lookup("OK1CALL").station
    assert (station.name, station.place) == ("Jan", "Melnik, Czech Republic")


def test_station_comes_from_qrz_even_when_hamqth_gives_the_heading():
    fetch = FakeFetch(qrz_login(), qrz_record("OK1CALL", geoloc="dxcc", grid=None),
                      hq_login(), hq_record("OK1CALL"))
    result = both(fetch).lookup("OK1CALL")
    assert result.location is not None and result.location.source == HAMQTH
    assert result.station is not None and result.station.source == QRZ


def test_no_record_means_no_station():
    fetch = FakeFetch(qrz_login(), qrz_xml(error="Not found: N0CALL"))
    assert qrz_only(fetch).lookup("N0CALL").station is None
