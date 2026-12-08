# SPDX-License-Identifier: GPL-3.0-or-later
"""macOS touches that need the Objective-C runtime, reached through ctypes (no PyObjC).

Run from Python, the process belongs to Python's own app bundle, so the menu
bar's app menu reads "Python". Renaming the bundle in memory, before Qt starts
Cocoa, makes it read "Spotator". A packaged .app sets the name in its
Info.plist instead, and this does nothing harmful there.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

from PySide6.QtCore import QCoreApplication, QTranslator


def _objc():
    path = ctypes.util.find_library("objc")
    if not path:
        return None
    lib = ctypes.cdll.LoadLibrary(path)
    lib.objc_getClass.restype = ctypes.c_void_p
    lib.objc_getClass.argtypes = [ctypes.c_char_p]
    lib.sel_registerName.restype = ctypes.c_void_p
    lib.sel_registerName.argtypes = [ctypes.c_char_p]
    return lib


def _send(lib, restype, argtypes):
    """objc_msgSend with an exact prototype (arm64 needs one per signature)."""
    proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)
    return proto(("objc_msgSend", lib))


def set_app_name(name: str) -> bool:
    """Names the app in the menu bar. Call before QApplication. True if it was set."""
    if sys.platform != "darwin":
        return False
    try:
        lib = _objc()
        if lib is None:
            return False
        sel = lib.sel_registerName
        obj = _send(lib, ctypes.c_void_p, [])
        make_string = _send(lib, ctypes.c_void_p, [ctypes.c_char_p])
        set_object = _send(lib, None, [ctypes.c_void_p, ctypes.c_void_p])

        bundle = obj(lib.objc_getClass(b"NSBundle"), sel(b"mainBundle"))
        if not bundle:
            return False
        ns_string = lib.objc_getClass(b"NSString")
        value = make_string(ns_string, sel(b"stringWithUTF8String:"), name.encode())
        key = make_string(ns_string, sel(b"stringWithUTF8String:"), b"CFBundleName")
        for getter in (b"localizedInfoDictionary", b"infoDictionary"):
            info = obj(bundle, sel(getter))
            # Both are mutable in practice; check rather than assume.
            responds = _send(lib, ctypes.c_bool, [ctypes.c_void_p])
            if info and responds(info, sel(b"respondsToSelector:"), sel(b"setObject:forKey:")):
                set_object(info, sel(b"setObject:forKey:"), value, key)
        return True
    except (OSError, AttributeError, ValueError):
        return False


class _MenuWording(QTranslator):
    """Qt still labels the app menu's settings item "Preferences..."; macOS 13 and later say "Settings…"."""

    def translate(self, context, source, disambiguation=None, n=-1):
        if context == "MAC_APPLICATION_MENU" and source.startswith("Preferences"):
            return "Settings…"
        # Anything else: None, which reaches Qt as a null string, meaning "not
        # translated". Any Python str, even "", counts as a translation and would
        # blank "Hide %1", "Quit %1" and every other string in the app.
        return None


def install_menu_wording(app: QCoreApplication) -> None:
    if sys.platform == "darwin":
        app._menu_wording = _MenuWording(app)  # kept alive with the app
        app.installTranslator(app._menu_wording)
