"""The encryption GitHub asks for before it takes a secret, without an extra package.

This is libsodium's ``crypto_box_seal``: X25519, XSalsa20 and Poly1305. It is
used only when PyNaCl is not installed, and the tests open its boxes with PyNaCl.
"""

from __future__ import annotations

import hashlib
import os
import struct

_P = 2 ** 255 - 19


def _x25519(scalar: bytes, point: bytes) -> bytes:
    """RFC 7748, section 5."""
    k = int.from_bytes(scalar, "little") & ~7 & (2 ** 254 - 1) | 2 ** 254
    x1 = int.from_bytes(point, "little") & (2 ** 255 - 1)
    x2, z2, x3, z3, swapped = 1, 0, x1, 1, 0
    for bit in range(254, -1, -1):
        now = k >> bit & 1
        if now != swapped:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swapped = now
        a, b, c, d = x2 + z2, x2 - z2, x3 + z3, x3 - z3
        aa, bb, da, cb = a * a % _P, b * b % _P, d * a % _P, c * b % _P
        e = aa - bb
        x3, z3 = (da + cb) ** 2 % _P, x1 * (da - cb) ** 2 % _P
        x2, z2 = aa * bb % _P, e * (aa + 121665 * e) % _P
    if swapped:
        x2, z2 = x3, z3
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def _salsa20(key: bytes, block: bytes, hashed: bool) -> bytes:
    """One Salsa20 block, or HSalsa20 when ``hashed``."""
    k, n, c = struct.unpack("<8I", key), struct.unpack("<4I", block), struct.unpack("<4I", b"expand 32-byte k")
    start = [c[0], *k[:4], c[1], *n, c[2], *k[4:], c[3]]
    x = list(start)

    def quarter(a: int, b: int, c: int, d: int) -> None:
        for to, one, two, turn in ((b, a, d, 7), (c, b, a, 9), (d, c, b, 13), (a, d, c, 18)):
            v = x[one] + x[two] & 0xFFFFFFFF
            x[to] ^= (v << turn | v >> 32 - turn) & 0xFFFFFFFF

    for _ in range(10):
        quarter(0, 4, 8, 12), quarter(5, 9, 13, 1), quarter(10, 14, 2, 6), quarter(15, 3, 7, 11)
        quarter(0, 1, 2, 3), quarter(5, 6, 7, 4), quarter(10, 11, 8, 9), quarter(15, 12, 13, 14)
    if hashed:
        return struct.pack("<8I", *(x[i] for i in (0, 5, 10, 15, 6, 7, 8, 9)))
    return struct.pack("<16I", *(a + b & 0xFFFFFFFF for a, b in zip(x, start)))


def _poly1305(key: bytes, message: bytes) -> bytes:
    r = int.from_bytes(key[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    total = 0
    for i in range(0, len(message), 16):
        total = (total + int.from_bytes(message[i:i + 16] + b"\1", "little")) * r % (2 ** 130 - 5)
    return (total + int.from_bytes(key[16:], "little") & (2 ** 128 - 1)).to_bytes(16, "little")


def seal(public_key: bytes, message: bytes) -> bytes:
    """Encrypt so that only the owner of ``public_key`` can read it."""
    if len(public_key) != 32:
        raise ValueError("GitHub sent an unknown kind of key.")
    secret = os.urandom(32)
    ours = _x25519(secret, (9).to_bytes(32, "little"))
    shared = _x25519(secret, public_key)
    if not any(shared):
        raise ValueError("GitHub sent an unsafe key.")
    nonce = hashlib.blake2b(ours + public_key, digest_size=24).digest()
    key = _salsa20(_salsa20(shared, bytes(16), True), nonce[:16], True)
    stream = b"".join(_salsa20(key, nonce[16:] + struct.pack("<Q", i), False) for i in range((len(message) + 95) // 64))
    text = bytes(a ^ b for a, b in zip(message, stream[32:]))
    return ours + _poly1305(stream[:32], text) + text
