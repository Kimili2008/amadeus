"""The `Sec-MS-GEC` token (version 2) that the speech service of Microsoft Edge asks for.

Derived from edge_tts/drm.py of edge-tts 7.4.2 (https://github.com/rany2/edge-tts), LGPL-3.0-only; this module stays under
that licence. The input is the time, rounded down to five minutes, and the public client token of the browser. The result is
"<CS64>-<SHA-256>" in hex. Both digests run over a fixed prefix as well, which is known only as the state it leaves behind:
hence the SHA-256 that starts in the middle of its first block, where hashlib cannot.
"""

from __future__ import annotations

import math
import struct
from functools import lru_cache

CLIENT_TOKEN = "6A5AA1D4EAFF4E9FB37E23D68491D6F4"      # the same in every copy of the browser, not a secret
WINDOWS_EPOCH_S = 11644473600
_M = 0xFFFFFFFF

# SHA-256 after the 56 bytes of the prefix, and their part of the words 16-29 of the first block
_STATE = (0xFD9FBEA2, 0x91243CE7, 0xBE499094, 0xCD2E1E0A, 0x6C006F49, 0x04BD35AB, 0xFEB0A7E4, 0x03EFFBD2)
_SCHEDULE = (0xEB24BF9E, 0x1558691F, 0xA0C09EE2, 0x0CFA32BA, 0xA622EE8C, 0xD1DD9491, 0xC0DD25A0,
             0xF9E70AB6, 0xF0C31573, 0x7058CE4E, 0x7188E606, 0x00E5AB33, 0xD258B060, 0x72766564)  # fmt: skip
_LAST = 0x2E000000      # byte 57 of the prefix, the first of word 14

_CS64 = ((0xE82E91B1, 0xB32700D0), (0x44DE24C6, 0x88DFF51D), (0x3BEB65BC, 0x29514038), (0xC89C5933, 0xB328CBDF),
         (0x8D1EC211, 0xD405B4D5), (0x314EF5D5, 0x26E55F3C), (0xE92491B1, 0x607801C6), (0xF0A5B9D5, 0x82B2C1FB),
         (0x06064CF3, 0xFA51A3DA), (0xDA79FA60, 0x207CC464), (0xBED20560, 0x3C3C74F3), (0x89F9C9F8, 0xD2D14B61),
         (0x35FA38C6, 0xBB04A2C1), (0xCB49E3C6, 0xC5626167))  # fmt: skip


def _cbrt(n: int) -> int:
    x = 1 << (n.bit_length() + 2) // 3
    while (y := (2 * x + n // (x * x)) // 3) < x:
        x = y
    return x


# FIPS 180-4: the fractions of the square and cube roots of the first primes
_PRIMES = [n for n in range(2, 312) if all(n % d for d in range(2, math.isqrt(n) + 1))]
_H = tuple(math.isqrt(p << 64) & _M for p in _PRIMES[:8])
_K = tuple(_cbrt(p << 96) & _M for p in _PRIMES)


def _ror(x: int, n: int) -> int:
    return (x >> n | x << (32 - n)) & _M


def _s0(x: int) -> int:
    return _ror(x, 7) ^ _ror(x, 18) ^ x >> 3


def _s1(x: int) -> int:
    return _ror(x, 17) ^ _ror(x, 19) ^ x >> 10


def _block(before: tuple[int, ...], words: list[int], working: tuple[int, ...] | None = None, first: int = 0) -> tuple[int, ...]:
    """One SHA-256 block. With `working`, the rounds before `first` are done already."""
    w = list(words)
    while len(w) < 64:
        w.append((_s1(w[-2]) + w[-7] + _s0(w[-15]) + w[-16]) & _M)
    a, b, c, d, e, f, g, h = working or before
    for i in range(first, 64):
        t = h + (_ror(e, 6) ^ _ror(e, 11) ^ _ror(e, 25)) + (e & f ^ ~e & g) + _K[i] + w[i]
        u = (_ror(a, 2) ^ _ror(a, 13) ^ _ror(a, 22)) + (a & b ^ a & c ^ b & c)
        a, b, c, d, e, f, g, h = (t + u) & _M, a, b, c, (d + t) & _M, e, f, g
    return tuple((x + y) & _M for x, y in zip(before, (a, b, c, d, e, f, g, h), strict=True))


def _sha256(data: bytes) -> bytes:
    """SHA-256 of the prefix and `data` (at least 7 bytes)."""
    w = [0] * 14 + [_LAST | int.from_bytes(data[:3], "big"), int.from_bytes(data[3:7], "big")]
    for i in range(16, 30):       # what the unknown words 0-13 add is in _SCHEDULE; so is _LAST where word 14 is only added
        plain = w[14] ^ _LAST if i == 21 else w[i - 7] if i > 21 else 0
        w.append((_SCHEDULE[i - 16] + _s1(w[i - 2]) + plain + (_s0(w[14]) if i == 29 else 0)) & _M)
    state = _block(_H, w, _STATE, 14)
    size = 57 + len(data)
    rest = data[7:] + b"\x80" + b"\0" * ((55 - size) % 64) + struct.pack(">Q", size * 8)
    for at in range(0, len(rest), 64):
        state = _block(state, list(struct.unpack_from(">16I", rest, at)))
    return struct.pack(">8I", *state)


def _swap(x: int) -> int:
    return (x >> 16 | x << 16) & _M


def _cs64(data: bytes, digest: bytes) -> bytes:
    """CS64 of the prefix and `data`, keyed with their SHA-256."""
    keys = [k | 1 for k in struct.unpack_from("<2I", digest)]
    scaled = [k * 0x82893933 & _M for k in keys]
    terms = [(c * scaled[i % 2] & _M, o) for i, (c, o) in enumerate(_CS64)]
    raw = b"\0" + data
    raw += b"\0" * (-len(raw) % 8)
    for i, word in enumerate(struct.unpack(f"<{len(raw) // 4}I", raw)):
        x, o = word * keys[i % 2], _swap(word) * (0xC31713DB if i % 2 else 0xEF0569FB)
        if i == 0:
            x, o = x + 0xF2F90B1A * scaled[0], o + 0x0B1A0000
        terms.append((x & _M, o & _M))

    def mix(x: int, *factors: int) -> int:
        for f in factors:
            x = _swap(x & _M) * f & _M
        return x

    one = one_sum = two = two_sum = 0
    for (x, p), (y, q) in zip(terms[::2], terms[1::2], strict=True):
        t = mix(p + x, 0x76F50F34)
        one_sum += _swap(t) * 0xC3EFEA97 + t
        t = mix(q + y, 0x1881CE3C)
        one = (_swap(t) * 0x35BD1EC9 + t) & _M
        one_sum += one
        two = mix(two * keys[0] + x, 0xCF98B111, 0x87085B9F, 0x12CEB96D, 0x257E1D83)
        two_sum += two
        two = mix(two * keys[1] + y, 0xA27416F5, 0xD38396FF, 0x7C932B89, 0xBFA49F69)
        two_sum += two
    return struct.pack("<2I", one ^ two, (one_sum & _M) ^ (two_sum & _M))


@lru_cache(maxsize=2)
def _token(window: int) -> str:
    data = f"{(window * 300) * 10**7}{CLIENT_TOKEN}".encode("ascii")
    digest = _sha256(data)
    return f"{_cs64(data, digest).hex()}-{digest.hex()}".upper()


def sec_ms_gec(unix_s: float) -> str:
    """The token for the five minutes that `unix_s` is in."""
    return _token(int(unix_s + WINDOWS_EPOCH_S) // 300)
