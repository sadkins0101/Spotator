# SPDX-License-Identifier: GPL-3.0-or-later
"""The Turn hotkey: key mapping everywhere, real Carbon registration on a Mac."""

import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QWidget

from spotator import hotkey
from spotator.hotkey import (
    CMD_KEY,
    CONTROL_KEY,
    OPTION_KEY,
    SHIFT_KEY,
    HotkeyError,
    TurnHotkey,
    mac_combo,
)

# An unlikely combination, so a test never takes a key the user has in use.
RARE = "Meta+Alt+Shift+F19"


def seq(text):
    return QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)


@pytest.mark.parametrize("text, expected", [
    ("Meta+Alt+T", (0x11, CONTROL_KEY | OPTION_KEY)),      # ⌃⌥T, the Mac default
    ("Ctrl+Shift+F19", (0x50, CMD_KEY | SHIFT_KEY)),       # ⌘⇧F19
    ("Meta+Ctrl+Alt+Shift+5", (0x17, CONTROL_KEY | CMD_KEY | OPTION_KEY | SHIFT_KEY)),
    ("Meta+Space", (0x31, CONTROL_KEY)),
])
def test_mac_combo_maps_qt_keys_to_carbon(text, expected):
    assert mac_combo(seq(text)) == expected


def test_mac_combo_without_the_swap_reads_ctrl_as_control():
    assert mac_combo(seq("Ctrl+Alt+T"), ctrl_is_command=False) == (0x11, CONTROL_KEY | OPTION_KEY)


@pytest.mark.parametrize("text, why", [
    ("Alt+T", "Include ⌃ or ⌘"),
    ("Alt+Shift+T", "Include ⌃ or ⌘"),
    ("T", "Include ⌃ or ⌘"),
    ("Meta+Alt+T, Meta+Alt+Y", "one key combination"),
])
def test_mac_combo_needs_control_or_command(text, why):
    with pytest.raises(HotkeyError, match=why):
        mac_combo(seq(text))


def test_mac_combo_refuses_keys_without_a_code():
    combo = QKeySequence(Qt.KeyboardModifier.MetaModifier | Qt.Key.Key_VolumeUp)
    with pytest.raises(HotkeyError, match="can't be a system-wide hotkey"):
        mac_combo(combo)


def test_empty_sequence_turns_the_hotkey_off():
    w = QWidget()
    hk = TurnHotkey(w)
    assert "No Turn hotkey" in hk.set_sequence("")
    assert hk.scope == "off"


@pytest.mark.skipif(sys.platform != "darwin", reason="Carbon hotkeys are macOS only")
def test_mac_registers_system_wide_and_frees_the_key_on_clear():
    w = QWidget()
    first, second = TurnHotkey(w), TurnHotkey(w)
    try:
        assert "from any app" in first.set_sequence(RARE) and first.scope == "global"
        # The same key twice: the second falls back to this window only, and says why.
        status = second.set_sequence(RARE)
        assert second.scope == "window" and "already uses it" in status
        second.clear()
        first.clear()
        assert second.set_sequence(RARE) and second.scope == "global"  # freed
    finally:
        first.clear()
        second.clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="Carbon hotkeys are macOS only")
def test_mac_hotkey_event_reaches_activated():
    w = QWidget()
    hk = TurnHotkey(w)
    fired = []
    hk.activated.connect(lambda: fired.append(True))
    try:
        hk.set_sequence(RARE)
        hotkey_id = hk._carbon[0]
        hotkey._targets[hotkey_id]()  # what the Carbon handler calls for this id
        assert fired == [True]
    finally:
        hk.clear()
    assert hotkey_id not in hotkey._targets
