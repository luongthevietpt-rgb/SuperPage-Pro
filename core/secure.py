"""Mã hoá dữ liệu nhạy cảm lưu trong SQLite (token, API key).

- Windows: dùng DPAPI của Windows (CryptProtectData) – chỉ đúng tài khoản Windows trên đúng máy này giải mã được.
  Ai copy thư mục data sang máy khác cũng không đọc được token.
- Hệ điều hành khác (chỉ dùng khi chạy test/dev): khoá ngẫu nhiên trong data/.tdup_key,
  mã hoá SHA-256-CTR + HMAC-SHA256 (mã hoá rồi xác thực).

Định dạng lưu: "enc:v1:dp:<base64>" (DPAPI) hoặc "enc:v1:kf:<base64>" (file khoá).
Giá trị không có tiền tố "enc:v1:" là dữ liệu cũ chưa mã hoá – vẫn đọc được (tương thích ngược).
"""
import base64
import hashlib
import hmac
import os
import secrets
import sys

PREFIX = "enc:v1:"
_ENTROPY = b"TD-Up/secure/v1"


class SecretError(Exception):
    pass


def is_enc(v):
    return isinstance(v, str) and v.startswith(PREFIX)


# ---------------- Windows DPAPI ----------------
_dpapi = None
if sys.platform == "win32":
    try:
        import ctypes
        from ctypes import wintypes

        class _BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        _crypt32 = ctypes.windll.crypt32
        _kernel32 = ctypes.windll.kernel32

        def _mk(b):
            buf = ctypes.create_string_buffer(b, len(b))
            return _BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

        def _call(fn, data):
            src, _k1 = _mk(data)
            ent, _k2 = _mk(_ENTROPY)
            out = _BLOB()
            ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))  # UI_FORBIDDEN
            if not ok:
                raise SecretError(f"DPAPI lỗi {ctypes.GetLastError()}")
            try:
                return ctypes.string_at(out.pbData, out.cbData)
            finally:
                _kernel32.LocalFree(out.pbData)

        def _protect(b):
            src, _k1 = _mk(b)
            ent, _k2 = _mk(_ENTROPY)
            out = _BLOB()
            if not _crypt32.CryptProtectData(ctypes.byref(src), "TD Up", ctypes.byref(ent), None, None, 0x1,
                                             ctypes.byref(out)):
                raise SecretError(f"DPAPI lỗi {ctypes.GetLastError()}")
            try:
                return ctypes.string_at(out.pbData, out.cbData)
            finally:
                _kernel32.LocalFree(out.pbData)

        def _unprotect(b):
            return _call(_crypt32.CryptUnprotectData, b)

        _dpapi = (_protect, _unprotect)
    except Exception:  # noqa
        _dpapi = None


# ---------------- File khoá (dự phòng / môi trường test) ----------------
def _key():
    from .db import DATA
    p = os.path.join(DATA, ".tdup_key")
    if not os.path.exists(p):
        k = secrets.token_bytes(32)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(k)
    with open(p, "rb") as f:
        k = f.read()
    if len(k) != 32:
        raise SecretError("File khoá .tdup_key hỏng")
    return hashlib.sha256(b"enc" + k).digest(), hashlib.sha256(b"mac" + k).digest()


def _stream(k, nonce, n):
    out, i = bytearray(), 0
    while len(out) < n:
        out += hashlib.sha256(k + nonce + i.to_bytes(8, "big")).digest()
        i += 1
    return bytes(out[:n])


def _kf_enc(b):
    ke, km = _key()
    nonce = secrets.token_bytes(16)
    ct = bytes(x ^ y for x, y in zip(b, _stream(ke, nonce, len(b))))
    tag = hmac.new(km, nonce + ct, hashlib.sha256).digest()
    return nonce + ct + tag


def _kf_dec(raw):
    ke, km = _key()
    if len(raw) < 48:
        raise SecretError("Dữ liệu mã hoá hỏng")
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    if not hmac.compare_digest(tag, hmac.new(km, nonce + ct, hashlib.sha256).digest()):
        raise SecretError("Dữ liệu mã hoá bị sửa hoặc sai khoá")
    return bytes(x ^ y for x, y in zip(ct, _stream(ke, nonce, len(ct))))


# ---------------- API ----------------
def method():
    return "dp" if _dpapi else "kf"


def enc(plain):
    if plain is None or plain == "" or is_enc(plain):
        return plain
    b = str(plain).encode("utf-8")
    if _dpapi:
        try:
            return PREFIX + "dp:" + base64.b64encode(_dpapi[0](b)).decode()
        except SecretError:
            pass
    return PREFIX + "kf:" + base64.b64encode(_kf_enc(b)).decode()


def dec(v):
    """Giải mã. Giá trị cũ chưa mã hoá trả về nguyên văn. Lỗi → SecretError."""
    if not is_enc(v):
        return v
    try:
        kind, data = v[len(PREFIX):].split(":", 1)
        raw = base64.b64decode(data)
    except Exception:  # noqa
        raise SecretError("Định dạng mã hoá không hợp lệ")
    if kind == "dp":
        if not _dpapi:
            raise SecretError("Dữ liệu được mã hoá bằng Windows DPAPI – chỉ đọc được trên máy/tài khoản Windows đã tạo")
        return _dpapi[1](raw).decode("utf-8")
    if kind == "kf":
        return _kf_dec(raw).decode("utf-8")
    raise SecretError(f"Kiểu mã hoá lạ: {kind}")


_warned = set()


def dec_safe(v, what=""):
    """Như dec() nhưng không làm sập app: lỗi → trả "" và ghi nhật ký 1 lần."""
    try:
        return dec(v)
    except SecretError as e:
        if what not in _warned:
            _warned.add(what)
            try:
                from .log import log
                log(f"⚠️ Không giải mã được {what or 'dữ liệu'}: {e}. Hãy nhập/nạp lại.", "err")
            except Exception:  # noqa
                pass
        return ""
