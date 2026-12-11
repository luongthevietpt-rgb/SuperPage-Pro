"""Chỉ cho chạy 1 SuperPage cùng lúc trên một thư mục dữ liệu (2 bản chạy song song = mỗi bài bị đăng 2 lần)."""
import json
import os
import sys

from .db import DATA

LOCK = os.path.join(DATA, "tdup.lock")
INFO = os.path.join(DATA, "instance.json")
_fh = None


def acquire():
    global _fh
    fh = open(LOCK, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    _fh = fh
    return True


def release():
    global _fh
    if _fh:
        try:
            if sys.platform == "win32":
                import msvcrt
                _fh.seek(0)
                msvcrt.locking(_fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        _fh.close()
        _fh = None


def save_url(url):
    try:
        with open(INFO, "w", encoding="utf-8") as f:
            json.dump({"url": url, "pid": os.getpid()}, f)
    except OSError:
        pass


def running_url():
    try:
        with open(INFO, encoding="utf-8") as f:
            return json.load(f).get("url")
    except (OSError, ValueError):
        return None


def alert(title, msg):
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, title, 0x40)
            return
        except Exception:  # noqa
            pass
    print(f"{title}: {msg}")
