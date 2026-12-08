# SPDX-License-Identifier: GPL-3.0-or-later
"""The Turn hotkey: system-wide on macOS, so it works while AetherSDR is in front.

On macOS the hotkey is registered with Carbon's RegisterEventHotKey, through
ctypes. That needs no Accessibility or Input Monitoring permission: the system
hands the app only its own key combination, and nothing else typed. Elsewhere
(and on a Mac if registration fails) it falls back to an ordinary shortcut that
works only while this window is in front.

macOS 15 and later refuse system-wide hotkeys whose only modifiers are ⌥ and
⇧, so a combination must include ⌃ or ⌘.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

IS_MAC = sys.platform == "darwin"
DEFAULT_SEQUENCE = "Meta+Alt+T" if IS_MAC else "Ctrl+Alt+T"
"""Portable text. On a Mac, Qt's "Meta" is ⌃ and "Ctrl" is ⌘, so this is ⌃⌥T there."""


class HotkeyError(ValueError):
    """Why a key combination can't be a system-wide hotkey. The message is for the user."""


# ── macOS key codes (Carbon kVK_*, ANSI layout positions) ──────────────────────

_K = Qt.Key
_MAC_KEYCODES: dict[Qt.Key, int] = {
    _K.Key_A: 0x00, _K.Key_S: 0x01, _K.Key_D: 0x02, _K.Key_F: 0x03, _K.Key_H: 0x04,
    _K.Key_G: 0x05, _K.Key_Z: 0x06, _K.Key_X: 0x07, _K.Key_C: 0x08, _K.Key_V: 0x09,
    _K.Key_B: 0x0B, _K.Key_Q: 0x0C, _K.Key_W: 0x0D, _K.Key_E: 0x0E, _K.Key_R: 0x0F,
    _K.Key_Y: 0x10, _K.Key_T: 0x11, _K.Key_1: 0x12, _K.Key_2: 0x13, _K.Key_3: 0x14,
    _K.Key_4: 0x15, _K.Key_6: 0x16, _K.Key_5: 0x17, _K.Key_Equal: 0x18, _K.Key_9: 0x19,
    _K.Key_7: 0x1A, _K.Key_Minus: 0x1B, _K.Key_8: 0x1C, _K.Key_0: 0x1D,
    _K.Key_BracketRight: 0x1E, _K.Key_O: 0x1F, _K.Key_U: 0x20, _K.Key_BracketLeft: 0x21,
    _K.Key_I: 0x22, _K.Key_P: 0x23, _K.Key_Return: 0x24, _K.Key_Enter: 0x24, _K.Key_L: 0x25,
    _K.Key_J: 0x26, _K.Key_Apostrophe: 0x27, _K.Key_K: 0x28, _K.Key_Semicolon: 0x29,
    _K.Key_Backslash: 0x2A, _K.Key_Comma: 0x2B, _K.Key_Slash: 0x2C, _K.Key_N: 0x2D,
    _K.Key_M: 0x2E, _K.Key_Period: 0x2F, _K.Key_Tab: 0x30, _K.Key_Space: 0x31,
    _K.Key_QuoteLeft: 0x32,
    _K.Key_F1: 0x7A, _K.Key_F2: 0x78, _K.Key_F3: 0x63, _K.Key_F4: 0x76, _K.Key_F5: 0x60,
    _K.Key_F6: 0x61, _K.Key_F7: 0x62, _K.Key_F8: 0x64, _K.Key_F9: 0x65, _K.Key_F10: 0x6D,
    _K.Key_F11: 0x67, _K.Key_F12: 0x6F, _K.Key_F13: 0x69, _K.Key_F14: 0x6B, _K.Key_F15: 0x71,
    _K.Key_F16: 0x6A, _K.Key_F17: 0x40, _K.Key_F18: 0x4F, _K.Key_F19: 0x50, _K.Key_F20: 0x5A,
    _K.Key_Home: 0x73, _K.Key_End: 0x77, _K.Key_PageUp: 0x74, _K.Key_PageDown: 0x79,
    _K.Key_Left: 0x7B, _K.Key_Right: 0x7C, _K.Key_Down: 0x7D, _K.Key_Up: 0x7E,
}

# Carbon modifier bits (Events.h).
CMD_KEY = 0x0100
SHIFT_KEY = 0x0200
OPTION_KEY = 0x0800
CONTROL_KEY = 0x1000


def describe(sequence: str) -> str:
    """How the platform writes it: "⌃⌥T" on a Mac, "Ctrl+Alt+T" elsewhere."""
    return QKeySequence.fromString(sequence, QKeySequence.SequenceFormat.PortableText).toString(
        QKeySequence.SequenceFormat.NativeText)


def mac_combo(sequence: QKeySequence, ctrl_is_command: bool = True) -> tuple[int, int]:
    """(Carbon key code, Carbon modifiers) for one key combination; raises HotkeyError.

    ctrl_is_command: Qt on macOS reports ⌘ as Ctrl and ⌃ as Meta (its default).
    """
    if sequence.count() != 1:
        raise HotkeyError("Use one key combination, such as ⌃⌥T.")
    combo = sequence[0]
    key, mods = combo.key(), combo.keyboardModifiers()
    code = _MAC_KEYCODES.get(key)
    if code is None:
        raise HotkeyError("That key can't be a system-wide hotkey: use a letter, digit, "
                          "F-key, arrow or punctuation key.")
    M = Qt.KeyboardModifier
    command = M.ControlModifier if ctrl_is_command else M.MetaModifier
    control = M.MetaModifier if ctrl_is_command else M.ControlModifier
    bits = 0
    if mods & command:
        bits |= CMD_KEY
    if mods & control:
        bits |= CONTROL_KEY
    if mods & M.AltModifier:
        bits |= OPTION_KEY
    if mods & M.ShiftModifier:
        bits |= SHIFT_KEY
    if not bits & (CMD_KEY | CONTROL_KEY):
        raise HotkeyError("Include ⌃ or ⌘: recent macOS refuses system-wide hotkeys that use "
                          "only ⌥ (or ⌥⇧), and without ⌃ or ⌘ a hotkey would catch ordinary typing.")
    return code, bits


# ── Carbon, through ctypes ─────────────────────────────────────────────────────


def _fourcc(text: str) -> int:
    return int.from_bytes(text.encode("ascii"), "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_OSStatus = ctypes.c_int32
_HandlerProc = ctypes.CFUNCTYPE(_OSStatus, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

_SIGNATURE = _fourcc("SPTR")
_K_EVENT_CLASS_KEYBOARD = _fourcc("keyb")
_K_EVENT_HOTKEY_PRESSED = 5
_K_EVENT_PARAM_DIRECT_OBJECT = _fourcc("----")
_TYPE_EVENT_HOTKEY_ID = _fourcc("hkid")
_EVENT_NOT_HANDLED = -9874
_HOTKEY_EXISTS = -9878

_carbon = None
_handler_ref = None  # the ctypes callback must outlive every registration
_targets: dict[int, Callable[[], None]] = {}
_next_id = 1


def _load_carbon():
    global _carbon
    if _carbon is not None:
        return _carbon
    lib = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    lib.GetApplicationEventTarget.restype = ctypes.c_void_p
    lib.GetApplicationEventTarget.argtypes = []
    lib.InstallEventHandler.restype = _OSStatus
    lib.InstallEventHandler.argtypes = [ctypes.c_void_p, _HandlerProc, ctypes.c_ulong,
                                        ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
                                        ctypes.POINTER(ctypes.c_void_p)]
    lib.RegisterEventHotKey.restype = _OSStatus
    lib.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID,
                                        ctypes.c_void_p, ctypes.c_uint32,
                                        ctypes.POINTER(ctypes.c_void_p)]
    lib.UnregisterEventHotKey.restype = _OSStatus
    lib.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
    lib.GetEventParameter.restype = _OSStatus
    lib.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                      ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                      ctypes.c_void_p]
    _carbon = lib
    return lib


def _on_carbon_event(_call_ref, event, _user_data) -> int:
    try:
        hotkey = _EventHotKeyID()
        status = _carbon.GetEventParameter(
            event, _K_EVENT_PARAM_DIRECT_OBJECT, _TYPE_EVENT_HOTKEY_ID, None,
            ctypes.sizeof(hotkey), None, ctypes.byref(hotkey))
        if status != 0 or hotkey.signature != _SIGNATURE:
            return _EVENT_NOT_HANDLED
        target = _targets.get(hotkey.id)
        if target is None:
            return _EVENT_NOT_HANDLED
        target()
        return 0
    except Exception:  # an exception must never cross back into Carbon
        return _EVENT_NOT_HANDLED


def _install_handler() -> None:
    global _handler_ref
    if _handler_ref is not None:
        return
    lib = _load_carbon()
    proc = _HandlerProc(_on_carbon_event)
    spec = _EventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOTKEY_PRESSED)
    ref = ctypes.c_void_p()
    status = lib.InstallEventHandler(lib.GetApplicationEventTarget(), proc, 1,
                                     ctypes.byref(spec), None, ctypes.byref(ref))
    if status != 0:
        raise HotkeyError(f"macOS refused the hotkey handler (error {status}).")
    _handler_ref = proc


def carbon_register(code: int, modifiers: int, target: Callable[[], None]) -> tuple[int, ctypes.c_void_p]:
    """Registers one system-wide hotkey; returns (id, ref) for carbon_unregister. Raises HotkeyError."""
    global _next_id
    _install_handler()
    lib = _load_carbon()
    hotkey_id = _next_id
    _next_id += 1
    ref = ctypes.c_void_p()
    status = lib.RegisterEventHotKey(code, modifiers, _EventHotKeyID(_SIGNATURE, hotkey_id),
                                     lib.GetApplicationEventTarget(), 0, ctypes.byref(ref))
    if status == _HOTKEY_EXISTS:
        raise HotkeyError("another app already uses it")
    if status != 0:
        raise HotkeyError(f"macOS refused it (error {status})")
    _targets[hotkey_id] = target
    return hotkey_id, ref


def carbon_unregister(hotkey_id: int, ref: ctypes.c_void_p) -> None:
    _targets.pop(hotkey_id, None)
    if _carbon is not None and ref:
        _carbon.UnregisterEventHotKey(ref)


# ── Qt side ────────────────────────────────────────────────────────────────────


class TurnHotkey(QObject):
    """One hotkey for the main window. `activated` fires on the Qt main thread."""

    activated = Signal()

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._carbon: tuple[int, ctypes.c_void_p] | None = None
        self._shortcut: QShortcut | None = None
        self.scope = "off"
        """"global", "window" or "off"."""
        self.status = ""

    def set_sequence(self, text: str) -> str:
        """Replaces the hotkey ("" turns it off). Returns a status line for the user."""
        self.clear()
        text = text.strip()
        if not text:
            self.status = "No Turn hotkey: set one in Settings."
            return self.status
        sequence = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
        shown = describe(text)
        if IS_MAC:
            try:
                code, modifiers = mac_combo(sequence)
                self._carbon = carbon_register(code, modifiers, self.activated.emit)
                self.scope = "global"
                self.status = f"Hotkey {shown} presses Turn, from any app."
                return self.status
            except (HotkeyError, OSError, AttributeError) as exc:
                why = f"{shown} can't work from other apps: {exc}."
        else:
            why = "System-wide hotkeys are built only for macOS so far."
        self._shortcut = QShortcut(sequence, self._window)
        self._shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._shortcut.activated.connect(self.activated.emit)
        self.scope = "window"
        self.status = f"{why} Hotkey {shown} presses Turn while this window is in front."
        return self.status

    def clear(self) -> None:
        if self._carbon is not None:
            carbon_unregister(*self._carbon)
            self._carbon = None
        if self._shortcut is not None:
            self._shortcut.setEnabled(False)
            self._shortcut.deleteLater()
            self._shortcut = None
        self.scope = "off"
