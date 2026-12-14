# SPDX-License-Identifier: GPL-3.0-or-later
import random

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from spotator import sweep, themes
from spotator.rotator_link import RotatorLink
from spotator.sweeper import Sweeper
from spotator.sweepview import NO_METER, PolarPlot, SweepWindow
from test_sweep import sweep_points


class Clock:
    t = 100.0

    def __call__(self) -> float:
        return self.t


def a_result(full: bool = False) -> sweep.Result:
    rng = random.Random(5)
    if full:
        return sweep.analyze(sweep_points(180, 360, sweep.CW, 10, 4, 0.5, rng),
                             sweep_points(180, 360, sweep.ACW, 10, 4, 0.5, rng), None)
    return sweep.analyze(sweep_points(40, 120, sweep.CW, 100, 4, 0.5, rng),
                         sweep_points(160, 120, sweep.ACW, 100, 4, 0.5, rng), (40, 160))


def test_the_plot_draws_every_state_in_every_theme():
    plot = PolarPlot()
    plot.resize(400, 440)
    for theme in themes.THEMES:
        plot.set_theme(theme)
        for result, span in ((None, None), (None, (40, 160)), (a_result(), (40, 160)), (a_result(True), None),
                             (sweep.analyze([(100.0, -80.0)], [], (90, 110)), (90, 110))):
            plot.set_data(result, span)
            plot.set_heading(123)
            assert not plot.grab().isNull()
    plot.resize(10, 10)  # too small to draw: no crash
    assert not plot.grab().isNull()


def test_the_window_lists_slices_and_follows_the_focus():
    link = RotatorLink()
    clock = Clock()
    sweeper = Sweeper(link, clock=clock)
    w = SweepWindow(sweeper, link)
    w.show()
    QApplication.processEvents()
    assert w.slice_box.itemText(0) == NO_METER
    assert not w.start_button.isEnabled()  # no rotator
    assert w.preview.text() == "Connect the rotator to plan a sweep."

    sweeper.meter(0, -73, 99.9)
    sweeper.meter(1, -101, 99.9)
    sweeper.active_slice(1, "B")
    w._refresh()
    assert [w.slice_box.itemText(i) for i in range(w.slice_box.count())] == [
        "Receiver 0", "Slice B (focused in AetherSDR)"]
    assert w.chosen_trx() == 1
    assert w.level.text() == "-101 dBm"

    w.slice_box.setCurrentIndex(0)
    w._on_slice_picked(0)
    sweeper.active_slice(0, "A")
    sweeper.active_slice(1, "B")
    w._refresh()
    assert w.chosen_trx() == 0  # a slice picked by hand stays picked

    link.connected, link.heading = True, 100  # as if connected, without a socket
    w.sector_radio.setChecked(True)
    w.width_spin.setValue(45)
    w._refresh()
    assert w.preview.text().startswith("Sector 055°–145° (±45° around 100°): about ")
    w.circle_radio.setChecked(True)
    assert w.preview.text().startswith("Full circle: about ")

    sweeper.result = a_result()
    sweeper.plan = sweep.plan_sector(100, 60)
    w._refresh()
    assert w.best_button.text() == f"Turn to Best ({sweeper.result.best:03d}°)"
    link.connected, link.heading = False, None
    w.close()


def test_esc_stops_the_rotator_and_does_not_close_the_window():
    link = RotatorLink()
    stops: list[bool] = []
    link.stopSent.connect(lambda: stops.append(True))
    w = SweepWindow(Sweeper(link), link)
    w.show()
    link.connected = True  # stop() writes to an unconnected socket: harmless here
    QApplication.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert w.isVisible()
    assert stops == [True]
    link.connected = False
    w.close()


def test_sweep_settings_are_remembered():
    from spotator import settings

    link = RotatorLink()
    w = SweepWindow(Sweeper(link), link)
    w.show()
    w.width_spin.setValue(70)
    w.circle_radio.setChecked(True)
    w.close()
    assert int(settings.store().value("sweep/half_width")) == 70
    assert settings.store().value("sweep/mode") == "circle"
    w2 = SweepWindow(Sweeper(link), link)
    assert w2.width_spin.value() == 70 and w2.circle_radio.isChecked()


def test_the_sector_centres_on_the_reported_heading():
    from spotator import settings

    link = RotatorLink()
    reported = [(274, "WC6H")]
    w = SweepWindow(Sweeper(link, clock=Clock()), link, reported=lambda: reported[0])
    w.show()
    link.connected, link.heading = True, 210
    w.sector_radio.setChecked(True)
    w.width_spin.setValue(45)
    w._refresh()
    assert w.around_box.itemText(0) == "reported 274° (WC6H)"
    assert w.around_box.itemText(1) == "the antenna, 210°"
    assert w.preview.text().startswith(
        "Turn to the reported 274° (WC6H), then sector 229°–319° (±45° around it): about ")
    plan = w.plan()
    assert plan.turns_first and plan.reference == 274 and plan.reference_name == "WC6H"

    w.around_box.setCurrentIndex(1)
    w.around_box.activated.emit(1)
    assert w.preview.text().startswith("Sector 165°–255° (±45° around 210°): about ")
    assert settings.store().value("sweep/around") == "antenna"
    assert w.plan().reference == 274 and not w.plan().turns_first  # still compared with it

    w.around_box.setCurrentIndex(0)
    w.around_box.activated.emit(0)
    reported[0] = None  # the Turn box emptied
    w._refresh()
    assert w.around_box.itemText(0) == "reported (Turn box empty)"
    assert w.preview.text().endswith("The Turn box is empty, so it's around the antenna's heading.")
    w.circle_radio.setChecked(True)
    assert not w.around_box.isEnabled()
    link.connected, link.heading = False, None
    w.close()


def test_sweep_each_clicked_spot_is_off_by_default_and_remembered():
    from spotator import settings

    link = RotatorLink()
    w = SweepWindow(Sweeper(link), link)
    w.show()
    assert not w.on_click_box.isChecked() and not w.sweeps_clicks
    w._refresh()
    assert "turns to its reported heading, reads the signal there, then sweeps ±" in w.on_click_box.toolTip()
    w.on_click_box.setChecked(True)
    w.close()
    assert SweepWindow(Sweeper(link), link).sweeps_clicks
    assert str(settings.store().value("sweep/on_click")).lower() == "true"


def test_deep_sweep_is_off_by_default_remembered_and_planned():
    from spotator import settings

    link = RotatorLink()
    w = SweepWindow(Sweeper(link, clock=Clock()), link, reported=lambda: (275, "WC6H"))
    w.show()
    assert not w.deep_box.isChecked() and not w.deep
    assert w.deep_box.text() == "Deep sweep"
    assert "comes and goes" in w.deep_box.toolTip() and "twice as long" in w.deep_box.toolTip()
    link.connected, link.heading = True, 210
    w.sector_radio.setChecked(True)
    w.width_spin.setValue(45)
    w.deep_box.setChecked(True)
    assert str(settings.store().value("sweep/deep")).lower() == "true"
    assert w.plan().deep and w.plan().rounds == (15, 30, 45)
    assert w.preview.text().startswith(
        "Turn to the reported 275° (WC6H), then a deep sweep: ±15°, ±30° then ±45° around it (230°–320°): about ")
    assert "then sweeps ±15°, ±30° then ±45° around it" in w.on_click_box.toolTip()
    w.circle_radio.setChecked(True)
    assert not w.plan().deep  # a full circle is swept the ordinary way
    assert w.deep_box.isEnabled()  # it still applies to each clicked spot's sweep
    link.connected, link.heading = False, None
    w.close()
    assert SweepWindow(Sweeper(link), link).deep


def test_a_finished_sweeps_result_and_the_turn_offset_line():
    from spotator.sweepview import HINT, load_history, save_history

    link = RotatorLink()
    sweeper = Sweeper(link)
    w = SweepWindow(sweeper, link)
    w.show()
    assert not w.summary.isVisibleTo(w) and not w.history_note.isVisibleTo(w)
    assert w.start_button.toolTip() == HINT  # the hint, out of the plot's way
    res = a_result()
    sweeper.plan = sweep.plan_sector(res.best, 45, centre=275, reference=275, reference_name="W6CALL",
                                     turn_first=True)
    sweeper.result = res
    sweeper.reference_dbm = -80.0  # read at 275° before the sweep
    sweeper.change = sweep.change_from(res, 275, -80.0)
    sweeper.status = "Done. Best heading 100°, -70 dBm; -3 dB beamwidth 40°."
    save_history([sweep.Record(1.0, "A1", 275, 258, 3.0, False)])
    w._on_finished(sweeper.status)
    # The headline and one line, the rest in the tooltip; the status line only for warnings.
    assert w.summary.isVisibleTo(w) and not w.status.isVisibleTo(w)
    assert f"dB at {res.best:03d}°" in w.summary.text()
    assert "vs -80 dBm at 275° (reported, W6CALL) · beamwidth" in w.summary.text()
    assert "(reported for W6CALL)" in w.summary.toolTip() and w.summary.toolTip().endswith(sweeper.status)
    assert w.status.toolTip() == sweeper.status
    assert len(load_history()) == 2  # this one kept too
    assert w.history_note.isVisibleTo(w)
    assert w.history_note.text().startswith("Turn offset: 2 of 5 sweeps, best typically ")
    assert "Use " not in w.history_note.text() and "Forget sweeps" in w.history_note.text()
    assert "over 2 sweeps so far" in w.history_note.toolTip() and sweep.OFFSET_WHY in w.history_note.toolTip()
    w._on_link("forget")
    assert load_history() == [] and not w.history_note.isVisibleTo(w)
    # A warning stays on show.
    sweeper.warnings = ["The rotator went the long way round at an end stop once; the sweep carried on."]
    w._show_result()
    assert w.status.isVisibleTo(w) and w.status.text() == sweeper.warnings[0]
    # Turn to Best's message shows too.
    w._say("Turning to the best heading, 100°.")
    assert w.status.isVisibleTo(w)
    # A new sweep clears the result (start() clears it before it says it's running).
    sweeper.change = None
    sweeper.runningChanged.emit(True)
    assert not w.summary.isVisibleTo(w) and w.status.isVisibleTo(w)
    w.close()
