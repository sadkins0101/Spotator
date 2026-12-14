# SPDX-License-Identifier: GPL-3.0-or-later
"""The Beam Sweep window: choose a slice and a sweep, watch the polar plot fill in, turn to the best heading."""

from __future__ import annotations

import html
import math
import time

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import settings, sweep, themes
from .rotator_link import RotatorLink
from .sweeper import Sweeper

RANGE_DB = 30.0
"""The plot's depth below the strongest reading."""
HINT = ("A steady carrier, such as a beacon or a broadcast station, gives the clearest result; for a station "
        "that comes and goes, tick Deep sweep. Leave the slice alone while the sweep runs. A strong signal off "
        "the back shows up as a second lobe. Stop or Esc stops the rotator. While a sweep runs, spot clicks "
        "don't turn it, unless each clicked spot is swept: then the latest click's sweep takes over.")
DEEP_TIP = ("Deep sweep: for a signal that comes and goes, such as CW or a contest station listening between calls, "
            "where one pass can cross the best heading in a gap and miss it.\n\n"
            "It sweeps a narrow window around the middle first, then wider ones out to the full sector "
            "(±15°, ±30° then ±45° for ±45°), each both ways, so the headings near the middle are crossed "
            "most often. At the reported heading it reads for 4 s instead of 2. Each heading's level is "
            "taken from its readings while the signal was there: those more than "
            f"{sweep.GATE_DB:.0f} dB below its strongest are left out.\n\n"
            "It takes about twice as long. It applies to sector sweeps, and to each clicked spot's sweep; "
            "a full circle is swept the ordinary way.")


NO_METER = "No S-meter readings yet"
HISTORY_KEY = "sweep/history"
"""Finished sweeps around a spot's reported heading, for the offset (sweep.Record, as JSON)."""
NOTE_STYLE = "QLabel { color: #9aa4b2; }"


def load_history() -> list[sweep.Record]:
    return sweep.records_from_json(settings.store().value(HISTORY_KEY, ""))


def save_history(records: list[sweep.Record]) -> None:
    settings.store().setValue(HISTORY_KEY, sweep.records_to_json(records))


def _point(cx: float, cy: float, heading: float, r: float) -> QPointF:
    a = math.radians(heading)
    return QPointF(cx + r * math.sin(a), cy - r * math.cos(a))


class WrappedLabel(QLabel):
    """A word-wrapped label that asks for the height its text needs at its width, so a
    small window can't squeeze it over the plot."""

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if self.text() and self.width() > 0:
            hint.setHeight(max(hint.height(), self.heightForWidth(self.width())))
        return hint

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.updateGeometry()


class PolarPlot(QWidget):
    """Signal against heading: clockwise, anticlockwise and their average, with the best heading."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._theme = themes.DARK
        self._result: sweep.Result | None = None
        self._span: tuple[int, int] | None = None
        self._heading: int | None = None
        self._offset = 0

    def set_theme(self, theme: themes.MapTheme) -> None:
        self._theme = theme
        self.update()

    def set_offset(self, degrees: int) -> None:
        """The turn offset in use: shown in the corner, since every heading here has it."""
        self._offset = degrees
        self.setToolTip(f"Every heading here is where the beam points, with the {degrees:+d}° turn offset: the "
                        f"rotator itself is at the heading {degrees:+d}°." if degrees else "")
        self.update()

    def set_data(self, result: sweep.Result | None, span: tuple[int, int] | None) -> None:
        self._result, self._span = result, span
        self.update()

    def set_heading(self, heading: int | None) -> None:
        self._heading = heading
        self.update()

    def paintEvent(self, _event) -> None:
        t = self._theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), t.color("bg"))
        fm = p.fontMetrics()
        pad = fm.height() * 1.6
        legend_h = fm.height() * 1.4
        size = min(self.width(), self.height() - legend_h) - 2 * pad
        if size <= 20:
            return
        r_max = size / 2
        cx, cy = self.width() / 2, pad + r_max

        if self._span is not None:  # the swept sector
            lo, hi = self._span
            shade = QColor(t.ring)
            shade.setAlpha(90)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shade)
            box = QRectF(cx - r_max, cy - r_max, 2 * r_max, 2 * r_max)
            p.drawPie(box, int((90 - lo) * 16), int(-sweep.cw_delta(lo, hi) * 16))

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(t.color("ring"), 1))
        for i in range(1, 4):
            r = r_max * i / 3
            p.drawEllipse(QPointF(cx, cy), r, r)
        for h in range(0, 360, 30):
            p.drawLine(QPointF(cx, cy), _point(cx, cy, h, r_max))
        p.setPen(t.color("compass"))
        names = {0: "N", 90: "E", 180: "S", 270: "W"}
        for h in range(0, 360, 30):
            text = names.get(h, str(h))
            pt = _point(cx, cy, h, r_max + fm.height() * 0.8)
            w = fm.horizontalAdvance(text)
            p.drawText(QPointF(pt.x() - w / 2, pt.y() + fm.ascent() / 2 - 1), text)
        for i, db in enumerate(("0", "-10", "-20")):
            r = r_max * (3 - i) / 3
            p.drawText(QPointF(cx + 3, cy - r + fm.ascent()), f"{db} dB")

        res = self._result
        if res is None or not res.average:
            p.setPen(t.color("compass"))
            text = "No readings yet" if res is None else "No readings placed yet"
            p.drawText(QRectF(0, cy + r_max / 3, self.width(), fm.height() * 2),
                       Qt.AlignmentFlag.AlignHCenter, text)
        else:
            top = max(max(b.values()) for b in (res.cw, res.acw, res.average) if b)

            def radius(v: float) -> float:
                return r_max * max(0.0, (v - top + RANGE_DB) / RANGE_DB)

            for bins, color, width in ((res.cw, t.coast, 1.4), (res.acw, t.place, 1.4),
                                       (res.average, t.selected, 2.6)):
                if bins:
                    p.setPen(QPen(QColor(color), width))
                    p.drawPath(self._curve(bins, cx, cy, radius))
            if res.best is not None:
                pen = QPen(t.color("selected"), 1.5, Qt.PenStyle.DashLine)
                p.setPen(pen)
                end = _point(cx, cy, res.best, r_max)
                p.drawLine(QPointF(cx, cy), end)
                bold = QFont(p.font())
                bold.setBold(True)
                p.setFont(bold)
                label = f"{res.best:03d}°"
                lp = _point(cx, cy, res.best, r_max * 0.55)
                p.drawText(QPointF(lp.x() + 4, lp.y() - 4), label)
                p.setFont(self.font())

        if self._heading is not None:
            p.setPen(QPen(t.color("heading"), 2.5))
            p.drawLine(QPointF(cx, cy), _point(cx, cy, self._heading, r_max * 0.9))

        if self._offset:
            bold = QFont(p.font())
            bold.setBold(True)
            p.setFont(bold)
            p.setPen(t.color("heading"))
            p.drawText(QPointF(pad / 2, fm.ascent() + 4), f"Turn offset {self._offset:+d}°")
            p.setFont(self.font())

        x = pad / 2
        y = self.height() - fm.descent() - 4
        for text, color in (("clockwise", t.coast), ("anticlockwise", t.place),
                            ("average", t.selected), ("rotator", t.heading)):
            p.setPen(QPen(QColor(color), 2.5))
            p.drawLine(QPointF(x, y - fm.ascent() / 2 + 1), QPointF(x + 16, y - fm.ascent() / 2 + 1))
            p.setPen(t.color("compass"))
            p.drawText(QPointF(x + 20, y), text)
            x += 20 + fm.horizontalAdvance(text) + 14
        p.end()

    @staticmethod
    def _curve(bins: dict[int, float], cx: float, cy: float, radius) -> QPainterPath:
        """Bins joined in heading order; a missing bin breaks the line."""
        step = sweep.BIN_DEG
        path = QPainterPath()
        keys = sorted(bins)
        full = len(keys) == 360 // step
        start = 0
        if not full:  # begin after a gap, so a run across north stays joined
            for i, k in enumerate(keys):
                if (k - step) % 360 not in bins:
                    start = i
                    break
        order = keys[start:] + keys[:start]
        prev = None
        for k in order:
            pt = _point(cx, cy, k, radius(bins[k]))
            if prev is not None and (k - prev) % 360 == step:
                path.lineTo(pt)
            else:
                path.moveTo(pt)
            prev = k
        if full:
            path.closeSubpath()
        return path


AROUND_REPORTED, AROUND_ANTENNA = "reported", "antenna"


class SweepWindow(QDialog):
    offsetChosen = Signal(int)
    """The user took the suggested turn offset ("Use …° in Spotator")."""

    REFRESH_MS = 250

    def __init__(self, sweeper: Sweeper, link: RotatorLink, parent: QWidget | None = None,
                 reported: Callable[[], tuple[int, str | None] | None] | None = None) -> None:
        """reported() gives the heading in the main window's Turn box and its callsign, if any."""
        super().__init__(parent)
        self.setWindowTitle("Beam Sweep")
        self.setModal(False)
        self.sweeper, self.link = sweeper, link
        self._reported = reported or (lambda: None)
        self.advice: sweep.OffsetAdvice | None = None
        """What the sweeps so far say about the turn offset, as last shown."""
        self._picked = False
        store = settings.store()

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Signal"))
        self.slice_box = QComboBox()
        self.slice_box.setMinimumContentsLength(26)
        self.slice_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.slice_box.activated.connect(self._on_slice_picked)
        row.addWidget(self.slice_box, 1)
        self.level = QLabel("")
        self.level.setMinimumWidth(80)
        row.addWidget(self.level)
        layout.addLayout(row)

        row = QHBoxLayout()
        self.sector_radio = QRadioButton("Sector ±")
        self.width_spin = QSpinBox()
        self.width_spin.setRange(sweep.SECTOR_MIN, sweep.SECTOR_MAX)
        self.width_spin.setSuffix("°")
        self.width_spin.setValue(_int(store.value("sweep/half_width", sweep.SECTOR_DEFAULT), sweep.SECTOR_DEFAULT))
        self.circle_radio = QRadioButton("Full circle")
        group = QButtonGroup(self)
        group.addButton(self.sector_radio)
        group.addButton(self.circle_radio)
        (self.circle_radio if store.value("sweep/mode", "sector") == "circle" else self.sector_radio).setChecked(True)
        self.around_box = QComboBox()
        self.around_box.addItem("reported", AROUND_REPORTED)
        self.around_box.addItem("the antenna", AROUND_ANTENNA)
        self.around_box.setToolTip("The reported heading is the one in the Turn box: a spot's great-circle "
                                   "heading from the callbook. Sweeping around it shows whether your "
                                   "installation does better a little to one side.")
        around = store.value("sweep/around", AROUND_REPORTED)
        self.around_box.setCurrentIndex(max(0, self.around_box.findData(around)))
        row.addWidget(self.sector_radio)
        row.addWidget(self.width_spin)
        row.addWidget(QLabel("around"))
        row.addWidget(self.around_box, 1)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.circle_radio)
        row.addSpacing(12)
        self.deep_box = QCheckBox("Deep sweep")
        self.deep_box.setToolTip(DEEP_TIP)
        self.deep_box.setChecked(_flag(store.value("sweep/deep", False)))
        row.addWidget(self.deep_box)
        row.addSpacing(12)
        self.on_click_box = QCheckBox("Sweep each clicked spot")
        self.on_click_box.setChecked(_flag(store.value("sweep/on_click", False)))
        row.addWidget(self.on_click_box)
        row.addStretch(1)
        layout.addLayout(row)
        self.preview = WrappedLabel("")
        self.preview.setStyleSheet(NOTE_STYLE)
        layout.addWidget(self.preview)

        self.plot = PolarPlot()
        layout.addWidget(self.plot, 1)

        self.summary = WrappedLabel()
        """A finished sweep's result: the change in dB from where it started."""
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.hide()
        layout.addWidget(self.summary)
        self.status = WrappedLabel()
        layout.addWidget(self.status)
        self.history_note = WrappedLabel()
        """Best against reported over the sweeps so far, and the offset that suggests."""
        self.history_note.setTextFormat(Qt.TextFormat.RichText)
        self.history_note.setStyleSheet(NOTE_STYLE)
        self.history_note.linkActivated.connect(self._on_link)
        self.history_note.hide()
        layout.addWidget(self.history_note)

        row = QHBoxLayout()
        self.start_button = QPushButton("Start Sweep")
        self.start_button.setToolTip(HINT)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Stop the rotator (Esc)")
        self.best_button = QPushButton("Turn to Best")
        close = QPushButton("Close")
        for b in (self.start_button, self.stop_button, self.best_button):
            b.setAutoDefault(False)
            row.addWidget(b)
        row.addStretch(1)
        close.setAutoDefault(False)
        row.addWidget(close)
        layout.addLayout(row)

        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(lambda: self.stop("Stop pressed"))
        self.best_button.clicked.connect(self.turn_to_best)
        close.clicked.connect(self.close)
        self.width_spin.valueChanged.connect(self._remember)
        self.sector_radio.toggled.connect(self._remember)
        self.around_box.activated.connect(self._remember)
        self.on_click_box.toggled.connect(self._remember)
        self.deep_box.toggled.connect(self._remember)
        sweeper.statusChanged.connect(self._say)
        sweeper.runningChanged.connect(lambda _on: self._refresh())
        sweeper.runningChanged.connect(lambda on: self._show_result() if on else None)
        sweeper.finished.connect(self._on_finished)
        link.headingChanged.connect(self.plot.set_heading)
        link.offsetChanged.connect(self._on_offset)
        self.plot.set_offset(link.offset)
        link.connectedChanged.connect(lambda _on: self._refresh())
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(self.REFRESH_MS)
        self.resize(600, 820)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.plot.set_heading(self.link.heading)
        QTimer.singleShot(0, self._refresh)

    # ── actions ──
    def plan(self) -> sweep.Plan | None:
        heading = self.link.heading
        if heading is None:
            return None
        reported = self._reported()
        ref, name = (reported[0], reported[1] or "") if reported is not None else (None, "")
        candidates = self.sweeper.candidates(heading)
        if self.circle_radio.isChecked():
            return sweep.plan_full_circle(heading, candidates=candidates, reference=ref, reference_name=name,
                                          stop=self.sweeper.stop)
        around_reported = ref is not None and self._around() == AROUND_REPORTED
        return sweep.plan_sector(heading, self.width_spin.value(), centre=ref if around_reported else None,
                                 candidates=candidates, reference=ref, reference_name=name,
                                 turn_first=around_reported, deep=self.deep, stop=self.sweeper.stop)

    @property
    def sweeps_clicks(self) -> bool:
        return self.on_click_box.isChecked()

    @property
    def deep(self) -> bool:
        return self.deep_box.isChecked()

    def sweep_reported(self, heading: int, name: str) -> str | None:
        """A spot click's sweep: turn to its reported heading, read the signal there, then sweep
        ±N° around it. A running sweep gives way (the latest click wins). Says why not, or None."""
        self._fill_slices(self.sweeper.meters, self.sweeper.clock())
        trx = self.chosen_trx()
        why = self.sweeper.why_not(trx, running_ok=True)
        antenna = self.link.heading
        if why is None and antenna is None:
            why = "Waiting for the rotator's heading."
        if why is not None:
            return why
        assert trx is not None and antenna is not None
        plan = sweep.plan_sector(antenna, self.width_spin.value(), centre=heading,
                                 candidates=self.sweeper.candidates(antenna), reference=heading,
                                 reference_name=name, turn_first=True, deep=self.deep, stop=self.sweeper.stop)
        self.sweeper.take_over(f"a newer spot click, {name or f'{heading:03d}°'}, takes over")
        self.sweeper.start(plan, trx)
        self._refresh()
        return None

    def _around(self) -> str:
        return self.around_box.currentData() or AROUND_REPORTED

    def chosen_trx(self) -> int | None:
        data = self.slice_box.currentData()
        return data if isinstance(data, int) else None

    def start(self) -> None:
        if not self.sweeper.running:
            self._fill_slices(self.sweeper.meters, self.sweeper.clock())
        trx = self.chosen_trx()
        why = self.sweeper.why_not(trx)
        plan = self.plan()
        if why is None and plan is None:
            why = "Waiting for the rotator's heading."
        if why is not None:
            self._say(why)
            return
        assert plan is not None and trx is not None
        self.sweeper.start(plan, trx)
        self._refresh()

    def stop(self, reason: str) -> None:
        if self.sweeper.running:
            self.sweeper.abort(reason)
        else:
            self.link.stop()

    def turn_to_best(self) -> None:
        res = self.sweeper.result
        if res is None or res.best is None or self.sweeper.running:
            return
        if self.link.turn_to(res.best):
            self._say(f"Turning to the best heading, {res.best:03d}°.")
        else:
            self._say("The rotator isn't connected.")

    def set_theme(self, theme: themes.MapTheme) -> None:
        self.plot.set_theme(theme)

    def _say(self, text: str) -> None:
        """The status line: hidden when there's nothing to say, so the plot gets the room."""
        self.status.setText(text)
        self.status.setVisible(bool(text))

    # ── the result ──
    def _on_finished(self, _text: str) -> None:
        self._record()
        self._show_result()

    def _record(self) -> None:
        """A finished sweep around a spot's reported heading goes into the history for the offset,
        when its best heading is inside the sector."""
        plan, res = self.sweeper.plan, self.sweeper.result
        if (self.sweeper.change is None or plan is None or res is None or res.best is None or res.at_edge
                or plan.reference is None or not plan.reference_name):
            return
        c = sweep.change_from(res, plan.reference, self.sweeper.reference_dbm if plan.turns_first else None,
                              gate_db=plan.gate_db)
        if c is None:
            return
        records = load_history()
        records.append(sweep.Record(time.time(), plan.reference_name, plan.reference % 360, res.best,
                                    c.gain_db, plan.deep, self.sweeper.turn_offset))
        save_history(records)

    def _show_result(self) -> None:
        """The change from the starting heading, big, with one line under it and the turn offset's below
        that; the full text in their tooltips. Nothing while a sweep runs, or after one that didn't finish."""
        c, plan, res = self.sweeper.change, self.sweeper.plan, self.sweeper.result
        if c is None or plan is None or res is None or self.sweeper.running:
            for label in (self.summary, self.history_note):
                label.hide()
            self.status.setToolTip("")
            self.status.setVisible(bool(self.status.text()))
            return
        name = plan.reference_name if plan.turns_first else None
        what = (" (reported" + (f" for {name}" if name else "") + ")") if plan.turns_first else " (the antenna's)"
        headline, detail = sweep.describe_change(c, what)
        where = (f" (reported, {name})" if name else " (reported)") if plan.turns_first else " (antenna)"
        parts = [f"{c.best_dbm:.0f} dBm, at the starting heading{where}" if c.same else
                 f"vs {c.start_dbm:.0f} dBm at {c.start:03d}°{where}"]
        if c.as_good and not c.same:
            parts.append("within the scatter")
        if res.width_deg is not None:
            parts.append(f"beamwidth {res.width_deg:.0f}°")
        if off := self.sweeper.turn_offset:
            best = c.start if c.same else c.best  # the one the headline names
            parts.append(f"rotator at {(best + off) % 360:03d}°")
            detail += (f" With the {off:+d}° turn offset in use, the rotator itself was at {(best + off) % 360:03d}° "
                       f"for {best:03d}°.")
        size = self.font().pointSizeF() * 1.5
        self.summary.setText(f'<span style="font-size:{size:.0f}pt; font-weight:700">{html.escape(headline, quote=False)}'
                             f"</span><br>{html.escape(' · '.join(parts), quote=False)}")
        self.summary.setToolTip(f"{detail}\n\n{self.sweeper.status}")
        self.summary.show()
        # The status line said it all in full: keep only what the result must be read with.
        self.status.setToolTip(self.sweeper.status)
        self._say(" ".join(self.sweeper.warnings))
        self._show_history()

    def _show_history(self) -> None:
        self.advice = sweep.offset_advice(load_history(), self.link.offset)
        if self.advice is None:
            self.history_note.hide()
            return
        links = []
        if self.advice.suggest is not None:
            fix = self.advice.suggest
            label = f"Use {fix:+d}°" if fix else "Take it off"
            links.append(f'<a href="use">{label}</a>')
        links.append('<a href="forget">Forget sweeps</a>')
        self.history_note.setText(f"{html.escape(self.advice.short, quote=False)} " + " · ".join(links))
        self.history_note.setToolTip(f"{self.advice.text}\n\n{self.advice.detail}")
        self.history_note.show()

    def _on_offset(self, degrees: int) -> None:
        """A new turn offset: the plot says so, and the sweeps that check it start again."""
        self.plot.set_offset(degrees)
        if self.history_note.isVisibleTo(self):
            self._show_history()

    def _on_link(self, link: str) -> None:
        if link == "use" and self.advice is not None and self.advice.suggest is not None:
            self.offsetChosen.emit(self.advice.suggest)
        elif link == "forget":
            save_history([])
        self._show_history()

    # ── state ──
    def _on_slice_picked(self, _index: int) -> None:
        self._picked = True
        self._refresh()

    def _remember(self, *_args: object) -> None:
        store = settings.store()
        store.setValue("sweep/half_width", self.width_spin.value())
        store.setValue("sweep/mode", "circle" if self.circle_radio.isChecked() else "sector")
        store.setValue("sweep/around", self._around())
        store.setValue("sweep/on_click", self.on_click_box.isChecked())
        store.setValue("sweep/deep", self.deep_box.isChecked())
        self._refresh()

    def _refresh(self) -> None:
        if not self.isVisible():
            return
        meters = self.sweeper.meters
        now = self.sweeper.clock()
        running = self.sweeper.running
        if not running:
            self._fill_slices(meters, now)
        trx = self.chosen_trx()
        if trx is not None and trx in meters.last and meters.fresh(trx, now):
            self.level.setText(f"{meters.last[trx][0]:.0f} dBm")
        else:
            self.level.setText("")

        plan = self.sweeper.plan if (running or self.sweeper.result is not None) else None
        preview = self.plan()
        if running:
            self.preview.setText("")
        elif preview is None:
            self.preview.setText("Connect the rotator to plan a sweep.")
        else:
            first = "Next sweep: " if self.sweeper.result is not None else ""
            text = f"{first}{preview.describe()}: about {_duration(preview.estimate_s())}."
            if (not self.circle_radio.isChecked() and self._around() == AROUND_REPORTED
                    and preview.reference is None):
                text += " The Turn box is empty, so it's around the antenna's heading."
            self.preview.setText(text)
        self._label_around()
        half = self.width_spin.value()
        rounds = sweep.deep_rounds(max(sweep.SECTOR_MIN, half)) if self.deep else ()
        widths = (", ".join(f"±{h}°" for h in rounds[:-1]) + f" then ±{rounds[-1]}°") if rounds else f"±{half}°"
        note = (f"A spot clicked in AetherSDR or on the map turns to its reported heading, reads the signal "
                f"there, then sweeps {widths} around it, in place of Turn automatically. "
                "A newer click takes over; a spot with no heading never moves the rotator.")
        if self.on_click_box.toolTip() != note:
            self.on_click_box.setToolTip(note)
        span = plan.span if plan is not None else (preview.span if preview is not None else None)
        self.plot.set_data(self.sweeper.live(), span)

        for w in (self.slice_box, self.sector_radio, self.circle_radio, self.width_spin):
            w.setEnabled(not running)
        self.width_spin.setEnabled(not running and self.sector_radio.isChecked())
        self.around_box.setEnabled(not running and self.sector_radio.isChecked())
        self.deep_box.setEnabled(not running)
        self.start_button.setEnabled(not running and self.link.connected)
        self.stop_button.setEnabled(self.link.connected)
        res = self.sweeper.result
        self.best_button.setEnabled(not running and self.link.connected and res is not None
                                    and res.best is not None)
        if res is not None and res.best is not None:
            self.best_button.setText(f"Turn to Best ({res.best:03d}°)")
        else:
            self.best_button.setText("Turn to Best")

    def _label_around(self) -> None:
        reported = self._reported()
        if reported is None:
            text = "reported (Turn box empty)"
        else:
            text = f"reported {reported[0]:03d}°" + (f" ({reported[1]})" if reported[1] else "")
        if self.around_box.itemText(0) != text:
            self.around_box.setItemText(0, text)
        heading = self.link.heading
        text = "the antenna" + (f", {heading:03d}°" if heading is not None else "")
        if self.around_box.itemText(1) != text:
            self.around_box.setItemText(1, text)

    def _fill_slices(self, meters: sweep.SliceMeters, now: float) -> None:
        heard = meters.heard(now)
        current = self.chosen_trx()
        if not self._picked and meters.focused in heard:
            current = meters.focused
        elif current not in heard:
            current = heard[0] if heard else None
        items = [(meters.label(trx), trx) for trx in heard] or [(NO_METER, None)]
        if items != [(self.slice_box.itemText(i), self.slice_box.itemData(i))
                     for i in range(self.slice_box.count())]:
            self.slice_box.blockSignals(True)
            self.slice_box.clear()
            for text, trx in items:
                self.slice_box.addItem(text, trx)
            self.slice_box.blockSignals(False)
        if current is None:
            return
        index = self.slice_box.findData(current)
        if index >= 0 and index != self.slice_box.currentIndex():
            self.slice_box.setCurrentIndex(index)

    # ── keys and closing ──
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:  # Esc stops the rotator, as in the main window
            self.stop("Esc pressed")
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        if self.sweeper.running:
            self.sweeper.abort("the Beam Sweep window was closed")
        super().closeEvent(event)


def _flag(value: object) -> bool:
    """A saved true/false: QSettings' INI files give strings back."""
    return value is True or str(value).lower() in ("true", "1")


def _int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _duration(seconds: float) -> str:
    seconds = int(round(seconds / 5.0) * 5)
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min {seconds % 60:02d} s" if seconds % 60 else f"{seconds // 60} min"
