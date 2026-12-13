# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved callbook answers: kept between runs, expired, and the log of questions asked."""

from __future__ import annotations

from spotator import lookupcache
from spotator.callbook import Location, LookupResult, Station
from spotator.lookupcache import DAY_S, FOUND_DAYS, OTHER_DAYS, LookupCache

FOUND = LookupResult(
    "G0CALL", Location(51.5, -0.12, "QRZ", "lat/lon from the record", "IO91wm"), ("a caution",),
    None, Station("G0CALL", "A. Operator", "London, England", "QRZ"))
COUNTRY_ONLY = LookupResult(
    "ZS6CALL", None, ("QRZ gives only the centre of South Africa.",),
    Location(-29.0, 24.0, "QRZ", "country centre", None), None)


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


def test_answers_are_kept_between_runs(tmp_path):
    path = tmp_path / "lookups.sqlite3"
    first = LookupCache(path)
    first.put("g0call", "QRZ", FOUND)
    first.close()
    again = LookupCache(path)
    assert again.get("G0CALL", "QRZ") == FOUND  # every field back, as it was
    assert again.count() == 1 and not again.problem


def test_the_default_file_is_in_the_cache_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(lookupcache, "CACHE_DIR", str(tmp_path))
    assert lookupcache.default_path() == tmp_path / "lookups.sqlite3"


def test_a_precise_answer_lasts_a_month_and_anything_else_a_week():
    clock = Clock()
    cache = LookupCache(clock=clock)
    cache.put("G0CALL", "QRZ", FOUND)
    cache.put("ZS6CALL", "QRZ", COUNTRY_ONLY)
    clock.t += OTHER_DAYS * DAY_S - 60
    assert cache.get("ZS6CALL", "QRZ") == COUNTRY_ONLY
    clock.t += 120
    assert cache.get("ZS6CALL", "QRZ") is None
    assert cache.get("G0CALL", "QRZ") == FOUND
    clock.t = 1_800_000_000.0 + FOUND_DAYS * DAY_S + 60
    assert cache.get("G0CALL", "QRZ") is None
    cache.prune()
    assert cache.count() == 0


def test_no_position_counts_only_from_the_same_callbooks():
    cache = LookupCache()
    cache.put("ZS6CALL", "HamQTH", COUNTRY_ONLY)
    cache.put("G0CALL", "HamQTH", FOUND)
    assert cache.get("ZS6CALL", "HamQTH") == COUNTRY_ONLY
    assert cache.get("ZS6CALL", "QRZ+HamQTH") is None  # QRZ, newly set up, may place it
    assert cache.get("G0CALL", "QRZ+HamQTH") == FOUND  # a precise position is one from anywhere


def test_a_clock_set_back_doesnt_keep_an_answer_forever():
    clock = Clock()
    cache = LookupCache(clock=clock)
    cache.put("G0CALL", "QRZ", FOUND)
    clock.t -= DAY_S
    assert cache.get("G0CALL", "QRZ") is None


def test_questions_are_counted_by_the_hour_and_day_and_kept_between_runs(tmp_path):
    clock = Clock()
    path = tmp_path / "lookups.sqlite3"
    cache = LookupCache(path, clock=clock)
    for _ in range(3):
        cache.note_question()
    clock.t += 2 * 3600
    cache.note_question()
    assert cache.questions_since(3600) == 1 and cache.questions_since(DAY_S) == 4
    cache.close()
    again = LookupCache(path, clock=clock)
    assert again.questions_since(DAY_S) == 4  # a restart doesn't reset the pace
    clock.t += 2 * DAY_S
    again.prune()  # a day's log is all the pace needs
    assert again.questions_since(10 * DAY_S) == 0


def test_clear_forgets_the_answers():
    cache = LookupCache()
    cache.put("G0CALL", "QRZ", FOUND)
    cache.clear()
    assert cache.count() == 0 and cache.get("G0CALL", "QRZ") is None


def test_an_unusable_file_falls_back_to_memory(tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    cache = LookupCache(blocker / "lookups.sqlite3")
    assert "Saved lookups are off" in cache.problem
    cache.put("G0CALL", "QRZ", FOUND)
    assert cache.get("G0CALL", "QRZ") == FOUND  # still works for this run


def test_an_unreadable_answer_is_just_asked_again(tmp_path):
    path = tmp_path / "lookups.sqlite3"
    cache = LookupCache(path)
    cache.put("G0CALL", "QRZ", FOUND)
    cache._db.execute("UPDATE answers SET result = '{\"call\": 1, \"nonsense\": true}'")
    cache._db.commit()
    assert cache.get("G0CALL", "QRZ") is None


def test_the_keep_time_can_be_set_and_a_shorter_one_drops_older_answers_at_once():
    clock = Clock()
    cache = LookupCache(clock=clock)
    cache.put("G0CALL", "QRZ", FOUND)
    cache.put("ZS6CALL", "QRZ", COUNTRY_ONLY)
    clock.t += 2 * DAY_S
    cache.set_keep_days(90)
    assert cache.get("G0CALL", "QRZ") == FOUND
    clock.t += 60 * DAY_S
    assert cache.get("G0CALL", "QRZ") == FOUND  # past the default month, within 90 days
    assert cache.get("ZS6CALL", "QRZ") is None  # no precise position: a week at most, whatever is set
    clock.t = 1_800_000_000.0 + 2 * DAY_S
    cache.set_keep_days(1)
    assert cache.count() == 0  # both were two days old
    cache.put("G0CALL", "QRZ", FOUND)
    clock.t += DAY_S + 60
    assert cache.get("G0CALL", "QRZ") is None


def test_the_keep_time_is_held_to_a_day_to_a_year():
    cache = LookupCache()
    cache.set_keep_days(0)
    assert cache.keep_days == 1
    cache.set_keep_days(10_000)
    assert cache.keep_days == 365
