"""SuperPage – ĐO LƯỜNG từng Page, từng nhóm Page và toàn bộ Page theo ngày / tuần / tháng.

Nguồn số liệu (API chính thức, chỉ ĐỌC):
  • Page Insights (period=day): lượt xem, người tiếp cận, tương tác, lượt xem video, follow mới, bỏ follow,
    tổng follow. Chỉ dùng các chỉ số Meta còn hỗ trợ sau đợt bỏ "impressions" (11/2025 – 06/2026).
    Chỉ số nào Facebook báo không hợp lệ → tool tự bỏ, không làm hỏng các chỉ số khác.
  • Số follow hiện tại (followers_count) – đọc mỗi lần cập nhật → "gần thời gian thực".
  • Bài đăng của Page (posts): số bài, cảm xúc, bình luận, chia sẻ theo ngày đăng.
  • Lịch sử đăng của chính SuperPage: số bài đã đăng / lỗi – thời gian thực tuyệt đối (đọc DB).

Gần thời gian thực: tool tự cập nhật mỗi N phút (mặc định 30) + nút "Cập nhật ngay".

SỐ HÔM NAY (2.1.1): Page Insights theo ngày được Facebook chốt theo ngày giờ Mỹ (PT) → với giờ Việt Nam, số của
"hôm nay" gần như luôn = 0 cho tới hôm sau. Vì vậy tool chụp lại số liệu TỪNG BÀI (lượt xem, cảm xúc, bình luận,
chia sẻ – Facebook cập nhật gần thời gian thực) mỗi lượt cập nhật, lấy phần TĂNG THÊM trong ngày → "tạm tính" cho
Lượt xem / Tương tác của các ngày Facebook chưa chốt; Follow ròng tạm tính từ số follow đọc trực tiếp.
Khi Facebook chốt số chính thức, tool tự thay số tạm tính bằng số chính thức.
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from . import db, graph
from .log import log

# (tên chỉ số Facebook, khoá nội bộ, tên tiếng Việt)
METRICS = [
    ("page_media_view", "views", "Lượt xem"),
    ("page_total_media_view_unique", "reach", "Người xem (tiếp cận)"),
    ("page_post_engagements", "engage", "Tương tác"),
    ("page_video_views", "video", "Lượt xem video"),
    ("page_daily_follows_unique", "follows", "Follow mới"),
    ("page_daily_unfollows_unique", "unfollows", "Bỏ follow"),
    ("page_follows", "followers", "Tổng follow"),
]
FB2KEY = {m: k for m, k, _ in METRICS}
LABEL = {k: v for _, k, v in METRICS} | {
    "net": "Follow ròng", "posts": "Bài đăng (Facebook)", "reactions": "Cảm xúc", "comments": "Bình luận",
    "shares": "Chia sẻ", "post_views": "Lượt xem bài", "tool_done": "SuperPage đã đăng", "tool_failed": "SuperPage đăng lỗi"}
SUM_KEYS = ("views", "reach", "engage", "video", "follows", "unfollows")
FIRST_DAYS = 89      # lần đầu lấy 90 ngày (Meta cho tối đa 90 ngày/lần gọi)
REFRESH_DAYS = 3     # các lần sau chỉ lấy lại 3 ngày gần nhất (hôm nay + 2 ngày Facebook còn cập nhật)
POST_DAYS_FIRST = 35
POST_DAYS = 14       # theo dõi số liệu từng bài trong 14 ngày gần nhất (đủ cho phần lớn lượt xem của video/Reels)
RT_DAYS = 3          # chỉ dùng số tạm tính cho 3 ngày gần nhất (các ngày cũ hơn Facebook đã chốt)
OFFICIAL = ("views", "reach", "engage", "video")
WORKERS = 4

_prog = {"running": False, "done": 0, "total": 0, "started": 0, "finished": 0, "errors": 0}
_lock = threading.Lock()


# ---------------- tiện ích ----------------
def _fb_day(end_time):
    """Giá trị ngày D của Facebook có end_time = đầu ngày D+1 (giờ Mỹ) → lấy ngày của (end_time − 1 ngày)."""
    try:
        t = datetime.strptime(end_time.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
    except (ValueError, AttributeError):
        return None
    return (t.astimezone(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")


def _num(v):
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, dict):  # chỉ số có breakdown → cộng lại
        return sum(_num(x) for x in v.values())
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _local_day(ts):
    return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")


def bad_metrics():
    try:
        return set(json.loads(db.get("stats_bad_metrics") or "[]"))
    except ValueError:
        return set()


def _mark_bad(m):
    b = bad_metrics()
    b.add(m)
    db.put("stats_bad_metrics", json.dumps(sorted(b)))
    log(f"📈 Facebook không còn hỗ trợ chỉ số '{m}' → bỏ qua chỉ số này")


def _is_invalid_metric(e):
    t = str(e).lower()
    return getattr(e, "code", None) == 100 and ("metric" in t or "insights" in t)


# ---------------- thu thập ----------------
def _insights(pg, since, until):
    """Gọi /insights cho nhiều chỉ số 1 lần; chỉ số nào Facebook báo không hợp lệ → thử từng cái để loại riêng nó."""
    ms = [m for m, _, _ in METRICS if m not in bad_metrics()]
    if not ms:
        return []
    p = {"period": "day", "since": int(since), "until": int(until)}
    try:
        return graph.call("GET", f"{pg['id']}/insights", pg["token"], {**p, "metric": ",".join(ms)}).get("data", [])
    except graph.GraphError as e:
        if not _is_invalid_metric(e):
            raise
    out = []
    for m in ms:
        try:
            out += graph.call("GET", f"{pg['id']}/insights", pg["token"], {**p, "metric": m}).get("data", [])
        except graph.GraphError as e:
            if _is_invalid_metric(e):
                _mark_bad(m)
            else:
                raise
    return out


POST_FIELDS = ("id,created_time,permalink_url,shares,reactions.summary(total_count).limit(0),"
               "comments.summary(total_count).limit(0)")


def _posts(pg, since):
    try:
        rows = graph.paged(f"{pg['id']}/posts", pg["token"],
                           {"fields": POST_FIELDS + ",insights.metric(post_media_view){values}", "since": int(since),
                            "limit": 50}, limit_pages=6)
    except graph.GraphError as e:
        if e.kind in ("token", "blocked", "spam"):
            raise
        rows = graph.paged(f"{pg['id']}/posts", pg["token"], {"fields": POST_FIELDS, "since": int(since), "limit": 50},
                           limit_pages=6)
    return rows


def _ts(s):
    try:
        return int(datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except (ValueError, AttributeError):
        return 0


def collect_page(pg, now=None):
    now = int(now or time.time())
    st = db.q("SELECT * FROM stats_pages WHERE page_id=?", (pg["id"],), one=True) or {}
    first = not st.get("first_done")
    try:
        # 1) Insights theo ngày
        rows = _insights(pg, now - (FIRST_DAYS if first else REFRESH_DAYS) * 86400, now)
        vals = []
        for it in rows:
            key = FB2KEY.get(it.get("name"))
            if not key or (it.get("period") not in (None, "day")):
                continue
            for v in it.get("values") or []:
                d = _fb_day(v.get("end_time"))
                if d:
                    vals.append((pg["id"], d, key, _num(v.get("value")), now))
        if vals:
            db.x_many("""INSERT INTO stats_daily(page_id, day, metric, value, updated) VALUES(?,?,?,?,?)
                         ON CONFLICT(page_id, day, metric) DO UPDATE SET value=excluded.value, updated=excluded.updated""",
                      vals)
        # 2) Follow hiện tại (gần thời gian thực)
        b = graph.page_basic(pg["id"], pg["token"])
        fol = int(b.get("followers_count") or b.get("fan_count") or 0)
        db.x("UPDATE pages SET followers=? WHERE id=?", (fol, pg["id"]))
        last = db.q("SELECT at, followers FROM stats_snap WHERE page_id=? ORDER BY at DESC LIMIT 1", (pg["id"],), one=True)
        if not last or last["followers"] != fol or now - last["at"] >= 3 * 3600:
            db.x("INSERT INTO stats_snap(page_id, at, followers) VALUES(?,?,?)", (pg["id"], now, fol))
        # 3) Bài đăng + tương tác từng bài
        prow = []
        for p in _posts(pg, now - (POST_DAYS_FIRST if first else POST_DAYS) * 86400):
            ct = _ts(p.get("created_time", ""))
            if not ct:
                continue
            pv = 0
            for ins in ((p.get("insights") or {}).get("data") or []):
                for v in ins.get("values") or []:
                    pv += _num(v.get("value"))
            prow.append((p["id"], pg["id"], ct, _local_day(ct), p.get("permalink_url") or "",
                         ((p.get("reactions") or {}).get("summary") or {}).get("total_count", 0),
                         ((p.get("comments") or {}).get("summary") or {}).get("total_count", 0),
                         (p.get("shares") or {}).get("count", 0), pv, now))
        if prow:
            db.x_many("""INSERT INTO stats_posts(id, page_id, created, day, permalink, reactions, comments, shares, views, updated)
                         VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET reactions=excluded.reactions,
                         comments=excluded.comments, shares=excluded.shares, views=excluded.views, updated=excluded.updated""",
                      prow)
            today = _local_day(now)
            db.x_many("""INSERT INTO stats_post_daily(post_id, page_id, day, views, reactions, comments, shares, updated)
                         VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(post_id, day) DO UPDATE SET views=MAX(views, excluded.views),
                         reactions=excluded.reactions, comments=excluded.comments, shares=excluded.shares,
                         updated=excluded.updated""",
                      [(r[0], r[1], today, r[8], r[5], r[6], r[7], now) for r in prow])
        db.x("""INSERT INTO stats_pages(page_id, last_at, first_done, error) VALUES(?,?,1,'')
                ON CONFLICT(page_id) DO UPDATE SET last_at=excluded.last_at, first_done=1, error=''""", (pg["id"], now))
        return True
    except graph.GraphError as e:
        db.x("""INSERT INTO stats_pages(page_id, last_at, first_done, error) VALUES(?,?,0,?)
                ON CONFLICT(page_id) DO UPDATE SET last_at=excluded.last_at, error=excluded.error""",
             (pg["id"], now, str(e)[:300]))
        if e.kind == "blocked":
            raise
        return False


def collect_all(pages, reason="tự động"):
    """Cập nhật số liệu cho các Page (chạy nền, nhiều luồng). Bỏ qua nếu đang có lượt cập nhật khác."""
    with _lock:
        if _prog["running"]:
            return False
        _prog.update(running=True, done=0, total=len(pages), started=int(time.time()), errors=0)
    try:
        def one(pg):
            ok = False
            try:
                ok = collect_page(pg)
            except Exception as e:  # noqa
                log(f"📈 Lấy số liệu {pg.get('name')} lỗi: {e}", "err")
            with _lock:
                _prog["done"] += 1
                _prog["errors"] += 0 if ok else 1
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            list(ex.map(one, pages))
        db.put("stats_last", int(time.time()))
        if reason != "tự động" or _prog["errors"]:
            log(f"📈 Cập nhật số liệu ({reason}): {len(pages)} Page, {_prog['errors']} lỗi")
        return True
    finally:
        with _lock:
            _prog.update(running=False, finished=int(time.time()))


def progress():
    with _lock:
        return dict(_prog)


def due(now=None):
    if db.get("stats_auto") != "1":
        return False
    try:
        every = max(5, int(db.get("stats_poll_min") or 30)) * 60
    except ValueError:
        every = 1800
    return int(now or time.time()) - int(db.get("stats_last") or 0) >= every and not _prog["running"]


# ---------------- tổng hợp ----------------
def _d(s):
    return date.fromisoformat(s)


def buckets(gran, n, today=None):
    """→ [(nhãn, ngày đầu, ngày cuối)] từ cũ → mới. Tuần bắt đầu Thứ 2, tháng theo lịch."""
    today = today or date.today()
    out = []
    if gran == "week":
        start = today - timedelta(days=today.weekday())
        for i in range(n - 1, -1, -1):
            a = start - timedelta(weeks=i)
            b = a + timedelta(days=6)
            out.append((f"{a:%d/%m}–{b:%d/%m}", a, b))
    elif gran == "month":
        y, m = today.year, today.month
        for i in range(n - 1, -1, -1):
            yy, mm = y, m - i
            while mm <= 0:
                mm += 12
                yy -= 1
            a = date(yy, mm, 1)
            b = (date(yy + (mm == 12), mm % 12 + 1, 1) - timedelta(days=1))
            out.append((f"T{mm}/{yy}", a, b))
    else:
        for i in range(n - 1, -1, -1):
            a = today - timedelta(days=i)
            out.append((f"{a:%d/%m}", a, a))
    return out


def scope_pages(scope):
    pages = db.pages(True)
    if scope.startswith("group:"):
        g = scope[6:]
        return [p for p in pages if (p.get("grp") or "") == g]
    if scope.startswith("page:"):
        pid = scope[5:]
        return [p for p in db.pages() if p["id"] == pid]
    return pages


def _in(ids):
    return ",".join("?" * len(ids))


def _bucket_index(bks):
    idx = {}
    for i, (_, a, b) in enumerate(bks):
        d = a
        while d <= b:
            idx[d.isoformat()] = i
            d += timedelta(days=1)
    return idx


def _midnight(d):
    return int(datetime.combine(d, datetime.min.time()).timestamp())


def _realtime(ids, d0, d1):
    """Số liệu TẠM TÍNH theo (page_id, ngày giờ máy) – phần tăng thêm trong ngày của từng bài + follow đọc trực tiếp.
    → {(pid, day): {"views", "engage", "follows", "unfollows"}}"""
    out = {}
    if not ids:
        return out
    lo = (d0 - timedelta(days=POST_DAYS + 2)).isoformat()
    created = {r["id"]: r["day"] for r in db.q(f"SELECT id, day FROM stats_posts WHERE page_id IN ({_in(ids)})", tuple(ids))}
    snaps = {}
    for r in db.q(f"""SELECT post_id, page_id, day, views, reactions, comments, shares FROM stats_post_daily
                      WHERE page_id IN ({_in(ids)}) AND day BETWEEN ? AND ? ORDER BY post_id, day""",
                  tuple(ids) + (lo, d1.isoformat())):
        snaps.setdefault(r["post_id"], []).append(r)
    a, b = d0.isoformat(), d1.isoformat()
    for pid_post, rows in snaps.items():
        prev = None
        for r in rows:
            cur = (int(r["views"] or 0), int(r["reactions"] or 0) + int(r["comments"] or 0) + int(r["shares"] or 0))
            if prev is None:
                # chưa có mốc của ngày trước: chỉ tính được nếu bài đăng chính ngày đó (bắt đầu từ 0)
                dv = cur if created.get(pid_post) == r["day"] else None
            else:
                dv = (max(0, cur[0] - prev[0]), max(0, cur[1] - prev[1]))
            prev = cur
            if dv and a <= r["day"] <= b:
                m = out.setdefault((r["page_id"], r["day"]), {"views": 0, "engage": 0})
                m["views"] += dv[0]
                m["engage"] += dv[1]
    # follow ròng trong ngày = follow cuối ngày − follow cuối ngày hôm trước (từ các lần đọc followers_count)
    t0, t1 = _midnight(d0) - 3 * 86400, _midnight(d1 + timedelta(days=1))
    by = {}
    for r in db.q(f"""SELECT page_id, at, followers FROM stats_snap WHERE page_id IN ({_in(ids)}) AND at>=? AND at<?
                      ORDER BY page_id, at""", tuple(ids) + (t0, t1)):
        by.setdefault(r["page_id"], []).append((r["at"], r["followers"]))
    d = d0
    while d <= d1:
        m0, m1 = _midnight(d), _midnight(d + timedelta(days=1))
        for pid, sn in by.items():
            before = [f for t, f in sn if t < m0]
            inday = [f for t, f in sn if m0 <= t < m1]
            if before and inday:
                net = inday[-1] - before[-1]
                if net:
                    m = out.setdefault((pid, d.isoformat()), {"views": 0, "engage": 0})
                    m["follows"], m["unfollows"] = max(net, 0), max(-net, 0)
        d += timedelta(days=1)
    # Pro: số đo Realtime 5 phút (phần tăng thêm từng bài, đo liên tục cả ngày) – không cần mốc của ngày hôm trước
    # → dùng khi lớn hơn (VD ngày đầu sau khi xoá/nạp lại dữ liệu, cách tính trên chỉ có bài đăng trong ngày).
    rt = {}
    for r in db.q(f"""SELECT page_id, slot, views, reactions, comments, shares, fdelta FROM rt_slots
                      WHERE page_id IN ({_in(ids)}) AND slot>=? AND slot<?""",
                  tuple(ids) + (_midnight(d0), _midnight(d1 + timedelta(days=1)))):
        a = rt.setdefault((r["page_id"], _local_day(r["slot"])), [0, 0, 0])
        a[0] += int(r["views"] or 0)
        a[1] += int(r["reactions"] or 0) + int(r["comments"] or 0) + int(r["shares"] or 0)
        a[2] += int(r["fdelta"] or 0)
    for key, (v, e, f) in rt.items():
        m = out.setdefault(key, {"views": 0, "engage": 0})
        m["views"], m["engage"] = max(m.get("views", 0), v), max(m.get("engage", 0), e)
        if f and not (m.get("follows") or m.get("unfollows")):
            m["follows"], m["unfollows"] = max(f, 0), max(-f, 0)
    return out


def _collect(ids, d0, d1):
    """Số liệu theo (page_id, ngày) cho khoảng [d0, d1] → dict[(pid, day)] = {metric: value}"""
    data = {}
    if not ids:
        return data
    a, b = d0.isoformat(), d1.isoformat()
    for r in db.q(f"""SELECT page_id, day, metric, value FROM stats_daily WHERE page_id IN ({_in(ids)})
                      AND day BETWEEN ? AND ?""", tuple(ids) + (a, b)):
        data.setdefault((r["page_id"], r["day"]), {})[r["metric"]] = r["value"]
    for r in db.q(f"""SELECT page_id, day, COUNT(*) posts, SUM(reactions) reactions, SUM(comments) comments,
                      SUM(shares) shares, SUM(views) post_views FROM stats_posts WHERE page_id IN ({_in(ids)})
                      AND day BETWEEN ? AND ? GROUP BY page_id, day""", tuple(ids) + (a, b)):
        m = data.setdefault((r["page_id"], r["day"]), {})
        for k in ("posts", "reactions", "comments", "shares", "post_views"):
            m[k] = int(r[k] or 0)
    t0 = int(datetime.combine(d0, datetime.min.time()).timestamp())
    t1 = int(datetime.combine(d1 + timedelta(days=1), datetime.min.time()).timestamp())
    for r in db.q(f"""SELECT page_id, status, done_at FROM posts WHERE page_id IN ({_in(ids)})
                      AND status IN ('done','failed') AND done_at>=? AND done_at<?""", tuple(ids) + (t0, t1)):
        m = data.setdefault((r["page_id"], _local_day(r["done_at"])), {})
        k = "tool_done" if r["status"] == "done" else "tool_failed"
        m[k] = m.get(k, 0) + 1
    # Ngày Facebook chưa chốt (Insights = 0) → dùng số tạm tính từ từng bài / follow trực tiếp
    rt_from = max(d0, date.today() - timedelta(days=RT_DAYS - 1))
    if rt_from <= d1:
        for key, rt in _realtime(ids, rt_from, d1).items():
            m = data.setdefault(key, {})
            m["rt_views"], m["rt_engage"] = rt.get("views", 0), rt.get("engage", 0)
            for k in ("views", "engage"):
                # số chính thức của các ngày gần đây có thể còn dở (Facebook tính theo ngày giờ Mỹ) → lấy số lớn hơn
                if rt.get(k) and rt[k] > (m.get(k) or 0):
                    m[k] = rt[k]
                    m["est_" + k] = 1
            if (rt.get("follows") or rt.get("unfollows")) and not m.get("follows") and not m.get("unfollows"):
                m["follows"], m["unfollows"] = rt.get("follows", 0), rt.get("unfollows", 0)
                m["est_net"] = 1
    return data


ADD_KEYS = SUM_KEYS + ("posts", "reactions", "comments", "shares", "post_views", "tool_done", "tool_failed",
                       "rt_views", "rt_engage", "est_views", "est_engage", "est_net")


def _agg(rows_by_day, bidx, nb, pids):
    """Cộng theo khoảng. 'followers' = giá trị ngày cuối cùng có số liệu trong khoảng (cộng các Page)."""
    out = [dict.fromkeys(ADD_KEYS, 0) | {"followers": 0, "_fd": {}} for _ in range(nb)]
    for (pid, day), m in rows_by_day.items():
        i = bidx.get(day)
        if i is None or pid not in pids:
            continue
        o = out[i]
        for k in ADD_KEYS:
            o[k] += int(m.get(k) or 0)
        if m.get("followers"):
            prev = o["_fd"].get(pid)
            if not prev or day > prev[0]:
                o["_fd"][pid] = (day, m["followers"])
    for o in out:
        o["followers"] = sum(v for _, v in o.pop("_fd").values())
        o["net"] = o["follows"] - o["unfollows"]
        o["interactions"] = o["reactions"] + o["comments"] + o["shares"]
    return out


def report(scope="all", gran="day", n=None, by="page"):
    gran = gran if gran in ("day", "week", "month") else "day"
    n = int(n or {"day": 14, "week": 12, "month": 6}[gran])
    n = max(2, min(n, {"day": 90, "week": 26, "month": 12}[gran]))
    pages = scope_pages(scope)
    ids = [p["id"] for p in pages]
    bks = buckets(gran, n)
    bidx = _bucket_index(bks)
    raw = _collect(ids, bks[0][1], bks[-1][2])
    series = _agg(raw, bidx, len(bks), set(ids))
    # follow hiện tại (đọc mỗi lần cập nhật) → điền vào khoảng hiện tại nếu Insights chưa có
    live_followers = sum(int(p.get("followers") or 0) for p in pages)
    if live_followers:
        series[-1]["followers"] = live_followers
    cur, prev = series[-1], series[-2]
    if gran != "day":
        # So sánh công bằng: tuần/tháng này mới đi được k ngày → so với k ngày ĐẦU của tuần/tháng trước
        k = (min(date.today(), bks[-1][2]) - bks[-1][1]).days + 1
        pa = bks[-2][1]
        same = {(pa + timedelta(days=i)).isoformat(): 0 for i in range(k) if pa + timedelta(days=i) <= bks[-2][2]}
        prev = _agg(raw, same, 1, set(ids))[0]
        prev["followers"] = series[-2]["followers"]

    # Facebook đã chốt số chính thức cho ngày hôm nay chưa? (Insights theo ngày giờ Mỹ → thường chưa)
    # Ngày Facebook của Page tính theo giờ Mỹ (PT) → ngày "hôm nay" giờ VN luôn mới tính DỞ (PT sang ngày lúc 14–15h VN)
    pending = set(OFFICIAL) if gran == "day" else set()

    def delta(k):
        a, b = cur.get(k, 0), prev.get(k, 0)
        if k in pending and not cur.get("est_" + k):
            return None
        if cur.get("est_" + k) and prev.get("rt_" + k):
            b = prev["rt_" + k]  # tạm tính so với tạm tính (cùng cách đo)
        return None if not b else round((a - b) * 100.0 / abs(b), 1)
    keys = ("views", "reach", "engage", "video", "net", "followers", "posts", "interactions", "tool_done", "tool_failed")
    kpi = {}
    for k in keys:
        est = bool(cur.get("est_" + k))
        wait = k in pending and not est
        kpi[k] = {"value": cur.get(k, 0), "prev": prev.get(k, 0), "delta": delta(k), "est": est,
                  "pending": wait and not cur.get(k), "partial": wait and bool(cur.get(k))}
    # bảng chi tiết: khoảng hiện tại & khoảng trước, theo Page hoặc theo nhóm
    rows = []
    groups = {}
    # thời gian đăng: bài mới nhất trên Page (Facebook + SuperPage đã đăng) và bài sắp đăng tiếp theo
    last_fb, last_tool, nxt = {}, {}, {}
    if ids:
        for r in db.q(f"SELECT page_id, MAX(created) t FROM stats_posts WHERE page_id IN ({_in(ids)}) GROUP BY page_id", tuple(ids)):
            last_fb[r["page_id"]] = int(r["t"] or 0)
        for r in db.q(f"""SELECT page_id, MAX(COALESCE(done_at, 0)) t FROM posts WHERE page_id IN ({_in(ids)})
                          AND status IN ('done','checking') GROUP BY page_id""", tuple(ids)):
            last_tool[r["page_id"]] = int(r["t"] or 0)
        for r in db.q(f"""SELECT page_id, MIN(run_at) t FROM posts WHERE page_id IN ({_in(ids)}) AND status='scheduled'
                          GROUP BY page_id""", tuple(ids)):
            nxt[r["page_id"]] = int(r["t"] or 0)
    for p in pages:
        groups.setdefault((p.get("grp") or "") if by == "group" else p["id"], []).append(p)
    for key, members in groups.items():
        mids = {m["id"] for m in members}
        two = _agg(raw, {d: (0 if bidx[d] == len(bks) - 2 else 1) for d in bidx if bidx[d] >= len(bks) - 2},
                   2, mids)
        c, pv = two[1], two[0]
        fol = sum(int(m.get("followers") or 0) for m in members) or c["followers"]
        rows.append({"key": key, "name": (key or "(Chưa có nhóm)") if by == "group" else members[0]["name"],
                     "picture": None if by == "group" else members[0].get("picture"), "n_pages": len(members),
                     "followers": fol, **{k: c.get(k, 0) for k in keys if k != "followers"},
                     "prev_views": pv["views"], "prev_engage": pv["engage"],
                     "est": [k for k in ("views", "engage", "net") if c.get("est_" + k)],
                     "trend": None if not pv["views"] else round((c["views"] - pv["views"]) * 100.0 / pv["views"], 1),
                     "last_post": max([last_fb.get(i, 0) for i in mids] + [last_tool.get(i, 0) for i in mids]) or None,
                     "next_post": min([nxt[i] for i in mids if nxt.get(i)], default=None)})
    rows.sort(key=lambda r: (r["engage"], r["interactions"], r["views"], r["followers"]), reverse=True)
    st = {r["page_id"]: r for r in db.q(f"SELECT * FROM stats_pages WHERE page_id IN ({_in(ids)})", tuple(ids))} if ids else {}
    errs = [{"name": p["name"], "error": st[p["id"]]["error"]} for p in pages if st.get(p["id"], {}).get("error")]
    return {"scope": scope, "gran": gran, "labels": [b[0] for b in bks],
            "ranges": [[b[1].isoformat(), b[2].isoformat()] for b in bks], "series": series, "kpi": kpi, "rows": rows,
            "n_pages": len(pages), "collected": sum(1 for p in pages if st.get(p["id"], {}).get("first_done")),
            "errors": errs[:20], "n_errors": len(errs), "last": int(db.get("stats_last") or 0),
            "progress": progress(), "auto": db.get("stats_auto") == "1", "poll_min": int(db.get("stats_poll_min") or 30),
            "bad_metrics": sorted(bad_metrics()), "labels_vn": LABEL, "now": int(time.time()),
            "like_for_like": gran != "day", "pending": sorted(pending),
            "est_series": [[k for k in ("views", "engage", "net") if x.get("est_" + k)] for x in series]}
