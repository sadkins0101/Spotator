# SPDX-License-Identifier: GPL-3.0-or-later
"""Callbook answers kept on this computer, so a call is asked about once a month at most.

QRZ and HamQTH are asked about a call only when no answer for it is saved, or
the saved one is too old: FOUND_DAYS for a precise position, OTHER_DAYS for
anything else (a record with only a country, or none at all), since records
get updated. Network failures are never saved.

It also logs when each question went out over the network, for every lookup,
clicked or not, so the pace of the background lookups for the map can be held
to a budget that survives restarts (see spotfeed).

One SQLite file in the cache folder, never sent anywhere. If it can't be
opened, everything still works, from memory only.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from .callbook import Location, LookupResult, Station

FOUND_DAYS = 30
OTHER_DAYS = 7
DAY_S = 86_400.0
CACHE_DIR: str | None = None
"""Where the file goes; None for the system's cache folder. Tests point it at a temporary folder."""
FILE_NAME = "lookups.sqlite3"
MEMORY = ":memory:"


def default_path() -> Path:
    base = CACHE_DIR or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
    return Path(base) / FILE_NAME


def _to_text(result: LookupResult) -> str:
    return json.dumps(asdict(result))


def _from_text(text: str) -> LookupResult | None:
    """None for anything unreadable (a file from another version, say): it is just asked again."""
    try:
        d = json.loads(text)
        if not isinstance(d.get("call"), str) or "location" not in d or "warnings" not in d:
            return None
        loc = Location(**d["location"]) if d.get("location") else None
        coarse = Location(**d["coarse"]) if d.get("coarse") else None
        station = Station(**d["station"]) if d.get("station") else None
        return LookupResult(str(d["call"]), loc, tuple(str(w) for w in d.get("warnings", ())), coarse, station)
    except (ValueError, TypeError, KeyError):
        return None


class LookupCache:
    """Thread-safe: the lookup worker writes, the window reads."""

    def __init__(self, path: Path | str = MEMORY, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.path = str(path)
        self.problem = ""
        """Why the file couldn't be used ("" when it could); answers are then kept in memory only."""
        self._db = self._open(self.path)
        if self._db is None:
            self._db = self._open(MEMORY)
        self.prune()

    def _open(self, path: str) -> sqlite3.Connection | None:
        try:
            if path != MEMORY:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
            db.execute("CREATE TABLE IF NOT EXISTS answers (call TEXT PRIMARY KEY, books TEXT NOT NULL,"
                       " saved REAL NOT NULL, found INTEGER NOT NULL, result TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS asked (at REAL NOT NULL)")
            db.commit()
            return db
        except (OSError, sqlite3.Error) as e:
            self.problem = f"Saved lookups are off ({e}); answers are kept until Spotator quits."
            return None

    # ── answers ──
    def get(self, call: str, books: str) -> LookupResult | None:
        """A saved answer still fresh enough. One without a position counts only if it came
        from the same callbooks: QRZ may place a call that HamQTH couldn't."""
        now = self._clock()
        with self._lock:
            row = self._db.execute("SELECT books, saved, found, result FROM answers WHERE call = ?",
                                   (call.upper(),)).fetchone()
        if row is None:
            return None
        saved_books, saved, found, text = row
        if now - saved > (FOUND_DAYS if found else OTHER_DAYS) * DAY_S or now < saved:
            return None
        if not found and saved_books != books:
            return None
        result = _from_text(text)
        return result if result is not None and result.call == call.upper() else None

    def put(self, call: str, books: str, result: LookupResult) -> None:
        with self._lock:
            self._write("INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?)",
                        (call.upper(), books, self._clock(), int(result.location is not None), _to_text(result)))

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM answers").fetchone()[0])

    def clear(self) -> None:
        with self._lock:
            self._write("DELETE FROM answers")

    # ── the pace of questions ──
    def note_question(self) -> None:
        """One question just went to QRZ or HamQTH."""
        with self._lock:
            self._write("INSERT INTO asked VALUES (?)", (self._clock(),))

    def questions_since(self, seconds: float) -> int:
        """Questions sent in the last so many seconds, by any lookup, this run or an earlier one."""
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM asked WHERE at > ?",
                                        (self._clock() - seconds,)).fetchone()[0])

    def prune(self) -> None:
        now = self._clock()
        with self._lock:
            self._write("DELETE FROM answers WHERE saved < ?", (now - FOUND_DAYS * DAY_S,))
            self._write("DELETE FROM answers WHERE found = 0 AND saved < ?", (now - OTHER_DAYS * DAY_S,))
            self._write("DELETE FROM asked WHERE at < ?", (now - DAY_S,))

    def close(self) -> None:
        with self._lock:
            try:
                self._db.close()
            except sqlite3.Error:
                pass

    def _write(self, sql: str, args: tuple = ()) -> None:
        try:
            self._db.execute(sql, args)
            self._db.commit()
        except sqlite3.Error as e:  # a full disk, say: carry on without saving
            self.problem = f"Saved lookups couldn't be written ({e})."
