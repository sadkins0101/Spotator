# SPDX-License-Identifier: GPL-3.0-or-later
"""RfbClient and VncWindow against an in-process fake VNC server on 127.0.0.1."""

import socket
import struct
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from spotator import rfb
from spotator.vnc import RfbClient, VncWindow, keysym_for
from spotator.vncauth import vnc_auth_response

CHALLENGE = bytes.fromhex("00112233445566778899aabbccddeeff")
WIDTH, HEIGHT = 4, 3


@pytest.fixture(scope="module", autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if condition():
            return True
        time.sleep(0.002)
    return condition()


def pump(seconds):
    wait_until(lambda: False, timeout=seconds)


def colour(x, y):
    return (x * 60, y * 80, 7)


def raw_pixels():
    out = bytearray()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            r, g, b = colour(x, y)
            out += bytes([b, g, r, 0])  # 32-bit little-endian, red at bit 16
    return bytes(out)


def recv_exact(conn, n):
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


class FakeVncServer:
    """A one-connection RFB 3.8 server with VNC auth. Records every client message."""

    def __init__(self, password="ARCO", mode="normal", echo_empty=False):
        self.password = password
        self.mode = mode
        self.echo_empty = echo_empty
        self.messages: list[tuple[int, bytes]] = []
        self.lock = threading.Lock()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.05)
        self.stop = threading.Event()
        self.conn = None
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def types(self):
        with self.lock:
            return [t for t, _ in self.messages]

    def of_type(self, kind):
        with self.lock:
            return [m for t, m in self.messages if t == kind]

    def close(self):
        self.stop.set()
        if self.conn is not None:
            try:
                self.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.thread.join(timeout=5)
        self.listener.close()

    def _run(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
                break
            except TimeoutError:
                continue
            except OSError:
                return
        else:
            return
        self.conn = conn
        with conn:
            conn.settimeout(10)
            try:
                if self.mode == "close_at_once":
                    return
                self._serve(conn)
            except (OSError, ConnectionError):
                pass

    def _serve(self, conn):
        conn.sendall(b"RFB 003.008\n")
        assert recv_exact(conn, 12) == b"RFB 003.008\n"
        conn.sendall(bytes([1, rfb.SECURITY_VNC]))
        assert recv_exact(conn, 1) == bytes([rfb.SECURITY_VNC])
        conn.sendall(CHALLENGE)
        if recv_exact(conn, 16) != vnc_auth_response(self.password, CHALLENGE):
            reason = b"Authentication failed"
            conn.sendall(struct.pack(">II", 1, len(reason)) + reason)
            return
        conn.sendall(struct.pack(">I", 0))
        recv_exact(conn, 1)  # shared flag
        name = b"ARCO"
        conn.sendall(struct.pack(">HH", WIDTH, HEIGHT) + bytes(16) + struct.pack(">I", len(name)) + name)
        sent_frame = False
        while True:
            kind = recv_exact(conn, 1)[0]
            if kind == 0:
                body = recv_exact(conn, 19)
            elif kind == 2:
                head = recv_exact(conn, 3)
                body = head + recv_exact(conn, 4 * struct.unpack(">H", head[1:3])[0])
            elif kind == 3:
                body = recv_exact(conn, 9)
            elif kind == 4:
                body = recv_exact(conn, 7)
            elif kind == 5:
                body = recv_exact(conn, 5)
            else:
                raise ConnectionError(f"unexpected client message {kind}")
            with self.lock:
                self.messages.append((kind, bytes([kind]) + body))
            if kind == 3 and not sent_frame:
                sent_frame = True
                raw = struct.pack(">HHHHi", 0, 0, WIDTH, HEIGHT, rfb.ENCODING_RAW) + raw_pixels()
                copy = struct.pack(">HHHHiHH", 2, 2, 2, 1, rfb.ENCODING_COPYRECT, 0, 0)
                conn.sendall(struct.pack(">BxH", 0, 2) + raw + copy)
            elif kind == 3 and self.echo_empty:
                conn.sendall(struct.pack(">BxH", 0, 0))


@pytest.fixture
def server():
    servers = []

    def make(**kw):
        s = FakeVncServer(**kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


def rgb(image, x, y):
    return image.pixel(x, y) & 0xFFFFFF


def to_int(r, g, b):
    return (r << 16) | (g << 8) | b


def open_client(srv, password="ARCO"):
    client = RfbClient()
    frames, failures = [], []
    client.frameUpdated.connect(frames.append)
    client.failed.connect(failures.append)
    client.open("127.0.0.1", srv.port, password)
    return client, frames, failures


def test_raw_and_copyrect_reach_the_image(server):
    srv = server()
    client, frames, failures = open_client(srv)
    assert wait_until(lambda: frames)
    assert not failures
    image = client.image
    assert (image.width(), image.height()) == (WIDTH, HEIGHT)
    for y in range(HEIGHT):
        for x in range(WIDTH):
            if y == 2 and x >= 2:
                continue
            assert rgb(image, x, y) == to_int(*colour(x, y)), (x, y)
    # CopyRect copied (0,0)-(1,0) onto (2,2)-(3,2).
    assert rgb(image, 2, 2) == to_int(*colour(0, 0))
    assert rgb(image, 3, 2) == to_int(*colour(1, 0))
    # The unused byte was set, so the pixels are opaque.
    assert image.pixel(1, 1) >> 24 == 0xFF
    client.close()


def test_client_asks_for_our_pixel_format_and_encodings(server):
    srv = server()
    client, frames, _ = open_client(srv)
    assert wait_until(lambda: frames)
    assert srv.of_type(0) == [rfb.set_pixel_format()]
    assert srv.of_type(2) == [rfb.set_encodings()]
    assert srv.of_type(3)[0] == rfb.framebuffer_update_request(False, 0, 0, WIDTH, HEIGHT)
    client.close()


def test_wrong_password_reports_the_servers_reason(server):
    srv = server(password="ARCO")
    client, _, failures = open_client(srv, password="WRONG")
    assert wait_until(lambda: failures)
    assert "password was refused" in failures[0]
    assert "Authentication failed" in failures[0]
    assert not client.is_connected


def test_nothing_is_sent_while_operate_is_off(server):
    srv = server()
    client, frames, _ = open_client(srv)
    assert wait_until(lambda: frames)
    assert not client.operate
    client.pointer(1, 1, 1)
    client.pointer(1, 1, 0)
    client.key(0x31, True)
    client.key(0x31, False)
    pump(0.3)
    assert 4 not in srv.types() and 5 not in srv.types()

    client.set_operate(True)
    client.pointer(2, 1, 1)
    client.key(0x31, True)
    assert wait_until(lambda: srv.of_type(5) and srv.of_type(4))
    assert srv.of_type(5) == [rfb.pointer_event(1, 2, 1)]
    assert srv.of_type(4) == [rfb.key_event(True, 0x31)]

    # Turning Operate off lets go of what is held, then sends nothing more.
    client.set_operate(False)
    assert wait_until(lambda: len(srv.of_type(5)) == 2 and len(srv.of_type(4)) == 2)
    assert srv.of_type(5)[-1] == rfb.pointer_event(0, 2, 1)
    assert srv.of_type(4)[-1] == rfb.key_event(False, 0x31)
    client.pointer(3, 2, 1)
    client.key(0x32, True)
    pump(0.3)
    assert len(srv.of_type(5)) == 2 and len(srv.of_type(4)) == 2
    client.close()


def test_open_resets_operate(server):
    srv = server()
    client, frames, _ = open_client(srv)
    assert wait_until(lambda: frames)
    client.set_operate(True)
    client.close()
    srv2 = server()
    client.open("127.0.0.1", srv2.port, "ARCO")
    assert not client.operate
    client.close()


def test_update_requests_are_paced(server):
    srv = server(echo_empty=True)
    client, frames, _ = open_client(srv)
    assert wait_until(lambda: frames)
    start = len(srv.of_type(3))
    pump(1.0)
    count = len(srv.of_type(3)) - start
    assert 3 <= count <= 7, count  # about five a second, not a flood
    client.close()


def test_server_closing_at_once_fails(server):
    srv = server(mode="close_at_once")
    client, _, failures = open_client(srv)
    assert wait_until(lambda: failures)
    assert "closed the connection" in failures[0]


def test_refused_connection_fails():
    probe = socket.create_server(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    client = RfbClient()
    failures = []
    client.failed.connect(failures.append)
    client.open("127.0.0.1", port, "ARCO")
    assert wait_until(lambda: failures)
    assert "refused" in failures[0]


# ── the window ──


def test_window_operate_is_off_and_clicks_send_nothing(server):
    srv = server()
    window = VncWindow("127.0.0.1", srv.port, "ARCO")
    window.show()
    window.start()
    assert wait_until(lambda: window.client.is_connected and not window.client.image.isNull())
    assert not window.operate.isChecked()
    assert "rotator" in window.operate.toolTip()
    centre = window.view.rect().center()
    QTest.mouseClick(window.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    QTest.keyClick(window.view, Qt.Key.Key_5)
    QTest.keyClick(window.view, Qt.Key.Key_Escape)
    pump(0.3)
    assert 4 not in srv.types() and 5 not in srv.types()

    window.operate.setChecked(True)
    QTest.mouseClick(window.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    QTest.keyClick(window.view, Qt.Key.Key_5, Qt.KeyboardModifier.NoModifier)
    QTest.keyClick(window.view, Qt.Key.Key_Escape)
    assert wait_until(lambda: len(srv.of_type(5)) >= 2 and len(srv.of_type(4)) >= 4)
    press, release = srv.of_type(5)[:2]
    assert press[1] == 1 and release[1] == 0
    keys = [struct.unpack(">BBxxI", m)[1:] for m in srv.of_type(4)]
    assert keys[:4] == [(1, 0x35), (0, 0x35), (1, 0xFF1B), (0, 0xFF1B)]
    window.close()


def test_window_reopens_with_operate_off(server):
    srv = server()
    window = VncWindow("127.0.0.1", srv.port, "ARCO")
    window.show()
    window.operate.setChecked(True)
    window.hide()
    window.show()
    assert not window.operate.isChecked()
    window.close()


def test_window_click_maps_to_framebuffer_coordinates(server):
    srv = server()
    window = VncWindow("127.0.0.1", srv.port, "ARCO")
    window.resize(600, 400)
    window.show()
    window.start()
    assert wait_until(lambda: window.client.is_connected and not window.client.image.isNull())
    target = window.view.target_rect()
    # The image keeps its 4:3 shape inside the view.
    assert abs(target.width() / target.height() - WIDTH / HEIGHT) < 0.01
    bottom_right = QPoint(int(target.right()) - 1, int(target.bottom()) - 1)
    assert window.view.to_framebuffer(bottom_right.x(), bottom_right.y()) == (WIDTH - 1, HEIGHT - 1)
    assert window.view.to_framebuffer(target.x() + 1, target.y() + 1) == (0, 0)
    window.close()


def test_window_failure_shows_the_enable_help(server):
    srv = server(mode="close_at_once")
    window = VncWindow("127.0.0.1", srv.port, "ARCO")
    window.show()
    window.start()
    assert wait_until(lambda: window.help.isVisible())
    text = window.help.text()
    for needle in ("LAN", "VNC", "5900", "ARCO", "LAN ENABLED", "one VNC viewer", "8 characters", "not encrypted"):
        assert needle in text, needle
    assert window.retry.isVisible()
    assert not window.operate.isChecked()
    window.close()


def test_window_close_ends_the_connection(server):
    srv = server()
    window = VncWindow("127.0.0.1", srv.port, "ARCO")
    window.show()
    window.start()
    assert wait_until(lambda: window.client.is_connected)
    window.close()
    assert not window.client.is_connected


@pytest.mark.parametrize(
    ("key", "text", "keysym"),
    [
        (Qt.Key.Key_Return, "\r", 0xFF0D),
        (Qt.Key.Key_Enter, "\r", 0xFF0D),
        (Qt.Key.Key_Escape, "\x1b", 0xFF1B),
        (Qt.Key.Key_Backspace, "\b", 0xFF08),
        (Qt.Key.Key_Tab, "\t", 0xFF09),
        (Qt.Key.Key_Delete, "", 0xFFFF),
        (Qt.Key.Key_Home, "", 0xFF50),
        (Qt.Key.Key_End, "", 0xFF57),
        (Qt.Key.Key_Insert, "", 0xFF63),
        (Qt.Key.Key_Up, "", 0xFF52),
        (Qt.Key.Key_Asterisk, "*", 0x2A),
        (Qt.Key.Key_Slash, "/", 0x2F),
        (Qt.Key.Key_Period, ".", 0x2E),
        (Qt.Key.Key_Space, " ", 0x20),
        (Qt.Key.Key_Minus, "-", 0x2D),
        (Qt.Key.Key_7, "7", 0x37),
        (Qt.Key.Key_7, "", 0x37),
        (Qt.Key.Key_A, "a", 0x61),
        (Qt.Key.Key_A, "A", 0x41),
        (Qt.Key.Key_A, "", 0x61),
        (Qt.Key.Key_F1, "", None),
        (Qt.Key.Key_Comma, ",", None),
    ],
)
def test_keysyms(key, text, keysym):
    assert keysym_for(key.value, text) == keysym
