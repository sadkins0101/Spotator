# SPDX-License-Identifier: GPL-3.0-or-later
import struct

import pytest

from spotator import rfb
from spotator.vncauth import vnc_auth_response

CHALLENGE = bytes(range(16))
SERVER_PIXEL_FORMAT = bytes(16)


def server_init(width=4, height=3, name=b"ARCO"):
    return struct.pack(">HH", width, height) + SERVER_PIXEL_FORMAT + struct.pack(">I", len(name)) + name


def client_after_init(width=4, height=3):
    return (rfb.set_pixel_format() + rfb.set_encodings()
            + rfb.framebuffer_update_request(False, 0, 0, width, height))


def raw_rect(x, y, w, h, pixels):
    return struct.pack(">HHHHi", x, y, w, h, rfb.ENCODING_RAW) + pixels


def copy_rect(x, y, w, h, sx, sy):
    return struct.pack(">HHHHi", x, y, w, h, rfb.ENCODING_COPYRECT) + struct.pack(">HH", sx, sy)


def update(*rects):
    return struct.pack(">BxH", 0, len(rects)) + b"".join(rects)


PIXELS_2x1 = bytes([1, 2, 3, 0, 4, 5, 6, 0])

# A whole 3.8 session as the server sends it, VNC auth succeeding.
SERVER_38 = (
    b"RFB 003.008\n"
    + bytes([1, rfb.SECURITY_VNC])
    + CHALLENGE
    + struct.pack(">I", 0)
    + server_init()
    + update(raw_rect(0, 0, 2, 1, PIXELS_2x1), copy_rect(2, 2, 2, 1, 0, 0))
)
CLIENT_38 = (
    b"RFB 003.008\n"
    + bytes([rfb.SECURITY_VNC])
    + vnc_auth_response("ARCO", CHALLENGE)
    + b"\x01"
    + client_after_init()
)
EVENTS_38 = [
    rfb.Connected(4, 3, "ARCO"),
    rfb.RawRect(0, 0, 2, 1, PIXELS_2x1),
    rfb.CopyRect(2, 2, 2, 1, 0, 0),
    rfb.UpdateDone(),
]


def run(stream, password="ARCO", chunk=None):
    proto = rfb.RfbProtocol(password)
    out, events = bytearray(), []
    step = chunk or len(stream)
    for i in range(0, len(stream), step):
        o, e = proto.feed(stream[i:i + step])
        out += o
        events += e
    return proto, bytes(out), events


def test_full_38_session_in_one_read():
    proto, out, events = run(SERVER_38)
    assert out == CLIENT_38
    assert events == EVENTS_38
    assert proto.connected and (proto.width, proto.height, proto.name) == (4, 3, "ARCO")


@pytest.mark.parametrize("chunk", [1, 2, 3, 5, 7, 13])
def test_any_split_gives_the_same_result(chunk):
    _, out, events = run(SERVER_38, chunk=chunk)
    assert out == CLIENT_38
    assert events == EVENTS_38


def test_wrong_password_38_carries_the_servers_reason():
    stream = (b"RFB 003.008\n" + bytes([1, 2]) + CHALLENGE
              + struct.pack(">I", 1) + struct.pack(">I", 21) + b"Authentication failed")
    proto, _, events = run(stream, password="WRONG")
    assert events == [rfb.Failed("the password was refused: Authentication failed")]
    assert proto.closed


def test_wrong_password_37_has_no_reason():
    stream = b"RFB 003.007\n" + bytes([1, 2]) + CHALLENGE + struct.pack(">I", 1)
    _, out, events = run(stream)
    assert out.startswith(b"RFB 003.007\n")
    assert events == [rfb.Failed("the password was refused")]


def test_version_33_vnc_auth():
    stream = (b"RFB 003.003\n" + struct.pack(">I", 2) + CHALLENGE + struct.pack(">I", 0)
              + server_init())
    _, out, events = run(stream)
    assert out == (b"RFB 003.003\n" + vnc_auth_response("ARCO", CHALLENGE) + b"\x01"
                   + client_after_init())
    assert events == [rfb.Connected(4, 3, "ARCO")]


def test_version_33_none():
    _, out, events = run(b"RFB 003.003\n" + struct.pack(">I", 1) + server_init())
    assert out == b"RFB 003.003\n" + b"\x01" + client_after_init()
    assert events == [rfb.Connected(4, 3, "ARCO")]


def test_version_33_refusal_reason():
    stream = b"RFB 003.003\n" + struct.pack(">I", 0) + struct.pack(">I", 4) + b"busy"
    _, _, events = run(stream)
    assert events == [rfb.Failed("the server refused the connection: busy")]


def test_version_37_none_has_no_security_result():
    _, out, events = run(b"RFB 003.007\n" + bytes([1, 1]) + server_init())
    assert out == b"RFB 003.007\n" + b"\x01" + b"\x01" + client_after_init()
    assert events == [rfb.Connected(4, 3, "ARCO")]


def test_version_38_none_reads_the_security_result():
    stream = b"RFB 003.008\n" + bytes([1, 1]) + struct.pack(">I", 0) + server_init()
    _, out, events = run(stream)
    assert out == b"RFB 003.008\n" + b"\x01" + b"\x01" + client_after_init()
    assert events == [rfb.Connected(4, 3, "ARCO")]


def test_none_preferred_when_both_offered():
    _, out, _ = run(b"RFB 003.008\n" + bytes([2, 2, 1]))
    assert out == b"RFB 003.008\n" + bytes([1])


def test_zero_security_types_gives_the_reason():
    stream = b"RFB 003.008\n" + b"\x00" + struct.pack(">I", 20) + b"Too many connections"
    _, _, events = run(stream)
    assert events == [rfb.Failed("the server refused the connection: Too many connections")]


def test_unsupported_security_types():
    _, _, events = run(b"RFB 003.008\n" + bytes([2, 16, 19]))
    assert len(events) == 1 and isinstance(events[0], rfb.Failed)
    assert "[16, 19]" in events[0].reason


@pytest.mark.parametrize(
    ("server", "client"),
    [
        (b"RFB 003.889\n", b"RFB 003.008\n"),  # Apple
        (b"RFB 004.001\n", b"RFB 003.008\n"),
        (b"RFB 005.000\n", b"RFB 003.008\n"),
        (b"RFB 003.005\n", b"RFB 003.003\n"),
        (b"RFB 003.007\n", b"RFB 003.007\n"),
    ],
)
def test_version_choice(server, client):
    _, out, events = run(server)
    assert out == client and events == []


@pytest.mark.parametrize("greeting", [b"HTTP/1.1 400", b"RFB 002.000\n", b"RFB 3.8\n\n\n\n\n"])
def test_bad_greetings_fail(greeting):
    proto, out, events = run(greeting)
    assert out == b""
    assert len(events) == 1 and isinstance(events[0], rfb.Failed)
    assert proto.closed


def connected_proto():
    proto = rfb.RfbProtocol("ARCO")
    proto.feed(b"RFB 003.008\n" + bytes([1, 1]) + struct.pack(">I", 0) + server_init())
    assert proto.connected
    return proto


def test_desktop_size_resizes():
    proto = connected_proto()
    rect = struct.pack(">HHHHi", 0, 0, 800, 480, rfb.ENCODING_DESKTOP_SIZE)
    _, events = proto.feed(update(rect))
    assert events == [rfb.Resized(800, 480), rfb.UpdateDone()]
    assert (proto.width, proto.height) == (800, 480)


def test_empty_update_is_done():
    proto = connected_proto()
    assert proto.feed(update())[1] == [rfb.UpdateDone()]


def test_bell_colour_map_and_cut_text_are_handled():
    proto = connected_proto()
    colour_map = struct.pack(">BxHH", 1, 0, 2) + bytes(12)
    cut_text = struct.pack(">B3xI", 3, 5) + b"hello"
    stream = colour_map + b"\x02" + cut_text + update()
    events = []
    for i in range(len(stream)):
        events += proto.feed(stream[i:i + 1])[1]
    assert events == [rfb.Bell(), rfb.UpdateDone()]
    assert proto.connected


def test_unknown_message_type_fails():
    proto = connected_proto()
    _, events = proto.feed(b"\x7f")
    assert events == [rfb.Failed("the server sent unknown message type 127")]


def test_rect_outside_the_screen_fails():
    proto = connected_proto()
    _, events = proto.feed(update(raw_rect(3, 0, 2, 1, PIXELS_2x1)))
    assert len(events) == 1 and isinstance(events[0], rfb.Failed)


def test_unrequested_encoding_fails():
    proto = connected_proto()
    rect = struct.pack(">HHHHi", 0, 0, 1, 1, 16)  # ZRLE
    _, events = proto.feed(update(rect))
    assert events == [rfb.Failed("the server used encoding 16, which was not asked for")]


def test_nothing_after_close():
    proto, _, _ = run(b"RFB 002.000\n")
    assert proto.feed(b"anything") == (b"", [])


def test_message_builders():
    assert rfb.pointer_event(1, 10, 20) == bytes([5, 1, 0, 10, 0, 20])
    assert rfb.pointer_event(0, -5, 70000) == bytes([5, 0, 0, 0, 0xFF, 0xFF])
    assert rfb.key_event(True, 0xFF0D) == bytes([4, 1, 0, 0, 0, 0, 0xFF, 0x0D])
    assert rfb.key_event(False, 0x31) == bytes([4, 0, 0, 0, 0, 0, 0, 0x31])
    assert rfb.framebuffer_update_request(True, 0, 0, 800, 480) == bytes([3, 1, 0, 0, 0, 0, 3, 0x20, 1, 0xE0])
    assert rfb.set_pixel_format() == bytes([0, 0, 0, 0, 32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0])
    assert rfb.set_encodings() == bytes([2, 0, 0, 3]) + struct.pack(">iii", 1, 0, -223)
