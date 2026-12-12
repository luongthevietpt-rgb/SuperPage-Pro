"""SuperPage Pro – ĐO LƯỜNG REALTIME 5 PHÚT.

Page Insights của Facebook chốt theo NGÀY (giờ Mỹ) → không xem được "5 phút vừa rồi Page có bao nhiêu lượt xem".
Cách SuperPage Pro đo gần thời gian thực:
  • Cứ mỗi 5 phút (chỉnh được 5–60) đọc 1 lệnh duy nhất / Page: số follow hiện tại + 25 bài mới nhất kèm
    cảm xúc, bình luận, chia sẻ và lượt xem từng bài (post_media_view). Chỉ ĐỌC, không đăng/sửa gì.
  • So với lần đọc trước → phần TĂNG THÊM của từng bài = hoạt động trong 5 phút đó.
    Bài mới đăng sau lần đọc trước: tính toàn bộ số của nó (bắt đầu từ 0).
  • Follow: chênh lệch số follow giữa 2 lần đọc.
Lần đọc đầu tiên chỉ lấy mốc (chưa có số tăng). Số liệu giữ 8 ngày (đủ xem 7 ngày theo từng khung 5 phút / giờ).
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import db, graph
from .log import log

SLOT = 300
KEEP_DAYS = 8
WORKERS = 6
_prog = {"running": False, "done": 0, "total": 0, "started": 0, "finished": 0, "errors": 0}
_lock = threading.Lock()

POST_F = ("id,created_time,shares,reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0)")


def _ts(s):
    try:
        return int(datetime.strptime((s or "").replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except ValueError:
        return 0


def _views(p):
    n = 0
    for ins in ((p.get("insights") or {}).get("data") or []):
        for v in ins.get("values") or []:
            x = v.get("value")
            n += int(x) if isinstance(x, (int, float)) else 0
    return n


def _read(pg):
    base = "followers_count,fan_count,posts.limit(25){%s%s}"
    try:
        return graph.call("GET", pg["id"], pg["token"],
                          {"fields": base % (POST_F, ",insights.metric(post_media_view){values}")}, timeout=40)
    except graph.GraphError as e:
        if e.kind in ("token", "blocked", "spam", "network"):
            raise
        return graph.call("GET", pg["id"], pg["token"], {"fields": base % (POST_F, "")}, timeout=40)


def collect_page(pg, now=None):
    now = int(now or time.time())
    slot = now - now % SLOT
    st = db.q("SELECT * FROM rt_pages WHERE page_id=?", (pg["id"],), one=True) or {}
    last = int(st.get("last_at") or 0)
    try:
        j = _read(pg)
    except graph.GraphError as e:
        db.x("""INSERT INTO rt_pages(page_id, last_at, followers, error) VALUES(?,?,?,?)
                ON CONFLICT(page_id) DO UPDATE SET error=excluded.error""", (pg["id"], last, st.get("followers") or 0,
                                                                             str(e)[:300]))
        if e.kind == "blocked":
            raise
        return False
    fol = int(j.get("followers_count") or j.get("fan_count") or 0)
    posts = (j.get("posts") or {}).get("data") or []
    ids = [p["id"] for p in posts if p.get("id")]
    prev = {}
    if ids:
        prev = {r["post_id"]: r for r in db.q(f"SELECT * FROM rt_post WHERE post_id IN ({','.join('?' * len(ids))})",
                                              tuple(ids))}
    d = {"views": 0, "reactions": 0, "comments": 0, "shares": 0, "new_posts": 0}
    rows = []
    for p in posts:
        cur = {"views": _views(p), "reactions": ((p.get("reactions") or {}).get("summary") or {}).get("total_count", 0) or 0,
               "comments": ((p.get("comments") or {}).get("summary") or {}).get("total_count", 0) or 0,
               "shares": (p.get("shares") or {}).get("count", 0) or 0}
        ct = _ts(p.get("created_time"))
        o = prev.get(p["id"])
        if o:
            for k in cur:
                d[k] += max(0, int(cur[k]) - int(o[k] or 0))
            # lượt xem có lúc Facebook trả 0 (chưa tính xong) → không để số cũ bị ghi đè thành 0
            cur["views"] = max(int(cur["views"]), int(o["views"] or 0))
        elif last and ct >= last - 60:
            for k in cur:
                d[k] += int(cur[k])
            d["new_posts"] += 1
        rows.append((p["id"], pg["id"], ct, int(cur["views"]), int(cur["reactions"]), int(cur["comments"]),
                     int(cur["shares"]), now))
    if rows:
        db.x_many("""INSERT INTO rt_post(post_id, page_id, created, views, reactions, comments, shares, seen_at)
                     VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(post_id) DO UPDATE SET views=excluded.views,
                     reactions=excluded.reactions, comments=excluded.comments, shares=excluded.shares,
                     seen_at=excluded.seen_at""", rows)
    fdelta = (fol - int(st.get("followers") or 0)) if last and st.get("followers") else 0
    if last:
        db.x("""INSERT INTO rt_slots(page_id, slot, views, reactions, comments, shares, followers, fdelta, new_posts)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(page_id, slot) DO UPDATE SET views=views+excluded.views,
                reactions=reactions+excluded.reactions, comments=comments+excluded.comments, shares=shares+excluded.shares,
                followers=excluded.followers, fdelta=fdelta+excluded.fdelta, new_posts=new_posts+excluded.new_posts""",
             (pg["id"], slot, d["views"], d["reactions"], d["comments"], d["shares"], fol, fdelta, d["new_posts"]))
    db.x("""INSERT INTO rt_pages(page_id, last_at, followers, error) VALUES(?,?,?,'')
            ON CONFLICT(page_id) DO UPDATE SET last_at=excluded.last_at, followers=excluded.followers, error=''""",
         (pg["id"], now, fol))
    db.x("UPDATE pages SET followers=? WHERE id=?", (fol, pg["id"]))
    return True


_alert_hooks = []  # bot Telegram đăng ký hàm gửi tin vào đây
ALERT_EVERY = 6 * 3600  # mỗi Page báo tối đa 1 lần / 6 giờ


def check_alerts(now=None):
    """Page có lượt xem 60 phút qua ≥ ngưỡng (Cài đặt Telegram → 🔔 Thông báo) → gửi 1 tin "🔥 Page đang bùng view"."""
    th = int(db.get("tg_rt_alert") or 0)
    if th <= 0 or not _alert_hooks:
        return []
    now = int(now or time.time())
    rows = db.q("""SELECT s.page_id, SUM(s.views) v, g.name FROM rt_slots s JOIN pages g ON g.id=s.page_id
                   WHERE s.slot>=? GROUP BY s.page_id HAVING v>=? ORDER BY v DESC""", (now - 3600, th))
    try:
        sent = {k: v for k, v in json.loads(db.get("rt_alerted") or "{}").items() if now - v < 86400}
    except ValueError:
        sent = {}
    hot = [r for r in rows if now - int(sent.get(r["page_id"]) or 0) >= ALERT_EVERY]
    if not hot:
        return []
    for r in hot:
        sent[r["page_id"]] = now
    db.put("rt_alerted", json.dumps(sent))
    msg = f"🔥 Page đang bùng view (≥ {th:,} lượt xem / 60 phút):\n" + "\n".join(
        f"• {r['name']}: {int(r['v']):,} lượt xem" for r in hot[:15])
    for h in list(_alert_hooks):
        try:
            h(msg)
        except Exception:  # noqa
            pass
    return hot


def collect_all(pages, reason="tự động"):
    with _lock:
        if _prog["running"]:
            return False
        _prog.update(running=True, done=0, total=len(pages), started=int(time.time()), errors=0)
    try:
        now = int(time.time())

        def one(pg):
            ok = False
            try:
                ok = collect_page(pg, now)
            except Exception as e:  # noqa
                log(f"⚡ Realtime {pg.get('name')}: {e}", "err")
            with _lock:
                _prog["done"] += 1
                _prog["errors"] += 0 if ok else 1
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            list(ex.map(one, pages))
        db.put("rt_last", now)
        _prune(now)
        try:
            check_alerts(now)
        except Exception as e:  # noqa – cảnh báo lỗi không được làm hỏng lượt đo
            log(f"⚡ Cảnh báo realtime lỗi: {e}", "err")
        if reason != "tự động":
            log(f"⚡ Realtime ({reason}): {len(pages)} Page, {_prog['errors']} lỗi")
        return True
    finally:
        with _lock:
            _prog.update(running=False, finished=int(time.time()))


def _prune(now):
    db.x("DELETE FROM rt_slots WHERE slot < ?", (now - KEEP_DAYS * 86400,))
    db.x("DELETE FROM rt_post WHERE seen_at < ?", (now - 3 * 86400,))


def progress():
    with _lock:
        return dict(_prog)


def every():
    try:
        return max(5, min(60, int(db.get("rt_every_min") or 5))) * 60
    except ValueError:
        return SLOT


def due(now=None):
    if db.get("rt_auto") != "1" or _prog["running"]:
        return False
    return int(now or time.time()) - int(db.get("rt_last") or 0) >= every() - 5


# ---------------- báo cáo ----------------
def report(scope="all", hours=6, step=None):
    from . import stats
    hours = max(1, min(168, int(hours or 6)))
    step = int(step or (300 if hours <= 12 else 1800 if hours <= 48 else 3600))
    step = max(SLOT, step - step % SLOT)
    pages = stats.scope_pages(scope)
    ids = [p["id"] for p in pages]
    now = int(time.time())
    end = now - now % step + step
    start = end - hours * 3600
    n = (end - start) // step
    series = [{"t": start + i * step, "views": 0, "eng": 0, "reactions": 0, "comments": 0, "shares": 0, "fdelta": 0,
               "new_posts": 0} for i in range(n)]
    by_page = {}
    q = ",".join("?" * len(ids))
    today0 = int(datetime.combine(datetime.now().date(), datetime.min.time()).timestamp())
    lo = min(start, today0, now - 7200)
    rows = db.q(f"SELECT * FROM rt_slots WHERE page_id IN ({q}) AND slot>=?", tuple(ids) + (lo,)) if ids else []
    k5 = {"views": 0, "eng": 0, "fdelta": 0}
    k60 = dict(k5)
    kp60 = dict(k5)
    ktd = {"views": 0, "eng": 0, "fdelta": 0, "new_posts": 0}
    last_slot = max([r["slot"] for r in rows], default=0)
    for r in rows:
        eng = r["reactions"] + r["comments"] + r["shares"]
        if r["slot"] >= start:
            i = (r["slot"] - start) // step
            if 0 <= i < n:
                s = series[i]
                s["views"] += r["views"]
                s["reactions"] += r["reactions"]
                s["comments"] += r["comments"]
                s["shares"] += r["shares"]
                s["eng"] += eng
                s["fdelta"] += r["fdelta"]
                s["new_posts"] += r["new_posts"]
        for bucket, ok in ((k5, r["slot"] == last_slot), (k60, r["slot"] >= now - 3600),
                           (kp60, now - 7200 <= r["slot"] < now - 3600)):
            if ok:
                bucket["views"] += r["views"]
                bucket["eng"] += eng
                bucket["fdelta"] += r["fdelta"]
        if r["slot"] >= today0:
            ktd["views"] += r["views"]
            ktd["eng"] += eng
            ktd["fdelta"] += r["fdelta"]
            ktd["new_posts"] += r["new_posts"]
        if r["slot"] >= now - 3600:
            b = by_page.setdefault(r["page_id"], {"views": 0, "eng": 0, "fdelta": 0})
            b["views"] += r["views"]
            b["eng"] += eng
            b["fdelta"] += r["fdelta"]
    st = {r["page_id"]: r for r in db.q(f"SELECT * FROM rt_pages WHERE page_id IN ({q})", tuple(ids))} if ids else {}
    names = {p["id"]: p for p in pages}
    top = sorted(({"id": pid, "name": names[pid]["name"], "picture": names[pid].get("picture"), **v}
                  for pid, v in by_page.items() if pid in names),
                 key=lambda x: (x["views"], x["eng"]), reverse=True)[:15]
    errs = [{"name": names[pid]["name"], "error": r["error"]} for pid, r in st.items() if r.get("error") and pid in names]

    def pct(a, b):
        return None if not b else round((a - b) * 100.0 / b, 1)
    last = int(db.get("rt_last") or 0)
    return {"series": series, "step": step, "hours": hours, "now": now, "last": last,
            "next": (last + every()) if db.get("rt_auto") == "1" and last else 0, "every_min": every() // 60,
            "auto": db.get("rt_auto") == "1", "progress": progress(), "n_pages": len(pages),
            "tracked": sum(1 for pid in ids if (st.get(pid) or {}).get("last_at")),
            "followers": sum(int((st.get(pid) or {}).get("followers") or names[pid].get("followers") or 0) for pid in ids),
            "k5": k5, "k60": k60, "kprev60": kp60, "today": ktd,
            "trend_views": pct(k60["views"], kp60["views"]), "trend_eng": pct(k60["eng"], kp60["eng"]),
            "last_slot": last_slot, "top": top, "errors": errs[:20], "n_errors": len(errs)}
