# SPDX-License-Identifier: GPL-3.0-or-later
#
# The Cluster and RBN tabs follow AetherSDR's SpotHub dialog
# (https://github.com/aethersdr/AetherSDR, src/gui/DxClusterDialog.cpp and
# src/gui/DxClusterStartupCommandsDialog.cpp): the same fields, defaults and wording.
# Copyright (C) 2024-2026 AetherSDR Contributors
# Copyright (C) 2026 the Spotator contributors
# Both under the GNU General Public License, version 3 or later. See NOTICE.
"""The Spot Sources window: where the map's cluster and RBN spots come from.

Changes take effect at once, as in AetherSDR's SpotHub; there is no OK button.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import sources
from .sources import CLUSTER, RBN, FeedSettings
from .spotfeed import REFINE_GAP_S, REFINE_PER_DAY, REFINE_PER_HOUR, SpotFeed

NOTE_STYLE = "QLabel { color: #9aa4b2; }"
STARTUP_HELP = (
    "<b>One command per line</b> — sent to the cluster immediately after login, every "
    "connect (including auto-reconnect).<br>Examples: <code>SET/NAME John</code>, "
    "<code>SET/QTH London</code>, <code>ACCEPT/SPOT 0 ON HF</code>, "
    "<code>SET/SKIMMER CW</code>.<br>Blank lines are skipped.")


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet(NOTE_STYLE)
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return label


def _swatch(button: QPushButton, color: str) -> None:
    button.setStyleSheet(f"QPushButton {{ background: {color}; border: 2px solid #888; border-radius: 3px; }}")


class StartupCommandsDialog(QDialog):
    def __init__(self, title: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(560, 380)
        layout = QVBoxLayout(self)
        header = QLabel(STARTUP_HELP)
        header.setWordWrap(True)
        header.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(header)
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText("One cluster command per line — e.g. SET/NAME John")
        layout.addWidget(self.edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class FeedTab(QWidget):
    """One feed's tab: connection, buttons, console."""

    def __init__(self, feed: SpotFeed, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.feed = feed
        self.name = name
        self.client = feed.clients[name]
        f = feed.feeds[name]
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        group = QGroupBox("RBN Connection" if name == RBN else "Connection")
        box = QVBoxLayout(group)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        row = 0
        grid.addWidget(QLabel("Server:"), row, 0)
        self.server = QComboBox()
        self.server.setEditable(True)
        self.server.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.server.lineEdit().setPlaceholderText("pick one, or type host or host:port")
        self.server.setToolTip("Pick a server, or type your own: host, or host:port")
        self.server.activated.connect(self._on_server_picked)
        self.server.lineEdit().editingFinished.connect(self._on_server_typed)
        grid.addWidget(self.server, row, 1)
        row += 1
        grid.addWidget(_note("Pick one, or type your own. Public servers come and go: if one doesn't "
                             "answer, try another."), row, 1)
        row += 1
        grid.addWidget(QLabel("Port:"), row, 0)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        port_row = QHBoxLayout()
        port_row.addWidget(self.port)
        if name == RBN:
            hint = QLabel(f"{sources.RBN_PORT}: CW and RTTY  ·  {sources.RBN_FT8_PORT}: FT8")
            hint.setStyleSheet(NOTE_STYLE)
            port_row.addWidget(hint)
        port_row.addStretch(1)
        grid.addLayout(port_row, row, 1)
        row += 1
        grid.addWidget(QLabel("Callsign:"), row, 0)
        self.callsign = QLineEdit()
        self.callsign.setPlaceholderText("your callsign")
        call_row = QHBoxLayout()
        call_row.addWidget(self.callsign, 1)
        call_row.addWidget(QLabel("SSID:"))
        self.ssid = QSpinBox()
        self.ssid.setRange(0, 15)
        self.ssid.setSpecialValueText("none")
        self.ssid.setMinimumWidth(self.ssid.sizeHint().width())  # never squeezed to "ione"
        self.ssid.setToolTip(
            "Log in as CALL-n instead of CALL. Some cluster software drops the older\n"
            "session when the same call logs in twice, so if AetherSDR is logged in to\n"
            "this server as your call, give Spotator an SSID (say 2) to keep both.")
        call_row.addWidget(self.ssid)
        grid.addLayout(call_row, row, 1)
        row += 1
        self.rate = QSpinBox()
        self.rate.setRange(1, 100)
        self.rate.setSuffix(" spots/sec")
        if name == RBN:
            grid.addWidget(QLabel("Rate Limit:"), row, 0)
            rate_row = QHBoxLayout()
            rate_row.addWidget(self.rate)
            rate_row.addStretch(1)
            grid.addLayout(rate_row, row, 1)
            self.rate.valueChanged.connect(self._save)
        box.addLayout(grid)

        buttons = QHBoxLayout()
        self.auto = QPushButton()
        self.auto.setCheckable(True)
        self.auto.toggled.connect(self._on_auto)
        buttons.addWidget(self.auto)
        startup = QPushButton("Startup Commands…")
        startup.setToolTip(f"Edit {'RBN ' if name == RBN else ''}cluster commands sent automatically after "
                           "every login.\nOne command per line — e.g. SET/NAME, SET/QTH, ACCEPT/SPOT.")
        startup.clicked.connect(self._edit_startup)
        buttons.addWidget(startup)
        self.hide_unverified = QPushButton()
        self.hide_unverified.setCheckable(True)
        self.hide_unverified.setToolTip(
            "GoCluster nodes only: hide new spots whose callsign GoCluster tags '?'\n"
            "(little supporting evidence — often a busted call). Applies to spots\n"
            "that arrive after you switch it on; spots already on the map stay.\n"
            "Other cluster servers send no confidence tag and are unaffected.")
        self.hide_unverified.toggled.connect(self._on_hide)
        buttons.addWidget(self.hide_unverified)
        buttons.addStretch(1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        buttons.addWidget(self.status, 2)
        self.connect_button = QPushButton()
        self.connect_button.setFixedWidth(100)
        self.connect_button.setDefault(False)
        self.connect_button.setAutoDefault(False)
        self.connect_button.clicked.connect(self._on_connect)
        buttons.addWidget(self.connect_button)
        box.addLayout(buttons)
        if name == CLUSTER:
            box.addWidget(_note(
                "Clusters marked \"carries RBN\" send skimmer spots only when asked, by a command "
                "under Startup Commands: SET/SKIMMER on CC Cluster (add SET/FT8 and SET/FT4 for "
                "digital) and on DX Spider (SET/SKIMMER FT8 FT4 for digital); W3LPL's welcome "
                "message says set/skimmer. Skimmer spots show as RBN on the map, so one connection "
                "can carry both."))
        layout.addWidget(group)

        console_row = QHBoxLayout()
        title = QLabel("RBN Console" if name == RBN else "Cluster Console")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        console_row.addWidget(title)
        console_row.addStretch(1)
        console_row.addWidget(QLabel("Spot Color:"))
        self.color = QPushButton()
        self.color.setFixedSize(18, 18)
        self.color.clicked.connect(self._pick_color)
        console_row.addWidget(self.color)
        layout.addLayout(console_row)

        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(2000)
        self.console.setPlainText("\n".join(feed.console[name]))
        layout.addWidget(self.console, 1)

        command_row = QHBoxLayout()
        self.command = QLineEdit()
        self.command.setPlaceholderText("Type a cluster command (e.g. sh/dx 20, set/filter, bye)")
        self.command.returnPressed.connect(self._send)
        self.send = QPushButton("Send")
        self.send.setMinimumWidth(60)
        self.send.setAutoDefault(False)
        self.send.clicked.connect(self._send)
        clear = QPushButton("Clear")
        clear.setAutoDefault(False)
        clear.clicked.connect(self._clear_console)
        command_row.addWidget(self.command, 1)
        command_row.addWidget(self.send)
        command_row.addWidget(clear)
        layout.addLayout(command_row)

        if name == RBN:
            layout.addWidget(_note(
                "reversebeacon.net asks that people connect to a DX cluster that carries RBN spots "
                "rather than to telnet.reversebeacon.net itself, which is meant for cluster nodes. "
                "Either works here: a cluster marked \"carries RBN\" needs its skimmer command under "
                "Startup Commands (see the Cluster tab). This tab keeps only skimmer spots (spotters "
                "ending -#); a cluster's other spots belong on the Cluster tab."))

        self.client.lineReceived.connect(self.console.appendPlainText)
        self.client.statusChanged.connect(self._sync)
        self.client.connectedChanged.connect(self._sync)
        self.load(f)

    # ── settings ──
    def load(self, f: FeedSettings) -> None:
        for w in (self.server, self.port, self.callsign, self.ssid, self.rate, self.auto, self.hide_unverified):
            w.blockSignals(True)
        self.server.clear()
        presets = sources.SERVERS[self.name]
        for server in presets:
            self.server.addItem(server.label, server.address)
        known = {s.address.lower() for s in presets}
        used = [a for a in f.history if a.lower() not in known]
        if used:
            self.server.insertSeparator(self.server.count())
            for address in used:
                self.server.addItem(f"{address}  (used before)", address)
        self.server.setEditText(f.host)
        self.port.setValue(f.port)
        self.callsign.setText(f.callsign)
        self.ssid.setValue(f.ssid)
        self.rate.setValue(f.rate_limit)
        self.auto.setChecked(f.auto_connect)
        self.hide_unverified.setChecked(f.hide_unverified)
        for w in (self.server, self.port, self.callsign, self.ssid, self.rate, self.auto, self.hide_unverified):
            w.blockSignals(False)
        self.auto.setText(f"Auto-Connect: {'ON' if f.auto_connect else 'OFF'}")
        self.hide_unverified.setText(f"Hide Unverified: {'ON' if f.hide_unverified else 'OFF'}")
        _swatch(self.color, f.color)
        self._sync()

    def settings(self) -> FeedSettings:
        """The feed's settings with what the form holds now."""
        f = self.feed.feeds[self.name]
        typed = self.server.currentText().strip()
        f.host, f.port = sources.parse_address(typed, self.port.value()) or (typed, self.port.value())
        f.callsign = self.callsign.text().strip().upper()
        f.ssid = self.ssid.value()
        f.rate_limit = self.rate.value()
        f.auto_connect = self.auto.isChecked()
        f.hide_unverified = self.hide_unverified.isChecked()
        return f

    def _save(self, *_args: object) -> None:
        sources.save_feed(self.settings())
        self.feed.apply_settings()

    def _on_server_picked(self, index: int) -> None:
        # Qt has just put the item's whole text in the box; keep the host there and
        # move the port to the Port box, as AetherSDR lays it out.
        found = sources.parse_address(str(self.server.itemData(index) or ""), self.port.value())
        if found:
            self._show_address(*found)

    def _on_server_typed(self) -> None:
        typed = self.server.currentText()
        if ":" in typed:
            found = sources.parse_address(typed, self.port.value())
            if found:
                self._show_address(*found)

    def _show_address(self, host: str, port: int) -> None:
        self.server.setEditText(host)
        self.port.setValue(port)

    def _on_auto(self, on: bool) -> None:
        self.auto.setText(f"Auto-Connect: {'ON' if on else 'OFF'}")
        self._save()

    def _on_hide(self, on: bool) -> None:
        self.hide_unverified.setText(f"Hide Unverified: {'ON' if on else 'OFF'}")
        self._save()

    def _edit_startup(self) -> None:
        f = self.feed.feeds[self.name]
        title = "RBN Startup Commands" if self.name == RBN else "DX Cluster Startup Commands"
        dialog = StartupCommandsDialog(title, f.startup_commands, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            f.startup_commands = dialog.edit.toPlainText()
            self._save()

    def show_color(self) -> None:
        """After the colour changed elsewhere (Settings)."""
        _swatch(self.color, self.feed.feeds[self.name].color)

    def _pick_color(self) -> None:
        f = self.feed.feeds[self.name]
        title = "RBN Spot Color" if self.name == RBN else "DX Cluster Spot Color"
        color = QColorDialog.getColor(QColor(f.color), self, title)
        if color.isValid():
            f.color = color.name()
            _swatch(self.color, f.color)
            self._save()

    # ── connection ──
    def _on_connect(self) -> None:
        if self.client.wanted:
            self.feed.disconnect_feed(self.name)
            return
        f = self.settings()
        where = "RBN" if self.name == RBN else "The cluster"
        if not f.callsign:
            self._refuse("No callsign", "Callsign needed",
                         f"Enter your callsign in the Callsign box first. {where} logs you in with it "
                         "and won't connect you without one.", self.callsign)
            return
        if not f.host:
            self._refuse("No server", "Server needed",
                         "Pick a server from the Server list, or type one (host, or host:port).", self.server)
            return
        if sources.parse_address(self.server.currentText(), f.port) is None:
            self._refuse("Type the server as host, or host:port", "Server",
                         f"\"{self.server.currentText().strip()}\" isn't a server address. Type it as "
                         "host, or host:port.", self.server)
            return
        f.remember(f.host, f.port)
        sources.save_feed(f)
        self.load(f)
        why = self.feed.connect_feed(self.name)
        if why:
            self.status.setText(why)

    def _refuse(self, status: str, title: str, text: str, field: QWidget) -> None:
        """Says why Connect did nothing, in the status line and in a message, and puts the cursor
        where the fix goes."""
        self.status.setText(status)
        QMessageBox.warning(self, title, text)
        field.setFocus()

    def _sync(self, *_args: object) -> None:
        self.status.setText(self.client.status)
        self.connect_button.setText("Disconnect" if self.client.wanted else "Connect")
        self.command.setEnabled(self.client.connected)
        self.send.setEnabled(self.client.connected)

    def _send(self) -> None:
        text = self.command.text().strip()
        if not text or not self.client.send_command(text):
            return
        self.console.appendPlainText("> " + text)
        self.command.clear()

    def _clear_console(self) -> None:
        self.console.clear()
        self.feed.console[self.name].clear()


class MapTab(QWidget):
    """Which spots the map shows, and for how long."""

    def __init__(self, feed: SpotFeed, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.feed = feed
        f = feed.filter
        layout = QVBoxLayout(self)

        show = QGroupBox("Show")
        row = QHBoxLayout(show)
        self.show_cluster = QCheckBox("Cluster spots")
        self.show_cluster.setChecked(f.show_cluster)
        self.show_rbn = QCheckBox("RBN spots")
        self.show_rbn.setChecked(f.show_rbn)
        row.addWidget(self.show_cluster)
        row.addWidget(self.show_rbn)
        row.addStretch(1)
        layout.addWidget(show)

        bands = QGroupBox("Bands")
        grid = QGridLayout(bands)
        self.bands: dict[str, QCheckBox] = {}
        for i, name in enumerate(sources.BAND_NAMES):
            box = QCheckBox(name)
            box.setChecked(name not in f.hidden_bands)
            box.toggled.connect(self._changed)
            box.toggled.connect(lambda _on, name=name: self._plain(name))
            grid.addWidget(box, i // 5, i % 5)
            self.bands[name] = box
        layout.addWidget(bands)

        age_row = QHBoxLayout()
        age_row.addWidget(QLabel("Keep spots on the map for"))
        self.max_age = QSpinBox()
        self.max_age.setRange(1, 24 * 60)
        self.max_age.setSuffix(" min")
        self.max_age.setValue(f.max_age_min)
        age_row.addWidget(self.max_age)
        age_row.addStretch(1)
        layout.addLayout(age_row)

        self.refine = QCheckBox("Look up spots shown on the map in the callbook for a better position")
        self.refine.setChecked(f.refine)
        layout.addWidget(self.refine)
        layout.addWidget(_note(
            f"Gently: saved answers first (kept as long as Settings → Spots and callbooks says), "
            f"then one call at a time, at least {REFINE_GAP_S:.0f} s apart, and "
            f"none while all lookups together, clicked ones too, have reached {REFINE_PER_HOUR} in "
            f"the last hour or {REFINE_PER_DAY} in the last day. Spots you click are always looked up."))
        self.lookups = QLabel()
        self.lookups.setWordWrap(True)
        self.lookups.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.lookups)
        self._lookups_timer = QTimer(self)
        self._lookups_timer.timeout.connect(self._show_lookups)
        self._lookups_timer.start(2000)
        self._show_lookups()

        clear = QPushButton("Clear Spots from the Map")
        clear.setAutoDefault(False)
        clear.clicked.connect(feed.clear)
        clear_row = QHBoxLayout()
        clear_row.addWidget(clear)
        clear_row.addStretch(1)
        layout.addLayout(clear_row)

        layout.addWidget(_note(
            "A filled mark sits where a callbook or the spot's own grid square places the station. "
            "A hollow, dashed mark sits at the centre of the call's country (from its prefix), "
            "which can be a long way off. Spots fade over the time set in Settings → Display.\n\n"
            "Click a mark to look the call up, as for a spot clicked in AetherSDR. The heading comes "
            "from the callbook, never from where the mark sits."))
        layout.addStretch(1)

        for box in (self.show_cluster, self.show_rbn, self.refine):
            box.toggled.connect(self._changed)
        self.max_age.valueChanged.connect(self._changed)

    def point_out(self, band: str) -> None:
        """Bold, with the focus, until it's ticked: the band the main window's warning is about."""
        for name, box in self.bands.items():
            font = box.font()
            font.setBold(name == band and not box.isChecked())
            box.setFont(font)
        self.bands[band].setFocus(Qt.FocusReason.OtherFocusReason)

    def _plain(self, name: str) -> None:
        font = self.bands[name].font()
        font.setBold(False)
        self.bands[name].setFont(font)

    def _show_lookups(self) -> None:
        if self.isVisible() or not self.lookups.text():
            self.lookups.setText(self.feed.lookup_status())

    def _changed(self, *_args: object) -> None:
        f = self.feed.filter
        f.show_cluster = self.show_cluster.isChecked()
        f.show_rbn = self.show_rbn.isChecked()
        f.hidden_bands = {name for name, box in self.bands.items() if not box.isChecked()}
        f.max_age_min = self.max_age.value()
        f.refine = self.refine.isChecked()
        sources.save_filter(f)
        self.feed.apply_settings()


class SpotSourcesWindow(QDialog):
    def __init__(self, feed: SpotFeed, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Spot Sources")
        self.setModal(False)
        self.resize(720, 620)
        self.feed = feed
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.feed_tabs = {name: FeedTab(feed, name) for name in (CLUSTER, RBN)}
        self.tabs.addTab(self.feed_tabs[CLUSTER], "Cluster")
        self.tabs.addTab(self.feed_tabs[RBN], "RBN")
        self.map_tab = MapTab(feed)
        self.tabs.addTab(self.map_tab, "Map")
        layout.addWidget(self.tabs, 1)

        row = QHBoxLayout()
        copy = QPushButton("Copy from AetherSDR")
        copy.setAutoDefault(False)
        copy.setToolTip("Fill in both tabs from AetherSDR's own SpotHub settings (read only, from "
                        f"{sources.aethersdr_hint()}). Nothing connects until you press Connect.")
        copy.clicked.connect(self.copy_from_aethersdr)
        row.addWidget(copy)
        self.copy_note = QLabel()
        self.copy_note.setTextFormat(Qt.TextFormat.PlainText)
        self.copy_note.setWordWrap(True)
        row.addWidget(self.copy_note, 1)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.close)
        row.addWidget(close)
        layout.addLayout(row)

    def copy_from_aethersdr(self) -> list[str]:
        values = sources.read_aethersdr()
        if not values:
            self.copy_note.setText(f"Found no SpotHub settings from AetherSDR in {sources.aethersdr_hint()}.")
            return []
        said = []
        for name, tab in self.feed_tabs.items():
            f = tab.settings()
            copied = sources.apply_aethersdr(values, f)
            if copied:
                sources.save_feed(f)
                tab.load(f)
                said.append(f"{name}: {', '.join(copied)}")
        self.feed.apply_settings()
        self.copy_note.setText("Copied from AetherSDR. " + "; ".join(said) if said
                               else "AetherSDR has no cluster or RBN settings yet.")
        return said

    def done(self, result: int) -> None:
        for tab in self.feed_tabs.values():
            tab._save()
        super().done(result)
