# SPDX-License-Identifier: GPL-3.0-or-later
"""The telnet client against a fake cluster node on 127.0.0.1. No real servers."""

from __future__ import annotations

import pytest
from conftest import wait_until
from PySide6.QtCore import QObject
from PySide6.QtNetwork import QHostAddress, QTcpServer, QTcpSocket

from spotator import cluster
from spotator.cluster import ClusterClient

SPOT = b"DX de W3LPL:     14025.0  JA1ABC       CW big signal       1824Z\x07\r\n"
GOCLUSTER_UNVERIFIED = b"DX de KM3T-#:     14074.0  W1AW        FT8 +3 dB              = fn42 ? 2359Z\r\n"
GOCLUSTER_VERIFIED = b"DX de W1ABC:     14074.00  K1XYZ       FT8 -12 dB             > FN31 V 1830Z\r\n"


class FakeNode(QObject):
    """Answers with a greeting and a login prompt, and records what the client sends."""

    def __init__(self, greeting: bytes = b"\xff\xfb\x01Welcome to the test node\r\nlogin: ") -> None:
        super().__init__()
        self.greeting = greeting
        self.server = QTcpServer(self)
        assert self.server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
        self.server.newConnection.connect(self._accept)
        self.socket: QTcpSocket | None = None
        self.received = bytearray()
        self.connections = 0

    @property
    def port(self) -> int:
        return self.server.serverPort()

    def _accept(self) -> None:
        self.socket = self.server.nextPendingConnection()
        self.connections += 1
        self.socket.readyRead.connect(lambda s=self.socket: self.received.extend(bytes(s.readAll().data())))
        if self.greeting:
            self.socket.write(self.greeting)

    def send(self, data: bytes) -> None:
        assert self.socket is not None
        self.socket.write(data)

    def hang_up(self) -> None:
        assert self.socket is not None
        self.socket.disconnectFromHost()

    def close(self) -> None:
        self.server.close()
        if self.socket is not None:
            self.socket.abort()


@pytest.fixture
def node():
    made = []

    def make(**kw) -> FakeNode:
        n = FakeNode(**kw)
        made.append(n)
        return n

    yield make
    for n in made:
        n.close()


@pytest.fixture
def client():
    c = ClusterClient("Cluster")
    yield c
    c.disconnect_from()


def test_logs_in_sends_startup_commands_then_reads_spots(node, client):
    n = node()
    spots, lines = [], []
    client.spotReceived.connect(spots.append)
    client.lineReceived.connect(lines.append)
    client.startup_commands = ["set/skimmer", "sh/dx 5"]
    client.connect_to("127.0.0.1", n.port, "N0CALL-2")
    assert wait_until(lambda: b"sh/dx 5\r\n" in n.received)
    assert bytes(n.received) == b"N0CALL-2\r\nset/skimmer\r\nsh/dx 5\r\n"
    assert client.connected and "Logged in" in client.status
    n.send(SPOT)
    assert wait_until(lambda: spots)
    assert spots[0].dx_call == "JA1ABC" and spots[0].comment == "CW big signal"
    assert "Welcome to the test node" in lines  # the telnet negotiation bytes are gone
    assert lines[-1].endswith("1824Z")  # and so is the BEL


def test_sends_nothing_before_the_login_prompt(node, client):
    n = node(greeting=b"Welcome\r\n")
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: client.connected)
    assert not wait_until(lambda: n.received, timeout_ms=300)
    n.send(b"Please enter your call: ")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")


def test_a_prompt_split_across_reads_still_logs_in(node, client):
    n = node(greeting=b"log")
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: client.connected)
    n.send(b"in: ")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")


def test_gocluster_tail_and_hide_unverified(node, client):
    n = node(greeting=b"N2WQ-2 GoCluster DX Cluster\r\nlogin: ")
    spots = []
    client.spotReceived.connect(spots.append)
    client.hide_unverified = True
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received)
    assert client.gocluster
    n.send(GOCLUSTER_UNVERIFIED + GOCLUSTER_VERIFIED)
    assert wait_until(lambda: spots)
    assert not wait_until(lambda: len(spots) > 1, timeout_ms=200)
    assert spots[0].dx_call == "K1XYZ" and spots[0].dx_grid == "FN31" and spots[0].comment == "FT8 -12 dB"


def test_disconnect_says_bye_and_stays_down(node, client, monkeypatch):
    monkeypatch.setattr(cluster, "INITIAL_RECONNECT_MS", 50)
    n = node()
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")
    client.disconnect_from()
    assert wait_until(lambda: n.received.endswith(b"bye\r\n"))
    assert not client.wanted and not client.connected and client.status == "Disconnected"
    assert not wait_until(lambda: n.connections > 1, timeout_ms=400)


def test_reconnects_after_the_server_hangs_up(node, client, monkeypatch):
    monkeypatch.setattr(cluster, "INITIAL_RECONNECT_MS", 50)
    n = node()
    changes = []
    client.connectedChanged.connect(changes.append)
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")
    n.hang_up()
    assert wait_until(lambda: n.connections == 2)
    assert wait_until(lambda: n.received == b"N0CALL\r\nN0CALL\r\n")  # logged in again
    assert changes[:3] == [True, False, True]


def test_refused_connection_keeps_retrying_until_disconnect(client, monkeypatch):
    monkeypatch.setattr(cluster, "INITIAL_RECONNECT_MS", 50)
    server = QTcpServer()
    assert server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
    port = server.serverPort()
    server.close()  # nothing listens there now
    client.connect_to("127.0.0.1", port, "N0CALL")
    assert wait_until(lambda: "retrying" in client.status)
    assert client.wanted and not client.connected
    client.disconnect_from()
    assert client.status == "Disconnected" and not client.wanted


def test_a_server_that_never_sends_a_line_break_is_dropped(node, client, monkeypatch):
    monkeypatch.setattr(cluster, "MAX_READ_BUFFER", 1000)
    n = node()
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received)
    n.send(b"x" * 2000)
    assert wait_until(lambda: "without a line break" in client.status or not client.connected)


def test_commands_go_out_only_when_connected(node, client):
    assert not client.send_command("sh/dx")
    n = node()
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")
    assert client.send_command("sh/dx 10")
    assert wait_until(lambda: n.received.endswith(b"sh/dx 10\r\n"))


def test_a_node_that_drops_each_login_is_redialled_ever_more_slowly(node, client, monkeypatch):
    # Two programs logged in with one call can knock each other off a node that
    # allows a call one session; neither may then redial it every few seconds.
    monkeypatch.setattr(cluster, "INITIAL_RECONNECT_MS", 50)
    n = node()
    delays = []
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    for i in range(1, 4):
        assert wait_until(lambda i=i: n.received.count(b"N0CALL\r\n") == i)
        n.hang_up()
        assert wait_until(lambda: client._reconnect.isActive())
        delays.append(client._reconnect.interval())
    assert delays == [50, 100, 200]


def test_a_spot_resets_the_redial_backoff(node, client, monkeypatch):
    monkeypatch.setattr(cluster, "INITIAL_RECONNECT_MS", 50)
    n = node()
    client.connect_to("127.0.0.1", n.port, "N0CALL")
    assert wait_until(lambda: n.received == b"N0CALL\r\n")
    n.hang_up()
    assert wait_until(lambda: n.received == b"N0CALL\r\nN0CALL\r\n")
    spots = []
    client.spotReceived.connect(spots.append)
    n.send(SPOT)
    assert wait_until(lambda: spots)
    n.hang_up()
    assert wait_until(lambda: client._reconnect.isActive())
    assert client._reconnect.interval() == 50
