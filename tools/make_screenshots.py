# SPDX-License-Identifier: GPL-3.0-or-later
"""Makes the README's screenshots, docs/screenshot.png and docs/beam-sweep.png.

    .venv/bin/python tools/make_screenshots.py            # writes into docs/
    .venv/bin/python tools/make_screenshots.py --out DIR  # or into DIR

Everything in the pictures is staged, with the test suite's own fakes: the ARCO-like
rotator simulator and an antenna with its best heading 17° off, both on a sped-up clock;
a local TCI server sending S-meter readings; two local cluster servers, for the Cluster
and RBN lights; a faked QRZ; and test callsigns. No real settings, keychain, rotator,
radio or network is used. Windows stay off screen. Run it on a Mac for the macOS look.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_HOME = tempfile.mkdtemp(prefix="spotator-shots-")
atexit.register(shutil.rmtree, _HOME, True)
os.environ["HOME"] = _HOME
os.environ["QT_QPA_PLATFORM"] = "cocoa" if sys.platform == "darwin" else "offscreen"
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import conftest  # noqa: E402  first: temporary settings and caches, an in-memory keyring
import sweep_rig  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from sim import Gs232aSimulator, SimConfig  # noqa: E402
from sweep_rig import ARCO, FakeTci, ScaledClock  # noqa: E402
from test_app import RECORDS, fake_qrz, record  # noqa: E402
from test_cluster import FakeNode  # noqa: E402

from spotator import geo, settings, sweep, themes  # noqa: E402
from spotator.app import LEVEL_NAMES, MainWindow  # noqa: E402
from spotator.callbook import Callbook, Credentials  # noqa: E402
from spotator.dxspot import parse_spot_line  # noqa: E402
from spotator.sources import CLUSTER, RBN  # noqa: E402
from spotator.sweepview import SweepWindow, save_history  # noqa: E402
from spotator.tci import SpotClick  # noqa: E402

parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
parser.add_argument("--out", type=Path, default=ROOT / "docs", help="folder to write into (default: docs/)")
out = parser.parse_args().out
out.mkdir(parents=True, exist_ok=True)


def beam_30(heading: float, best: float) -> float:
    """An antenna 30° wide at -3 dB, with a back lobe 18 dB down."""
    d = sweep.circular_distance(heading, best)
    main = -3 * (d / 15) ** 2 if d <= 45 else -40
    back = -18 - 3 * ((180 - d) / 30) ** 2 if d >= 120 else -40
    return max(main, back, -28)


sweep_rig.pattern = beam_30
wait = conftest.wait_until
SCALE = 14
REPORTED, TRUE_BEST = 275, 258

lat, lon = geo.destination(*geo.grid_to_latlon("FN31pr"), REPORTED, 3800)
RECORDS["W6CALL"] = record("W6CALL", round(lat, 4), round(lon, 4), fname="Sam", name="Rivera", country="USA")
RECORDS["VK2CALL"] = record("VK2CALL", -33.87, 151.21, fname="Alex", name="Brown", addr2="Sydney",
                            country="Australia")
RECORDS["PY2CALL"] = record("PY2CALL", -23.55, -46.63, fname="Ana", name="Souza", addr2="São Paulo",
                            country="Brazil")

# The rotator and the meter on one sped-up clock.
clock = ScaledClock(SCALE)
loop = asyncio.new_event_loop()
sim = Gs232aSimulator(SimConfig(**dict(ARCO, azimuth=210.0, mech_start=210.0)), clock=clock)
threading.Thread(target=loop.run_forever, daemon=True).start()
asyncio.run_coroutine_threadsafe(sim.start(), loop).result(5)
tci = FakeTci(sim.rotator, clock, TRUE_BEST, noise=0.6).__enter__()

settings.save(settings.AppSettings(home="FN31pr", tci_url=f"ws://127.0.0.1:{tci.port}", tiles=False,
                                   rotator_host="", turn_hotkey=""))
# Four earlier sweeps from all round, each best 17° anticlockwise of the reported heading:
# this one makes five, and the turn offset is offered.
save_history([sweep.Record(1.0, call, rep, (rep - 17) % 360, 3.5, False)
              for call, rep in (("JA1CALL", 334), ("G0CALL", 52), ("ZS6CALL", 110), ("PY2CALL", 160))])

w = MainWindow()
w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
w.runner.set_callbook(Callbook(Credentials("me", "pw"), None, fetch=fake_qrz))
link = w.rotator
link._mono = clock
link.POLL_IDLE_MS, link.POLL_TURNING_MS, link.POLL_SWEEP_MS = (max(5, int(ms / SCALE)) for ms in (1000, 500, 250))
w.sweeper.clock = clock
w.tci._clock = clock
w.sweeper.TICK_MS = max(5, int(100 / SCALE))
w.sweeper._still_since = clock()
w.resize(1200, 940)
w.show()
link.connect_to("127.0.0.1", sim.lan_port)
assert wait(lambda: link.connected and link.heading == 210, 4000)
assert wait(lambda: w.tci_status.text().startswith("TCI: Listening"), 4000), w.tci_status.text()
assert wait(lambda: w.sweeper.meters.heard(clock()) != [], 4000)

# Cluster and RBN, both live.
nodes = {CLUSTER: FakeNode(), RBN: FakeNode()}
for kind, node in nodes.items():
    f = w.feed.feeds[kind]
    f.host, f.port, f.callsign = "127.0.0.1", node.port, "N0CALL"
    assert w.feed.connect_feed(kind) is None
    assert wait(lambda node=node: node.received.startswith(b"N0CALL"), 3000)


def line(spotter: str, khz: float, call: str, comment: str, utc: str) -> bytes:
    text = f"DX de {spotter + ':':<10}{khz:>9.1f}  {call:<13}{comment:<31}{utc}Z"
    assert parse_spot_line(text) is not None, text
    return (text + "\r\n").encode()


cluster = [("W1CALL", 14074.0, "VP8CALL", "FT8 -12 dB", "2141"), ("K2CALL", 21074.0, "BY1CALL", "FT8", "2142"),
           ("N3CALL", 14205.0, "VK6CALL", "LP 5/9", "2143"), ("W4CALL", 28480.0, "PY7CALL", "59 SP", "2143"),
           ("K5CALL", 21300.0, "ZS1CALL", "nice sig", "2144"), ("W1CALL", 14195.0, "EA8CALL", "up 5", "2144"),
           ("N2CALL", 7074.0, "UN7CALL", "FT8", "2145"), ("K1CALL", 14230.0, "LU1CALL", "", "2145"),
           ("W2CALL", 18100.0, "UA9CALL", "FT8", "2146"), ("K3CALL", 14250.0, "KH6CALL", "", "2146"),
           ("W5CALL", 14025.0, "VE7CALL", "CQ", "2147"), ("N1CALL", 10136.0, "9V1CALL", "FT8", "2147")]
skimmed = [("K1CALL-#", 14010.0, "ZL2CALL", "CW    18 dB  24 WPM  CQ", "2141"),
           ("W3CALL-#", 7012.0, "OH2CALL", "CW    22 dB  26 WPM  CQ", "2142"),
           ("K9CALL-#", 21020.0, "5B4CALL", "CW    15 dB  22 WPM  CQ", "2143"),
           ("N7CALL-#", 14035.0, "HS0CALL", "CW    12 dB  28 WPM  CQ", "2144"),
           ("K1CALL-#", 28030.0, "CE3CALL", "CW    20 dB  25 WPM  CQ", "2145")]
nodes[CLUSTER].send(b"".join(line(*s) for s in cluster))
nodes[RBN].send(b"".join(line(*s) for s in skimmed))
assert wait(lambda: all(w.lights[k].text() == f"{k}: live" for k in (CLUSTER, RBN)), 4000), \
    [w.lights[k].text() for k in (CLUSTER, RBN)]

# A few spots clicked in AetherSDR, for the history.
for call, hz in (("PY2CALL", 28_480_000), ("VK2CALL", 14_205_000), ("JA1CALL", 21_074_000),
                 ("G0CALL", 14_074_000)):
    w._on_spot_click(SpotClick(call, hz))
    assert wait(lambda call=call: w._selected == call and not w._entries[call].pending, 3000)

# The sweep window, made here so it stays off screen; then a sweep around W6CALL's reported heading.
sw = SweepWindow(w.sweeper, w.rotator, w, w._sweep_reported)
sw.offsetChosen.connect(w._on_offset_chosen)
sw.set_theme(themes.resolve(w.cfg.theme))
sw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
w._sweep_window = sw
sw.resize(600, 820)
sw.on_click_box.setChecked(True)
sw.show()
w._on_spot_click(SpotClick("W6CALL", 14_025_000))
assert wait(lambda: w.sweeper.running, 4000), w.turn_note.text()
assert wait(lambda: not w.sweeper.running, 30_000), w.sweeper.status
print("sweep:", w.sweeper.status)
print("offset line:", sw.history_note.text())
wait(lambda: False, 300)
sw.grab().save(str(out / "beam-sweep.png"))
sw.turn_to_best()
assert wait(lambda: w.motion_label.text().startswith("Arrived at"), 10_000), w.motion_label.text()

w.level_buttons.button(LEVEL_NAMES.index("World")).click()
wait(lambda: False, 300)
w.grab().save(str(out / "screenshot.png"))
print("wrote", out / "screenshot.png", "and", out / "beam-sweep.png")

w.close()
for node in nodes.values():
    node.close()
tci.__exit__(None, None, None)
asyncio.run_coroutine_threadsafe(sim.stop(), loop).result(5)
