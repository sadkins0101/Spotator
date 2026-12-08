# SPDX-License-Identifier: GPL-3.0-or-later
import shutil
import subprocess

import pytest

from spotator.vncauth import des_encrypt_block, vnc_auth_response, vnc_key


@pytest.mark.parametrize(
    ("key", "plain", "cipher"),
    [
        # The worked example in J. Orlin Grabbe, "The DES Algorithm Illustrated".
        ("133457799BBCDFF1", "0123456789ABCDEF", "85E813540F0AB405"),
        # Published test vectors.
        ("0E329232EA6D0D73", "8787878787878787", "0000000000000000"),
        ("0000000000000000", "0000000000000000", "8CA64DE9C1B123A7"),
    ],
)
def test_des_known_vectors(key, plain, cipher):
    got = des_encrypt_block(bytes.fromhex(key), bytes.fromhex(plain))
    assert got.hex().upper() == cipher


def test_des_rejects_wrong_sizes():
    with pytest.raises(ValueError):
        des_encrypt_block(b"short", bytes(8))
    with pytest.raises(ValueError):
        des_encrypt_block(bytes(8), b"short")


def test_vnc_key_reverses_each_byte_and_pads():
    # "A" = 0x41 = 01000001 -> 10000010 = 0x82; "R" 0x52 -> 0x4A;
    # "C" 0x43 -> 0xC2; "O" 0x4F -> 0xF2; then four zero bytes.
    assert vnc_key("ARCO") == bytes.fromhex("824AC2F200000000")


def test_vnc_password_uses_only_eight_characters():
    challenge = bytes(range(16))
    assert vnc_auth_response("123456789", challenge) == vnc_auth_response("12345678", challenge)
    assert vnc_auth_response("1234567", challenge) != vnc_auth_response("12345678", challenge)


def test_vnc_response_is_two_des_blocks():
    challenge = bytes(range(16))
    key = vnc_key("ARCO")
    expected = des_encrypt_block(key, challenge[:8]) + des_encrypt_block(key, challenge[8:])
    assert vnc_auth_response("ARCO", challenge) == expected


def test_vnc_challenge_must_be_16_bytes():
    with pytest.raises(ValueError):
        vnc_auth_response("ARCO", bytes(15))


def _openssl_des_ecb(key: bytes, data: bytes) -> bytes | None:
    exe = shutil.which("openssl")
    if exe is None:
        return None
    result = subprocess.run(
        [exe, "enc", "-des-ecb", "-nopad", "-K", key.hex(),
         "-provider", "legacy", "-provider", "default"],
        input=data, capture_output=True, check=False,
    )
    return result.stdout if result.returncode == 0 and len(result.stdout) == len(data) else None


@pytest.mark.parametrize("password", ["ARCO", "secret12", "longer-than-eight", ""])
def test_vnc_response_matches_openssl(password):
    challenge = bytes.fromhex("0f1e2d3c4b5a69788796a5b4c3d2e1f0")
    oracle = _openssl_des_ecb(vnc_key(password), challenge)
    if oracle is None:
        pytest.skip("no openssl with DES (legacy provider) here")
    assert vnc_auth_response(password, challenge) == oracle
