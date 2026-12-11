"""SuperPage Pro – TỰ ĐỘNG CẬP NHẬT qua GitHub Releases.

Quy trình an toàn:
  1. Hỏi GitHub bản phát hành mới nhất (api.github.com/repos/<kho>/releases/latest) – chỉ đọc, không gửi dữ liệu gì.
  2. Có bản mới hơn → báo trên giao diện (+ Telegram nếu đã kết nối). Không tự cài khi bạn chưa bấm.
  3. Bấm "Cập nhật ngay": tải file cài đặt SuperPagePro_Setup_x.y.z.exe từ GitHub, KIỂM TRA:
       • tải từ đúng github.com (HTTPS), đúng dung lượng GitHub công bố,
       • mã SHA-256 khớp với file SHA256SUMS.txt đi kèm bản phát hành (sai 1 byte → huỷ, không cài),
       • đúng là file chương trình Windows.
  4. Chạy bộ cài ở chế độ im lặng → bộ cài đợi SuperPage Pro tắt hẳn, chép bản mới, rồi tự mở lại.
Dữ liệu (Page, token, lịch, bản quyền) nằm riêng trong %LOCALAPPDATA%\\SuperPage\\data → cập nhật không mất gì.
Đang có bài tải lên dở → nút cập nhật sẽ hỏi lại (bài đó sẽ được xử lý tiếp an toàn khi mở lại).
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

import requests

from . import db
from .log import log
from .version import APP_NAME, SETUP_PREFIX, UPDATE_REPO, VERSION

CHECK_EVERY = 6 * 3600
FIRST_DELAY = 90
ALLOWED_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
                 "github-releases.githubusercontent.com")
_started = time.time()
_prog = {"state": "idle", "done": 0, "total": 0, "error": "", "path": ""}
_lock = threading.Lock()
_shutdown = []  # app gắn hàm đóng cửa sổ vào đây


def parse_ver(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def newer(a, b):
    return parse_ver(a) > parse_ver(b)


def repo():
    r = (db.get("update_repo") or UPDATE_REPO).strip()
    return r if re.match(r"^[\w.-]+/[\w.-]+$", r) else UPDATE_REPO


def latest():
    try:
        return json.loads(db.get("update_latest") or "{}")
    except ValueError:
        return {}


def state():
    lt = latest()
    return {"current": VERSION, "app": APP_NAME, "repo": repo(), "latest": lt,
            "available": bool(lt.get("version") and newer(lt["version"], VERSION)),
            "checked": int(db.get("update_checked") or 0), "auto": db.get("update_auto") == "1",
            "frozen": bool(getattr(sys, "frozen", False)), "progress": dict(_prog)}


def due(now=None):
    now = int(now or time.time())
    if db.get("update_auto") != "1" or time.time() - _started < FIRST_DELAY:
        return False
    return now - int(db.get("update_checked") or 0) >= CHECK_EVERY


def _host_ok(url):
    u = urlparse(url or "")
    return u.scheme == "https" and (u.hostname or "") in ALLOWED_HOSTS


def check(notify=None):
    """Hỏi GitHub bản mới nhất. → state()"""
    db.put("update_checked", int(time.time()))
    try:
        r = requests.get(f"https://api.github.com/repos/{repo()}/releases/latest", timeout=20,
                         headers={"Accept": "application/vnd.github+json", "User-Agent": "SuperPagePro-Updater"})
    except requests.RequestException as e:
        raise RuntimeError(f"Không kết nối được GitHub: {e}")
    if r.status_code == 404:
        raise RuntimeError("Chưa có bản phát hành nào trên GitHub (hoặc kho đang để riêng tư)")
    if r.status_code >= 400:
        raise RuntimeError(f"GitHub trả lỗi {r.status_code}")
    j = r.json()
    tag = j.get("tag_name") or ""
    ver = ".".join(str(x) for x in parse_ver(tag))
    assets = {a.get("name"): a for a in j.get("assets") or []}
    setup = next((a for n, a in assets.items() if n and n.startswith(SETUP_PREFIX) and n.endswith(".exe")), None)
    sha = ""
    sums = assets.get("SHA256SUMS.txt")
    if setup and sums and _host_ok(sums.get("browser_download_url")):
        try:
            t = requests.get(sums["browser_download_url"], timeout=20, headers={"User-Agent": "SuperPagePro-Updater"}).text
            for line in t.splitlines():
                m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line.strip())
                if m and m.group(2).strip() == setup["name"]:
                    sha = m.group(1).lower()
        except requests.RequestException:
            pass
    info = {"version": ver, "tag": tag, "name": j.get("name") or tag, "notes": (j.get("body") or "")[:6000],
            "published": j.get("published_at") or "", "page": j.get("html_url") or "",
            "file": setup.get("name") if setup else "", "url": setup.get("browser_download_url") if setup else "",
            "size": int(setup.get("size") or 0) if setup else 0, "sha256": sha}
    db.put("update_latest", json.dumps(info, ensure_ascii=False))
    if newer(ver, VERSION) and db.get("update_notified") != ver:
        db.put("update_notified", ver)
        log(f"⬆️ Có bản {APP_NAME} {ver} mới (bạn đang dùng {VERSION}) – vào Cài đặt → Cập nhật để cài.")
        if notify:
            try:
                notify(f"⬆️ {APP_NAME} {ver} đã phát hành (bạn đang dùng {VERSION}). Mở SuperPage Pro → Cập nhật để cài.")
            except Exception:  # noqa
                pass
    return state()


def _dir():
    p = os.path.join(db.DATA, "updates")
    os.makedirs(p, exist_ok=True)
    return p


def download():
    """Tải + kiểm tra file cài đặt (chạy nền). Theo dõi bằng state()['progress']."""
    lt = latest()
    if not (lt.get("version") and newer(lt["version"], VERSION)):
        raise ValueError("Bạn đang dùng bản mới nhất")
    if not lt.get("url") or not _host_ok(lt["url"]):
        raise ValueError("Bản phát hành không có file cài đặt hợp lệ trên GitHub")
    if not lt.get("sha256"):
        raise ValueError("Bản phát hành thiếu SHA256SUMS.txt → không thể xác minh file, đã từ chối tải")
    if not _lock.acquire(blocking=False):
        raise ValueError("Đang tải bản cập nhật")
    _prog.update(state="downloading", done=0, total=lt.get("size") or 0, error="", path="")
    threading.Thread(target=_dl, args=(lt,), daemon=True, name="sp-update-dl").start()


def _dl(lt):
    try:
        name = os.path.basename(lt["file"])
        if not re.match(r"^[\w.\-]+\.exe$", name):
            raise ValueError("Tên file cài đặt không hợp lệ")
        part = os.path.join(_dir(), name + ".part")
        h = hashlib.sha256()
        with requests.get(lt["url"], stream=True, timeout=60, allow_redirects=True,
                          headers={"User-Agent": "SuperPagePro-Updater"}) as r:
            if not _host_ok(r.url):
                raise ValueError(f"File bị chuyển hướng tới nơi lạ ({urlparse(r.url).hostname}) – đã huỷ")
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    if chunk:
                        f.write(chunk)
                        h.update(chunk)
                        _prog["done"] += len(chunk)
        size = os.path.getsize(part)
        if lt.get("size") and size != lt["size"]:
            raise ValueError(f"Dung lượng tải về ({size}) khác GitHub công bố ({lt['size']})")
        if h.hexdigest().lower() != lt["sha256"].lower():
            raise ValueError("Mã SHA-256 KHÔNG khớp – file có thể bị hỏng/giả mạo, đã xoá")
        with open(part, "rb") as f:
            if f.read(2) != b"MZ":
                raise ValueError("File tải về không phải chương trình Windows")
        final = os.path.join(_dir(), name)
        os.replace(part, final)
        _prog.update(state="ready", path=final)
        log(f"⬆️ Đã tải & xác minh bản cập nhật {lt['version']} (SHA-256 khớp)")
    except Exception as e:  # noqa
        _prog.update(state="error", error=str(e)[:300])
        log(f"⬆️ Tải bản cập nhật lỗi: {e}", "err")
        try:
            os.remove(os.path.join(_dir(), os.path.basename(lt.get("file") or "x") + ".part"))
        except OSError:
            pass
    finally:
        _lock.release()


def install():
    """Chạy bộ cài im lặng rồi tắt SuperPage Pro (bộ cài tự mở lại bản mới)."""
    if not getattr(sys, "frozen", False):
        raise ValueError("Đang chạy từ mã nguồn – cập nhật bằng: git pull")
    p = _prog.get("path")
    if _prog.get("state") != "ready" or not p or not os.path.isfile(p):
        raise ValueError("Chưa tải xong bản cập nhật")
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([p, "/S", "/UPDATE"], creationflags=flags, close_fds=True, cwd=os.path.dirname(p))
    log("⬆️ Đang cài bản mới – SuperPage Pro sẽ tự mở lại sau ít giây")

    def bye():
        time.sleep(1.2)
        for fn in list(_shutdown):
            try:
                fn()
            except Exception:  # noqa
                pass
        time.sleep(1.5)
        os._exit(0)
    threading.Thread(target=bye, daemon=True).start()


def cleanup():
    """Xoá file cài đặt cũ đã dùng."""
    d = os.path.join(db.DATA, "updates")
    if not os.path.isdir(d):
        return
    for f in os.listdir(d):
        try:
            if time.time() - os.path.getmtime(os.path.join(d, f)) > 86400:
                os.remove(os.path.join(d, f))
        except OSError:
            pass
