"""Bản quyền SuperPage – dùng CHUNG hệ thống key với Drama Dubber AI (bot @mmoappstore_bot).

• Key có chữ ký số Ed25519 (cùng cặp khoá của người bán). App chỉ chứa KHOÁ CÔNG KHAI → khách không tự chế được key.
• Mỗi key gắn với Mã máy của khách (1 key = 1 máy) và có hạn dùng (1 tháng / 3 tháng / 1 năm / vĩnh viễn).
• Key SuperPage có tiền tố SPAG và ghi rõ sản phẩm "superpage" bên trong phần đã ký → key Drama Dubber AI
  không mở được SuperPage và ngược lại (Mã máy của 2 app cũng khác nhau).
• Chống chỉnh lùi đồng hồ để ăn gian hạn.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import threading
import time

from . import ed25519_pure as ed
from .db import DATA

PUBLIC_KEY_HEX = "0a61f4da78fa1a3802e455c377f880b9974fa2bffb9aa9024160c926868d8291"  # KHÔNG phải bí mật
PREFIX = "SPAG"
PRODUCT = "superpage"
MID_SALT = "SPAG-MID-v1|"
BUY_URL = "https://t.me/mmoappstore_bot"
LIFETIME_DAYS = 36500
LIC_FILE = os.path.join(DATA, "license.key")
STATE_FILE = os.path.join(DATA, ".sp_state")
REG_PATH = r"Software\SuperPage"
ROLLBACK_SLACK = 2 * 86400
RECHECK = 600  # kiểm tra lại bản quyền mỗi 10 phút khi đang chạy

_cache = {"at": 0, "res": None}
_lock = threading.Lock()


# ---------------- mã máy ----------------
def _reg_machine_guid():
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                           winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        val, _ = winreg.QueryValueEx(k, "MachineGuid")
        winreg.CloseKey(k)
        return str(val or "")
    except Exception:  # noqa
        return ""


def _volume_serial():
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        vol = ctypes.c_uint(0)
        ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p("C:\\"), None, 0, ctypes.byref(vol),
                                                     None, None, None, 0)
        return str(vol.value)
    except Exception:  # noqa
        return ""


def _raw_fingerprint():
    parts = []
    if sys.platform == "win32":
        parts = [_reg_machine_guid(), _volume_serial(), os.environ.get("PROCESSOR_IDENTIFIER", "")]
    if not any(parts):
        import platform
        import uuid
        parts = [str(uuid.getnode()), platform.node(), platform.machine()]
    return "|".join(parts)


def machine_id():
    return hashlib.sha256((MID_SALT + _raw_fingerprint()).encode()).hexdigest().upper()[:16]


def machine_id_display(mid=None):
    mid = mid or machine_id()
    return "-".join(mid[i:i + 4] for i in range(0, 16, 4))


# ---------------- chống chỉnh đồng hồ ----------------
def _read_last_seen():
    vals = [0]
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            vals.append(int(json.load(f).get("ls", 0)))
    except Exception:  # noqa
        pass
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH)
            v, _ = winreg.QueryValueEx(k, "s")
            winreg.CloseKey(k)
            vals.append(int(v))
        except Exception:  # noqa
            pass
    return max(vals)


def _write_last_seen(ts):
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"ls": int(ts)}, f)
    except Exception:  # noqa
        pass
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH)
            winreg.SetValueEx(k, "s", 0, winreg.REG_SZ, str(int(ts)))
            winreg.CloseKey(k)
        except Exception:  # noqa
            pass


# ---------------- key ----------------
def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def parse_key(key):
    """Xác minh chữ ký + đúng sản phẩm SuperPage. Trả payload nếu hợp lệ, None nếu sai / giả / key app khác."""
    try:
        key = "".join((key or "").split())
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != PREFIX:
            return None
        raw, sig = _b64d(parts[1]), _b64d(parts[2])
        if not ed.verify(sig, raw, bytes.fromhex(PUBLIC_KEY_HEX)):
            return None
        p = json.loads(raw.decode("utf-8"))
        return p if p.get("p") == PRODUCT else None
    except Exception:  # noqa
        return None


def check_payload(p, mid=None, now=None):
    mid = mid or machine_id()
    now = int(now or time.time())
    exp = int(p.get("e", 0))
    days_total = int(p.get("d", 0))
    info = {"name": p.get("n", ""), "exp": exp, "machine": p.get("m", ""),
            "lifetime": days_total >= LIFETIME_DAYS - 1, "days": max(0, (exp - now + 86399) // 86400)}
    if p.get("m") != mid:
        return False, "Key này không dùng cho máy này (sai Mã máy). Mỗi key chỉ dùng cho đúng 1 máy.", info
    if now < _read_last_seen() - ROLLBACK_SLACK:
        return False, "Đồng hồ máy đang bị chỉnh lùi. Hãy chỉnh lại đúng ngày giờ rồi mở lại SuperPage.", info
    if now > exp:
        return False, "Key đã hết hạn – mua gói mới trong bot để gia hạn.", info
    return True, "", info


def load_license():
    try:
        with open(LIC_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:  # noqa
        return ""


def activate(key):
    p = parse_key(key)
    if p is None:
        k = "".join((key or "").split())
        if k.startswith("DDAI."):
            return False, "Đây là key của Drama Dubber AI, không dùng cho SuperPage. Hãy mua key SuperPage trong bot.", {}
        return False, "Key không hợp lệ (sai, thiếu ký tự hoặc đã bị sửa).", {}
    ok, msg, info = check_payload(p)
    if not ok:
        return False, msg, info
    os.makedirs(DATA, exist_ok=True)
    with open(LIC_FILE, "w", encoding="utf-8") as f:
        f.write("".join(key.split()))
    _write_last_seen(time.time())
    invalidate()
    return True, "", info


def status(force=False):
    """(còn hạn?, lý do, thông tin) – có bộ nhớ đệm 10 phút cho bộ lập lịch."""
    with _lock:
        if not force and _cache["res"] and time.time() - _cache["at"] < RECHECK:
            return _cache["res"]
        key = load_license()
        if not key:
            res = (False, "Chưa kích hoạt bản quyền.", {})
        else:
            p = parse_key(key)
            if p is None:
                res = (False, "Key đã lưu không hợp lệ – hãy nhập lại key.", {})
            else:
                res = check_payload(p)
                if res[0]:
                    _write_last_seen(time.time())
        _cache.update(at=time.time(), res=res)
        return res


def valid():
    return status()[0]


def invalidate():
    _cache.update(at=0, res=None)


def public():
    ok, msg, info = status()
    return {"ok": ok, "msg": msg, "machine_id": machine_id_display(), "buy_url": BUY_URL, "info": info}
