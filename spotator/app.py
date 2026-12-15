# SPDX-License-Identifier: GPL-3.0-or-later
"""Spotator: click a spot in AetherSDR, see its heading on the map, turn the rotator to it.

The rotator turns when Turn, the Turn hotkey or a double-click in the history
asks it to, or, with "Turn automatically" ticked, when a spot clicked in
AetherSDR resolves to a heading. A spot whose lookup gives no usable location
shows a warning with the reasons, clears the heading, and nothing turns.
"""

from __future__ import annotations

import argparse
import html
import sys
import time
from pathlib import Path
from dataclasses import dataclass

from collections.abc import Callable

from PySide6.QtCore import QByteArray, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QIntValidator,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__, antennas, geo, lookupcache, macos, rotators, settings, sources, themes
from .rotator_link import RotatorLink
from .callbook import Callbook, Credentials, LookupResult, LookupRunner, is_callsign
from .hotkey import IS_MAC, HotkeyError, TurnHotkey, mac_combo
from .lookupcache import LookupCache
from .mapview import MapView, SpotMark
from .settings import KM_PER_MILE, LEVEL_NAMES, AppSettings
from .sources import CLUSTER, OTHER_BAND, RBN, band_of
from .spotfeed import LIVE, OFF, WAITING, SpotFeed
from .sweeper import Sweeper
from .sweepview import SweepWindow
from .tci import SliceTuned, SpotClick, TciListener
from .tiles import TileCache

WARN_STYLE = ("QLabel { background: #5c3d00; color: #ffe2a8; border: 1px solid #b07a00;"
              " border-radius: 4px; padding: 6px; }")
NOTE_COLOR = "#9aa4b2"
NOTE_STYLE = f"QLabel {{ color: {NOTE_COLOR}; }}"
MAP_TUNES_TIP = ("A spot or a cluster or RBN mark clicked on this map tunes the slice focused in AetherSDR to "
                 "its frequency, over TCI, as a click on a spot in AetherSDR does (its mode stays as it is). "
                 "It needs AetherSDR 26.7.4 or newer to know which slice is focused; otherwise it tunes the "
                 "slice of your last spot click in AetherSDR, or slice A. Off: map clicks send AetherSDR nothing.")
ONLY_BAND = "Only the active band's spots"
ONLY_BAND_TIP = ("The map shows only spots on the band AetherSDR's focused slice is tuned to, and follows it when you "
                 "change band or slice. The selected spot always stays. Off: every band ticked in Spot sources → "
                 "Map. Before AetherSDR 26.7.4, which says which slice is focused, it goes by the slice of your "
                 "last spot click there, or slice A.")
MAX_RECENT = 30
RECENT_COLUMNS = ("Time", "Call", "Heading", "Turned", "MHz", "Name", "Location")
ICON_PATH = Path(__file__).with_name("data") / "icon.png"
PANEL_WIDTH = 360
CARD_COLORS = {"rotator": "#3d8bd4", "spot": "#d49a22", "recent": "#3fa66b"}
"""The side panel's card borders: blue, amber and green, clear on a light or a dark window."""
START_LEVEL = LEVEL_NAMES.index("Country+")
MAP_TAB = "Map"  # in Spot sources, beside CLUSTER and RBN
LIGHT_COLORS = {LIVE: "#2fb344", WAITING: "#e0a020", OFF: "#d64545"}
"""The spot sources' lights: green, amber, red."""
APP_NAME = "Spotator"
REPO_URL = "https://github.com/sadkins0101/Spotator"


class AutoHideLabel(QLabel):
    """A status line that takes no room while it has nothing to say. Plain text:
    what it shows can come from outside (a spot's call, a server's message)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setVisible(bool(text))

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setVisible(bool(text))


class Card(QFrame):
    """A section of the side panel: a coloured border, a large bold heading (with a grey note beside
    it, if any), and `body` for what's in it."""

    def __init__(self, title: str, color: str, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(f"QFrame#card {{ border: 2px solid {color}; border-radius: 8px; }}")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(10, 4, 10, 8)
        self.body.setSpacing(6)
        row = QHBoxLayout()
        self.heading = QLabel(title)
        font = QFont(self.heading.font())
        font.setPointSizeF(font.pointSizeF() * 1.35)
        font.setBold(True)
        self.heading.setFont(font)
        row.addWidget(self.heading)
        row.addStretch(1)
        self.note = QLabel(note)
        self.note.setStyleSheet(NOTE_STYLE)
        self.note.setVisible(bool(note))
        row.addWidget(self.note, 0, Qt.AlignmentFlag.AlignBottom)
        self.body.addLayout(row)

    def title(self) -> str:
        return self.heading.text()


def light_icon(color: str, size: int = 12) -> QIcon:
    """A round light, drawn at twice the size for sharp edges on a Retina screen."""
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor(color).darker(150), 1))
    p.drawEllipse(QRectF(1, 1, size - 2, size - 2))
    p.end()
    return QIcon(pixmap)


class ColorChoice(QWidget):
    """A colour swatch to click, and Default to go back to the default colour.
    value() is "#rrggbb", or "" while it is the default."""

    changed = Signal()

    def __init__(self, value: str, default: Callable[[], str], title: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = value
        self._default = default
        self._title = title
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.swatch = QPushButton()
        self.swatch.setFixedSize(44, 22)
        self.swatch.setAutoDefault(False)
        self.swatch.clicked.connect(self._pick)
        self.reset = QPushButton("Default")
        self.reset.setAutoDefault(False)
        self.reset.clicked.connect(lambda: self.set_value(""))
        row.addWidget(self.swatch)
        row.addWidget(self.reset)
        row.addStretch(1)
        self.refresh()

    def value(self) -> str:
        return self._value

    def color(self) -> str:
        """The colour shown: the chosen one, or the default."""
        return self._value or self._default()

    def set_value(self, value: str) -> None:
        self._value = value.lower()
        self.refresh()
        self.changed.emit()

    def refresh(self) -> None:
        """Shows the colour again; the default can change (a different map theme)."""
        color = self.color()
        self.swatch.setStyleSheet(
            f"QPushButton {{ background: {color}; border: 1px solid #888; border-radius: 3px; }}")
        self.swatch.setToolTip(f"{color}{'' if self._value else ' (default)'}: click to choose another")
        self.reset.setEnabled(bool(self._value))

    def _pick(self) -> None:
        color = QColorDialog.getColor(QColor(self.color()), self, self._title)
        if color.isValid():
            self.set_value(color.name())


@dataclass
class SpotEntry:
    call: str
    freq_hz: int | None
    when: float
    result: LookupResult | None = None
    clicked: bool = False
    """Clicked in AetherSDR or on the map, not typed: only these may turn automatically."""
    long_path: bool = False
    turned_deg: int | None = None
    """The heading last turned to from this entry, for the history."""
    auto_pending: bool = False
    """Waiting for its lookup to decide whether to turn automatically."""

    @property
    def pending(self) -> bool:
        return self.result is None


def _mhz_text(hz: int | None) -> str:
    """14.074; 14.0255 when the spot has 100 Hz in it. "typed" for a typed lookup."""
    if not hz:
        return "typed"
    places = 3 if hz % 1000 == 0 else 4 if hz % 100 == 0 else 6
    return f"{hz / 1e6:,.{places}f}"


def _freq_text(hz: int | None) -> str:
    """14.074 MHz, or "(typed)" for a typed lookup."""
    return f"{_mhz_text(hz)} MHz" if hz else "(typed)"


def _grey(text: str) -> str:
    return f'<span style="color: {NOTE_COLOR};">{html.escape(text)}</span>'


# ── Settings dialog ────────────────────────────────────────────────────────────


class SettingsDialog(QDialog):
    """Settings in tabs, so the dialog fits a laptop screen."""

    def __init__(self, current: AppSettings, parent: QWidget | None = None,
                 feed_colors: dict[str, str] | None = None, cache: LookupCache | None = None) -> None:
        """feed_colors: the cluster and RBN spot colours, which live with the spot sources.
        cache: the saved lookups, to show and clear."""
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} settings")
        self._current = current
        self._lookup_cache = cache
        self._feed_colors = dict(feed_colors or {})
        self._units = current.units
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._map_page(current), "Home and map")
        self.tabs.addTab(self._display_page(current), "Display")
        self.tabs.addTab(self._rotator_page(current), "Rotator")
        self.tabs.addTab(self._turning_page(current), "Turning")
        self.tabs.addTab(self._spots_page(current), "Spots and callbooks")
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setMinimumWidth(600)
        self._check_home()
        self._check_hotkey()

    # ── pages ──
    @staticmethod
    def _form(page: QWidget | None = None) -> QFormLayout:
        """A form whose fields fill the width (macOS keeps them at their natural size by default)."""
        form = QFormLayout(page) if page is not None else QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setVerticalSpacing(8)
        return form

    @staticmethod
    def _fixed(widget: QWidget, width: int | None = None) -> QWidget:
        """Keeps a spin box or combo at its own width instead of stretching across the form."""
        widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if width:
            widget.setFixedWidth(width)
        return widget

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        label.setContentsMargins(0, 8, 0, 0)
        return label

    def _map_page(self, current: AppSettings) -> QWidget:
        page = QWidget()
        form = self._form(page)
        self.home = QLineEdit(current.home)
        self.home.setPlaceholderText("FN31pr  or  41.71, -72.73")
        self.home_check = QLabel()
        self.home_check.setWordWrap(True)
        self.home.textChanged.connect(self._check_home)
        form.addRow("Location (grid or lat, lon):", self.home)
        form.addRow("", self.home_check)
        self.units = QComboBox()
        self.units.addItem("Miles", "mi")
        self.units.addItem("Kilometres", "km")
        self.units.setCurrentIndex(1 if current.units == "km" else 0)
        self.units.currentIndexChanged.connect(self._units_changed)
        form.addRow("Distances in:", self._fixed(self.units))
        self.tiles = QCheckBox("Street map at local zoom (OpenStreetMap, needs internet)")
        self.tiles.setChecked(current.tiles)
        form.addRow("", self.tiles)
        form.addRow(self._heading("Zoom levels"))
        self.levels: list[QDoubleSpinBox] = []
        for name, km in zip(LEVEL_NAMES, current.levels_km, strict=True):
            spin = QDoubleSpinBox()
            spin.setDecimals(0)
            spin.setRange(1, 30000)
            spin.setValue(current.to_unit(km))
            self.levels.append(spin)
            form.addRow(f"{name} radius:", self._fixed(spin, 130))
        form.addRow(self._note("The map is centred on your location. Each zoom button shows "
                               "this far from it; World reaches the far side of the Earth."))
        self._units_label()
        return page

    def _display_page(self, current: AppSettings) -> QWidget:
        page = QWidget()
        form = self._form(page)
        self.theme = QComboBox()
        for key, name in themes.CHOICES:
            self.theme.addItem(name, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(current.theme)))
        form.addRow("Map theme:", self._fixed(self.theme))
        form.addRow(self._note("Night keeps the map red and dim, to spare eyes used to the dark. "
                               "\"Match the system\" follows the light or dark appearance."))

        form.addRow(self._heading("Greyline"))
        self.greyline = QCheckBox("Shade the night side, easing through twilight")
        self.greyline.setChecked(current.greyline)
        form.addRow("", self.greyline)
        row = QHBoxLayout()
        self.greyline_opacity = QSlider(Qt.Orientation.Horizontal)
        self.greyline_opacity.setRange(10, 90)
        self.greyline_opacity.setSingleStep(5)
        self.greyline_opacity.setPageStep(10)
        self.greyline_opacity.setValue(current.greyline_opacity)
        self.greyline_value = QLabel()
        self.greyline_value.setMinimumWidth(40)
        row.addWidget(self.greyline_opacity, 1)
        row.addWidget(self.greyline_value)
        form.addRow("Night shading:", row)
        self.greyline_opacity.valueChanged.connect(self._greyline_changed)
        self.greyline.toggled.connect(self._greyline_changed)
        self._greyline_changed()
        form.addRow(self._note("Shading is fullest where the Sun is more than 12° below the horizon. "
                               "A small sun marks where it is overhead. Also in the Map menu."))

        form.addRow(self._heading("Spots"))
        self.spot_fade = QSpinBox()
        self.spot_fade.setRange(0, 24 * 60)
        self.spot_fade.setSingleStep(5)
        self.spot_fade.setSuffix(" min")
        self.spot_fade.setSpecialValueText("Never")
        self.spot_fade.setValue(current.spot_fade_min)
        form.addRow("Older spots fade over:", self._fixed(self.spot_fade, 110))
        form.addRow(self._note("The newest spot and the selected one stay solid; older ones fade "
                               "to a faint ghost over this time."))

        def theme_color(name: str) -> Callable[[], str]:
            return lambda: getattr(themes.resolve(self.theme.currentData()), name)

        def feed_color(feed: str) -> ColorChoice:
            default = sources.default_feed(feed).color
            chosen = self._feed_colors.get(feed, default)
            return ColorChoice("" if chosen.lower() == default.lower() else chosen, lambda: default,
                               f"{feed} spot colour")

        self.spot_color = ColorChoice(current.spot_color, theme_color("spot"), "AetherSDR spot colour")
        self.selected_color = ColorChoice(current.selected_color, theme_color("selected"),
                                          "Selected spot colour")
        self.cluster_color = feed_color(sources.CLUSTER)
        self.rbn_color = feed_color(sources.RBN)
        form.addRow("AetherSDR spots:", self.spot_color)
        form.addRow("Selected spot:", self.selected_color)
        form.addRow("Cluster spots:", self.cluster_color)
        form.addRow("RBN spots:", self.rbn_color)
        self.theme.currentIndexChanged.connect(
            lambda _i: (self.spot_color.refresh(), self.selected_color.refresh()))
        form.addRow(self._note("Click a colour to change it. Default is the map theme's colour for "
                               "AetherSDR and selected spots, and AetherSDR's for cluster and RBN "
                               "spots. A colour you choose is kept in every theme, Night included."))
        return page

    def _greyline_changed(self) -> None:
        self.greyline_value.setText(f"{self.greyline_opacity.value()}%")
        self.greyline_opacity.setEnabled(self.greyline.isChecked())

    def _rotator_page(self, current: AppSettings) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        form = self._form()
        outer.addLayout(form)
        self.rotator_model = QComboBox()
        for m in rotators.MODELS:
            self.rotator_model.addItem(m.name, m.key)
        index = self.rotator_model.findData(rotators.model(current.rotator).key)
        self.rotator_model.setCurrentIndex(max(0, index))
        self.rotator_model.setToolTip("Any controller that speaks Yaesu GS-232A over the network "
                                      "can be added as a model.")
        form.addRow("Rotator:", self._fixed(self.rotator_model))
        self.rotator_host = QLineEdit(current.rotator_host)
        self.rotator_host.setPlaceholderText("the controller's IP address or name")
        self.rotator_port = QSpinBox()
        self.rotator_port.setRange(1, 65535)
        self.rotator_port.setValue(current.rotator_port)
        form.addRow("Address:", self.rotator_host)
        form.addRow("GS-232A port:", self._fixed(self.rotator_port, 100))
        self.rotator_setup = self._note("")
        form.addRow(self.rotator_setup)

        form.addRow(self._heading("Antenna"))
        self.antenna = QComboBox()
        for a in antennas.ANTENNAS:
            self.antenna.addItem(a.name, a.key)
        self.antenna.setCurrentIndex(max(0, self.antenna.findData(antennas.antenna(current.antenna).key)))
        self.beam_deg = QSpinBox()
        self.beam_deg.setRange(antennas.MIN_DEG, antennas.MAX_DEG)
        self.beam_deg.setSuffix("°")
        self._custom_beam = current.beam_deg
        form.addRow("Antenna:", self._fixed(self.antenna))
        form.addRow("Beam width:", self._fixed(self.beam_deg, 90))
        form.addRow(self._note("Drawn as a wedge along the rotator's heading. The widths are typical "
                               "half-power beamwidths; choose Custom to set your antenna's own."))
        self.antenna.currentIndexChanged.connect(self._antenna_changed)
        self.beam_deg.valueChanged.connect(self._beam_edited)
        self._antenna_changed()

        # The controller's own screen over VNC, shown only for a model that has one.
        self.screen_box = QWidget()
        screen = self._form(self.screen_box)
        screen.setContentsMargins(0, 0, 0, 0)
        self.screen_heading = self._heading("")
        screen.addRow(self.screen_heading)
        self.vnc_port = QSpinBox()
        self.vnc_port.setRange(1, 65535)
        self.vnc_port.setValue(current.vnc_port)
        self.vnc_password = QLineEdit(settings.get_password("vnc"))
        self.vnc_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.vnc_password.setMaxLength(8)
        screen.addRow("VNC port:", self._fixed(self.vnc_port, 100))
        screen.addRow("VNC password:", self.vnc_password)
        screen.addRow(self._note(
            "To see the ARCO's screen: on the ARCO, open the LAN menu, tick VNC and set its "
            "password (the default is ARCO; only the first 8 characters count). Changing any LAN "
            "setting switches the LAN off: tick LAN ENABLED again before leaving the menu. The "
            "ARCO allows one VNC viewer at a time, and VNC is unencrypted: use it on your own LAN."))
        outer.addWidget(self.screen_box)
        outer.addStretch(1)
        self.rotator_model.currentIndexChanged.connect(self._model_changed)
        self._model_changed()
        return page

    def _antenna_changed(self) -> None:
        key = self.antenna.currentData()
        custom = key == antennas.CUSTOM
        preset = antennas.antenna(key).beam_deg
        self.beam_deg.blockSignals(True)
        self.beam_deg.setValue(self._custom_beam if custom or preset is None else preset)
        self.beam_deg.blockSignals(False)
        self.beam_deg.setEnabled(custom)

    def _beam_edited(self, value: int) -> None:
        if self.antenna.currentData() == antennas.CUSTOM:
            self._custom_beam = value

    def _model_changed(self) -> None:
        m = rotators.model(self.rotator_model.currentData())
        self.rotator_setup.setText(m.setup)
        self.screen_heading.setText(f"{m.short} screen (VNC)")
        self.screen_box.setVisible(m.has_screen)

    def _turning_page(self, current: AppSettings) -> QWidget:
        page = QWidget()
        form = self._form(page)
        row = QHBoxLayout()
        self.hotkey = QKeySequenceEdit(QKeySequence.fromString(
            current.turn_hotkey, QKeySequence.SequenceFormat.PortableText))
        self.hotkey.setMaximumSequenceLength(1)
        clear = QPushButton("None")
        clear.setToolTip("No Turn hotkey")
        clear.clicked.connect(self.hotkey.clear)
        row.addWidget(self.hotkey, 1)
        row.addWidget(clear)
        form.addRow("Turn hotkey:", row)
        self.hotkey_check = QLabel()
        self.hotkey_check.setWordWrap(True)
        self.hotkey.keySequenceChanged.connect(self._check_hotkey)
        form.addRow("", self.hotkey_check)
        form.addRow(self._note(
            "The hotkey turns to the heading in the Turn box, the same as pressing Turn. On a Mac "
            "it works from any app, AetherSDR included, and needs no permissions; elsewhere it "
            "works while this window is in front."))
        form.addRow(self._note(
            "\"Turn automatically on spot clicks\" is in the main window and the Rotator menu. With "
            "it on, each spot clicked in AetherSDR or on the map that resolves to a heading turns the "
            "rotator at once, the short way; a spot with no heading never turns."))
        self.turn_offset = QSpinBox()
        self.turn_offset.setRange(-180, 180)
        self.turn_offset.setSuffix("°")
        self.turn_offset.setValue(current.turn_offset)
        form.addRow("Turn offset:", self._fixed(self.turn_offset, 90))
        form.addRow(self._note(
            "Added to every turn Spotator sends, and taken off the heading it reads, so the beam points "
            "where the Turn box says when the rotator's heading and the beam's don't match. The beam "
            "sweeps suggest one once enough of them agree. 0 for none. The controller's own settings are "
            "never changed."))
        return page

    def _spots_page(self, current: AppSettings) -> QWidget:
        page = QWidget()
        form = self._form(page)
        form.addRow(self._heading("AetherSDR"))
        self.tci_url = QLineEdit(current.tci_url)
        form.addRow("TCI server:", self.tci_url)
        form.addRow(self._note("Turn TCI on in AetherSDR: the TCI tile in the applet drawer (the ▼ "
                               "at the right of the applet buttons), or Settings → Autostart TCI. "
                               "Only a click on a spot label in the panadapter reaches TCI."))
        form.addRow(self._note("\"Map clicks tune AetherSDR\" is above the map and in the Map menu: with it "
                               "on, a spot clicked on Spotator's map tunes AetherSDR's focused slice to it."))
        form.addRow(self._heading("Callbooks (QRZ first, then HamQTH)"))
        self.qrz_user = QLineEdit(current.qrz_user)
        self.qrz_password = QLineEdit(settings.get_password("qrz", current.qrz_user))
        self.qrz_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.hamqth_user = QLineEdit(current.hamqth_user)
        self.hamqth_password = QLineEdit(settings.get_password("hamqth", current.hamqth_user))
        self.hamqth_password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("QRZ user:", self.qrz_user)
        form.addRow("QRZ password:", self.qrz_password)
        form.addRow("HamQTH callsign:", self.hamqth_user)
        form.addRow("HamQTH password:", self.hamqth_password)
        form.addRow(self._note("QRZ lookups need a QRZ XML subscription; HamQTH is free. "
                               "Passwords are kept in the system keychain."))
        self.keep_days = QSpinBox()
        self.keep_days.setRange(lookupcache.MIN_DAYS, lookupcache.MAX_DAYS)
        self.keep_days.setSuffix(" days")
        self.keep_days.setValue(current.lookup_days)
        form.addRow("Keep answers for:", self._fixed(self.keep_days, 110))
        if self._lookup_cache is not None:
            row = QHBoxLayout()
            self.saved_lookups = QLabel()
            self.clear_lookups = QPushButton("Clear Saved Lookups")
            self.clear_lookups.setAutoDefault(False)
            self.clear_lookups.clicked.connect(self._clear_lookups)
            row.addWidget(self.saved_lookups)
            row.addStretch(1)
            row.addWidget(self.clear_lookups)
            form.addRow("Saved lookups:", row)
        form.addRow(self._note(
            "Answers are kept on this computer, so during a contest each call goes to QRZ or HamQTH "
            f"once. A call with no precise position is asked again after {lookupcache.OTHER_DAYS} days at "
            "most, in case its record gains one. Clear them to ask afresh, after a station updates its "
            "record, say."))
        if self._lookup_cache is not None:
            self._show_saved_lookups()
        return page

    def _show_saved_lookups(self) -> None:
        assert self._lookup_cache is not None
        n = self._lookup_cache.count()
        self.saved_lookups.setText(f"{n:,} call{'' if n == 1 else 's'}")
        self.clear_lookups.setEnabled(n > 0)

    def _clear_lookups(self) -> None:
        assert self._lookup_cache is not None
        self._lookup_cache.clear()
        self._show_saved_lookups()

    @staticmethod
    def _note(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(NOTE_STYLE)
        label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        return label

    def _check_home(self) -> bool:
        try:
            lat, lon, label = geo.parse_location(self.home.text())
        except ValueError as exc:
            self.home_check.setText(f"⚠ {exc}")
            return False
        self.home_check.setText(f"✓ {label}: {lat:.4f}, {lon:.4f}")
        return True

    def hotkey_text(self) -> str:
        return self.hotkey.keySequence().toString(QKeySequence.SequenceFormat.PortableText)

    def _check_hotkey(self) -> None:
        sequence = self.hotkey.keySequence()
        if sequence.isEmpty():
            self.hotkey_check.setText("No hotkey.")
        elif not IS_MAC:
            self.hotkey_check.setText("✓ Works while this window is in front.")
        else:
            try:
                mac_combo(sequence)
                self.hotkey_check.setText("✓ Works from any app.")
            except HotkeyError as exc:
                self.hotkey_check.setText(f"⚠ {exc} It would work only while this window is in front.")

    def _units_label(self) -> None:
        for spin in self.levels:
            spin.setSuffix(f" {self._units}")

    def _units_changed(self) -> None:
        new = self.units.currentData()
        if new == self._units:
            return
        factor = 1 / KM_PER_MILE if new == "mi" else KM_PER_MILE
        for spin in self.levels:
            spin.setValue(spin.value() * factor)
        self._units = new
        self._units_label()

    def _accept(self) -> None:
        if self.home.text().strip() and not self._check_home():
            QMessageBox.warning(self, "Location", "The home location isn't a grid square or "
                                "coordinates: " + self.home_check.text().lstrip("⚠ "))
            return
        self.accept()

    def result_settings(self) -> AppSettings:
        units = self.units.currentData()
        to_km = KM_PER_MILE if units == "mi" else 1.0
        return AppSettings(
            tci_url=self.tci_url.text().strip() or "ws://localhost:50001",
            rotator=self.rotator_model.currentData(),
            rotator_host=self.rotator_host.text().strip(),
            rotator_port=self.rotator_port.value(),
            vnc_port=self.vnc_port.value(),
            home=self.home.text().strip(),
            units=units,
            tiles=self.tiles.isChecked(),
            levels_km=[min(s.value() * to_km, geo.ANTIPODE_KM) for s in self.levels],
            qrz_user=self.qrz_user.text().strip(),
            hamqth_user=self.hamqth_user.text().strip(),
            auto_turn=self._current.auto_turn,
            turn_hotkey=self.hotkey_text(),
            theme=self.theme.currentData(),
            greyline=self.greyline.isChecked(),
            greyline_opacity=self.greyline_opacity.value(),
            spot_fade_min=self.spot_fade.value(),
            spot_color=self.spot_color.value(),
            selected_color=self.selected_color.value(),
            antenna=self.antenna.currentData(),
            beam_deg=self._custom_beam,
            lookup_days=self.keep_days.value(),
            map_tunes=self._current.map_tunes,
            only_active_band=self._current.only_active_band,
            turn_offset=self.turn_offset.value(),
        )

    def feed_colors(self) -> dict[str, str]:
        """The cluster and RBN spot colours, "#rrggbb"."""
        return {sources.CLUSTER: self.cluster_color.color(), sources.RBN: self.rbn_color.color()}

    def passwords(self) -> dict[str, str]:
        return {"qrz": self.qrz_password.text(), "hamqth": self.hamqth_password.text(),
                "vnc": self.vnc_password.text()}


# ── Main window ────────────────────────────────────────────────────────────────


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.cfg = settings.load()
        self._entries: dict[str, SpotEntry] = {}
        self._order: list[str] = []
        self._selected: str | None = None
        self._seq_call: dict[int, str] = {}
        self._box_call: str | None = None
        """The spot whose heading is in the Turn box; None when typed or picked on the map."""
        self._focused: tuple[int, str] | None = None
        """The slice focused in AetherSDR (trx, letter), from TCI's active_slice."""
        self._click_trx: int | None = None
        """The receiver of the last spot clicked in AetherSDR."""
        self._slice_hz: dict[int, int] = {}
        """Where each of AetherSDR's slices is tuned, by trx, from TCI's vfo."""
        self._tci_up = False
        self._vnc = None

        self.tci = TciListener(self)
        self.rotator = RotatorLink(self)
        self.sweeper = Sweeper(self.rotator, self)
        self._sweep_window: SweepWindow | None = None
        self.lookup_cache = LookupCache(lookupcache.default_path())
        self.lookup_cache.set_keep_days(self.cfg.lookup_days)
        self.runner = LookupRunner(self._make_callbook(), self)
        self.tiles = TileCache(self)
        self.map = MapView(self.tiles)
        self.hotkey = TurnHotkey(self)
        self.feed = SpotFeed(self.runner, self._map_view, self, cache=self.lookup_cache)
        self._sources = None

        self._build_ui()
        self._wire()
        self._apply_settings(first=True)
        self.feed.start()
        geometry = settings.store().value("window/geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        else:
            self.resize(1180, 820)

    # ── layout ──
    def _build_ui(self) -> None:
        central = QWidget()
        outer = QHBoxLayout(central)

        left = QVBoxLayout()
        bar = QHBoxLayout()
        self.level_buttons = QButtonGroup(self)
        self.level_buttons.setExclusive(True)
        for i, name in enumerate(LEVEL_NAMES):
            b = QPushButton(name)
            b.setCheckable(True)
            self.level_buttons.addButton(b, i)
            bar.addWidget(b)
        bar.addSpacing(12)
        bar.addWidget(QLabel("Radius"))
        self.radius = QDoubleSpinBox()
        self.radius.setDecimals(0)
        self.radius.setRange(1, 30000)
        self.radius.setKeyboardTracking(False)
        bar.addWidget(self.radius)
        bar.addStretch(1)
        left.addLayout(bar)
        left.addWidget(self.map, 1)
        outer.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(8)
        mono = QFont(self.font())
        mono.setPointSizeF(mono.pointSizeF() * 2.4)
        mono.setBold(True)

        rotator_box = Card("Rotator", CARD_COLORS["rotator"])
        v = rotator_box.body
        row = QHBoxLayout()
        self.heading_label = QLabel("---°")
        self.heading_label.setFont(mono)
        row.addWidget(self.heading_label)
        row.addStretch(1)
        self.connect_button = QPushButton("Connect")
        row.addWidget(self.connect_button)
        v.addLayout(row)
        self.offset_label = AutoHideLabel("")
        """The turn offset in use, and the rotator's own heading, when there's one."""
        self.offset_label.setStyleSheet(NOTE_STYLE)
        v.addWidget(self.offset_label)
        self.rotator_status = QLabel("Not connected")
        self.rotator_status.setWordWrap(True)
        self.rotator_status.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.rotator_status)
        self.motion_label = AutoHideLabel("")
        self.motion_label.setWordWrap(True)
        v.addWidget(self.motion_label)
        row = QHBoxLayout()
        row.addWidget(QLabel("Turn to"))
        self.heading_box = QLineEdit()
        self.heading_box.setValidator(QIntValidator(0, 359, self))
        self.heading_box.setMaximumWidth(70)
        self.heading_box.setPlaceholderText("0-359")
        row.addWidget(self.heading_box)
        row.addWidget(QLabel("°"))
        self.turn_button = QPushButton("Turn")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Stop the rotator (Esc)")
        row.addWidget(self.turn_button)
        row.addWidget(self.stop_button)
        v.addLayout(row)
        self.heading_source = AutoHideLabel("")
        self.heading_source.setWordWrap(True)
        v.addWidget(self.heading_source)
        self.turn_note = AutoHideLabel("")
        self.turn_note.setWordWrap(True)
        v.addWidget(self.turn_note)
        self.auto_turn = QCheckBox("Turn automatically on spot clicks")
        self.auto_turn.setToolTip(
            "When a spot clicked in AetherSDR or on the map resolves to a heading, turn straight "
            "away (short path). The heading comes from the callbook, never from where the map "
            "placed the spot; a spot with no heading never turns. Typed lookups always wait for Turn.")
        v.addWidget(self.auto_turn)
        self.hotkey_label = AutoHideLabel("")
        self.hotkey_label.setWordWrap(True)
        self.hotkey_label.setStyleSheet(NOTE_STYLE)
        v.addWidget(self.hotkey_label)
        row = QHBoxLayout()
        self.sweep_button = QPushButton("Beam sweep…")
        self.sweep_button.setToolTip("Turn across a range while reading a signal, and find its best heading")
        row.addWidget(self.sweep_button)
        row.addStretch(1)
        v.addLayout(row)
        side.addWidget(rotator_box)

        spot_box = Card("Spot", CARD_COLORS["spot"])
        v = spot_box.body
        self.spot_title = QLabel("Click a spot in AetherSDR, or look up a call below.")
        self.spot_title.setWordWrap(True)
        self.spot_title.setTextFormat(Qt.TextFormat.RichText)
        title_font = QFont(self.font())
        title_font.setPointSizeF(title_font.pointSizeF() * 1.2)
        self.spot_title.setFont(title_font)
        v.addWidget(self.spot_title)
        self.station_label = AutoHideLabel("")
        self.station_label.setWordWrap(True)
        self.station_label.setTextFormat(Qt.TextFormat.RichText)
        self.station_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.station_label)
        v.addSpacing(10)
        self.short_radio = QRadioButton("Short path")
        self.long_radio = QRadioButton("Long path")
        self.short_radio.setChecked(True)
        v.addWidget(self.short_radio)
        v.addWidget(self.long_radio)
        self.basis_label = AutoHideLabel("")
        self.basis_label.setWordWrap(True)
        v.addWidget(self.basis_label)
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setTextFormat(Qt.TextFormat.PlainText)
        self.warning.setStyleSheet(WARN_STYLE)
        self.warning.hide()
        v.addWidget(self.warning)
        row = QHBoxLayout()
        self.lookup_edit = QLineEdit()
        self.lookup_edit.setPlaceholderText("Callsign")
        self.lookup_button = QPushButton("Look up")
        row.addWidget(self.lookup_edit)
        row.addWidget(self.lookup_button)
        v.addLayout(row)
        side.addWidget(spot_box)

        recent_box = Card(f"Last {MAX_RECENT} spots", CARD_COLORS["recent"], "double-click one to turn to it")
        v = recent_box.body
        self.recent = QTableWidget(0, len(RECENT_COLUMNS))
        self.recent.setHorizontalHeaderLabels(RECENT_COLUMNS)
        self.recent.verticalHeader().hide()
        self.recent.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.recent.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.recent.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recent.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.recent.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.recent.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.recent.setAlternatingRowColors(True)
        self.recent.setShowGrid(False)
        self.recent.setWordWrap(False)
        header = self.recent.horizontalHeader()
        header.setSectionResizeMode(header.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row_height = self.fontMetrics().height() + 8
        self.recent.verticalHeader().setDefaultSectionSize(row_height)
        self.recent.setMinimumHeight(header.sizeHint().height() + 4 * row_height + 4)
        self.recent.setToolTip("Click to show a spot again; double-click to turn to it.")
        v.addWidget(self.recent)
        side.addWidget(recent_box, 1)
        self.cards = (rotator_box, spot_box, recent_box)

        pinned = QVBoxLayout()  # always visible, below the scrolling part
        self.tci_status = QLabel("")
        self.tci_status.setWordWrap(True)
        self.tci_status.setTextFormat(Qt.TextFormat.PlainText)
        pinned.addWidget(self.tci_status)
        self.map_tunes = QCheckBox("Map clicks tune AetherSDR")
        self.map_tunes.setToolTip(MAP_TUNES_TIP)
        pinned.addWidget(self.map_tunes)
        self.only_band = QCheckBox(ONLY_BAND)
        self.only_band.setToolTip(ONLY_BAND_TIP)
        pinned.addWidget(self.only_band)
        self.band_warning = QLabel("")
        """With "Only the active band's spots" on: why none of that band's can show, and where to fix it."""
        self.band_warning.setWordWrap(True)
        self.band_warning.setTextFormat(Qt.TextFormat.RichText)
        self.band_warning.setStyleSheet(WARN_STYLE)
        self.band_warning.hide()
        pinned.addWidget(self.band_warning)
        self.band_note = AutoHideLabel("")
        self.band_note.setWordWrap(True)
        self.band_note.setStyleSheet(NOTE_STYLE)
        pinned.addWidget(self.band_note)
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(QLabel("Spots:"))
        self._light_icons = {state: light_icon(color) for state, color in LIGHT_COLORS.items()}
        self.lights: dict[str, QToolButton] = {}
        for kind in (CLUSTER, RBN):
            light = QToolButton()
            light.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            light.setAutoRaise(True)
            light.setCursor(Qt.CursorShape.PointingHandCursor)
            light.setFont(self.font())  # a Mac tool button's own is smaller than the label beside it
            light.clicked.connect(lambda _=False, kind=kind: self._open_sources(kind))
            self.lights[kind] = light
            row.addWidget(light)
        row.addStretch(1)
        pinned.addLayout(row)
        row = QHBoxLayout()
        self.vnc_button = QPushButton("ARCO screen…")
        self.vnc_button.setToolTip("Show the rotator controller's own screen over VNC")
        self.sources_button = QPushButton("Spot sources…")
        self.sources_button.setToolTip("DX cluster and RBN spots for the map")
        self.settings_button = QPushButton("Settings…")
        row.addWidget(self.vnc_button)
        row.addStretch(1)
        row.addWidget(self.sources_button)
        row.addWidget(self.settings_button)
        pinned.addLayout(row)

        panel = QWidget()
        panel.setLayout(side)
        panel.setFixedWidth(PANEL_WIDTH)
        # Scrolls rather than squashing the warning when the window is short.
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        width = PANEL_WIDTH + scroll.verticalScrollBar().sizeHint().width() + 4
        scroll.setFixedWidth(width)
        column = QVBoxLayout()
        column.addWidget(scroll, 1)
        column.addLayout(pinned)
        holder = QWidget()
        holder.setLayout(column)
        holder.setFixedWidth(width + 4)
        outer.addWidget(holder)
        self.setCentralWidget(central)
        self._build_menus()
        self._update_turn_enabled()

    def _action(self, menu, text: str, slot=None, shortcut=None,
                role: QAction.MenuRole | None = None, checkable: bool = False) -> QAction:
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        if role is not None:
            action.setMenuRole(role)
        action.setCheckable(checkable)
        if slot is not None:
            action.triggered.connect(slot)
        menu.addAction(action)
        return action

    def _build_menus(self) -> None:
        """A proper menu bar. On a Mac, Qt moves About, Settings and Quit into the app menu."""
        bar = self.menuBar()
        Role = QAction.MenuRole
        file_menu = bar.addMenu("File")
        self._action(file_menu, "Look Up a Call…", self._focus_lookup, "Ctrl+L")
        self.screen_action = self._action(file_menu, "ARCO Screen…", self._open_vnc)
        self._action(file_menu, "Spot Sources…", lambda: self._open_sources())
        if not IS_MAC:  # on a Mac these two move to the app menu and would leave bare lines
            file_menu.addSeparator()
        self._action(file_menu, "Settings…", self._open_settings,
                     QKeySequence.StandardKey.Preferences, Role.PreferencesRole)
        if not IS_MAC:
            file_menu.addSeparator()
        self._action(file_menu, "Quit", self.close, QKeySequence.StandardKey.Quit, Role.QuitRole)

        rotator = bar.addMenu("Rotator")
        self.connect_action = self._action(rotator, "Connect", self._toggle_connect)
        rotator.addSeparator()
        self.turn_action = self._action(rotator, "Turn to the Heading in the Box", self._turn)
        self.stop_action = self._action(rotator, "Stop (Esc)", self.rotator.stop)
        rotator.addSeparator()
        self._action(rotator, "Beam Sweep…", lambda: self._open_sweep())
        rotator.addSeparator()
        self.auto_turn_action = self._action(rotator, "Turn Automatically on Spot Clicks",
                                             checkable=True)
        self.auto_turn_action.toggled.connect(self.auto_turn.setChecked)
        self.auto_turn.toggled.connect(self.auto_turn_action.setChecked)

        map_menu = bar.addMenu("Map")
        for i, name in enumerate(LEVEL_NAMES):
            self._action(map_menu, name, lambda _=False, i=i: self.map.set_level(i), f"Ctrl+{i + 1}")
        map_menu.addSeparator()
        self._action(map_menu, "Zoom In", lambda: self.map.step_level(-1), QKeySequence.StandardKey.ZoomIn)
        self._action(map_menu, "Zoom Out", lambda: self.map.step_level(1), QKeySequence.StandardKey.ZoomOut)
        map_menu.addSeparator()
        self.map_tunes_action = self._action(map_menu, "Map Clicks Tune AetherSDR", checkable=True)
        self.map_tunes_action.toggled.connect(self.map_tunes.setChecked)
        self.map_tunes.toggled.connect(self.map_tunes_action.setChecked)
        self.only_band_action = self._action(map_menu, "Only the Active Band's Spots", checkable=True)
        self.only_band_action.toggled.connect(self.only_band.setChecked)
        self.only_band.toggled.connect(self.only_band_action.setChecked)
        self.greyline_action = self._action(map_menu, "Show Greyline", checkable=True)
        self.greyline_action.toggled.connect(self._on_greyline_toggled)
        theme_menu = map_menu.addMenu("Theme")
        self.theme_actions = QActionGroup(self)
        self.theme_actions.setExclusive(True)
        for key, name in themes.CHOICES:
            action = self._action(theme_menu, name, checkable=True)
            action.setData(key)
            self.theme_actions.addAction(action)
        self.theme_actions.triggered.connect(lambda a: self._on_theme_chosen(a.data()))

        if IS_MAC:
            window_menu = bar.addMenu("Window")
            self._action(window_menu, "Minimize", self.showMinimized, "Ctrl+M")
            self._action(window_menu, "Zoom", lambda: self.showNormal() if self.isMaximized()
                         else self.showMaximized())

        help_menu = bar.addMenu("Help")
        self._action(help_menu, "Getting Spots from AetherSDR…", self._show_tci_help)
        self._action(help_menu, f"About {APP_NAME}", self._show_about, role=Role.AboutRole)

    def _focus_lookup(self) -> None:
        self.lookup_edit.setFocus()
        self.lookup_edit.selectAll()

    def _show_tci_help(self) -> None:
        QMessageBox.information(
            self, "Getting spots from AetherSDR",
            "1. In AetherSDR, turn TCI on: Settings → Autostart TCI with AetherSDR, or the TCI "
            "tile in the applet drawer (the ▼ at the right end of the applet buttons).\n"
            "2. Show spots: Settings → SpotHub…, Cluster tab, enter your callsign and Connect.\n"
            "3. Click a spot's label on the panadapter. It appears here with its heading.\n\n"
            "Only panadapter label clicks reach TCI: a double-click in SpotHub's Spot List only "
            "tunes, and SpotHub → Display → Passive blocks them.")

    def _show_about(self) -> None:
        QMessageBox.about(
            self, f"About {APP_NAME}",
            f"<h3>{APP_NAME} {html.escape(__version__)}</h3>"
            "<p>Click a spot in AetherSDR, see its great-circle heading, turn the rotator to it.</p>"
            "<p>Rotators: the microHAM ARCO, over the network. Other controllers that speak Yaesu "
            "GS-232A should work, but haven't been tested.</p>"
            "<p>Map outlines: Natural Earth (public domain). Street map © OpenStreetMap "
            "contributors. Callbook data from QRZ.com. Data provided by HamQTH.com. Country "
            "prefixes: cty.dat by AD1C, country-files.com (MIT licence).</p>"
            "<p>The DX cluster and RBN client is ported from AetherSDR (GPL-3.0-or-later), "
            "© the AetherSDR contributors.</p>"
            "<p>Built with Qt for Python (PySide6), used under the LGPL v3.</p>"
            f'<p>Copyright © 2026 the Spotator contributors. <a href="{REPO_URL}">{REPO_URL}</a></p>'
            "<p>Spotator is free software under the GNU General Public License, version 3 or "
            "later. It comes with ABSOLUTELY NO WARRANTY.</p>")

    def _wire(self) -> None:
        self.tci.spotClicked.connect(self._on_spot_click)
        self.tci.meterRead.connect(self.sweeper.meter)
        self.tci.activeSlice.connect(self.sweeper.active_slice)
        self.tci.activeSlice.connect(self._on_active_slice)
        self.tci.sliceTuned.connect(self._on_slice_tuned)
        self.tci.connectedChanged.connect(self._on_tci_connected)
        self.sweeper.finished.connect(self._on_sweep_finished)
        self.sweep_button.clicked.connect(lambda: self._open_sweep())
        self.tci.statusChanged.connect(lambda t: self.tci_status.setText(f"TCI: {t}"))
        self.rotator.headingChanged.connect(self._on_heading)
        self.rotator.connectedChanged.connect(self._on_rotator_connected)
        self.rotator.statusChanged.connect(self.rotator_status.setText)
        self.rotator.statusChanged.connect(self._sync_connect_button)
        self.rotator.motionChanged.connect(self._on_motion)
        self.runner.finished.connect(self._on_lookup)
        self.connect_button.clicked.connect(self._toggle_connect)
        self.turn_button.clicked.connect(self._turn)
        self.stop_button.clicked.connect(self.rotator.stop)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.rotator.stop)
        self.heading_box.textEdited.connect(self._on_heading_typed)
        self.heading_box.returnPressed.connect(self._turn)
        self.short_radio.toggled.connect(self._on_path_choice)
        self.lookup_button.clicked.connect(self._manual_lookup)
        self.lookup_edit.returnPressed.connect(self._manual_lookup)
        self.recent.currentCellChanged.connect(self._on_recent_cell)
        self.recent.cellDoubleClicked.connect(lambda row, _col: self._on_recent_double(row))
        self.auto_turn.toggled.connect(self._on_auto_turn_toggled)
        self.map_tunes.toggled.connect(self._on_map_tunes_toggled)
        self.only_band.toggled.connect(self._on_only_band_toggled)
        self.band_warning.linkActivated.connect(self._open_band)
        self.hotkey.activated.connect(self._on_hotkey)
        self.map.headingPicked.connect(self._on_map_heading)
        self.map.spotPicked.connect(self._on_map_spot)
        # A cluster or RBN mark clicked on the map is a spot click, as in AetherSDR.
        self.map.clusterSpotPicked.connect(self._on_map_mark)
        self.feed.marksChanged.connect(self.map.set_cluster_spots)
        self.feed.settingsChanged.connect(self._refresh_band)
        self.feed.statusChanged.connect(self._refresh_lights)
        self._lights_timer = QTimer(self)
        self._lights_timer.timeout.connect(self._refresh_lights)
        self._lights_timer.start(1000)  # a first spot turns a light green; a quiet spell turns it amber
        self._refresh_lights()
        self.sources_button.clicked.connect(lambda: self._open_sources())
        self.map.radiusChanged.connect(self._on_radius)
        self.level_buttons.idClicked.connect(self.map.set_level)
        self.radius.valueChanged.connect(lambda v: self.map.set_radius_km(self.cfg.from_unit(v)))
        self.settings_button.clicked.connect(self._open_settings)
        self.vnc_button.clicked.connect(self._open_vnc)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_system_scheme)

    # ── settings ──
    def _make_callbook(self) -> Callbook:
        qrz = hamqth = None
        if self.cfg.qrz_user:
            pw = settings.get_password("qrz", self.cfg.qrz_user)
            qrz = Credentials(self.cfg.qrz_user, pw) if pw else None
        if self.cfg.hamqth_user:
            pw = settings.get_password("hamqth", self.cfg.hamqth_user)
            hamqth = Credentials(self.cfg.hamqth_user, pw) if pw else None
        return Callbook(qrz, hamqth, agent=f"{APP_NAME}/{__version__}", cache=self.lookup_cache)

    def _apply_settings(self, first: bool = False, old: AppSettings | None = None) -> None:
        c = self.cfg
        self.lookup_cache.set_keep_days(c.lookup_days)
        self.rotator.set_offset(c.turn_offset)
        self._show_offset()
        try:
            lat, lon, label = geo.parse_location(c.home)
            self.map.set_home(lat, lon, label)
        except ValueError:
            self.map.clear_home()
        self.map.set_units(c.units)
        self.map.set_levels(c.levels_km)
        self.map.set_tiles_enabled(c.tiles)
        self._apply_look()
        self.radius.blockSignals(True)
        self.radius.setSuffix(f" {c.units}")
        self.radius.setRange(1, c.to_unit(geo.ANTIPODE_KM))
        self.radius.blockSignals(False)
        if first:
            self.map.set_level(START_LEVEL)
        self._on_radius(self.map.radius_km())
        if first or old is None or old.tci_url != c.tci_url:
            self.tci.start(c.tci_url)
        model = rotators.model(c.rotator)
        self.rotator.describe(model.name, model.connect_hint)
        self.vnc_button.setText(f"{model.short} screen…")
        self.vnc_button.setVisible(model.has_screen)
        self.screen_action.setText(f"{model.short} Screen…")
        self.screen_action.setVisible(model.has_screen)
        where = (c.rotator, c.rotator_host, c.rotator_port)
        if c.rotator_host and (first or old is None or (old.rotator, old.rotator_host, old.rotator_port) != where):
            self.rotator.connect_to(c.rotator_host, c.rotator_port)
        elif not c.rotator_host:
            self.rotator_status.setText("Set the rotator's address in Settings")
        self.runner.set_callbook(self._make_callbook())
        for box, on in ((self.auto_turn, c.auto_turn), (self.auto_turn_action, c.auto_turn),
                        (self.map_tunes, c.map_tunes), (self.map_tunes_action, c.map_tunes),
                        (self.only_band, c.only_active_band), (self.only_band_action, c.only_active_band)):
            box.blockSignals(True)
            box.setChecked(on)
            box.blockSignals(False)
        self._refresh_band()
        if first or old is None or old.turn_hotkey != c.turn_hotkey:
            self.hotkey_label.setText(self.hotkey.set_sequence(c.turn_hotkey))
        if self._selected:
            # A heading in the box that came from this spot was worked out from the
            # old home: work it out again rather than leave it there to be turned to.
            self._show(self._selected, refill=self._box_call == self._selected)

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.cfg, self, {name: f.color for name, f in self.feed.feeds.items()},
                                self.lookup_cache)
        # Off while the dialog is open: pressing the current hotkey there records it.
        self.hotkey.clear()
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self.hotkey_label.setText(self.hotkey.set_sequence(self.cfg.turn_hotkey))
        if not accepted:
            return
        old, new = self.cfg, dialog.result_settings()
        settings.save(new)
        pw = dialog.passwords()
        for kind, before, after in (("qrz", old.qrz_user, new.qrz_user), ("hamqth", old.hamqth_user, new.hamqth_user)):
            if before and before != after:
                settings.set_password(kind, before, "")  # the old account's password goes too
        problems = [e for e in (
            settings.set_password("qrz", new.qrz_user, pw["qrz"]) if new.qrz_user else None,
            settings.set_password("hamqth", new.hamqth_user, pw["hamqth"]) if new.hamqth_user else None,
            settings.set_password("vnc", "", pw["vnc"]),
        ) if e]
        if problems:
            QMessageBox.warning(self, "Keychain", "\n".join(problems))
        self.cfg = new
        self._apply_settings(old=old)
        self.feed.forget_lookups()  # a new callbook may find calls the old one didn't
        self._set_feed_colors(dialog.feed_colors())

    def _set_feed_colors(self, colors: dict[str, str]) -> None:
        """The cluster and RBN colours, chosen in Settings; also shown in Spot Sources."""
        for name, color in colors.items():
            f = self.feed.feeds[name]
            if f.color.lower() != color.lower():
                f.color = color
                sources.save_feed(f)
                if self._sources is not None:
                    self._sources.feed_tabs[name].show_color()
        self.feed.apply_settings()

    def _apply_look(self) -> None:
        """Theme, greyline, beam width and spot fading, from the settings."""
        c = self.cfg
        self.map.set_theme(themes.resolve(c.theme))
        self.map.set_spot_colors(c.spot_color, c.selected_color)
        if self._sweep_window is not None:
            self._sweep_window.set_theme(themes.resolve(c.theme))
        self.map.set_greyline(c.greyline, c.greyline_opacity / 100.0)
        self.map.set_beam_width(c.beam_width())
        self.map.set_spot_fade(c.spot_fade_min * 60.0)
        self.greyline_action.blockSignals(True)
        self.greyline_action.setChecked(c.greyline)
        self.greyline_action.blockSignals(False)
        for action in self.theme_actions.actions():
            action.setChecked(action.data() == c.theme)

    def _on_greyline_toggled(self, on: bool) -> None:
        self.cfg.greyline = on
        settings.save(self.cfg)
        self._apply_look()

    def _on_theme_chosen(self, key: str) -> None:
        self.cfg.theme = key
        settings.save(self.cfg)
        self._apply_look()

    def _on_system_scheme(self, *_args: object) -> None:
        if self.cfg.theme == themes.SYSTEM:
            self._apply_look()

    # ── rotator ──
    def _toggle_connect(self) -> None:
        if self.rotator.wanted:  # connected, or still trying: either way, stop
            self.rotator.disconnect_from()
        elif self.cfg.rotator_host:
            self.rotator.connect_to(self.cfg.rotator_host, self.cfg.rotator_port)
        else:
            self._open_settings()
        self._sync_connect_button()

    def _sync_connect_button(self, *_args: object) -> None:
        """Disconnect while connected or still trying to connect; otherwise Connect."""
        text = "Disconnect" if self.rotator.wanted else "Connect"
        self.connect_button.setText(text)
        self.connect_action.setText(text)
        self.connect_button.setToolTip(
            "Disconnecting does not stop a turn in progress: the controller finishes it on its own. "
            "Press Stop first if it must stop." if self.rotator.connected else
            "Stops trying to connect." if self.rotator.wanted else "")

    def _on_rotator_connected(self, on: bool) -> None:
        self._sync_connect_button()
        if not on:
            self.heading_label.setText("---°")
            self.map.set_heading(None)
        self._update_turn_enabled()

    def _on_heading(self, azimuth: int) -> None:
        self.heading_label.setText(f"{azimuth:03d}°")
        self.map.set_heading(azimuth)
        self._show_offset()

    def _show_offset(self) -> None:
        offset, raw = self.rotator.offset, self.rotator.raw_heading
        if not offset:
            self.offset_label.setText("")
            return
        reads = f": the rotator itself reads {raw:03d}°" if raw is not None else ""
        self.offset_label.setText(f"Turn offset {offset:+d}°{reads}.")

    def _on_offset_chosen(self, degrees: int) -> None:
        """The beam sweeps' suggested turn offset, taken in the Beam Sweep window."""
        self.cfg.turn_offset = degrees
        settings.save(self.cfg)
        self.rotator.set_offset(degrees)
        self._show_offset()
        self._note(f"Turn offset set to {degrees:+d}°: every turn from now on adds it. Change it in Settings → "
                   "Turning.")

    def _on_motion(self, text: str) -> None:
        self.motion_label.setText(text)

    def _turn(self) -> None:
        self._turn_to_box("")

    def _turn_to_box(self, how: str) -> bool:
        """Turns to the heading in the box. how: "" (Turn), "by hotkey", "automatically"... Says why not."""
        value = self._box_heading()
        if value is None:
            self._note(f"Nothing turned{' ' + how if how else ''}: no heading in the Turn box.", refused=bool(how))
            return False
        if not self.rotator.connected:
            self._note(f"Nothing turned{' ' + how if how else ''}: the rotator isn't connected.", refused=bool(how))
            return False
        if not self.rotator.turn_to(value):
            self._note(f"Nothing turned: the rotator didn't take the turn to {value}°.", refused=bool(how))
            return False
        entry = self._entries.get(self._box_call or "")
        what = ""
        if entry is not None:
            entry.turned_deg = value
            self._refresh_recent()
            what = f" for {entry.call}, {'long' if entry.long_path else 'short'} path"
        raw = f" (the rotator to {self.rotator.raw(value):03d}°, with the {self.rotator.offset:+d}° turn offset)" \
            if self.rotator.offset else ""
        self._note(f"Turned {how + ' ' if how else ''}to {value:03d}°{what}{raw}.")
        return True

    def _note(self, text: str, refused: bool = False) -> None:
        self.turn_note.setText(("⚠ " if refused else "") + text)
        if refused:
            QApplication.beep()

    def _on_hotkey(self) -> None:
        self._turn_to_box("by hotkey")

    def _on_auto_turn_toggled(self, on: bool) -> None:
        self.cfg.auto_turn = on
        settings.save(self.cfg)
        self._note("Spots clicked in AetherSDR or on the map now turn the rotator as soon as they resolve."
                   if on else "Spots clicked in AetherSDR or on the map wait for Turn.")

    def _on_map_tunes_toggled(self, on: bool) -> None:
        self.cfg.map_tunes = on
        settings.save(self.cfg)
        self._note("Spots clicked on the map now tune AetherSDR's focused slice too." if on else
                   "Spots clicked on the map no longer tune AetherSDR.")

    def _on_only_band_toggled(self, on: bool) -> None:
        self.cfg.only_active_band = on
        settings.save(self.cfg)
        self._refresh_band()

    def _on_map_spot(self, call: str) -> None:
        """A spot already looked up, clicked on the map: a spot click like any other, so with
        auto-turn on it turns. Its saved answer makes the lookup instant, with no network."""
        entry = self._entries.get(call)
        if entry is not None:
            self._tune_to(call, entry.freq_hz)
            self._add_spot(call, entry.freq_hz, clicked=True)

    def _box_heading(self) -> int | None:
        text = self.heading_box.text().strip()
        if not (text.isascii() and text.isdigit()):
            return None
        v = int(text)
        return v if 0 <= v <= 359 else None

    def _set_box(self, value: int | None, source: str, call: str | None = None) -> None:
        self._box_call = call if value is not None else None
        self.heading_box.setText("" if value is None else str(value))
        self.heading_source.setText(source)
        self.map.set_target(value)
        self._update_turn_enabled()

    def _on_heading_typed(self, _text: str) -> None:
        self._box_call = None
        v = self._box_heading()
        self.heading_source.setText("Typed" if v is not None else "")
        self.map.set_target(v)
        self._update_turn_enabled()

    def _on_map_heading(self, azimuth: int) -> None:
        self._set_box(azimuth, f"Picked on the map: {azimuth}°")

    def _update_turn_enabled(self) -> None:
        ok = self.rotator.connected and self._box_heading() is not None
        self.turn_button.setEnabled(ok)
        self.stop_button.setEnabled(self.rotator.connected)
        if hasattr(self, "turn_action"):
            self.turn_action.setEnabled(ok)
            self.stop_action.setEnabled(self.rotator.connected)

    # ── spots ──
    def _on_spot_click(self, click: SpotClick) -> None:
        if click.trx is not None:
            self._click_trx = click.trx
            self._refresh_band()
        self._add_spot(click.call, click.freq_hz, clicked=True)

    def _on_active_slice(self, trx: int, letter: str) -> None:
        self._focused = (trx, letter)
        self._refresh_band()

    def _on_slice_tuned(self, tuned: SliceTuned) -> None:
        self._slice_hz[tuned.trx] = tuned.freq_hz
        self._refresh_band()

    def _on_tci_connected(self, on: bool) -> None:
        """AetherSDR says again where its slices are when it's back; until then, nobody knows."""
        was, self._tci_up = self._tci_up, on
        if was and not on:
            self._slice_hz.clear()
            self._focused = None
            self._refresh_band()

    def _active_slice(self) -> tuple[int, str]:
        """(trx, what to call it) of the slice focused in AetherSDR, or the best guess before 26.7.4."""
        if self._focused is not None:
            return self._focused[0], f"slice {self._focused[1]}"
        if self._click_trx is not None:
            return self._click_trx, "the slice of your last spot click"
        return 0, "slice A"

    def _refresh_band(self) -> None:
        """Limits the map to the active band with "Only the active band's spots" on, and says so when
        that band's spots are turned off in Spot sources, or the band isn't known."""
        on = self.cfg.only_active_band
        hz = self._slice_hz.get(self._active_slice()[0]) if on else None
        band = band_of(hz / 1000) if hz else None
        name = "other frequencies" if band == OTHER_BAND else band or ""
        self.only_band.setText(f"{ONLY_BAND} ({name})" if name else ONLY_BAND)
        self.map.set_only_band(name)
        if band != self.feed.only_band:
            self.feed.set_only_band(band)
            self._refresh_map_spots()
        self.band_note.setText("The active band isn't known until AetherSDR says where it's tuned, over TCI. "
                               "Every band is shown." if on and band is None else "")
        f = self.feed.filter
        if band is not None and band in f.hidden_bands:
            why = f"{name[0].upper() + name[1:]} {'are' if band == OTHER_BAND else 'is'} turned off in Spot " \
                  "sources, so no cluster or RBN spots show."
            fix = f"tick <b>{band}</b>."
        elif band is not None and not (f.show_cluster or f.show_rbn):
            why = "Cluster and RBN spots are both turned off in Spot sources, so none show."
            fix = "tick <b>Cluster spots</b> or <b>RBN spots</b>."
        else:
            self.band_warning.hide()
            return
        self.band_warning.setText(f"⚠ {why} To show them, open "
                                  f'<a href="map" style="color: #ffd27a">Spot sources → Map</a> and {fix}')
        self.band_warning.show()

    def _open_band(self, _link: str) -> None:
        """The warning's link: Spot sources at its Map tab, with the active band's box picked out."""
        self._open_sources(MAP_TAB)
        if self.feed.only_band in self.feed.filter.hidden_bands:
            self._sources.map_tab.point_out(self.feed.only_band)

    def _on_map_mark(self, call: str, freq_hz: int) -> None:
        """A cluster or RBN mark clicked on the map: tune AetherSDR to it, then as a spot click."""
        self._tune_to(call, freq_hz)
        self._add_spot(call, freq_hz, clicked=True)

    def _tune_to(self, call: str, freq_hz: int | None) -> None:
        """Tune AetherSDR's focused slice to a spot clicked on the map, with "Map clicks tune AetherSDR" on."""
        if not self.cfg.map_tunes or not freq_hz:
            return
        trx, which = self._active_slice()
        if self.tci.tune(trx, freq_hz):
            self._note(f"Tuned {which} to {freq_hz / 1e6:.3f} MHz for {call}.")
        else:
            self._note(f"AetherSDR wasn't tuned to {call}: TCI isn't connected.")

    def _manual_lookup(self) -> None:
        call = self.lookup_edit.text().strip().upper()
        if not call:
            return
        self._add_spot(call, None)
        self.lookup_edit.clear()

    def _add_spot(self, call: str, freq_hz: int | None, clicked: bool = False) -> None:
        for other in self._entries.values():
            other.auto_pending = False  # only the latest click may turn by itself
        entry = SpotEntry(call, freq_hz, time.time(), clicked=clicked, auto_pending=clicked)
        self._entries[call] = entry
        if call in self._order:
            self._order.remove(call)
        self._order.insert(0, call)
        del self._order[MAX_RECENT:]
        self._entries = {c: self._entries[c] for c in self._order}
        if not is_callsign(call):
            entry.result = LookupResult(call, None, (f"“{call}” is not a callsign.",))
            entry.auto_pending = False
        else:
            entry.result = None
            seq = self.runner.submit(call)
            self._seq_call[seq] = call
        self._refresh_recent()
        self._select(call)

    def _on_lookup(self, seq: int, result: LookupResult) -> None:
        call = self._seq_call.pop(seq, None)
        entry = self._entries.get(call or "")
        if entry is None:
            return  # dropped from the history meanwhile
        if any(c == call for c in self._seq_call.values()):
            return  # a newer lookup of the same call is still running
        entry.result = result
        self._refresh_recent()
        self._refresh_map_spots()
        auto, entry.auto_pending = entry.auto_pending, False
        if call == self._selected:
            self._show(call)
            if auto and self._sweeps_clicks():
                self._sweep_click(entry)
            elif auto and self.auto_turn.isChecked():
                self._auto_turn(entry)

    def _sweeps_clicks(self) -> bool:
        """The Beam Sweep window's "Sweep each clicked spot", saved, so it holds with the window closed."""
        if self._sweep_window is not None:
            return self._sweep_window.sweeps_clicks
        value = settings.store().value("sweep/on_click", False)
        return value is True or str(value).lower() in ("true", "1")

    def _sweep_click(self, entry: SpotEntry) -> None:
        """A clicked spot with a heading: turn to it, then sweep around it. Without one, nothing moves."""
        heading = self._box_heading() if self._box_call == entry.call else None
        if heading is None:
            self._note(f"Not swept: no heading for {entry.call} (see the warning below).")
            return
        self._open_sweep(activate=False)
        assert self._sweep_window is not None
        why = self._sweep_window.sweep_reported(heading, entry.call)
        if why is None:
            self._note(f"Sweeping around {heading:03d}° for {entry.call}: to the reported heading first, "
                       "then either side of it.")
        else:
            self._note(f"Not swept for {entry.call}: {why}", refused=True)

    def _on_sweep_finished(self, _text: str) -> None:
        """A finished sweep's result in a line here too: a click's sweep leaves the focus in AetherSDR."""
        c, plan = self.sweeper.change, self.sweeper.plan
        if c is None or plan is None:
            return
        name = f" for {plan.reference_name}" if plan.turns_first and plan.reference_name else ""
        off = self.sweeper.turn_offset
        with_offset = f" Headings include the {off:+d}° turn offset." if off else ""
        if c.same:
            self._note(f"Beam sweep{name}: {c.start:03d}°, where it started, is the best.{with_offset}")
            return
        way = "clockwise" if c.offset_deg > 0 else "anticlockwise"
        self._note(f"Beam sweep{name}: {c.gain_db:+.1f} dB at {c.best:03d}°, {abs(c.offset_deg):.0f}° {way} "
                   f"of {c.start:03d}° where it started. Turn to Best is in the Beam Sweep window.{with_offset}")

    def _auto_turn(self, entry: SpotEntry) -> None:
        """Turns to a clicked spot that resolved; otherwise the warning above already says why not."""
        if self.sweeper.running:
            self._note(f"Not turned automatically to {entry.call}: a beam sweep is running.")
            return
        if self._box_call != entry.call or self._box_heading() is None:
            self._note(f"Not turned automatically: no heading for {entry.call} (see the warning below).")
            return
        self._turn_to_box("automatically")

    def _recent_cells(self, e: SpotEntry) -> list[str]:
        heading = self._entry_heading(e)
        if e.pending:
            mark = "…"
        elif heading is None:
            mark = "⚠ none"
        else:
            mark = f"{heading:03d}°{' long' if e.long_path else ''}"
        station = e.result.station if e.result else None
        return [
            time.strftime("%H:%M", time.localtime(e.when)),
            e.call,
            mark,
            f"✓ {e.turned_deg:03d}°" if e.turned_deg is not None else "",
            _mhz_text(e.freq_hz),
            station.name if station else "",
            station.place if station else "",
        ]

    def recent_row(self, row: int) -> list[str]:
        """The texts of one history row, left to right (RECENT_COLUMNS)."""
        return [self.recent.item(row, c).text() for c in range(self.recent.columnCount())]

    def _refresh_recent(self) -> None:
        self.recent.blockSignals(True)
        self.recent.setRowCount(len(self._order))
        for row, call in enumerate(self._order):
            e = self._entries[call]
            cells = self._recent_cells(e)
            tip = "  ·  ".join(t for t in cells if t)
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, call)
                item.setToolTip(tip + "\nClick to show again; double-click to turn to it.")
                if col == 1:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.recent.setItem(row, col, item)
        row = self._order.index(self._selected) if self._selected in self._order else -1
        if row >= 0:
            self.recent.setCurrentCell(row, 1)
        else:
            self.recent.clearSelection()
        self.recent.blockSignals(False)

    def _on_recent_cell(self, row: int, _col: int, prev_row: int, _prev_col: int) -> None:
        if 0 <= row < len(self._order) and row != prev_row:
            self._select(self._order[row])

    def _on_recent_double(self, row: int) -> None:
        if not 0 <= row < len(self._order):
            return
        call = self._order[row]
        if call != self._selected:
            self._select(call)
        if self._box_call != call:
            self._note(f"Nothing turned: no heading for {call}.", refused=True)
            return
        self._turn_to_box("from the history")

    def _entry_heading(self, entry: SpotEntry) -> int | None:
        path = self._path(entry)
        if path is None:
            return None
        return path.long_heading if entry.long_path else path.short_heading

    def _refresh_map_spots(self) -> None:
        marks = [SpotMark(c, e.result.location.lat, e.result.location.lon, e.when)
                 for c, e in self._entries.items() if e.result and e.result.location and self._on_shown_band(e)]
        self.map.set_spots(marks)

    def _on_shown_band(self, entry: SpotEntry) -> bool:
        """Whether a looked-up spot belongs on the map: all do, unless it shows only the active band's.
        The selected one always does: the Turn box's heading is its."""
        band = self.feed.only_band
        return band is None or entry.call == self._selected or \
            (entry.freq_hz is not None and band_of(entry.freq_hz / 1000) == band)

    def _select(self, call: str) -> None:
        if call not in self._entries:
            return
        self._selected = call
        long_path = self._entries[call].long_path
        for radio, on in ((self.short_radio, not long_path), (self.long_radio, long_path)):
            radio.blockSignals(True)
            radio.setChecked(on)
            radio.blockSignals(False)
        self._refresh_recent()
        self._refresh_map_spots()
        self._show(call)

    def _path(self, entry: SpotEntry) -> geo.Path | None:
        home = self.map.home()
        if home is None or entry.result is None or entry.result.location is None:
            return None
        loc = entry.result.location
        return geo.path_between(home[0], home[1], loc.lat, loc.lon)

    def _show(self, call: str, refill: bool = True) -> None:
        entry = self._entries[call]
        self.spot_title.setText(f"<b>{html.escape(call)}</b>&nbsp;&nbsp;·&nbsp;&nbsp;"
                                f"{html.escape(_freq_text(entry.freq_hz))}")
        self.station_label.setText(self._station_text(entry))
        self.warning.hide()
        self.basis_label.setText("")
        for radio in (self.short_radio, self.long_radio):
            radio.setEnabled(False)
        self.short_radio.setText("Short path")
        self.long_radio.setText("Long path")
        self.map.set_selected(None)

        if entry.pending:
            self.basis_label.setText(f"Looking up {call}…")
            if refill:
                self._set_box(None, "")
            return
        result = entry.result
        assert result is not None
        if result.location is None:
            self._no_heading(call, result.warnings, result)
            return
        path = self._path(entry)
        if path is None:
            self._no_heading(call, ("Your location isn't set: add a grid square or coordinates "
                                    "in Settings.",), result)
            return
        loc = result.location
        d = self.cfg.format_distance
        self.short_radio.setText(f"Short path  {path.short_heading:03d}°  ·  {d(path.short_km)}")
        self.long_radio.setText(f"Long path  {path.long_heading:03d}°  ·  {d(path.long_km)}")
        for radio in (self.short_radio, self.long_radio):
            radio.setEnabled(True)
        lines = [f"Location: {loc.source}, {loc.basis}"]
        lines += [f"Note: {w}" for w in result.warnings]
        self.basis_label.setText("\n".join(lines))
        long_path = self.long_radio.isChecked()
        self.map.set_selected(call, long_path)
        if refill:
            self._fill_from_path(call, path, long_path)

    @staticmethod
    def _station_text(entry: SpotEntry) -> str:
        """Rich text: the name and place in bold; what's missing, and whose record, in grey."""
        if entry.pending:
            return ""
        station = entry.result.station if entry.result else None
        if station is None:
            return _grey("No callbook record.")
        lines = [f"<b>{html.escape(station.name)}</b>" if station.name else _grey("No name listed"),
                 f"<b>{html.escape(station.place)}</b>" if station.place else _grey("No address listed")]
        if station.call and station.call != entry.call:
            lines.append(_grey(f"(from {station.call}'s {station.source} record)"))
        return "<br>".join(lines)

    def _no_heading(self, call: str, reasons: tuple[str, ...], result: LookupResult | None) -> None:
        text = f"No heading for {call}, so the rotator will not turn."
        if reasons:
            text += "\n• " + "\n• ".join(reasons)
        home = self.map.home()
        if result is not None and result.coarse is not None and home is not None:
            c = result.coarse
            approx = geo.path_between(home[0], home[1], c.lat, c.lon)
            text += (f"\n{c.source}'s {c.basis} would give about {approx.short_heading:03d}°. "
                     "Not used; type it in if you want it.")
        self.warning.setText(text)
        self.warning.show()
        self._set_box(None, "")

    def _fill_from_path(self, call: str, path: geo.Path, long_path: bool) -> None:
        value = path.long_heading if long_path else path.short_heading
        self._set_box(value, f"From {call}, {'long' if long_path else 'short'} path", call)

    def _on_path_choice(self) -> None:
        if not self._selected:
            return
        entry = self._entries[self._selected]
        path = self._path(entry)
        if path is None:
            return
        long_path = self.long_radio.isChecked()
        entry.long_path = long_path
        self.map.set_selected(self._selected, long_path)
        self._fill_from_path(self._selected, path, long_path)
        self._refresh_recent()

    # ── map ──
    def _on_radius(self, km: float) -> None:
        self.radius.blockSignals(True)
        self.radius.setValue(self.cfg.to_unit(km))
        self.radius.blockSignals(False)
        level = self.map.level()
        exact = abs(km / self.cfg.levels_km[level] - 1) < 0.02
        for i, b in enumerate(self.level_buttons.buttons()):
            b.setChecked(exact and i == level)
        if not exact:
            # Leave no level checked when the radius sits between levels.
            self.level_buttons.setExclusive(False)
            for b in self.level_buttons.buttons():
                b.setChecked(False)
            self.level_buttons.setExclusive(True)

    def _map_view(self) -> tuple[tuple[float, float] | None, float]:
        home = self.map.home()
        return (home[:2] if home else None), self.map.radius_km()

    # ── spot sources ──
    def _refresh_lights(self, *_args: object) -> None:
        """Cluster and RBN: green while their spots come in, amber while connecting or quiet, red when off."""
        for kind, button in self.lights.items():
            light = self.feed.light(kind)
            text = f"{kind}: {light.text}"
            tip = f"{light.tip}\nClick for Spot sources → {kind}."
            if button.text() != text or button.toolTip() != tip or button.property("state") != light.state:
                button.setText(text)
                button.setToolTip(tip)
                button.setIcon(self._light_icons[light.state])
                button.setProperty("state", light.state)

    def _open_sources(self, tab: str | None = None) -> None:
        """tab: CLUSTER, RBN or MAP_TAB to show that tab; None leaves it as it was."""
        from .spotsources import SpotSourcesWindow

        if self._sources is None:
            self._sources = SpotSourcesWindow(self.feed, self)
        if tab is not None:
            self._sources.tabs.setCurrentWidget(
                self._sources.map_tab if tab == MAP_TAB else self._sources.feed_tabs[tab])
        self._sources.show()
        self._sources.raise_()
        self._sources.activateWindow()

    # ── VNC ──
    def _open_vnc(self) -> None:
        password = settings.get_password("vnc")
        if not self.cfg.rotator_host or not password:
            QMessageBox.information(
                self, "ARCO screen",
                "To see the ARCO's screen, first:\n\n"
                "1. On the ARCO, open the LAN menu and tick VNC. Note its password (the default "
                "is ARCO).\n"
                "2. Changing a LAN setting switches the LAN off: tick LAN ENABLED again before "
                "leaving the menu.\n"
                "3. In Settings → Rotator here, choose microHAM ARCO, enter its address and the "
                "same VNC password.")
            return
        from .vnc import VncWindow

        if self._vnc is not None:  # already open: bring it forward
            self._vnc.showNormal()
            self._vnc.raise_()
            self._vnc.activateWindow()
            return
        window = VncWindow(self.cfg.rotator_host, self.cfg.vnc_port, password)
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.destroyed.connect(self._on_vnc_closed)
        self._vnc = window
        window.show()
        window.start()

    def _on_vnc_closed(self, *_args: object) -> None:
        self._vnc = None

    def _sweep_reported(self) -> tuple[int, str | None] | None:
        """The Turn box's heading and its spot's callsign, for a sweep around the reported heading."""
        value = self._box_heading()
        return None if value is None else (value, self._box_call)

    def _open_sweep(self, activate: bool = True) -> None:
        """activate: bring it to the front with the focus; a click's sweep only shows it, so the
        focus stays in AetherSDR."""
        if self._sweep_window is None:
            self._sweep_window = SweepWindow(self.sweeper, self.rotator, self, self._sweep_reported)
            self._sweep_window.offsetChosen.connect(self._on_offset_chosen)
            self._sweep_window.set_theme(themes.resolve(self.cfg.theme))
        self._sweep_window.show()
        if activate:
            self._sweep_window.raise_()
            self._sweep_window.activateWindow()

    # ── shutdown ──
    def closeEvent(self, event) -> None:
        settings.store().setValue("window/geometry", self.saveGeometry())
        self.hotkey.clear()
        if self._vnc is not None:
            self._vnc.close()
        if self._sources is not None:
            self._sources.close()
        self.feed.shutdown()
        self.tci.stop()
        self.runner.shutdown()
        self.rotator.disconnect_from()
        super().closeEvent(event)


def _parse_args(argv: list[str] | None) -> None:
    """--help and --version, and an error for anything else: a mistyped option must
    not open the app, which connects to the rotator as it starts."""
    parser = argparse.ArgumentParser(
        prog="spotator",
        description="Click a spot in AetherSDR, see where it is, and turn your antenna to it. "
                    "With no options, opens Spotator's window; everything is set up in Settings there.",
        epilog=f"Set-up guide: {REPO_URL}")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _parse_args(argv)
    macos.set_app_name(APP_NAME)  # the menu bar's app menu, instead of "Python"
    app = QApplication(sys.argv)
    macos.install_menu_wording(app)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(settings.STORE_NAME)  # also names the cache folder
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    window = MainWindow()
    window.show()
    QTimer.singleShot(0, window.raise_)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
