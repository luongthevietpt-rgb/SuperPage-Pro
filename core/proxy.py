"""SuperPage – PROXY cho từng Page.

• Nhập danh sách proxy (HTTP/HTTPS/SOCKS5, có hoặc không user:pass). Mật khẩu proxy được MÃ HOÁ như token.
• Chia đều proxy cho các Page được chọn: Page nào cũng có 1 proxy cố định, số Page trên mỗi proxy chênh tối đa 1.
• MỌI lệnh gọi Facebook của 1 Page (đăng, upload video, đọc trạng thái Reels, bình luận, đo lường…) đều đi qua
  đúng proxy của Page đó – tool nhận ra Page qua token nên không sót lệnh nào.
• Proxy chết: KHÔNG tự chuyển sang mạng thật (giữ tách biệt IP). Bài của Page đó được giữ lại, chờ proxy sống
  lại hoặc bạn đổi proxy khác. Tool tự kiểm tra proxy định kỳ và báo Telegram.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote

import requests

from . import db
from .log import log

SCHEMES = ("http", "https", "socks5", "socks5h", "socks4")
CHECK_IP_URL = "https://api.ipify.org?format=json"
CHECK_FB_URL = "https://graph.facebook.com/"
_map = {"dirty": True, "tok": {}}
_lock = threading.Lock()
_checking = {"on": False}


class ProxyError(ValueError):
    pass


_HOST_RX = re.compile(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.\-]+)$")


def _hp(x):
    """'host:port' → (host, port) hoặc None. Hỗ trợ IPv6 dạng [::1]:8080."""
    m = re.match(r"^(\[[0-9A-Fa-f:]+\]|[^:\[\]@\s]+):(\d{1,5})$", x.strip())
    if not m or not _HOST_RX.match(m.group(1)):
        return None
    return m.group(1), m.group(2)


def _looks_host(h):
    return h.startswith("[") or "." in h or h.lower() == "localhost"


def parse(line):
    """Chuẩn hoá 1 dòng proxy → URL. Nhận mọi dạng hay gặp của nhà cung cấp:
    ip:port · ip:port:user:pass · user:pass:ip:port · user:pass@ip:port · ip:port@user:pass ·
    ip port user pass (cách nhau bởi dấu cách / tab / |) · http:// https:// socks5:// socks4:// ở đầu."""
    s = (line or "").replace("\ufeff", "").strip().rstrip(",;").strip().strip("\"'`").strip()
    if not s or s.startswith("#"):
        return None
    scheme, rest = "http", s
    m = re.match(r"^([a-z0-9]+)://(.+)$", s, re.I)
    if m:
        scheme, rest = m.group(1).lower(), m.group(2).strip()
        if scheme not in SCHEMES:
            raise ProxyError(f"Kiểu proxy '{scheme}' không hỗ trợ (dùng http / socks5): {s}")
    if scheme == "https":
        # "https://ip:port" của nhà cung cấp gần như luôn là proxy HTTP (hỗ trợ web https) → kết nối kiểu http
        scheme = "http"
    rest = rest.rstrip("/")
    if re.search(r"[\s|]", rest):                       # ip port user pass / ip:port user:pass / ip|port|user|pass
        rest = ":".join(t for t in re.split(r"[\s|]+", rest) if t)
    user = pw = ""
    host = port = None
    if "@" in rest:
        left, right = rest.rsplit("@", 1)
        hp = _hp(right)
        if hp and _looks_host(hp[0]) and ":" in left:      # user:pass@host:port
            host, port = hp
            user, pw = left.split(":", 1)
        else:
            left, right = rest.split("@", 1)
            hp = _hp(left)
            if hp and ":" in right:                        # host:port@user:pass
                host, port = hp
                user, pw = right.split(":", 1)
            elif _hp(right) and ":" in left:
                host, port = _hp(right)
                user, pw = left.split(":", 1)
    if not host:   # không có '@' – hoặc '@' nằm trong mật khẩu (ip:port:user:p@ss)
        m6 = re.match(r"^(\[[0-9A-Fa-f:]+\]):(\d+)(?::([^:]*):(.*))?$", rest)
        if m6:
            host, port, user, pw = m6.group(1), m6.group(2), m6.group(3) or "", m6.group(4) or ""
        else:
            parts = rest.split(":")
            if len(parts) == 2:
                host, port = parts
            elif len(parts) >= 4 and parts[1].isdigit() and _HOST_RX.match(parts[0]):
                host, port, user, pw = parts[0], parts[1], parts[2], ":".join(parts[3:])   # ip:port:user:pass
            elif len(parts) == 4 and parts[3].isdigit():
                user, pw, host, port = parts                                               # user:pass:ip:port
            else:
                raise ProxyError(f"Sai định dạng (dạng đúng ip:port hoặc ip:port:user:pass): {s}")
    host = (host or "").strip()
    if not host or not _HOST_RX.match(host):
        raise ProxyError(f"Địa chỉ proxy không hợp lệ: {s}")
    if not str(port).isdigit() or not 0 < int(port) < 65536:
        raise ProxyError(f"Cổng (port) không hợp lệ: {s}")
    if scheme == "socks5":
        scheme = "socks5h"  # phân giải tên miền qua proxy → không lộ DNS thật
    auth = f"{quote(unquote(user), safe='')}:{quote(unquote(pw), safe='')}@" if user else ""
    return f"{scheme}://{auth}{host}:{int(port)}"


def label(url):
    m = re.match(r"^(\w+)://(?:([^:@]*):[^@]*@)?(.+)$", url or "")
    if not m:
        return "?"
    sch, user, hp = m.groups()
    return f"{sch.replace('socks5h', 'socks5')}://{(unquote(user) + ':•••@') if user else ''}{hp}"


def _enc(url):
    from . import secure
    return secure.enc(url)


def _dec(v):
    from . import secure
    return secure.dec_safe(v, "proxy")


# ---------------- lưu trữ ----------------
def add(text):
    added, dup, errs = 0, 0, []
    have = {p["url"] for p in all_proxies(with_url=True)}
    now = int(time.time())
    for i, line in enumerate((text or "").splitlines(), 1):
        try:
            url = parse(line)
        except ProxyError as e:
            errs.append(f"Dòng {i}: {e}")
            continue
        if not url:
            continue
        if url in have:
            dup += 1
            continue
        have.add(url)
        db.x("INSERT INTO proxies(url, label, status, enabled, created) VALUES(?,?,?,?,?)",
             (_enc(url), label(url), "new", 1, now))
        added += 1
    invalidate()
    if added:
        log(f"🌐 Thêm {added} proxy{f', bỏ {dup} proxy trùng' if dup else ''}")
    return {"added": added, "dup": dup, "errors": errs[:50]}


def all_proxies(with_url=False):
    rows = db.q("""SELECT x.*, (SELECT COUNT(*) FROM pages g WHERE g.proxy_id=x.id) n_pages,
                   (SELECT COUNT(*) FROM accounts a WHERE a.proxy_id=x.id) n_tokens
                   FROM proxies x ORDER BY x.id""")
    for r in rows:
        u = r.pop("url")
        if with_url:
            r["url"] = _dec(u)
    return rows


def delete(ids):
    for i in ids:
        db.x("UPDATE pages SET proxy_id=0, proxy_src='' WHERE proxy_id=?", (int(i),))
        from . import accounts
        accounts.on_proxy_deleted(i)
        db.x("DELETE FROM proxies WHERE id=?", (int(i),))
    invalidate()
    log(f"🌐 Xoá {len(ids)} proxy (các Page dùng proxy này chuyển về 'chưa có proxy')")


def set_enabled(ids, on):
    for i in ids:
        db.x("UPDATE proxies SET enabled=? WHERE id=?", (1 if on else 0, int(i)))
    invalidate()


def assign(page_ids, mode="even", only_ok=True):
    """Chia đều proxy cho các Page được chọn.
    mode='even'  : xếp lại TẤT CẢ Page được chọn (Page đã có proxy cũng được chia lại cho đều)
    mode='fill'  : chỉ gán cho Page CHƯA có proxy, ưu tiên proxy đang ít Page nhất
    → luôn chọn proxy đang gánh ít Page nhất ⇒ số Page/proxy chênh nhau tối đa 1."""
    page_ids = list(dict.fromkeys(page_ids or []))
    if not page_ids:
        raise ProxyError("Chưa chọn Page nào")
    px = [p for p in all_proxies() if p["enabled"] and (not only_ok or p["status"] != "bad")]
    if not px:
        raise ProxyError("Chưa có proxy dùng được (thêm proxy hoặc bỏ tick 'chỉ dùng proxy đang sống')")
    if mode == "even":
        db.x(f"UPDATE pages SET proxy_id=0 WHERE id IN ({','.join('?' * len(page_ids))})", tuple(page_ids))
    cur = {r["id"]: r["proxy_id"] for r in db.q("SELECT id, proxy_id FROM pages")}
    load = {p["id"]: 0 for p in px}
    for pid, x in cur.items():
        if x in load:
            load[x] += 1
    order = [p["id"] for p in px]
    n = 0
    for pid in page_ids:
        if pid not in cur or (mode == "fill" and cur.get(pid)):
            continue
        best = min(order, key=lambda i: (load[i], order.index(i)))
        db.x("UPDATE pages SET proxy_id=?, proxy_src='manual' WHERE id=?", (best, pid))
        load[best] += 1
        n += 1
    invalidate()
    log(f"🌐 Gán proxy cho {n} Page ({len(px)} proxy, mỗi proxy {min(load.values())}–{max(load.values())} Page)")
    return {"assigned": n, "proxies": len(px), "min": min(load.values()), "max": max(load.values())}


def unassign(page_ids):
    for pid in page_ids or []:
        db.x("UPDATE pages SET proxy_id=0, proxy_src='' WHERE id=?", (pid,))
    invalidate()


# ---------------- dùng proxy khi gọi Facebook ----------------
def invalidate():
    _map["dirty"] = True


def _refresh():
    tok = {}
    px = {p["id"]: p for p in all_proxies(with_url=True) if p["enabled"]}
    for pg in db.pages():
        x = px.get(pg.get("proxy_id") or 0)
        if x and pg.get("token"):
            tok[pg["token"]] = x["url"]
    # token người dùng (nạp / đồng bộ Page) → proxy gắn cho token đó
    from . import accounts
    for t, pid in accounts.token_proxy_map().items():
        x = px.get(pid)
        if x and t not in tok:
            tok[t] = x["url"]
    _map.update(tok=tok, dirty=False)


def for_token(token):
    if not token:
        return None
    if _map["dirty"]:
        with _lock:
            if _map["dirty"]:
                try:
                    _refresh()
                except Exception as e:  # noqa
                    log(f"Đọc danh sách proxy lỗi: {e}", "err")
                    return None
    return _map["tok"].get(token)


def tokens_from(url, kw):
    """Mọi token có thể có trong 1 lệnh gọi (theo thứ tự ưu tiên): access_token ở params / data / URL (link trang sau),
    header OAuth, fb_exchange_token (đổi token dài hạn), input_token (kiểm tra hạn token)."""
    out = []
    for src in (kw.get("params"), kw.get("data")):
        if isinstance(src, dict):
            out += [src.get("access_token"), src.get("fb_exchange_token"), src.get("input_token")]
    a = (kw.get("headers") or {}).get("Authorization") or ""
    if a.startswith("OAuth "):
        out.append(a[6:])
    if url and "?" in url:
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(url).query)
        out += (q.get("access_token") or []) + (q.get("fb_exchange_token") or []) + (q.get("input_token") or [])
    return [t for t in out if t]


def token_from(kw, url=None):
    t = tokens_from(url, kw)
    return t[0] if t else None


def for_request(url, kw):
    for t in tokens_from(url, kw):
        p = for_token(t)
        if p:
            return p
    return None


# ---------------- kiểm tra proxy ----------------
IP_URLS = ("https://api.ipify.org?format=json", "https://ifconfig.me/ip", "https://icanhazip.com")
_pending = {"ids": set(), "all": False}


def friendly(e):
    """Lỗi kỹ thuật → câu tiếng Việt dễ hiểu + cách xử lý."""
    t = str(e)
    lo = t.lower()
    if "407" in t or "proxy authentication" in lo:
        return "Sai user/mật khẩu proxy (407)"
    if "socks" in lo and ("auth" in lo or "0x01" in lo or "username" in lo or "password" in lo):
        return "Sai user/mật khẩu proxy SOCKS5"
    if "missing dependencies for socks" in lo:
        return "Thiếu thư viện SOCKS – cài lại bản SuperPage mới nhất"
    if "403" in t and ("tunnel" in lo or "forbidden" in lo):
        return ("Proxy từ chối (403) – kiểm tra IP máy bạn đã được thêm vào whitelist của nhà cung cấp proxy chưa, "
                "hoặc proxy đã hết hạn")
    if "tunnel connection failed" in lo:
        code = re.search(r"failed: (\d{3})", t)
        return f"Proxy từ chối kết nối ({code.group(1) if code else 'lỗi'}) – proxy hết hạn / chặn trang đích"
    if "timed out" in lo or "timeout" in lo:
        return "Hết thời gian chờ – proxy chậm hoặc đã chết"
    if "refused" in lo or "10061" in t:
        return "Proxy từ chối kết nối – sai IP:port, proxy tắt hoặc đã hết hạn"
    if "getaddrinfo" in lo or "name or service" in lo or "nameresolution" in lo or "11001" in t:
        return "Không tìm thấy địa chỉ proxy – kiểm tra lại tên miền / IP"
    if "ssl" in lo or "certificate" in lo or "wrong version number" in lo:
        return "Lỗi SSL qua proxy – proxy không hỗ trợ web https hoặc chặn kết nối bảo mật"
    if "unreachable" in lo or "10051" in t or "10065" in t:
        return "Không tới được proxy (mạng không thông)"
    if "remotedisconnected" in lo or "aborted" in lo or "reset" in lo or "10054" in t:
        return "Proxy ngắt kết nối giữa chừng – proxy lỗi hoặc đang giới hạn số kết nối"
    return "Không dùng được: " + re.sub(r"\s+", " ", t)[:140]


def _is_fb(r):
    return any(k.lower().startswith("x-fb") for k in r.headers) or '"error"' in (r.text or "")[:500] or \
        "facebook" in (r.text or "")[:2000].lower()


def _exit_ip(pr):
    for u in [CHECK_IP_URL] + [x for x in IP_URLS if x != CHECK_IP_URL]:
        try:
            r = requests.get(u, proxies=pr, timeout=10)
            if r.status_code != 200:
                continue
            try:
                ip = (r.json() or {}).get("ip", "")
            except ValueError:
                ip = (r.text or "").strip()
            if re.match(r"^[0-9A-Fa-f.:]{3,45}$", ip or ""):
                return ip
        except Exception:  # noqa
            continue
    return ""


def check_one(p):
    """Kiểm tra 1 proxy: (1) vào được Facebook – điều kiện BẮT BUỘC, thử lại 1 lần nếu chậm;
    (2) đọc IP ra ngoài – chỉ để hiển thị, không đọc được cũng không coi là lỗi."""
    url = p["url"]
    pr = {"http": url, "https": url}
    err = None
    for attempt in range(2):
        t0 = time.time()
        try:
            r = requests.get(CHECK_FB_URL, proxies=pr, timeout=20)
            ms = int((time.time() - t0) * 1000)
            if r.status_code == 407:
                raise RuntimeError("407 Proxy Authentication Required")
            if not _is_fb(r):
                raise RuntimeError(f"Tunnel connection failed: {r.status_code} (proxy trả trang lạ, không phải Facebook)")
            ip = _exit_ip(pr)
            db.x("UPDATE proxies SET status='ok', latency=?, exit_ip=?, error='', checked=? WHERE id=?",
                 (ms, ip, int(time.time()), p["id"]))
            return True, ms, ip
        except Exception as e:  # noqa
            err = e
            lo = str(e).lower()
            if attempt == 0 and ("timed out" in lo or "timeout" in lo or "reset" in lo or "aborted" in lo):
                continue  # proxy chập chờn → thử lại 1 lần
            break
    msg = friendly(err)
    db.x("UPDATE proxies SET status='bad', error=?, checked=? WHERE id=?", (msg[:250], int(time.time()), p["id"]))
    return False, 0, msg


def check_all(ids=None, notify=None):
    if _checking["on"]:
        # đang kiểm tra lượt khác → xếp hàng, kiểm tra ngay sau khi lượt hiện tại xong (không bỏ sót proxy mới thêm)
        with _lock:
            if ids:
                _pending["ids"].update(ids)
            else:
                _pending["all"] = True
        return None
    _checking["on"] = True
    try:
        res_all = None
        while True:
            res_all = _check_batch(ids, notify)
            with _lock:
                if _pending["all"]:
                    ids = None
                elif _pending["ids"]:
                    ids = list(_pending["ids"])
                else:
                    break
                _pending["ids"].clear()
                _pending["all"] = False
        return res_all
    finally:
        _checking["on"] = False


def _check_batch(ids, notify):
    px = [p for p in all_proxies(with_url=True) if (ids is None and p["enabled"]) or (ids and p["id"] in ids)]
    before = {p["id"]: p["status"] for p in px}
    with ThreadPoolExecutor(max_workers=10) as ex:
        res = list(ex.map(check_one, px))
    ok = sum(1 for r in res if r[0])
    died = [p for p, r in zip(px, res) if not r[0] and before.get(p["id"]) == "ok"]
    back = [p for p, r in zip(px, res) if r[0] and before.get(p["id"]) == "bad"]
    db.put("proxy_checked", int(time.time()))
    invalidate()
    if px:
        log(f"🌐 Kiểm tra {len(px)} proxy: {ok} sống, {len(px) - ok} lỗi")
    if notify and died:
        notify(f"🌐 {len(died)} proxy vừa CHẾT – bài của {sum(p['n_pages'] for p in died)} Page dùng các proxy này "
               f"đang được giữ lại (không đăng bằng mạng thật):\n" + "\n".join("• " + p["label"] for p in died[:10])
               + "\nVào SuperPage → Proxy → đổi proxy cho các Page đó.")
    if notify and back:
        notify(f"🌐 {len(back)} proxy đã sống lại – tiếp tục đăng bài.")
    return {"total": len(px), "ok": ok}


def held_posts(now=None):
    """Số bài đã tới giờ nhưng đang bị GIỮ vì Page dùng proxy chết."""
    r = db.q("""SELECT COUNT(*) n, COUNT(DISTINCT p.page_id) pages FROM posts p JOIN pages g ON g.id=p.page_id
                JOIN proxies x ON x.id=g.proxy_id WHERE p.status='scheduled' AND p.run_at<=? AND x.enabled=1
                AND x.status='bad'""", (int(now or time.time()),), one=True) or {}
    return {"posts": r.get("n") or 0, "pages": r.get("pages") or 0}


def checking():
    return _checking["on"]


def due(now=None):
    if not db.q("SELECT 1 FROM proxies WHERE enabled=1 LIMIT 1", one=True) or _checking["on"]:
        return False
    bad = db.q("SELECT 1 FROM proxies WHERE enabled=1 AND status='bad' LIMIT 1", one=True)
    every = 600 if bad else 3600  # có proxy chết → 10 phút thử lại 1 lần để đăng tiếp sớm
    return int(now or time.time()) - int(db.get("proxy_checked") or 0) >= every


# điều kiện SQL: Page dùng proxy đang chết → giữ bài lại (dùng chung cho bộ lập lịch)
BAD_PROXY_SQL = "NOT EXISTS (SELECT 1 FROM proxies x WHERE x.id=COALESCE(g.proxy_id,0) AND x.enabled=1 AND x.status='bad')"
