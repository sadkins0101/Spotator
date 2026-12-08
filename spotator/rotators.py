# SPDX-License-Identifier: GPL-3.0-or-later
"""The rotator models Spotator knows. Each speaks Yaesu GS-232A over TCP.

A model brings its name for the status line, its usual port, a setup note for
Settings, and its extras (the ARCO's screen over VNC). Adding a controller that
speaks GS-232A over the network is one more entry here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RotatorModel:
    key: str
    """Stored in settings; never shown."""
    name: str
    """Shown in Settings and the status line: "Connected to microHAM ARCO at …"."""
    short: str
    """For buttons and menus: "ARCO screen…"."""
    default_port: int
    setup: str
    """How to switch the controller's GS-232A server on, for Settings."""
    connect_hint: str
    """Added to a failed-connection status."""
    has_screen: bool = False
    """It shows its own screen over VNC."""


MICROHAM_ARCO = RotatorModel(
    key="microham-arco",
    name="microHAM ARCO",
    short="ARCO",
    default_port=4001,
    setup=("On the ARCO's LAN tab, tick CONTROL PROTOCOL, set it to Yaesu GS-232A, and use the "
           "port shown there. The ARCO takes four connections at once, so other GS-232A "
           "programs can stay connected too."),
    connect_hint="Is CONTROL PROTOCOL ticked in the ARCO's LAN menu?",
    has_screen=True,
)

MODELS: tuple[RotatorModel, ...] = (MICROHAM_ARCO,)
DEFAULT_MODEL = MICROHAM_ARCO.key


def model(key: str) -> RotatorModel:
    """The model stored under key; the default for an unknown or empty key."""
    return next((m for m in MODELS if m.key == key), MICROHAM_ARCO)
