import collections
import os
import re
import threading
import time

from .db import DATA

_buf = collections.deque(maxlen=800)
_lock = threading.Lock()
_seq = 0
LOG_FILE = os.path.join(DATA, "nhat_ky.txt")


_PATTERNS = [
    (re.compile(r"((?:access_token|key|client_secret|fb_exchange_token|input_token|token)=)[^&\s\"'<>]+", re.I), r"\1***"),
    (re.compile(r"\bEAA[A-Za-z0-9]{12,}"), "EAA***"),
    (re.compile(r"\bbot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot***"),
    (re.compile(r"\b\d{6,}:AA[A-Za-z0-9_-]{20,}"), "***:***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "sk-***"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "AIza***"),
    (re.compile(r"\b(OAuth|Bearer)\s+[A-Za-z0-9._|-]{12,}"), r"\1 ***"),
]
_known = {"t": 0, "vals": []}


def _known_secrets():
    """Các giá trị bí mật đang lưu (cache 30 giây) – che cả khi không khớp mẫu nào."""
    if time.time() - _known["t"] > 30:
        vals = []
        try:
            from . import db
            for k in db.SECRET_KEYS:
                v = db.get(k)
                if v and len(v) >= 8:
                    vals.append(v)
        except Exception:  # noqa
            pass
        _known.update(t=time.time(), vals=vals)
    return _known["vals"]


def forget_known():
    _known["t"] = 0


def redact(text):
    s = str(text)
    for pat, rep in _PATTERNS:
        s = pat.sub(rep, s)
    for v in _known_secrets():
        if v in s:
            s = s.replace(v, "***")
    return s


def log(msg, level="info"):
    global _seq
    line = f"[{time.strftime('%d/%m %H:%M:%S')}] {redact(msg)}"
    with _lock:
        _seq += 1
        _buf.append({"n": _seq, "t": line, "lv": level})
        try:
            _rotate()
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    try:
        print(line, flush=True)
    except Exception:  # noqa – pythonw không có cửa sổ console
        pass


MAX_LOG = 5 * 1024 * 1024


def _rotate():
    """Nhật ký > 5 MB → đổi tên thành .1 (giữ 3 bản cũ)."""
    if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_LOG:
        for i in (3, 2, 1):
            src = LOG_FILE + (f".{i - 1}" if i > 1 else "")
            dst = f"{LOG_FILE}.{i}"
            if os.path.exists(src):
                if os.path.exists(dst):
                    os.remove(dst)
                os.replace(src, dst)


def since(n=0):
    with _lock:
        return [e for e in _buf if e["n"] > n]
