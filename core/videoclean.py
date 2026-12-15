"""🗑 Tự xoá video đã đăng xong (bật/tắt ở Cài đặt).

Quy tắc an toàn:
• Chỉ xoá file VIDEO (.mp4, .mov…) của bài đăng XONG sau thời điểm bật tính năng – không đụng tới bài cũ.
• Một video thường dùng cho nhiều Page / nhiều bài: chỉ xoá khi MỌI bài dùng video đó đã xong (đã đăng hoặc đã huỷ).
  Còn bài chờ đăng, đang đăng, tạm dừng hoặc LỖI (có thể bấm đăng lại) → giữ file, kiểm tra lại sau.
• Mặc định chuyển vào Thùng rác (khôi phục được); chọn "Xoá vĩnh viễn" mới xoá hẳn.
• Kèm file caption .txt cùng tên (nếu bật).
"""
import json
import os
import sys
import threading
import time

from . import db
from .log import log
from .videocheck import VIDEO_EXT

EVERY = 300         # quét mỗi 5 phút
GRACE = 120         # chờ 2 phút sau khi đăng xong rồi mới xoá
KEEP_RECENT = 50
_lock = threading.Lock()
_last = {"t": 0}


def enabled():
    return db.get("video_autodel") == "1"


def _norm(p):
    return os.path.normcase(os.path.abspath(p))


def _videos(payload):
    try:
        p = json.loads(payload or "{}")
    except ValueError:
        return []
    return [f for f in (p.get("files") or []) if isinstance(f, str) and f and not f.startswith(("http://", "https://"))
            and f.lower().endswith(VIDEO_EXT)]


def _load(k, default):
    try:
        return json.loads(db.get(k) or "") or default
    except ValueError:
        return default


def _to_trash(path):
    """Windows: chuyển vào Thùng rác (SHFileOperationW + FOF_ALLOWUNDO). Trả False nếu không làm được."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(path) + "\0\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.fAnyOperationsAborted \
        and not os.path.exists(path)


def _remove(path):
    """→ 'trash' | 'deleted'. Lỗi → raise OSError."""
    if db.get("video_autodel_mode") != "permanent" and _to_trash(path):
        return "trash"
    if db.get("video_autodel_mode") != "permanent" and sys.platform == "win32":
        raise OSError("không chuyển được vào Thùng rác (file đang mở? ổ mạng/USB không có Thùng rác?)")
    os.remove(path)
    return "deleted"


def sweep(now=None, force=False):
    """Gọi từ vòng lặp chính. Trả số file đã xoá."""
    now = int(now or time.time())
    if not enabled():
        if db.get("vclean_cursor"):
            db.put("vclean_cursor", "")
            db.put("vclean_wait", "[]")
        return 0
    if not force and now - _last["t"] < EVERY:
        return 0
    if not _lock.acquire(blocking=False):
        return 0
    try:
        _last["t"] = now
        cur = int(db.get("vclean_cursor") or 0)
        if not cur:  # vừa bật: chỉ xử lý bài đăng xong từ bây giờ
            db.put("vclean_cursor", now)
            return 0
        wait = dict.fromkeys(_load("vclean_wait", []))
        upto = now - GRACE
        for r in db.q("SELECT payload FROM posts WHERE status='done' AND done_at>? AND done_at<=? AND payload LIKE '%files%'",
                      (cur, upto)):
            for f in _videos(r["payload"]):
                wait.setdefault(f)
        if upto > cur:
            db.put("vclean_cursor", upto)
        if not wait:
            db.put("vclean_wait", "[]")
            return 0
        busy = set()
        for r in db.q("SELECT payload FROM posts WHERE status NOT IN ('done','cancelled') AND payload LIKE '%files%'"):
            busy.update(_norm(f) for f in _videos(r["payload"]))
        n, keep = 0, []
        recent = _load("vclean_recent", [])
        errs = _load("vclean_err", {})
        for f in wait:
            if _norm(f) in busy:
                keep.append(f)
                continue
            if not os.path.isfile(f):
                continue  # đã bị xoá / di chuyển
            size = os.path.getsize(f)
            try:
                how = _remove(f)
            except OSError as e:
                first = errs.setdefault(f, now)
                if now - first < 86400:  # file đang mở / ổ chưa sẵn sàng → thử lại mỗi 5 phút, tối đa 1 ngày
                    keep.append(f)
                if first == now:
                    log(f"🗑 Chưa xoá được video đã đăng {os.path.basename(f)}: {e} – sẽ thử lại", "err")
                continue
            errs.pop(f, None)
            n += 1
            txt = os.path.splitext(f)[0] + ".txt"
            if db.get("video_autodel_txt") != "0" and os.path.isfile(txt):
                try:
                    _remove(txt)
                except OSError:
                    pass
            db.put("vclean_count", int(db.get("vclean_count") or 0) + 1)
            db.put("vclean_bytes", int(db.get("vclean_bytes") or 0) + size)
            recent.insert(0, {"path": f, "size": size, "at": now, "how": how})
            log(f"🗑 Đã {'chuyển vào Thùng rác' if how == 'trash' else 'xoá vĩnh viễn'} video đã đăng xong: "
                f"{os.path.basename(f)} ({size / 1048576:.1f} MB)")
        db.put("vclean_wait", json.dumps(keep, ensure_ascii=False))
        db.put("vclean_err", json.dumps({k: v for k, v in errs.items() if k in keep}, ensure_ascii=False))
        db.put("vclean_recent", json.dumps(recent[:KEEP_RECENT], ensure_ascii=False))
        return n
    finally:
        _lock.release()


def status():
    return {"on": enabled(), "mode": db.get("video_autodel_mode") or "trash", "txt": db.get("video_autodel_txt") != "0",
            "count": int(db.get("vclean_count") or 0), "bytes": int(db.get("vclean_bytes") or 0),
            "waiting": len(_load("vclean_wait", [])), "recent": _load("vclean_recent", [])[:20],
            "since": int(db.get("vclean_cursor") or 0)}
