# SPDX-License-Identifier: GPL-3.0-or-later
#
# Cases ported from AetherSDR's tests/dx_spot_line_parser_test.cpp
# (https://github.com/aethersdr/AetherSDR).
# Copyright (C) 2024-2026 AetherSDR Contributors
# Copyright (C) 2026 the Spotator contributors
# Both under the GNU General Public License, version 3 or later. See NOTICE.
"""The "DX de" line parser, the login prompt and line cleaning."""

import pytest

from spotator.dxspot import (
    clean_line,
    extract_report_snr,
    is_gocluster_banner,
    is_login_prompt,
    parse_spot_line,
    strip_telnet_iac,
)

# ── Servers that predate GoCluster ──


def test_dxspider():
    s = parse_spot_line("DX de W3LPL:     14025.0  JA1ABC       CW big signal       1824Z")
    assert s is not None
    assert s.spotter == "W3LPL"
    assert s.freq_khz == pytest.approx(14025.0)
    assert s.freq_hz == 14_025_000
    assert s.dx_call == "JA1ABC"
    assert s.comment == "CW big signal"
    assert s.utc_hhmm == (18, 24)
    assert s.snr is None
    assert (s.dx_grid, s.confidence, s.path_glyph) == ("", "", "")


def test_dxspider_grid_after_time_and_ar_cluster_state():
    # DXSpider's set/dxgrid locator and AR-Cluster's state follow the time.
    s = parse_spot_line("DX de K1TTT:     21025.0  VP8LP        up 2                           1305Z FN32")
    assert s is not None and s.comment == "up 2" and s.utc_hhmm == (13, 5)
    s = parse_spot_line("DX de N6TV:      7012.0  K1XYZ        599 tnx QSO               0230Z CA")
    assert s is not None and s.comment == "599 tnx QSO"


def test_cc_cluster_padding_collapsed():
    s = parse_spot_line("DX de W1AW:      28074.0  ZL1ABC       FT8   loud   in   NE          2101Z")
    assert s is not None and s.comment == "FT8 loud in NE"


def test_rbn_cw_and_ft8():
    s = parse_spot_line("DX de W3LPL-#:   14025.0  JA1ABC       CW    22 dB  25 WPM  CQ      1824Z")
    assert s is not None
    assert s.comment == "CW 22 dB 25 WPM CQ"
    assert s.snr == 22
    s = parse_spot_line("DX de KM3T-#:    14074.0  W1AW         FT8   -12 dB  CQ          1824Z")
    assert s is not None and s.snr == -12


def test_lowercase():
    s = parse_spot_line("dx de w3lpl:     3525.5  ja1abc       cw                          0001z")
    assert s is not None and s.freq_khz == pytest.approx(3525.5)


def test_comment_ending_in_grid_and_letter_is_left_alone():
    s = parse_spot_line("DX de W3LPL:     14025.0  JA1ABC       QSL via FN31 V              1824Z")
    assert s is not None
    assert s.comment == "QSL via FN31 V"
    assert s.dx_grid == "" and s.confidence == ""


def test_non_spots_rejected():
    assert parse_spot_line("Hello N0CALL, this is N2WQ-2") is None
    assert parse_spot_line("DX de W3LPL:     0.0  JA1ABC       CW                          1824Z") is None


# ── GoCluster's shipped 76-column layout: the tail is the last 15 columns ──


def test_gocluster():
    s = parse_spot_line("DX de W1ABC:     14074.00  K1XYZ       FT8 -12 dB             > FN31 V 1830Z", True)
    assert s is not None
    assert s.spotter == "W1ABC"
    assert s.freq_khz == pytest.approx(14074.0)
    assert s.dx_call == "K1XYZ"
    assert s.comment == "FT8 -12 dB"
    assert s.dx_grid == "FN31"
    assert s.confidence == "V"
    assert s.path_glyph == ">"
    assert s.utc_hhmm == (18, 30)
    assert s.snr == -12


def test_gocluster_blank_tail():
    s = parse_spot_line("DX de N2WQ-2-#:    7025.0  JA1ABC      CW 23 dB 25 WPM CQ              0102Z", True)
    assert s is not None
    assert s.comment == "CW 23 dB 25 WPM CQ"
    assert (s.dx_grid, s.confidence, s.path_glyph) == ("", "", "")
    assert s.utc_hhmm == (1, 2)
    assert s.snr == 23


def test_gocluster_derived_grid_and_unverified():
    s = parse_spot_line("DX de KM3T-#:     14074.0  W1AW        FT8 +3 dB              = fn42 ? 2359Z", True)
    assert s is not None
    assert s.dx_grid == "fn42"  # lower case: the cluster worked it out
    assert s.confidence == "?"
    assert s.snr == 3


def test_gocluster_empty_comment():
    s = parse_spot_line("DX de W1ABC:       1840.0  VP8LP                              > GD18 C 1200Z", True)
    assert s is not None
    assert s.comment == ""
    assert s.dx_call == "VP8LP"
    assert s.confidence == "C"


def test_gocluster_fallback_and_trailing_space():
    # A gated line that isn't GoCluster-shaped falls back to the generic parse.
    s = parse_spot_line("DX de W3LPL:     14025.0  JA1ABC       CW big signal       1824Z", True)
    assert s is not None and s.comment == "CW big signal" and s.dx_grid == "" and s.confidence == ""
    # Trailing whitespace (a stripped BEL) does not hide the anchored tail.
    s = parse_spot_line("DX de KM3T-#:     14074.0  W1AW        FT8 +3 dB              = fn42 ? 2359Z  ", True)
    assert s is not None and s.confidence == "?" and s.comment == "FT8 +3 dB"


def test_gocluster_line_ungated_keeps_tail_in_comment():
    s = parse_spot_line("DX de W1ABC:     14074.00  K1XYZ       FT8 -12 dB             > FN31 V 1830Z", False)
    assert s is not None
    assert s.comment == "FT8 -12 dB > FN31 V"
    assert s.confidence == ""


def test_gocluster_banner():
    assert is_gocluster_banner("N2WQ-2 GoCluster DX Cluster")
    assert is_gocluster_banner("GoCluster")
    assert not is_gocluster_banner("Hello, this is W3LPL-2 running DXSpider V1.57 build 594")


# ── Skimmer reports ──


@pytest.mark.parametrize("comment, snr", [
    ("CW 23 dB 25 WPM CQ", 23),
    ("FT8 +12 dB", 12),
    ("RTTY 0 dB", 0),  # zero is a reading
    ("CW 9 DB 18 WPM CQ", 9),
    ("big sig 20 dB over S9", None),  # not from free text
    ("599 tnx", None),
    ("CW 23 dBm", None),
    ("", None),
])
def test_report_snr(comment, snr):
    assert extract_report_snr(comment) == snr


# ── The client's line handling (DxClusterClient.cpp) ──


@pytest.mark.parametrize("line, prompt", [
    ("login:", True),
    ("Please enter your call:", True),
    ("Enter your callsign", True),
    ("your call>", True),
    ("Callsign:", True),
    ("DX de W3LPL:     14025.0  JA1ABC       CW big signal       1824Z", False),
    ("Welcome to the cluster", False),
])
def test_login_prompt(line, prompt):
    assert is_login_prompt(line) is prompt


def test_telnet_negotiation_is_stripped_and_a_partial_one_waits():
    buf = bytearray(b"\xff\xfb\x01login: \xff\xfd")
    strip_telnet_iac(buf)
    assert bytes(buf) == b"login: \xff\xfd"  # the last IAC is incomplete: kept for now
    buf += b"\x03"
    strip_telnet_iac(buf)
    assert bytes(buf) == b"login: "


def test_control_characters_are_dropped_but_tabs_kept():
    assert clean_line(b"DX de W1AW:  14025.0  K1ABC  CW  1830Z \x07\r") == "DX de W1AW:  14025.0  K1ABC  CW  1830Z"
    assert clean_line(b"a\tb\x85c") == "a\tbc"
    assert clean_line(b"  \x07 ") == ""
