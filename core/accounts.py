"""SuperPage 2.2 – TOKEN (tài khoản Facebook) & gắn proxy cho token.

Mỗi token người dùng nạp vào = 1 dòng trong bảng accounts. Gắn proxy cho token thì:
  • mọi lệnh gọi Facebook bằng chính token đó (đổi token dài hạn, đọc danh sách Page, đồng bộ Page) đi qua proxy đó;
  • TẤT CẢ Page lấy từ token đó dùng chung proxy đó (Facebook thấy tài khoản và các Page của nó cùng 1 IP)
    – trừ Page bạn tự gán proxy riêng nếu bỏ tick "ghi đè".
  • Chia đều: proxy ít token nhất được chọn trước → số token / proxy chênh nhau tối đa 1.
  • Nạp token mới khi đã có proxy (bật "tự gắn proxy cho token mới"): token được gắn proxy TRƯỚC lệnh gọi
    Facebook đầu tiên → ngay từ lúc nạp đã không lộ IP thật.
"""
import hashlib
import json
import time

from . import db
from .log import log


class AccountError(ValueError):
    pass


def _hash(tok):
    return hashlib.sha256((tok or "").strip().encode()).hexdigest()[:32]


def _dec(v):
    from . import secure
    return secure.dec_safe(v, "token tài khoản") if v else ""


def _mask(t):
    t = t or ""
    return f"{t[:6]}…{t[-4:]}" if len(t) > 14 else "••••"


def _user_tokens():
    try:
        return json.loads(db.get("user_tokens_json") or "[]")
    except ValueError:
        return []


def seed():
    """Token đã lưu từ bản cũ (user_tokens_json) chưa có trong bảng accounts → thêm vào (tên tạm, chờ đồng bộ)."""
    have = {r["tok_hash"] for r in db.q("SELECT tok_hash FROM accounts")}
    n = 0
    for i, t in enumerate(_user_tokens(), 1):
        h = _hash(t)
        if h in have:
            continue
        db.x("""INSERT OR IGNORE INTO accounts(name, token, tok_hash, status, created) VALUES(?,?,?,?,?)""",
             (f"Token {i}", db.enc_token(t), h, "new", int(time.time())))
        have.add(h)
        n += 1
    return n


def _row(acc_id):
    r = db.q("SELECT * FROM accounts WHERE id=?", (acc_id,), one=True)
    if r:
        r["token"] = _dec(r["token"])
    return r


def all_accounts(with_token=False):
    rows = db.q("""SELECT a.*, (SELECT COUNT(*) FROM pages g WHERE g.account_id=a.id) pages_now FROM accounts a
                   ORDER BY a.id""")
    for r in rows:
        t = _dec(r.pop("token"))
        r["token_mask"] = _mask(t)
        if with_token:
            r["token"] = t
    return rows


def token_proxy_map():
    """{token người dùng: proxy_id} – cho bộ định tuyến proxy."""
    return {a["token"]: a["proxy_id"] for a in all_accounts(with_token=True) if a["proxy_id"] and a["token"]}


def _usable_proxies(only_ok=True):
    from . import proxy
    return [p for p in proxy.all_proxies() if p["enabled"] and (not only_ok or p["status"] != "bad")]


def _least_loaded(px, exclude_acc=None):
    load = {p["id"]: 0 for p in px}
    for r in db.q("SELECT id, proxy_id FROM accounts"):
        if r["proxy_id"] in load and r["id"] != exclude_acc:
            load[r["proxy_id"]] += 1
    order = [p["id"] for p in px]
    return min(order, key=lambda i: (load[i], order.index(i))) if order else 0


def begin_import(tok):
    """Gọi TRƯỚC mọi lệnh Facebook khi nạp token → trả id tài khoản. Token mới + đang bật tự gắn proxy → gắn luôn."""
    from . import proxy
    h = _hash(tok)
    r = db.q("SELECT id, proxy_id FROM accounts WHERE tok_hash=?", (h,), one=True)
    if r:
        acc = r["id"]
    else:
        acc = db.x("INSERT INTO accounts(name, token, tok_hash, status, created) VALUES(?,?,?,?,?)",
                   ("Token mới", db.enc_token(tok.strip()), h, "new", int(time.time())))
    row = db.q("SELECT proxy_id FROM accounts WHERE id=?", (acc,), one=True)
    if not row["proxy_id"] and db.get("proxy_auto_token") == "1":
        px = _usable_proxies(True)
        if px:
            best = _least_loaded(px, acc)
            db.x("UPDATE accounts SET proxy_id=? WHERE id=?", (best, acc))
            log(f"🌐 Token mới được tự gắn proxy #{best} trước khi kết nối Facebook")
    proxy.invalidate()
    return acc


def set_token(acc, tok):
    """Token đổi sang dài hạn → lưu token mới (vẫn giữ proxy của tài khoản)."""
    from . import proxy
    h = _hash(tok)
    other = db.q("SELECT id FROM accounts WHERE tok_hash=? AND id!=?", (h, acc), one=True)
    if other:
        _merge(other["id"], acc)
    db.x("UPDATE accounts SET token=?, tok_hash=? WHERE id=?", (db.enc_token(tok.strip()), h, acc))
    proxy.invalidate()


def _merge(old, new):
    """Hai dòng cùng 1 tài khoản (token cũ & token mới) → gộp về `new`. Giữ proxy CŨ của tài khoản (IP quen thuộc
    với Facebook) thay vì proxy vừa tự gắn cho token mới."""
    o = db.q("SELECT * FROM accounts WHERE id=?", (old,), one=True)
    n = db.q("SELECT * FROM accounts WHERE id=?", (new,), one=True)
    if not o or not n:
        return
    if o["proxy_id"]:
        db.x("UPDATE accounts SET proxy_id=? WHERE id=?", (o["proxy_id"], new))
    db.x("UPDATE pages SET account_id=? WHERE account_id=?", (new, old))
    db.x("DELETE FROM accounts WHERE id=?", (old,))
    old_tok = _dec(o["token"])
    toks = [t for t in _user_tokens() if t != old_tok]
    db.put("user_tokens_json", json.dumps(toks))


def finish_import(acc, uid, name, page_ids):
    """Nạp xong: ghi tên tài khoản, Page nào thuộc token này; Page mới nhận proxy của token."""
    from . import proxy
    if uid:
        for r in db.q("SELECT id FROM accounts WHERE uid=? AND id!=?", (uid, acc)):
            _merge(r["id"], acc)   # cùng tài khoản Facebook, token cũ → gộp
    db.x("UPDATE accounts SET uid=?, name=?, n_pages=?, status='ok', error='', updated=? WHERE id=?",
         (uid or "", (name or "")[:120], len(page_ids), int(time.time()), acc))
    for pid in page_ids:
        db.x("UPDATE pages SET account_id=? WHERE id=?", (acc, pid))
    _apply(acc, override=False)
    proxy.invalidate()


def fail_import(acc, msg):
    db.x("UPDATE accounts SET status='error', error=?, updated=? WHERE id=?", (str(msg)[:300], int(time.time()), acc))


def _apply(acc, override=True):
    """Proxy của token → các Page của token. override=False: không đụng Page đã được gán proxy riêng (manual)."""
    r = db.q("SELECT proxy_id FROM accounts WHERE id=?", (acc,), one=True)
    if not r:
        return 0
    x = r["proxy_id"] or 0
    if override:
        return db.xn("UPDATE pages SET proxy_id=?, proxy_src=? WHERE account_id=?", (x, "token" if x else "", acc))
    return db.xn("""UPDATE pages SET proxy_id=?, proxy_src=? WHERE account_id=?
                    AND (COALESCE(proxy_id,0)=0 OR proxy_src='token')""", (x, "token" if x else "", acc))


def assign(acc_ids, mode="even", only_ok=True, override=True):
    """Chia đều proxy cho các token được chọn (mode='even': chia lại tất cả; 'fill': chỉ token chưa có proxy)."""
    from . import proxy
    acc_ids = [int(i) for i in dict.fromkeys(acc_ids or [])]
    if not acc_ids:
        raise AccountError("Chưa chọn token nào")
    px = _usable_proxies(only_ok)
    if not px:
        raise AccountError("Chưa có proxy dùng được (thêm proxy hoặc bỏ tick 'chỉ dùng proxy đang sống')")
    if mode == "even":
        db.x(f"UPDATE accounts SET proxy_id=0 WHERE id IN ({','.join('?' * len(acc_ids))})", tuple(acc_ids))
    cur = {r["id"]: r["proxy_id"] for r in db.q("SELECT id, proxy_id FROM accounts")}
    load = {p["id"]: 0 for p in px}
    for a, x in cur.items():
        if x in load:
            load[x] += 1
    order = [p["id"] for p in px]
    n = pages = 0
    for a in acc_ids:
        if a not in cur:
            continue
        if not (mode == "fill" and cur.get(a)):
            best = min(order, key=lambda i: (load[i], order.index(i)))
            db.x("UPDATE accounts SET proxy_id=? WHERE id=?", (best, a))
            load[best] += 1
            n += 1
        pages += _apply(a, override)
    proxy.invalidate()
    log(f"🌐 Gắn proxy cho {n} token ({len(px)} proxy, mỗi proxy {min(load.values())}–{max(load.values())} token)"
        f" → {pages} Page dùng proxy theo token")
    return {"assigned": n, "proxies": len(px), "min": min(load.values()), "max": max(load.values()), "pages": pages}


def unassign(acc_ids):
    from . import proxy
    for a in acc_ids or []:
        db.x("UPDATE accounts SET proxy_id=0 WHERE id=?", (int(a),))
        db.x("UPDATE pages SET proxy_id=0, proxy_src='' WHERE account_id=? AND proxy_src='token'", (int(a),))
    proxy.invalidate()


def _pages_of(acc):
    """Page thuộc token này. Token chưa đồng bộ (nạp từ bản cũ) → hỏi Facebook danh sách Page của token
    (đi qua proxy của token). Page đang thuộc token KHÁC thì không tính (token kia vẫn quản lý Page đó)."""
    ids = [r["id"] for r in db.q("SELECT id FROM pages WHERE account_id=?", (acc["id"],))]
    if ids or not acc.get("token"):
        return ids, True
    from . import graph
    try:
        fb = [p["id"] for p in graph.fetch_pages(acc["token"])]
    except Exception as e:  # noqa
        log(f"🔑 Không đọc được danh sách Page của token '{acc.get('name')}': {e}", "err")
        return [], False
    return [r["id"] for r in db.q(f"SELECT id FROM pages WHERE id IN ({','.join('?' * len(fb))}) AND COALESCE(account_id,0) IN (0, ?)",
                                  tuple(fb) + (acc["id"],))] if fb else [], True


def delete(acc_ids, with_pages=True):
    """Xoá token khỏi tool – kèm TOÀN BỘ Page lấy từ token đó (bài chưa đăng của các Page này bị huỷ)."""
    from . import proxy
    toks = _user_tokens()
    n_tok = n_pages = 0
    unknown = []
    for a in acc_ids or []:
        r = _row(int(a))
        if not r:
            continue
        if with_pages:
            ids, ok = _pages_of(r)
            if not ok:
                unknown.append(r.get("name") or f"Token #{r['id']}")
            n_pages += db.delete_pages(ids)
        toks = [t for t in toks if t != r["token"]]
        db.x("UPDATE pages SET account_id=0 WHERE account_id=?", (int(a),))
        db.x("DELETE FROM accounts WHERE id=?", (int(a),))
        n_tok += 1
    db.put("user_tokens_json", json.dumps(toks))
    proxy.invalidate()
    log(f"🔑 Xoá {n_tok} token" + (f" + {n_pages} Page của các token đó (bài chưa đăng của các Page này đã huỷ)"
                                   if with_pages else ""))
    return {"tokens": n_tok, "pages": n_pages, "unknown": unknown}


def on_proxy_deleted(proxy_id):
    db.x("UPDATE accounts SET proxy_id=0 WHERE proxy_id=?", (int(proxy_id),))
