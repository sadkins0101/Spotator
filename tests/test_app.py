# SPDX-License-Identifier: GPL-3.0-or-later
"""The whole window, with a fake QRZ, a simulated ARCO, and no real network."""

import pytest
from conftest import wait_until
from test_rotator_link import ARCO_LIKE, SimThread

import spotator
from spotator import app, settings, sources, themes
from spotator.app import MAX_RECENT, RECENT_COLUMNS, MainWindow, SettingsDialog, _freq_text, _mhz_text
from spotator.callbook import Callbook, Credentials
from spotator.tci import SpotClick

NS = 'xmlns="http://xmldata.qrz.com"'
LOGIN = f'<QRZDatabase version="1.34" {NS}><Session><Key>k1</Key></Session></QRZDatabase>'.encode()


def record(call, lat, lon, geoloc="user", returned=None, **extra):
    fields = "".join(f"<{k}>{v}</{k}>" for k, v in extra.items())
    return (f'<QRZDatabase version="1.34" {NS}><Callsign><call>{returned or call}</call>'
            f"<lat>{lat}</lat><lon>{lon}</lon><geoloc>{geoloc}</geoloc>{fields}</Callsign>"
            f"<Session><Key>k1</Key></Session></QRZDatabase>").encode()


def not_found(call):
    return (f'<QRZDatabase version="1.34" {NS}><Session><Error>Not found: {call}</Error>'
            f"<Key>k1</Key></Session></QRZDatabase>").encode()


RECORDS = {
    "G0CALL": record("G0CALL", 51.5, -0.12, name_fmt="Pat Jones", addr2="London",
                    country="England"),
    "JA1CALL": record("JA1CALL", 35.68, 139.69, fname="Ken", name="Sato", country="Japan"),
    "VP2V/W1CALL": record("VP2V/W1CALL", 42.36, -71.06, returned="W1CALL"),
    "ZS6CALL": record("ZS6CALL", -29.0, 24.0, geoloc="dxcc"),
}


def fake_qrz(method, url, headers, body, timeout):
    if "username=" in url:
        return 200, LOGIN
    call = url.split("callsign=")[1].replace("%2F", "/")
    return 200, RECORDS.get(call, not_found(call))


@pytest.fixture
def window_factory():
    made = []

    def make(rotator_port=None, auto_turn=False):
        # No hotkey: a test must never take a key combination from the user's session.
        cfg = settings.AppSettings(home="FN31pr", tci_url="ws://127.0.0.1:9", tiles=False,
                                   rotator_host="127.0.0.1" if rotator_port else "",
                                   rotator_port=rotator_port or 4001, auto_turn=auto_turn,
                                   turn_hotkey="")
        settings.save(cfg)
        w = MainWindow()
        w.runner.set_callbook(Callbook(Credentials("me", "pw"), None, fetch=fake_qrz))
        made.append(w)
        return w

    yield make
    for w in made:
        w.close()


def test_a_found_spot_fills_the_heading(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    assert w.heading_source.text() == "From G0CALL, short path"
    assert w.warning.isHidden()
    assert "Short path  052°" in w.short_radio.text() and "3,365 mi" in w.short_radio.text()
    w.long_radio.setChecked(True)
    assert w.heading_box.text() == "232"
    assert w.map._selected == "G0CALL" and w.map._long_path


@pytest.mark.parametrize("call, why", [
    ("N0CALL", "no record"),
    ("VP2V/W1CALL", "home record"),
    ("ZS6CALL", "country centre"),
])
def test_no_heading_warns_and_clears_the_last_heading(window_factory, call, why):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    w._on_spot_click(SpotClick(call, 7074000))
    assert wait_until(lambda: not w.warning.isHidden())
    text = w.warning.text()
    assert f"No heading for {call}, so the rotator will not turn." in text
    assert why in text
    assert w.heading_box.text() == ""
    assert not w.turn_button.isEnabled()
    assert not w.short_radio.isEnabled()


def test_coarse_position_is_shown_but_not_used(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("ZS6CALL", 14074000))
    assert wait_until(lambda: not w.warning.isHidden())
    assert "would give about" in w.warning.text() and "Not used" in w.warning.text()
    assert w.heading_box.text() == ""


def test_not_a_callsign_never_looks_up(window_factory):
    w = window_factory()
    w.lookup_edit.setText("hello")
    w._manual_lookup()
    assert not w.warning.isHidden() and "not a callsign" in w.warning.text()


def test_no_home_means_no_heading(window_factory):
    w = window_factory()
    w.map.clear_home()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: not w.warning.isHidden())
    assert "location isn't set" in w.warning.text()
    assert w.heading_box.text() == ""


def test_map_click_fills_the_heading(window_factory):
    w = window_factory()
    w._on_map_heading(123)
    assert w.heading_box.text() == "123" and w.heading_source.text() == "Picked on the map: 123°"
    assert w.map._target == 123


def test_spot_to_turn_against_the_simulated_arco(window_factory):
    with SimThread(**ARCO_LIKE) as sim:
        w = window_factory(sim.lan_port)
        assert wait_until(lambda: w.rotator.connected and w.rotator.heading == 100, 4000)
        assert w.heading_label.text() == "100°"

        # A spot with no heading: Turn stays off, and pressing it anyway sends nothing.
        w._on_spot_click(SpotClick("N0CALL", 7074000))
        assert wait_until(lambda: not w.warning.isHidden())
        assert not w.turn_button.isEnabled()
        w._turn()
        assert not [c for c in sim.commands() if c.startswith("M")]

        # A found spot: the heading fills, and only pressing Turn moves the rotator.
        w._on_spot_click(SpotClick("G0CALL", 14074000))
        assert wait_until(lambda: w.heading_box.text() == "52")
        assert w.turn_button.isEnabled()
        wait_until(lambda: False, 300)
        assert not [c for c in sim.commands() if c.startswith("M")]
        w.turn_button.click()
        assert wait_until(lambda: "M052" in sim.commands(), 2000)
        assert wait_until(lambda: w.motion_label.text() == "Arrived at 52°", 8000), w.motion_label.text()
        assert w.heading_label.text() == "052°"
        assert set(sim.commands()) <= {"C", "M052"}


def moves(sim):
    return [c for c in sim.commands() if c.startswith("M")]


@pytest.fixture
def rotator_window(window_factory):
    """A window connected to a simulated ARCO; yields (window, sim)."""
    def make(auto_turn=False):
        thread = SimThread(**ARCO_LIKE)
        sim = thread.__enter__()
        made.append(thread)
        w = window_factory(sim.lan_port, auto_turn=auto_turn)
        assert wait_until(lambda: w.rotator.connected and w.rotator.heading == 100, 4000)
        return w, sim

    made = []
    yield make
    for thread in made:
        thread.__exit__(None, None, None)


# ── Station details and frequency ──


@pytest.mark.parametrize("hz, text", [
    (14074000, "14.074 MHz"), (14025500, "14.0255 MHz"), (7074123, "7.074123 MHz"), (None, "(typed)"),
])
def test_frequency_text(hz, text):
    assert _freq_text(hz) == text


def test_history_frequency_is_bare_megahertz():
    assert _mhz_text(14025500) == "14.0255" and _mhz_text(None) == "typed"


def col(name):
    return RECENT_COLUMNS.index(name)


def test_clicked_spot_shows_name_place_and_frequency(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14025500))
    assert wait_until(lambda: w.heading_box.text() == "52")
    # The call in bold, the frequency not; the name and place in bold beneath.
    assert w.spot_title.text() == "<b>G0CALL</b>&nbsp;&nbsp;·&nbsp;&nbsp;14.0255 MHz"
    assert w.station_label.text() == "<b>Pat Jones</b><br><b>London, England</b>"


def test_typed_lookup_title_says_typed_in_plain_text(window_factory):
    w = window_factory()
    w.lookup_edit.setText("g0call")
    w._manual_lookup()
    assert wait_until(lambda: w.heading_box.text() == "52")
    assert w.spot_title.text() == "<b>G0CALL</b>&nbsp;&nbsp;·&nbsp;&nbsp;(typed)"
    assert w.recent_row(0)[col("MHz")] == "typed"


def test_missing_name_is_grey_not_bold(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("ZS6CALL", 14074000))
    assert wait_until(lambda: not w.warning.isHidden())
    text = w.station_label.text()
    assert "No name listed" in text and "<b>No name" not in text


def test_home_record_details_say_whose_record_they_are(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("VP2V/W1CALL", 14074000))
    assert wait_until(lambda: not w.warning.isHidden())
    assert "(from W1CALL&#x27;s QRZ record)" in w.station_label.text()


def test_no_record_says_so(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("N0CALL", 14074000))
    assert wait_until(lambda: not w.warning.isHidden())
    assert "No callbook record." in w.station_label.text()


# ── History ──


def test_history_keeps_the_last_thirty_newest_first_and_scrolls(window_factory):
    w = window_factory()
    calls = [f"K{i}CALL" for i in range(32)]
    for i, call in enumerate(calls):
        w._on_spot_click(SpotClick(call, 14000000 + i * 1000))
    assert wait_until(lambda: not any(e.pending for e in w._entries.values()), 8000)
    assert len(w._order) == MAX_RECENT == 30
    assert w._order == list(reversed(calls))[:30]
    assert w.recent.rowCount() == 30
    assert w.recent_row(0)[col("Call")] == "K31CALL"
    assert w.recent_row(29)[col("Call")] == "K2CALL"
    assert w.cards[2].title() == "Last 30 spots"
    w.resize(1180, 820)
    w.show()
    assert wait_until(lambda: w.recent.verticalScrollBar().maximum() > 0)  # more rows than fit: it scrolls


def test_history_rows_show_heading_and_name(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    w._on_spot_click(SpotClick("N0CALL", 7074000))
    assert wait_until(lambda: not any(e.pending for e in w._entries.values()))
    assert w.recent.columnCount() == len(RECENT_COLUMNS)
    first, second = w.recent_row(0), w.recent_row(1)
    assert first[col("Call")] == "N0CALL" and first[col("Heading")] == "⚠ none"
    assert second[1:] == ["G0CALL", "052°", "", "14.074", "Pat Jones", "London, England"]


def test_history_remembers_the_path_choice(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    w.long_radio.setChecked(True)
    assert w.heading_box.text() == "232"
    w._on_spot_click(SpotClick("JA1CALL", 21074000))
    assert wait_until(lambda: w._selected == "JA1CALL" and w.heading_box.text() not in ("", "232"))
    w._select("G0CALL")
    assert w.long_radio.isChecked() and w.heading_box.text() == "232"
    assert w.recent_row(1)[col("Heading")] == "232° long"


def test_double_click_in_history_turns_back(rotator_window):
    w, sim = rotator_window()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    w._on_spot_click(SpotClick("ZS6CALL", 7074000))
    assert wait_until(lambda: not w.warning.isHidden())
    assert not moves(sim)
    assert w.recent.item(1, 0).data(0x0100) == "G0CALL"
    w._on_recent_double(1)
    assert w._selected == "G0CALL" and w.heading_box.text() == "52"
    assert wait_until(lambda: "M052" in sim.commands(), 2000)
    assert w.turn_note.text() == "Turned from the history to 052° for G0CALL, short path."
    assert w.recent_row(1)[col("Turned")] == "✓ 052°"


def test_double_click_on_a_spot_without_heading_turns_nothing(rotator_window):
    w, sim = rotator_window()
    w._on_spot_click(SpotClick("N0CALL", 7074000))
    assert wait_until(lambda: not w.warning.isHidden())
    w._on_recent_double(0)
    wait_until(lambda: False, 300)
    assert not moves(sim)
    assert "Nothing turned: no heading for N0CALL" in w.turn_note.text()


# ── Turn automatically ──


def test_auto_turn_turns_a_resolved_click(rotator_window):
    w, sim = rotator_window(auto_turn=True)
    assert w.auto_turn.isChecked()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: "M052" in sim.commands(), 3000)
    assert w.turn_note.text() == "Turned automatically to 052° for G0CALL, short path."
    assert w.recent_row(0)[col("Turned")] == "✓ 052°"


def test_auto_turn_never_turns_without_a_heading_and_says_why(rotator_window):
    w, sim = rotator_window(auto_turn=True)
    for call in ("N0CALL", "VP2V/W1CALL", "ZS6CALL"):
        w._on_spot_click(SpotClick(call, 7074000))
        assert wait_until(lambda c=call: w._selected == c and not w._entries[c].pending)
        assert f"No heading for {call}, so the rotator will not turn." in w.warning.text()
        assert w.turn_note.text().startswith(f"Not turned automatically: no heading for {call}")
    wait_until(lambda: False, 300)
    assert not moves(sim)


def test_auto_turn_ignores_typed_lookups(rotator_window):
    w, sim = rotator_window(auto_turn=True)
    w.lookup_edit.setText("G0CALL")
    w._manual_lookup()
    assert wait_until(lambda: w.heading_box.text() == "52")
    wait_until(lambda: False, 300)
    assert not moves(sim)


def test_auto_turn_only_follows_the_latest_click(rotator_window):
    w, sim = rotator_window(auto_turn=True)
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    w._on_spot_click(SpotClick("N0CALL", 7074000))  # before G0CALL's lookup comes back
    assert wait_until(lambda: not any(e.pending for e in w._entries.values()))
    wait_until(lambda: False, 300)
    assert not moves(sim)


def test_auto_turn_off_waits_for_turn(rotator_window):
    w, sim = rotator_window(auto_turn=False)
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    wait_until(lambda: False, 300)
    assert not moves(sim)


def test_auto_turn_checkbox_is_saved(window_factory):
    w = window_factory()
    w.auto_turn.setChecked(True)
    assert settings.load().auto_turn
    w.auto_turn.setChecked(False)
    assert not settings.load().auto_turn


def test_auto_turn_without_a_rotator_says_so(window_factory):
    w = window_factory(auto_turn=True)
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    assert w.turn_note.text() == "⚠ Nothing turned automatically: the rotator isn't connected."


# ── Hotkey ──


def test_hotkey_turns_to_the_box(rotator_window):
    w, sim = rotator_window()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    w.hotkey.activated.emit()
    assert wait_until(lambda: "M052" in sim.commands(), 2000)
    assert w.turn_note.text() == "Turned by hotkey to 052° for G0CALL, short path."


def test_hotkey_with_an_empty_box_turns_nothing(rotator_window):
    w, sim = rotator_window()
    w._on_spot_click(SpotClick("N0CALL", 7074000))
    assert wait_until(lambda: not w.warning.isHidden())
    w.hotkey.activated.emit()
    wait_until(lambda: False, 300)
    assert not moves(sim)
    assert w.turn_note.text() == "⚠ Nothing turned by hotkey: no heading in the Turn box."


def test_hotkey_with_a_typed_heading(rotator_window):
    w, sim = rotator_window()
    w.heading_box.setText("123")
    w._on_heading_typed("123")
    w.hotkey.activated.emit()
    assert wait_until(lambda: "M123" in sim.commands(), 2000)
    assert w.turn_note.text() == "Turned by hotkey to 123°."


def test_settings_dialog_keeps_the_hotkey_and_auto_turn(window_factory):
    w = window_factory(auto_turn=True)
    w.cfg.turn_hotkey = "Meta+Alt+T"
    dialog = SettingsDialog(w.cfg, w)
    assert dialog.hotkey_text() == "Meta+Alt+T"
    result = dialog.result_settings()
    assert result.turn_hotkey == "Meta+Alt+T" and result.auto_turn
    dialog.hotkey.clear()
    assert dialog.result_settings().turn_hotkey == ""
    assert dialog.hotkey_check.text() == "No hotkey."


def test_spot_colours_in_settings_reach_the_map_and_the_spot_sources(window_factory):
    w = window_factory()
    assert (w.cfg.spot_color, w.cfg.selected_color) == ("", "")
    dialog = SettingsDialog(w.cfg, w, {n: f.color for n, f in w.feed.feeds.items()})
    assert dialog.spot_color.color() == themes.resolve(w.cfg.theme).spot  # the theme's, to start
    assert not dialog.spot_color.reset.isEnabled()
    assert {k: v.lower() for k, v in dialog.feed_colors().items()} == {"Cluster": "#d2b48c", "RBN": "#4488ff"}
    dialog.theme.setCurrentIndex(dialog.theme.findData(themes.LIGHT.key))
    assert dialog.spot_color.color() == themes.LIGHT.spot  # a default follows the theme picked

    dialog.spot_color.set_value("#00FF00")
    dialog.selected_color.set_value("#ff00ff")
    dialog.rbn_color.set_value("#123456")
    assert dialog.spot_color.reset.isEnabled()
    result = dialog.result_settings()
    assert (result.spot_color, result.selected_color) == ("#00ff00", "#ff00ff")
    settings.save(result)
    assert (settings.load().spot_color, settings.load().selected_color) == ("#00ff00", "#ff00ff")

    w._open_sources()
    w.cfg = result
    w._apply_settings()
    w._set_feed_colors(dialog.feed_colors())
    assert w.map.spot_color("spot").name() == "#00ff00"
    assert w.map.spot_color("selected").name() == "#ff00ff"
    assert w.feed.feeds["RBN"].color == "#123456"
    assert sources.load_feed("RBN").color == "#123456"  # saved with the feed
    assert "#123456" in w._sources.feed_tabs["RBN"].color.styleSheet()

    dialog.selected_color.reset.click()
    assert dialog.result_settings().selected_color == ""


def test_a_hand_edited_spot_colour_that_isnt_one_means_the_themes():
    s = settings.store()
    s.setValue("map/spot_color", "red")
    s.setValue("map/selected_color", "#ABCDEF")
    loaded = settings.load()
    assert (loaded.spot_color, loaded.selected_color) == ("", "#abcdef")


def test_how_long_lookups_are_kept_is_a_setting_that_reaches_the_cache(window_factory):
    w = window_factory()
    assert w.cfg.lookup_days == 30 and w.lookup_cache.keep_days == 30
    dialog = SettingsDialog(w.cfg, w, None, w.lookup_cache)
    assert dialog.keep_days.value() == 30
    dialog.keep_days.setValue(1)
    result = dialog.result_settings()
    assert result.lookup_days == 1
    settings.save(result)
    assert settings.load().lookup_days == 1
    w.cfg = result
    w._apply_settings()
    assert w.lookup_cache.keep_days == 1


def test_a_hand_edited_keep_time_is_held_to_a_day_to_a_year():
    s = settings.store()
    for raw, days in (("0", 1), ("9999", 365), ("ten", 30), ("14", 14)):
        s.setValue("callbook/keep_days", raw)
        assert settings.load().lookup_days == days


def test_clicking_a_history_row_shows_that_spot(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    w._on_spot_click(SpotClick("JA1CALL", 21074000))
    assert wait_until(lambda: not any(e.pending for e in w._entries.values()))
    w.recent.setCurrentCell(1, 2)
    assert w._selected == "G0CALL" and w.heading_box.text() == "52"


# ── Menus ──


def menu_texts(w):
    return {m.title(): [a.text() for a in m.actions() if a.text()]
            for m in (a.menu() for a in w.menuBar().actions()) if m}


def test_menu_bar_has_the_usual_menus(window_factory):
    w = window_factory()
    menus = menu_texts(w)
    assert {"File", "Rotator", "Map", "Help"} <= set(menus)
    assert "Settings…" in menus["File"] and "Quit" in menus["File"]
    assert menus["Map"][:5] == ["Local", "State", "Country", "Country+", "World"]


def test_the_turn_offset_is_a_setting_and_off_to_start(window_factory):
    from spotator import settings

    assert settings.load().turn_offset == 0
    w = window_factory()
    assert w.rotator.offset == 0 and w.offset_label.isHidden()
    dialog = SettingsDialog(w.cfg)
    dialog.turn_offset.setValue(12)
    settings.save(dialog.result_settings())
    assert settings.load().turn_offset == 12
    settings.store().setValue("rotator/turn_offset", 500)  # hand-edited
    assert settings.load().turn_offset == 180


def test_the_map_starts_at_country_plus(window_factory):
    w = window_factory()
    assert w.map.level() == 3 and w.level_buttons.checkedButton().text() == "Country+"


def test_map_menu_picks_a_zoom_level(window_factory):
    w = window_factory()
    world = next(a for a in w.menuBar().actions() if a.text() == "Map").menu().actions()[4]
    world.trigger()
    assert w.map.level() == 4


def test_auto_turn_menu_item_follows_the_checkbox(window_factory):
    w = window_factory()
    assert not w.auto_turn_action.isChecked()
    w.auto_turn.setChecked(True)
    assert w.auto_turn_action.isChecked()
    w.auto_turn_action.setChecked(False)
    assert not w.auto_turn.isChecked() and not w.cfg.auto_turn


def test_turn_menu_item_needs_the_rotator_and_a_heading(window_factory):
    w = window_factory()
    w.heading_box.setText("123")
    w._on_heading_typed("123")
    assert not w.turn_action.isEnabled()  # no ARCO connected


# ── Settings dialog layout ──


def test_settings_dialog_is_in_tabs(window_factory):
    w = window_factory()
    dialog = SettingsDialog(w.cfg, w)
    names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
    assert names == ["Home and map", "Display", "Rotator", "Turning", "Spots and callbooks"]


def test_settings_notes_span_the_whole_form(window_factory):
    from PySide6.QtWidgets import QFormLayout, QLabel

    w = window_factory()
    dialog = SettingsDialog(w.cfg, w)
    page = dialog.tabs.widget(3)  # Turning
    form = page.layout()
    spans = [form.itemAt(i, QFormLayout.ItemRole.SpanningRole) for i in range(form.rowCount())]
    notes = [s.widget() for s in spans if s and isinstance(s.widget(), QLabel)]
    assert any("Turn box" in n.text() for n in notes)


# ── Rotator model and name ──


def test_status_names_the_rotator_model_and_address(rotator_window):
    w, sim = rotator_window()
    assert w.rotator_status.text() == f"Connected to microHAM ARCO at 127.0.0.1:{sim.lan_port}"
    assert w.windowTitle() == "Spotator"


def test_settings_dialog_offers_the_rotator_model(window_factory):
    w = window_factory()
    dialog = SettingsDialog(w.cfg, w)
    assert dialog.windowTitle() == "Spotator settings"
    assert dialog.rotator_model.currentText() == "microHAM ARCO"
    assert "CONTROL PROTOCOL" in dialog.rotator_setup.text()
    assert not dialog.screen_box.isHidden()  # the ARCO has a screen
    assert dialog.result_settings().rotator == "microham-arco"


def test_empty_status_lines_take_no_room(window_factory):
    w = window_factory()
    assert w.motion_label.isHidden() and w.turn_note.isHidden()
    w._note("Turned to 050°.")
    assert not w.turn_note.isHidden()


# ── Map look ──


def test_display_settings_round_trip():
    settings.store().clear()
    saved = settings.AppSettings(theme="night", greyline=False, greyline_opacity=70, spot_fade_min=10,
                                 antenna="custom", beam_deg=33)
    settings.save(saved)
    loaded = settings.load()
    assert (loaded.theme, loaded.greyline, loaded.greyline_opacity, loaded.spot_fade_min) == ("night", False, 70, 10)
    assert loaded.beam_width() == 33


def test_antenna_presets_and_custom_width(window_factory):
    w = window_factory()
    dialog = SettingsDialog(w.cfg, w)
    dialog.antenna.setCurrentIndex(dialog.antenna.findData("hexbeam"))
    assert dialog.beam_deg.value() == 65 and not dialog.beam_deg.isEnabled()
    dialog.antenna.setCurrentIndex(dialog.antenna.findData("custom"))
    assert dialog.beam_deg.isEnabled()
    dialog.beam_deg.setValue(25)
    result = dialog.result_settings()
    assert (result.antenna, result.beam_width()) == ("custom", 25)
    dialog.antenna.setCurrentIndex(dialog.antenna.findData("none"))
    assert dialog.result_settings().beam_width() is None


def test_settings_apply_the_map_look(window_factory):
    w = window_factory()
    w.cfg.theme, w.cfg.greyline, w.cfg.greyline_opacity = "light", True, 60
    w.cfg.antenna, w.cfg.spot_fade_min = "moxon", 5
    w._apply_look()
    assert w.map.theme().key == "light"
    assert w.map.greyline() == (True, 0.6)
    assert w.map._beam_deg == 70 and w.map._fade_s == 300


def test_map_menu_toggles_greyline_and_theme(window_factory):
    w = window_factory()
    w.greyline_action.setChecked(False)
    assert not w.map.greyline()[0] and not settings.load().greyline
    night = next(a for a in w.theme_actions.actions() if a.data() == "night")
    night.trigger()
    assert w.map.theme().key == "night" and settings.load().theme == "night"


def test_spots_carry_their_time_to_the_map(window_factory):
    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.map._spots)
    assert w.map._spots[0].when == w._entries["G0CALL"].when


def test_a_new_home_works_out_the_box_again(window_factory):
    """The box's heading came from the old home: it must not stay there to be turned to."""
    import dataclasses
    import re

    w = window_factory()
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: w.heading_box.text() == "52")
    old = w.cfg
    w.cfg = dataclasses.replace(old, home="PM95")
    w._apply_settings(old=old)
    short = re.search(r"(\d+)°", w.short_radio.text()).group(1)
    assert short != "52"
    assert w.heading_box.text() == str(int(short))
    assert w.heading_source.text() == "From G0CALL, short path"


def test_auto_turn_menu_item_matches_the_saved_setting_at_start(window_factory):
    w = window_factory(auto_turn=True)
    assert w.auto_turn.isChecked() and w.auto_turn_action.isChecked()


def test_reopening_the_screen_brings_the_open_one_forward(window_factory):
    from PySide6.QtCore import QCoreApplication, QEvent

    w = window_factory(rotator_port=9)  # nothing listens there
    settings.set_password("vnc", "", "pw")
    w.cfg.vnc_port = 9
    w._open_vnc()
    first = w._vnc
    assert first is not None
    w._open_vnc()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert w._vnc is first and first.isVisible()
    first.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert w._vnc is None


def test_a_port_out_of_range_in_the_settings_file_falls_back(window_factory):
    settings.save(settings.AppSettings(rotator_port=70000, vnc_port=0))
    loaded = settings.load()
    assert loaded.rotator_port == settings.AppSettings().rotator_port
    assert loaded.vnc_port == settings.AppSettings().vnc_port


@pytest.mark.parametrize("args, code, says", [
    (["--help"], 0, "usage: spotator"),
    (["-h"], 0, "usage: spotator"),
    (["--version"], 0, f"Spotator {spotator.__version__}"),
    (["--hlep"], 2, "unrecognized arguments: --hlep"),
])
def test_command_line_options_never_open_the_app(monkeypatch, capsys, args, code, says):
    """Opening the app connects to the rotator, so asking for help must not."""
    def opened(*_args):
        raise AssertionError("the app opened")

    monkeypatch.setattr(app, "QApplication", opened)
    monkeypatch.setattr(app, "MainWindow", opened)
    with pytest.raises(SystemExit) as exit_info:
        app.main(args)
    out = capsys.readouterr()
    assert exit_info.value.code == code
    assert says in out.out + out.err


# ── Beam sweep ──


def test_beam_sweep_opens_from_the_menu_and_the_button(window_factory):
    w = window_factory()
    assert "Beam Sweep…" in menu_texts(w)["Rotator"]
    w.sweep_button.click()
    first = w._sweep_window
    assert first is not None and first.isVisible()
    w._open_sweep()
    assert w._sweep_window is first


def test_a_sweep_holds_off_auto_turn_and_gives_way_to_turn_and_quit(rotator_window):
    import time

    from spotator import sweep

    w, sim = rotator_window(auto_turn=True)
    w.sweeper.meter(0, -80, time.monotonic())
    assert w.sweeper.start(sweep.plan_sector(100, 20), 0)
    w._on_spot_click(SpotClick("G0CALL", 14074000))
    assert wait_until(lambda: "a beam sweep is running" in w.turn_note.text(), 3000)
    assert "M052" not in sim.commands()

    w._turn()  # the Turn box holds G0CALL's heading: an explicit Turn wins
    assert not w.sweeper.running and "another turn" in w.sweeper.status
    assert wait_until(lambda: "M052" in sim.commands(), 2000)

    w.sweeper.meter(0, -80, time.monotonic())
    assert w.sweeper.start(sweep.plan_sector(52, 20), 0)
    w.close()  # quitting mid-sweep stops the rotator first
    assert not w.sweeper.running
    assert wait_until(lambda: "S" in sim.commands(), 2000)
