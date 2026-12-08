# SPDX-License-Identifier: GPL-3.0-or-later
"""The GS-232A encoder is the safety layer: what it refuses never reaches a rotator."""
import pytest

from spotator import gs232a as g
from spotator.gs232a import CommandClass


@pytest.mark.parametrize("text", ["O", "O2", "F", "F2", "Z", "T", "N", "P36", "P45", "M090,180",
                                  "o", "f2", "C O", "M1Z0"])
def test_calibration_mode_and_sequence_commands_are_never_sent(text):
    assert g.classify(text) is CommandClass.FORBIDDEN
    with pytest.raises(g.ForbiddenCommandError):
        g.Command(text)
    with pytest.raises(g.ForbiddenCommandError):
        g.encode(text, allow_motion=True, allow_unknown=True)


@pytest.mark.parametrize("text", ["C\rR", "C\nM090", "S\r", "M090\x00", "C²"])
def test_control_and_non_ascii_characters_are_refused(text):
    """A CR or LF inside the text would smuggle in a second command."""
    with pytest.raises(g.InvalidCommandError):
        g.encode(text, allow_motion=True, allow_unknown=True)


@pytest.mark.parametrize("text", ["M090", "R", "L", "U", "D", "W090 010", "X2", "m090", "CR"])
def test_anything_that_can_move_needs_allow_motion(text):
    assert g.classify(text) is CommandClass.MOTION
    with pytest.raises(g.MotionNotAllowedError):
        g.encode(text)
    assert g.encode(text, allow_motion=True) == text.encode() + b"\r"


def test_reads_and_stops_need_no_permission():
    for text in ("C", "C2", "B", "H", "c2"):
        assert g.classify(text) is CommandClass.READ
        assert g.encode(text) == text.encode() + b"\r"
    for text in ("S", "A", "E"):
        assert g.classify(text) is CommandClass.STOP
        assert g.encode(text, b"\r\n") == text.encode() + b"\r\n"


def test_padded_or_unknown_text_needs_allow_unknown():
    for text in (" C", "C2 ", "Q"):
        assert g.classify(text) is CommandClass.UNKNOWN
        with pytest.raises(g.UnknownCommandNotAllowedError):
            g.encode(text)


def test_goto_azimuth_range_and_types():
    assert g.goto_azimuth(0).text == "M000"
    assert g.goto_azimuth(450).text == "M450"
    for bad in (-1, 451, True, 90.0, "90"):
        with pytest.raises(g.InvalidCommandError):
            g.goto_azimuth(bad)  # type: ignore[arg-type]


def test_a_tampered_command_is_still_caught_when_encoded():
    cmd = g.Command("C")
    object.__setattr__(cmd, "text", "O")
    with pytest.raises(g.ForbiddenCommandError):
        g.encode(cmd)


def test_only_cr_lf_or_crlf_end_a_command():
    for bad in (b"", b";", b"\r\r", "LFCR"):
        with pytest.raises(g.InvalidCommandError):
            g.encode("C", bad)


def test_two_replies_run_together_are_not_read_as_one():
    assert g.decode_reply("C2", b"+0090+0010\r").kind is g.ReplyKind.AZ_EL
    assert g.decode_reply("C2", b"+0090\r+0010\r").kind is g.ReplyKind.OTHER
