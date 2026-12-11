"""Ed25519 thuần Python (RFC 8032) – ký (phía người bán) và xác minh (phía tool), không cần thư viện ngoài.

Dùng để chống làm giả key: tool chỉ chứa khóa công khai, chỉ người bán có khóa bí mật mới tạo được key hợp lệ.
"""
from __future__ import annotations

import hashlib

_b = 256
_q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493


def _H(m: bytes) -> bytes:
    return hashlib.sha512(m).digest()


def _inv(x: int) -> int:
    return pow(x, _q - 2, _q)


_d = -121665 * _inv(121666) % _q
_I = pow(2, (_q - 1) // 4, _q)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * _inv(_d * y * y + 1)
    x = pow(xx, (_q + 3) // 8, _q)
    if (x * x - xx) % _q != 0:
        x = (x * _I) % _q
    if x % 2 != 0:
        x = _q - x
    return x


_By = 4 * _inv(5) % _q
_Bx = _xrecover(_By)
_B = (_Bx % _q, _By % _q, 1, (_Bx * _By) % _q)


def _edwards_add(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    a = (y1 - x1) * (y2 - x2) % _q
    b = (y1 + x1) * (y2 + x2) % _q
    c = t1 * 2 * _d * t2 % _q
    dd = z1 * 2 * z2 % _q
    e = b - a
    f = dd - c
    g = dd + c
    h = b + a
    return (e * f % _q, g * h % _q, f * g % _q, e * h % _q)


def _edwards_double(P):
    x1, y1, z1, _t1 = P
    a = x1 * x1 % _q
    b = y1 * y1 % _q
    c = 2 * z1 * z1 % _q
    h = a + b
    e = (h - (x1 + y1) * (x1 + y1)) % _q
    g = a - b
    f = c + g
    return (e * f % _q, g * h % _q, f * g % _q, e * h % _q)


def _scalarmult(P, e: int):
    if e == 0:
        return (0, 1, 1, 0)
    Q = _scalarmult(P, e // 2)
    Q = _edwards_double(Q)
    if e & 1:
        Q = _edwards_add(Q, P)
    return Q


def _encodeint(y: int) -> bytes:
    return y.to_bytes(_b // 8, "little")


def _encodepoint(P) -> bytes:
    x, y, z, _t = P
    zi = _inv(z)
    x = (x * zi) % _q
    y = (y * zi) % _q
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(_b // 8, "little")


def _bit(h: bytes, i: int) -> int:
    return (h[i // 8] >> (i % 8)) & 1


def publickey(sk: bytes) -> bytes:
    h = _H(sk)
    a = 2 ** (_b - 2) + sum(2 ** i * _bit(h, i) for i in range(3, _b - 2))
    A = _scalarmult(_B, a)
    return _encodepoint(A)


def _Hint(m: bytes) -> int:
    return int.from_bytes(_H(m), "little")


def sign(message: bytes, sk: bytes, pk: bytes | None = None) -> bytes:
    if pk is None:
        pk = publickey(sk)
    h = _H(sk)
    a = 2 ** (_b - 2) + sum(2 ** i * _bit(h, i) for i in range(3, _b - 2))
    r = _Hint(h[_b // 8:_b // 4] + message)
    R = _scalarmult(_B, r)
    enc_r = _encodepoint(R)
    s = (r + _Hint(enc_r + pk + message) * a) % _L
    return enc_r + _encodeint(s)


def _decodepoint(s: bytes):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    x = _xrecover(y)
    if x & 1 != _bit(s, _b - 1):
        x = _q - x
    P = (x, y, 1, (x * y) % _q)
    if not _isoncurve(P):
        raise ValueError("decoding point that is not on curve")
    return P


def _isoncurve(P) -> bool:
    x, y, z, t = P
    return (z % _q != 0 and x * y % _q == z * t % _q
            and (y * y - x * x - z * z - _d * t * t) % _q == 0)


def verify(signature: bytes, message: bytes, pk: bytes) -> bool:
    try:
        if len(signature) != _b // 4 or len(pk) != _b // 8:
            return False
        R = _decodepoint(signature[:_b // 8])
        A = _decodepoint(pk)
        s = int.from_bytes(signature[_b // 8:_b // 4], "little")
        h = _Hint(signature[:_b // 8] + pk + message)
        x1, y1, z1, _t1 = P = _scalarmult(_B, s)
        x2, y2, z2, _t2 = Q = _edwards_add(R, _scalarmult(A, h))
        _ = P, Q
        if (x1 * z2 - x2 * z1) % _q != 0:
            return False
        if (y1 * z2 - y2 * z1) % _q != 0:
            return False
        return True
    except Exception:
        return False


def new_keypair(seed: bytes | None = None) -> tuple[bytes, bytes]:
    import os

    sk = seed or os.urandom(32)
    return sk, publickey(sk)
