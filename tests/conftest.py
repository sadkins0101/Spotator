# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared test setup.

- One QApplication for the whole run, made before any test module asks for a
  QCoreApplication (widgets need the full one).
- Settings go to a temporary INI folder, map tiles and saved lookups to a
  temporary cache, and passwords to an in-memory keyring, so tests never read
  or write the user's real settings, cache or keychain.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import keyring  # noqa: E402
import pytest  # noqa: E402
from keyring.backend import KeyringBackend  # noqa: E402
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEventLoop, QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])
_SETTINGS_DIR = tempfile.mkdtemp(prefix="spotator-test-")
atexit.register(shutil.rmtree, _SETTINGS_DIR, True)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _SETTINGS_DIR)

from spotator import tiles  # noqa: E402

tiles.CACHE_DIR = tempfile.mkdtemp(prefix="spotator-tiles-")
atexit.register(shutil.rmtree, tiles.CACHE_DIR, True)

from spotator import lookupcache  # noqa: E402

lookupcache.CACHE_DIR = tempfile.mkdtemp(prefix="spotator-lookups-")
atexit.register(shutil.rmtree, lookupcache.CACHE_DIR, True)


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


keyring.set_keyring(MemoryKeyring())


@pytest.fixture(autouse=True)
def _clean_settings():
    from spotator import settings

    settings.store().clear()
    keyring.get_keyring().store.clear()  # type: ignore[attr-defined]
    lookupcache.default_path().unlink(missing_ok=True)  # each test starts with nothing saved
    yield
    settings.store().clear()


def wait_until(predicate, timeout_ms: int = 3000) -> bool:
    """Run the Qt event loop until predicate() is true or the time is up."""
    timer = QElapsedTimer()
    timer.start()
    while not predicate():
        if timer.elapsed() > timeout_ms:
            return False
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
    return True
