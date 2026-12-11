"""SuperPage Pro – XOÁ SẠCH token / Page / Ứng dụng (App) khỏi dữ liệu của tool.

"Xoá sạch" nghĩa là không còn bất kỳ dấu vết nào trong tdup.db:
  • Page: dòng Page (kèm token Page đã mã hoá), toàn bộ bài trong lịch & lịch sử đăng, tác vụ Reels + nhật ký Reels,
    số liệu đo lường (theo ngày, theo bài, realtime 5 phút), hồ sơ Page / ảnh AI gắn với Page, luật bình luận riêng
    của Page, Page trong chiến dịch AI và chiến dịch chia video.
  • Token (tài khoản Facebook): dòng token, token trong danh sách "Làm mới tất cả", + (tuỳ chọn) mọi Page lấy từ token.
  • Ứng dụng (App): App trong mục Báo lỗi, mọi token tạo bằng App đó + Page của chúng, và App ID / App Secret trong
    Cài đặt nếu đó là App đang dùng.
Sau khi xoá: ghi đè vùng dữ liệu cũ (secure_delete đã bật), gom WAL và VACUUM → token cũ không còn sót trong file.
Tuỳ chọn xoá luôn các bản sao lưu cũ (vì bản sao lưu vẫn còn chứa dữ liệu vừa xoá).

Chỉ xoá trong máy (dữ liệu của SuperPage) – KHÔNG xoá gì trên Facebook.
"""
import json
import os
import threading

from . import db
from .log import forget_known, log

_lock = threading.Lock()


def _in(ids):
    return ",".join("?" * len(ids))


def _tables():
    return {r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table'")}


def _strip_json_ids(table, col, ids):
    """Bỏ các Page đã xoá khỏi cột JSON danh sách Page (chiến dịch AI, chiến dịch chia video)."""
    ids = set(ids)
    n = 0
    for r in db.q(f"SELECT id, {col} v FROM {table}"):
        try:
            cur = json.loads(r["v"] or "[]")
        except ValueError:
            continue
        if not isinstance(cur, list):
            continue
        new = [x for x in cur if str(x) not in ids]
        if len(new) != len(cur):
            db.x(f"UPDATE {table} SET {col}=? WHERE id=?", (json.dumps(new), r["id"]))
            n += 1
    return n


def purge_pages(ids):
    """Xoá sạch Page khỏi dữ liệu. → {pages, posts, reels, stats}"""
    ids = [str(i) for i in dict.fromkeys(ids or []) if i]
    out = {"pages": 0, "posts": 0, "reels": 0, "stats": 0}
    if not ids:
        return out
    t = _tables()
    with _lock:
        for k in range(0, len(ids), 400):
            part = ids[k:k + 400]
            a = tuple(part)
            if "reel_jobs" in t:
                jobs = [r["id"] for r in db.q(f"SELECT id FROM reel_jobs WHERE page_id IN ({_in(part)})", a)]
                for j in range(0, len(jobs), 400):
                    jj = tuple(jobs[j:j + 400])
                    db.x(f"DELETE FROM reel_events WHERE job_id IN ({_in(jj)})", jj)
                out["reels"] += db.xn(f"DELETE FROM reel_jobs WHERE page_id IN ({_in(part)})", a)
            out["posts"] += db.xn(f"DELETE FROM posts WHERE page_id IN ({_in(part)})", a)
            for tb in ("stats_daily", "stats_snap", "stats_posts", "stats_post_daily", "stats_pages",
                       "rt_post", "rt_slots", "rt_pages", "safety_log"):
                if tb in t:
                    out["stats"] += db.xn(f"DELETE FROM {tb} WHERE page_id IN ({_in(part)})", a)
            for tb in ("profile_items", "ai_batch_items"):
                if tb in t:
                    db.xn(f"DELETE FROM {tb} WHERE page_id IN ({_in(part)})", a)
            db.xn(f"DELETE FROM rules WHERE page_id IN ({_in(part)})", a)
            out["pages"] += db.xn(f"DELETE FROM pages WHERE id IN ({_in(part)})", a)
        _strip_json_ids("campaigns", "page_ids", ids)
        if "bulk_jobs" in t:
            _strip_json_ids("bulk_jobs", "page_ids", ids)
    try:
        from . import proxy
        proxy.invalidate()
    except Exception:  # noqa
        pass
    return out


def _user_tokens():
    try:
        return json.loads(db.get("user_tokens_json") or "[]")
    except ValueError:
        return []


def purge_accounts(acc_ids, with_pages=True):
    """Xoá sạch token (tài khoản). with_pages=True → xoá sạch luôn mọi Page lấy từ token đó."""
    from . import accounts
    acc_ids = [int(i) for i in dict.fromkeys(acc_ids or [])]
    res = {"tokens": 0, "pages": 0, "posts": 0, "unknown": []}
    toks = _user_tokens()
    for a in acc_ids:
        r = accounts._row(a)
        if not r:
            continue
        if with_pages:
            pids, ok = accounts._pages_of(r)
            if not ok:
                res["unknown"].append(r.get("name") or f"Token #{a}")
            x = purge_pages(pids)
            res["pages"] += x["pages"]
            res["posts"] += x["posts"]
        if r.get("token"):
            toks = [t for t in toks if t != r["token"]]
            if db.get("user_token") == r["token"]:
                db.put("user_token", "")
        db.x("UPDATE pages SET account_id=0, proxy_src=CASE WHEN proxy_src='token' THEN '' ELSE proxy_src END, "
             "proxy_id=CASE WHEN proxy_src='token' THEN 0 ELSE proxy_id END WHERE account_id=?", (a,))
        db.x("DELETE FROM accounts WHERE id=?", (a,))
        res["tokens"] += 1
    db.put("user_tokens_json", json.dumps(toks))
    try:
        from . import proxy
        proxy.invalidate()
    except Exception:  # noqa
        pass
    return res


def purge_apps(app_ids, with_tokens=True, with_pages=True):
    """Xoá sạch Ứng dụng (App): App khỏi mục Báo lỗi + token tạo bằng App + Page của các token đó
    + Page được ghi nhận thuộc App + App ID / App Secret trong Cài đặt nếu trùng."""
    app_ids = [str(i) for i in dict.fromkeys(app_ids or []) if str(i).strip()]
    res = {"apps": 0, "tokens": 0, "pages": 0, "posts": 0, "settings": False, "unknown": []}
    if not app_ids:
        return res
    real = [i for i in app_ids if i != "?"]
    if with_tokens:
        accs = []
        if real:
            accs = [r["id"] for r in db.q(f"SELECT id FROM accounts WHERE app_id IN ({_in(real)})", tuple(real))]
        if "?" in app_ids:  # "Không rõ App" = token lỗi trước khi tool biết App → token chết, chưa có app_id
            accs += [r["id"] for r in db.q("SELECT id FROM accounts WHERE COALESCE(app_id,'')='' AND dg_status='dead'")]
        x = purge_accounts(accs, with_pages)
        res["tokens"], res["pages"], res["posts"], res["unknown"] = x["tokens"], x["pages"], x["posts"], x["unknown"]
    if with_pages and real:
        pids = [r["id"] for r in db.q(f"SELECT id FROM pages WHERE app_id IN ({_in(real)})", tuple(real))]
        x = purge_pages(pids)
        res["pages"] += x["pages"]
        res["posts"] += x["posts"]
    res["apps"] = db.xn(f"DELETE FROM dg_apps WHERE id IN ({_in(app_ids)})", tuple(app_ids))
    if db.get("app_id") and db.get("app_id").strip() in real:
        db.put("app_id", "")
        db.put("app_secret", "")
        res["settings"] = True
    return res


def finalize(wipe_backups=False):
    """Ghi đè vùng trống + gom WAL + VACUUM → dữ liệu đã xoá không còn khôi phục được từ tdup.db.
    wipe_backups=True: xoá luôn các bản sao lưu cũ trong data/backups (chúng vẫn chứa dữ liệu vừa xoá)."""
    forget_known()
    with db._lock:
        c = db.conn()
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c.execute("VACUUM")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()
    n = 0
    if wipe_backups and os.path.isdir(db.BACKUPS):
        for f in os.listdir(db.BACKUPS):
            p = os.path.join(db.BACKUPS, f)
            try:
                if os.path.isfile(p):
                    _shred(p)
                    n += 1
            except OSError as e:
                log(f"Không xoá được bản sao lưu {f}: {e}", "err")
    return n


def _shred(path):
    """Ghi đè 0 lên file rồi mới xoá (khó khôi phục hơn xoá thường)."""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b") as f:
            left = size
            blk = b"\0" * (1 << 20)
            while left > 0:
                f.write(blk[:min(left, len(blk))])
                left -= len(blk)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    os.remove(path)


def summary_text(kind, r, wiped=0):
    if kind == "pages":
        s = f"🧹 Đã xoá sạch {r['pages']} Page (+ {r['posts']} bài/lịch sử, {r['reels']} tác vụ Reels, {r['stats']} dòng số liệu)"
    elif kind == "tokens":
        s = f"🧹 Đã xoá sạch {r['tokens']} token" + (f" + {r['pages']} Page ({r['posts']} bài)" if r.get("pages") else "")
    else:
        s = (f"🧹 Đã xoá sạch {r['apps']} Ứng dụng (App), {r['tokens']} token, {r['pages']} Page ({r['posts']} bài)"
             + (" · đã xoá App ID/App Secret trong Cài đặt" if r.get("settings") else ""))
    if wiped:
        s += f" · đã huỷ {wiped} bản sao lưu cũ"
    return s
