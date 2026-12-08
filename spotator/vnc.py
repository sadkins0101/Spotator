# SPDX-License-Identifier: GPL-3.0-or-later
"""A small VNC viewer for the ARCO's screen.

RfbClient runs one RFB connection over a QTcpSocket. VncWindow shows the
screen and has an Operate switch. With it off (always, when the window opens)
no click or key is ever sent; with it on, clicks and keys go to the ARCO,
where they can turn the rotator.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import (
    QElapsedTimer,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFocusEvent, QHideEvent, QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import rfb

CONNECT_TIMEOUT_MS = 8000
# At most about five update requests a second.
MIN_REQUEST_INTERVAL_MS = 200

ENABLE_HELP = (
    "<b>To view the ARCO's screen, VNC must be on in the ARCO:</b>"
    "<ol>"
    "<li>On the ARCO, touch the settings icon at the bottom left of the main screen, "
    "open the <b>LAN</b> tab and tick <b>VNC</b>.</li>"
    "<li>Its <b>PORT</b> defaults to 5900 and its <b>PASSWORD</b> to <b>ARCO</b>. "
    "Put the same port and password in this app's Settings. "
    "VNC uses only the first 8 characters of a password.</li>"
    "<li>Changing any LAN setting switches the ARCO's LAN off. Tick "
    "<b>LAN ENABLED</b> again before leaving the menu, or rotator control "
    "over the network drops too.</li>"
    "</ol>"
    "The ARCO allows only one VNC viewer at a time, so close any other VNC "
    "viewer first. VNC traffic is not encrypted (only the login is password "
    "protected), so use it on your own network only."
)

OPERATE_TIP = (
    "When ticked, your clicks and keys go to the ARCO's screen, and can turn the "
    "rotator. Off each time this window opens."
)

# X11 keysyms (RFC 6143 §7.5.4).
_KEYSYMS = {
    Qt.Key.Key_Return: 0xFF0D,
    Qt.Key.Key_Enter: 0xFF0D,
    Qt.Key.Key_Escape: 0xFF1B,
    Qt.Key.Key_Backspace: 0xFF08,
    Qt.Key.Key_Tab: 0xFF09,
    Qt.Key.Key_Delete: 0xFFFF,
    Qt.Key.Key_Home: 0xFF50,
    Qt.Key.Key_End: 0xFF57,
    Qt.Key.Key_Insert: 0xFF63,
    Qt.Key.Key_Left: 0xFF51,
    Qt.Key.Key_Up: 0xFF52,
    Qt.Key.Key_Right: 0xFF53,
    Qt.Key.Key_Down: 0xFF54,
    Qt.Key.Key_Asterisk: 0x2A,
    Qt.Key.Key_Slash: 0x2F,
    Qt.Key.Key_Period: 0x2E,
    Qt.Key.Key_Space: 0x20,
    Qt.Key.Key_Minus: 0x2D,
}


def keysym_for(key: int, text: str) -> int | None:
    """The keysym for a key the ARCO understands, or None for any other key."""
    try:
        special = _KEYSYMS.get(Qt.Key(key))
    except ValueError:
        special = None
    if special is not None:
        return special
    if len(text) == 1 and text.isascii() and text.isalnum():
        return ord(text)  # Latin-1 keysyms equal their character codes
    if Qt.Key.Key_0.value <= key <= Qt.Key.Key_9.value:
        return key  # Qt's digit keys equal their ASCII codes
    if Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value:
        return key + 0x20  # lowercase when no text came with the key
    return None


class RfbClient(QObject):
    """One VNC connection. pointer() and key() send nothing unless operate is True."""

    stateChanged = Signal(str)
    failed = Signal(str)
    frameUpdated = Signal(QRect)
    connected = Signal(int, int, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._socket = QTcpSocket(self)
        self._socket.connected.connect(self._on_socket_connected)
        self._socket.readyRead.connect(self._on_ready_read)
        self._socket.errorOccurred.connect(self._on_socket_error)
        self._connect_timer = QTimer(self)
        self._connect_timer.setSingleShot(True)
        self._connect_timer.timeout.connect(self._on_connect_timeout)
        self._request_timer = QTimer(self)
        self._request_timer.setSingleShot(True)
        self._request_timer.timeout.connect(self._request_update)
        self._since_request = QElapsedTimer()
        self._protocol: rfb.RfbProtocol | None = None
        self._image = QImage()
        self._dirty = QRect()
        self._need_full = False
        self._operate = False
        self._buttons = 0
        self._last_x = self._last_y = 0
        self._keys_down: set[int] = set()
        self._done = True
        self._host = ""
        self._port = 0

    # ── public ──

    @property
    def operate(self) -> bool:
        return self._operate

    def set_operate(self, on: bool) -> None:
        if not on and self._operate:
            self.release_all()  # while sending is still allowed
        self._operate = bool(on)

    def release_all(self) -> None:
        """Lets go of every key and button held on the controller."""
        if self._buttons:
            self.pointer(self._last_x, self._last_y, 0)
        for keysym in sorted(self._keys_down):
            self.key(keysym, False)

    @property
    def image(self) -> QImage:
        return self._image

    @property
    def is_connected(self) -> bool:
        return self._protocol is not None and self._protocol.connected

    def open(self, host: str, port: int, password: str) -> None:
        self.close(quiet=True)
        self._host, self._port = host, port
        self._protocol = rfb.RfbProtocol(password, big_endian=sys.byteorder == "big")
        self._operate = False
        self._buttons = 0
        self._last_x = self._last_y = 0
        self._keys_down.clear()
        self._done = False
        self._image = QImage()
        self.stateChanged.emit(f"Connecting to {host}:{port}…")
        self._connect_timer.start(CONNECT_TIMEOUT_MS)
        self._socket.connectToHost(host, port)

    def close(self, quiet: bool = False) -> None:
        was_open = self._protocol is not None and not self._done
        self._done = True
        self._connect_timer.stop()
        self._request_timer.stop()
        self._operate = False
        self._socket.abort()
        self._protocol = None
        if was_open and not quiet:
            self.stateChanged.emit("Disconnected")

    def pointer(self, x: int, y: int, buttons: int) -> None:
        if not self._operate or not self.is_connected:
            return
        self._last_x, self._last_y = x, y
        self._buttons = buttons
        self._socket.write(rfb.pointer_event(buttons, x, y))

    def key(self, keysym: int, down: bool) -> None:
        if not self._operate or not self.is_connected:
            return
        if down:
            self._keys_down.add(keysym)
        else:
            self._keys_down.discard(keysym)
        self._socket.write(rfb.key_event(down, keysym))

    # ── socket ──

    def _on_socket_connected(self) -> None:
        self.stateChanged.emit(f"Connected to {self._host}:{self._port}; logging in…")

    def _on_connect_timeout(self) -> None:
        if not self.is_connected and not self._done:
            self._fail(f"No answer from {self._host}:{self._port} within "
                       f"{CONNECT_TIMEOUT_MS // 1000} s")

    def _on_socket_error(self, error: QAbstractSocket.SocketError) -> None:
        if self._done:
            return
        if error == QAbstractSocket.SocketError.ConnectionRefusedError:
            self._fail(f"{self._host}:{self._port} refused the connection")
        elif error == QAbstractSocket.SocketError.RemoteHostClosedError:
            if self.is_connected:
                self._fail("The ARCO closed the VNC connection")
            else:
                self._fail("The ARCO closed the connection before the screen came up")
        elif error == QAbstractSocket.SocketError.HostNotFoundError:
            self._fail(f"Host {self._host} not found")
        else:
            self._fail(self._socket.errorString())

    def _on_ready_read(self) -> None:
        if self._protocol is None or self._done:
            return
        data = self._socket.readAll().data()
        out, events = self._protocol.feed(data)
        if out:
            self._socket.write(out)
        for event in events:
            self._handle(event)
            if self._done:
                return

    def _handle(self, event: rfb.Event) -> None:
        if isinstance(event, rfb.Connected):
            self._connect_timer.stop()
            self._new_image(event.width, event.height)
            self._since_request.start()  # the first full request went with the init
            self.connected.emit(event.width, event.height, event.name)
            name = f" ({event.name[:64]})" if event.name else ""
            self.stateChanged.emit(f"Showing {self._host}{name}, {event.width}×{event.height}")
        elif isinstance(event, rfb.RawRect):
            self._paint_raw(event)
        elif isinstance(event, rfb.CopyRect):
            self._paint_copy(event)
        elif isinstance(event, rfb.Resized):
            self._new_image(event.width, event.height)
            self._need_full = True
        elif isinstance(event, rfb.UpdateDone):
            if not self._dirty.isEmpty():
                self.frameUpdated.emit(self._dirty)
                self._dirty = QRect()
            self._schedule_request()
        elif isinstance(event, rfb.Failed):
            self._fail(event.reason[:1].upper() + event.reason[1:])

    def _fail(self, reason: str) -> None:
        self.close(quiet=True)
        self.stateChanged.emit(reason)
        self.failed.emit(reason)

    # ── framebuffer ──

    def _new_image(self, width: int, height: int) -> None:
        self._image = QImage(width, height, QImage.Format.Format_RGB32)
        self._image.fill(QColor(0, 0, 0))
        self._dirty = QRect(0, 0, width, height)

    def _paint_raw(self, rect: rfb.RawRect) -> None:
        if rect.width == 0 or rect.height == 0:
            return
        pixels = bytearray(rect.pixels)
        # Format_RGB32 wants the unused byte at 0xFF; servers often send 0.
        pad = 0 if sys.byteorder == "big" else 3
        pixels[pad::4] = b"\xff" * (len(pixels) // 4)
        data = bytes(pixels)  # must outlive the QImage that borrows it
        patch = QImage(data, rect.width, rect.height, rect.width * 4,
                       QImage.Format.Format_RGB32)
        painter = QPainter(self._image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(QPoint(rect.x, rect.y), patch)
        painter.end()
        del patch, data
        self._dirty = self._dirty.united(QRect(rect.x, rect.y, rect.width, rect.height))

    def _paint_copy(self, rect: rfb.CopyRect) -> None:
        if rect.width == 0 or rect.height == 0:
            return
        patch = self._image.copy(QRect(rect.src_x, rect.src_y, rect.width, rect.height))
        painter = QPainter(self._image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(QPoint(rect.x, rect.y), patch)
        painter.end()
        self._dirty = self._dirty.united(QRect(rect.x, rect.y, rect.width, rect.height))

    def _schedule_request(self) -> None:
        wait = MIN_REQUEST_INTERVAL_MS - self._since_request.elapsed()
        self._request_timer.start(max(0, int(wait)))

    def _request_update(self) -> None:
        if not self.is_connected or self._protocol is None:
            return
        full = self._need_full
        self._need_full = False
        self._since_request.start()
        self._socket.write(rfb.framebuffer_update_request(
            not full, 0, 0, self._protocol.width, self._protocol.height))


class FramebufferView(QWidget):
    """Draws the screen scaled to fit, and turns mouse and keys into RFB input."""

    def __init__(self, client: RfbClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._buttons = 0
        self.setMinimumSize(QSize(240, 136))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        client.frameUpdated.connect(lambda _rect: self.update())
        client.connected.connect(lambda *_: self.update())

    def target_rect(self) -> QRectF:
        image = self._client.image
        if image.isNull():
            return QRectF()
        scale = min(self.width() / image.width(), self.height() / image.height())
        w, h = image.width() * scale, image.height() * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def to_framebuffer(self, x: float, y: float) -> tuple[int, int] | None:
        image = self._client.image
        target = self.target_rect()
        if image.isNull() or target.isEmpty():
            return None
        fx = (x - target.x()) * image.width() / target.width()
        fy = (y - target.y()) * image.height() / target.height()
        return (max(0, min(image.width() - 1, int(fx))),
                max(0, min(image.height() - 1, int(fy))))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0))
        image = self._client.image
        if not image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.target_rect(), image)
        painter.end()

    @staticmethod
    def _mask(buttons: Qt.MouseButton) -> int:
        mask = 0
        if buttons & Qt.MouseButton.LeftButton:
            mask |= 1
        if buttons & Qt.MouseButton.MiddleButton:
            mask |= 2
        if buttons & Qt.MouseButton.RightButton:
            mask |= 4
        return mask

    def _send_mouse(self, event: QMouseEvent) -> None:
        point = self.to_framebuffer(event.position().x(), event.position().y())
        if point is not None:
            self._client.pointer(point[0], point[1], self._mask(event.buttons()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        self._send_mouse(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons():  # only drags, like a finger on the touch screen
            self._send_mouse(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._send_mouse(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        keysym = keysym_for(event.key(), event.text())
        if keysym is None or not self._client.operate:
            super().keyPressEvent(event)
            return
        if not event.isAutoRepeat():
            self._client.key(keysym, True)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        keysym = keysym_for(event.key(), event.text())
        if keysym is None or not self._client.operate:
            super().keyReleaseEvent(event)
            return
        if not event.isAutoRepeat():
            self._client.key(keysym, False)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        # The key-up or button-up would go to another window: let go now, so
        # nothing stays held on the controller.
        self._client.release_all()
        super().focusOutEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._client.release_all()
        super().hideEvent(event)

    def focusNextPrevChild(self, _next: bool) -> bool:
        # Keep Tab for the ARCO (it switches to the Heading Dial Screen).
        return not self._client.operate and super().focusNextPrevChild(_next)


class VncWindow(QWidget):
    """The ARCO's screen in a window. Operate is off every time it opens."""

    def __init__(self, host: str, port: int, password: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ARCO screen (VNC)")
        self._host, self._port, self._password = host, port, password
        self.client = RfbClient(self)

        self.operate = QCheckBox("Operate")
        self.operate.setToolTip(OPERATE_TIP)
        self.operate.toggled.connect(self.client.set_operate)
        self.status = QLabel("Not connected")
        self.status.setTextFormat(Qt.TextFormat.PlainText)  # it shows the server's own strings
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.retry = QPushButton("Try again")
        self.retry.clicked.connect(self.start)
        self.retry.hide()
        self.view = FramebufferView(self.client)
        self.help = QLabel(ENABLE_HELP)
        self.help.setWordWrap(True)
        self.help.setTextFormat(Qt.TextFormat.RichText)
        self.help.hide()

        top = QHBoxLayout()
        top.addWidget(self.operate)
        top.addWidget(self.status, 1)
        top.addWidget(self.retry)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.help)
        self.resize(520, 360)

        self.client.failed.connect(self._on_failed)
        self.client.stateChanged.connect(self.status.setText)
        self.client.connected.connect(self._on_connected)

    def start(self) -> None:
        self.operate.setChecked(False)
        self.help.hide()
        self.retry.hide()
        self.client.open(self._host, self._port, self._password)

    def _on_connected(self, *_args) -> None:
        self.help.hide()
        self.retry.hide()
        self.view.setFocus()

    def _on_failed(self, reason: str) -> None:
        self.operate.setChecked(False)
        self.status.setText(reason)
        self.help.show()
        self.retry.show()

    def showEvent(self, event) -> None:
        self.operate.setChecked(False)
        super().showEvent(event)

    def closeEvent(self, event) -> None:
        self.operate.setChecked(False)
        self.client.close()
        super().closeEvent(event)
