# SPDX-License-Identifier: GPL-3.0-or-later
#
# Ported to Python from AetherSDR (https://github.com/aethersdr/AetherSDR):
# src/core/DxClusterClient.{h,cpp}.
# Copyright (C) 2024-2026 AetherSDR Contributors
# Copyright (C) 2026 the Spotator contributors
# Both under the GNU General Public License, version 3 or later. See NOTICE.
"""A telnet client for DX cluster nodes and the Reverse Beacon Network.

DX Spider, AR-Cluster, CC Cluster and GoCluster nodes, and RBN's relays, all
work the same way from here: connect, answer the login prompt with a callsign,
send the startup commands, then read "DX de" lines. One client per feed: the
Cluster tab and the RBN tab each have their own.

Nothing is sent until the user presses Connect (or turned on Auto-Connect), and
then only the callsign, the startup commands, what is typed in the console, and
"bye" on the way out.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket

from .dxspot import (
    MAX_READ_BUFFER,
    DxSpot,
    clean_line,
    is_gocluster_banner,
    is_login_prompt,
    parse_spot_line,
    strip_telnet_iac,
)

INITIAL_RECONNECT_MS = 5_000
MAX_RECONNECT_MS = 60_000
CONNECT_TIMEOUT_MS = 10_000


class ClusterClient(QObject):
    spotReceived = Signal(object)  # DxSpot
    lineReceived = Signal(str)
    """Every line from the server, cleaned, for the console."""
    connectedChanged = Signal(bool)
    statusChanged = Signal(str)

    def __init__(self, name: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name
        """"Cluster" or "RBN", for status lines."""
        self.host = ""
        self.port = 0
        self.login = ""
        self.startup_commands: list[str] = []
        self.hide_unverified = False
        """Drop GoCluster spots whose call it marks '?' (unverified)."""
        self.status = "Disconnected"
        self._socket = QTcpSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_disconnected)
        self._socket.readyRead.connect(self._on_ready_read)
        self._socket.errorOccurred.connect(self._on_error)
        self._reconnect = QTimer(self)
        self._reconnect.setSingleShot(True)
        self._reconnect.timeout.connect(self._on_reconnect)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(CONNECT_TIMEOUT_MS)
        self._timeout.timeout.connect(self._on_timeout)
        self._buffer = bytearray()
        self._connected = False
        self._logged_in = False
        self._gocluster = False
        self._wanted = False
        self._attempts = 0

    # ── state ──
    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def wanted(self) -> bool:
        """Connected, or trying to be."""
        return self._wanted

    @property
    def gocluster(self) -> bool:
        return self._gocluster

    # ── commands ──
    def connect_to(self, host: str, port: int, login: str) -> None:
        """Connects and keeps reconnecting, backing off from 5 s to 60 s, until disconnect()."""
        self._wanted = True
        self._reconnect.stop()
        if self._socket.state() != QAbstractSocket.SocketState.UnconnectedState:
            self._socket.abort()
            self._set_connected(False)
        self.host, self.port, self.login = host, port, login
        self._attempts = 0
        self._open()

    def disconnect_from(self) -> None:
        self._wanted = False
        self._reconnect.stop()
        self._timeout.stop()
        if self._connected:
            self._socket.write(b"bye\r\n")
            self._socket.flush()
            self._socket.disconnectFromHost()
        else:
            self._socket.abort()
        self._set_connected(False)
        self._set_status("Disconnected")

    def send_command(self, command: str) -> bool:
        if not self._connected:
            return False
        self._socket.write(command.encode("latin-1", "replace") + b"\r\n")
        return True

    # ── socket ──
    def _open(self) -> None:
        self._logged_in = False
        self._gocluster = False
        self._buffer.clear()
        self._set_status(f"Connecting to {self.host}:{self.port}…")
        self._socket.connectToHost(self.host, self.port)
        self._timeout.start()

    def _on_timeout(self) -> None:
        if self._connected or not self._wanted:
            return
        self._socket.abort()
        self._schedule_reconnect(f"No answer from {self.host}:{self.port}")

    def _on_connected(self) -> None:
        self._timeout.stop()
        # The backoff is not reset here: a node that takes the connection and drops
        # it at once (one that allows a call only one login, say) must not be
        # redialled every 5 s. A spot proves the session works; that resets it.
        self._set_connected(True)
        self._set_status(f"Connected to {self.host}:{self.port}")

    def _on_disconnected(self) -> None:
        was = self._connected
        self._set_connected(False)
        self._logged_in = False
        if was:
            self._schedule_reconnect(f"{self.host} closed the connection")

    def _on_error(self, _error: QAbstractSocket.SocketError) -> None:
        if not self._wanted:
            return
        self._timeout.stop()
        # A failed attempt never reaches disconnected(), so arm the retry here.
        if not self._connected:
            self._schedule_reconnect(f"{self.host}:{self.port}: {self._socket.errorString()}")

    def _schedule_reconnect(self, why: str) -> None:
        if not self._wanted or self._reconnect.isActive():
            return
        delay = min(INITIAL_RECONNECT_MS * (1 << min(self._attempts, 8)), MAX_RECONNECT_MS)
        self._attempts += 1
        self._reconnect.start(delay)
        self._set_status(f"{why}; retrying in {delay // 1000} s")

    def _on_reconnect(self) -> None:
        if self._wanted and self._socket.state() == QAbstractSocket.SocketState.UnconnectedState:
            self._open()

    def _on_ready_read(self) -> None:
        self._buffer += bytes(self._socket.readAll().data())
        # After the IAC strip, so telnet noise that compresses away doesn't trip it.
        strip_telnet_iac(self._buffer)
        if len(self._buffer) > MAX_READ_BUFFER:
            self._buffer.clear()
            self._set_status(f"{self.host} sent too much without a line break; disconnected")
            self._socket.disconnectFromHost()
            return
        while True:
            end = self._buffer.find(b"\n")
            if end < 0:
                # The login prompt may not end in a newline.
                if not self._logged_in and is_login_prompt(clean_line(bytes(self._buffer))):
                    self._buffer.clear()
                    self._log_in()
                break
            raw = bytes(self._buffer[:end])
            del self._buffer[:end + 1]
            line = clean_line(raw)
            if line:
                self.lineReceived.emit(line)
                self._handle(line)

    def _handle(self, line: str) -> None:
        if not self._logged_in and not self._gocluster and is_gocluster_banner(line):
            self._gocluster = True
        if not self._logged_in and is_login_prompt(line):
            self._log_in()
            return
        spot = parse_spot_line(line, self._gocluster)
        if spot is None:
            return
        self._attempts = 0
        if spot.confidence == "?" and self.hide_unverified:
            return
        self.spotReceived.emit(spot)

    def _log_in(self) -> None:
        self._logged_in = True
        self._socket.write(self.login.encode("latin-1", "replace") + b"\r\n")
        self._set_status(f"Logged in to {self.host} as {self.login}")
        for command in self.startup_commands:
            if command.strip():
                self.send_command(command.strip())

    def _set_connected(self, on: bool) -> None:
        if on != self._connected:
            self._connected = on
            self.connectedChanged.emit(on)

    def _set_status(self, text: str) -> None:
        self.status = text
        self.statusChanged.emit(text)


def accepts(spot: DxSpot) -> bool:
    """A spot worth keeping: a real frequency and a callsign-shaped DX call."""
    return spot.freq_khz > 0 and any(c.isdigit() for c in spot.dx_call) and any(c.isalpha() for c in spot.dx_call)
