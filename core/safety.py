"""SuperPage Pro – CHẾ ĐỘ ĐĂNG AN TOÀN (chống bị Facebook đánh dấu spam).

Facebook không công bố ngưỡng spam cụ thể, nhưng các tín hiệu bị phạt đã được Meta nêu trong Tiêu chuẩn cộng đồng
(mục Spam), Chính sách nội dung có thể kiếm tiền, tài liệu Graph API (giới hạn tốc độ, lỗi 368) và kinh nghiệm vận
hành dàn Page:
  1. Đăng DỒN DẬP: nhiều bài liên tiếp trên 1 Page, hoặc nhiều Page cùng 1 tài khoản quản trị đăng cùng lúc.
  2. Nhịp đăng MÁY MÓC: đúng từng phút, cách đều tuyệt đối.
  3. Nội dung TRÙNG LẶP hàng loạt (cùng caption, cùng ảnh/video, cùng link) trên nhiều Page.
  4. Link bị chia sẻ hàng loạt / link rút gọn / link ngoài lặp lại nhiều lần trong ngày.
  5. Page MỚI (hoặc vừa đổi chủ) đăng nhiều ngay lập tức – không có giai đoạn "làm nóng".
  6. Tiếp tục đăng ngay sau khi đã bị chặn tạm (lỗi 368) → dễ bị hạn chế lâu hơn.
  7. Hoạt động vào giờ bất thường (2–5h sáng) liên tục mỗi ngày.

Bộ lọc này chạy NGAY TRƯỚC KHI ĐĂNG từng bài. Vi phạm quy tắc nào → bài KHÔNG bị huỷ mà được DỜI tới thời điểm
an toàn gần nhất (có cộng ngẫu nhiên để không thành nhịp máy móc), ghi rõ lý do trong Lịch đăng & Nhật ký.
Quy tắc (chỉnh trong 🛡 Đăng an toàn):
  • Giờ nghỉ (mặc định 01:00–05:30): không đăng.
  • Khoảng cách tối thiểu giữa 2 bài trên cùng Page (mặc định 30 phút).
  • Khoảng cách giữa các Page CÙNG 1 TOKEN tài khoản (mặc định 60 giây) → không bắn đồng loạt.
  • Tối đa bài / ngày / Page (mặc định 8) và video-Reels / ngày / Page (mặc định 5).
  • Page mới thêm < N ngày (mặc định 7): giới hạn / ngày giảm một nửa (làm nóng).
  • Tối đa bài có link / ngày / Page (mặc định 3).
  • Sau khi bị chặn spam (368): nghỉ N giờ (mặc định 12) và 3 ngày sau đó giới hạn / ngày giảm một nửa.
  • Ngẫu nhiên hoá ±% (mặc định 20%) cho mọi lần dời.
"""
import json
import math
import random
import re
import threading
import time
from datetime import datetime, timedelta

from . import db
from .log import log

URL_RE = re.compile(r"https?://\S+", re.I)
VIDEO_KINDS = ("reel", "video")
_mem = {"acct": {}}
_lock = threading.Lock()


def _i(k, d):
    try:
        return int(float(db.get(k) or d))
    except ValueError:
        return d


# 3 mức có sẵn (giao diện + bot Telegram)
PRESETS = {
    "can_than": {"safe_page_gap_min": "60", "safe_max_day": "5", "safe_max_video_day": "3", "safe_account_gap_sec": "180",
                 "safe_jitter_pct": "30", "safe_warmup_days": "14", "safe_link_day": "2", "safe_spam_hours": "24"},
    "can_bang": {"safe_page_gap_min": "30", "safe_max_day": "8", "safe_max_video_day": "5", "safe_account_gap_sec": "60",
                 "safe_jitter_pct": "20", "safe_warmup_days": "7", "safe_link_day": "3", "safe_spam_hours": "12"},
    "nhanh": {"safe_page_gap_min": "15", "safe_max_day": "15", "safe_max_video_day": "8", "safe_account_gap_sec": "20",
              "safe_jitter_pct": "10", "safe_warmup_days": "3", "safe_link_day": "5", "safe_spam_hours": "6"},
}


def conf():
    return {"on": db.get("safe_mode") == "1", "quiet": db.get("safe_quiet") or "",
            "page_gap": _i("safe_page_gap_min", 30) * 60, "max_day": _i("safe_max_day", 8),
            "max_video": _i("safe_max_video_day", 5), "acct_gap": _i("safe_account_gap_sec", 60),
            "jitter": max(0, min(60, _i("safe_jitter_pct", 20))), "warmup": _i("safe_warmup_days", 7),
            "link_day": _i("safe_link_day", 3), "spam_h": _i("safe_spam_hours", 12)}


def parse_quiet(s):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$", s or "")
    if not m:
        return None
    a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    if a == b or not (0 <= a < 1440 and 0 <= b <= 1440):
        return None
    return a, b


def quiet_end(now, quiet):
    """Đang trong giờ nghỉ → trả thời điểm hết giờ nghỉ; không thì None."""
    q = parse_quiet(quiet)
    if not q:
        return None
    a, b = q
    dt = datetime.fromtimestamp(now)
    m = dt.hour * 60 + dt.minute
    inside = (a <= m < b) if a < b else (m >= a or m < b)
    if not inside:
        return None
    end = dt.replace(hour=b // 60 % 24, minute=b % 60, second=0, microsecond=0)
    if end <= dt:
        end += timedelta(days=1)
    return int(end.timestamp())


def _jit(base, c):
    if not c["jitter"]:
        return int(base)
    return int(base * (1 + random.uniform(0, c["jitter"] / 100.0)))


def _day_start(now):
    return int(datetime.combine(datetime.fromtimestamp(now).date(), datetime.min.time()).timestamp())


def _tomorrow(now, c):
    """Đầu ngày mai sau giờ nghỉ (hoặc 07:00) + ngẫu nhiên 0–40 phút."""
    t = _day_start(now) + 86400
    q = parse_quiet(c["quiet"])
    start = t + (q[1] * 60 if q and q[1] <= 12 * 60 else 7 * 3600)
    return start + random.randint(0, 2400)


def _has_link(row):
    try:
        p = json.loads(row.get("payload") or "{}")
    except ValueError:
        return False
    return bool(p.get("link") or URL_RE.search(p.get("text") or ""))


def _started_today(pid, plat, since, exclude):
    return db.q("""SELECT id, kind, payload FROM posts WHERE page_id=? AND platform=? AND id!=?
                   AND status IN ('running','checking','unknown','done') AND COALESCE(NULLIF(started_at,0), done_at, 0)>=?""",
                (pid, plat, exclude, since))


def _last_start(pid, plat, exclude):
    r = db.q("""SELECT MAX(COALESCE(NULLIF(started_at,0), done_at, 0)) t FROM posts WHERE page_id=? AND platform=? AND id!=?
                AND status IN ('running','checking','unknown','done','failed')""", (pid, plat, exclude), one=True)
    return int((r or {}).get("t") or 0)


def _acct_last(acc):
    if not acc:
        return 0
    with _lock:
        mem = _mem["acct"].get(acc, 0)
    r = db.q("""SELECT MAX(COALESCE(NULLIF(p.started_at,0), 0)) t FROM posts p JOIN pages g ON g.id=p.page_id
                WHERE g.account_id=? AND p.status IN ('running','checking','unknown','done','failed')""", (acc,), one=True)
    return max(mem, int((r or {}).get("t") or 0))


def gate(row, now=None, page=None):
    """→ (True, 0, '') được đăng ngay · (False, thời điểm dời tới, lý do)."""
    c = conf()
    if not c["on"]:
        return True, 0, ""
    now = int(now or time.time())
    page = page or db.q("SELECT id, name, account_id, added_at, spam_at FROM pages WHERE id=?", (row["page_id"],), one=True)
    if not page:
        return True, 0, ""
    pid, plat = row["page_id"], row["platform"]
    # 1. giờ nghỉ
    qe = quiet_end(now, c["quiet"])
    if qe:
        return False, qe + random.randint(60, 1800), f"Giờ nghỉ an toàn ({c['quiet']})"
    # 2. vừa bị chặn spam
    sp = int(page.get("spam_at") or 0)
    if sp and now < sp + c["spam_h"] * 3600:
        return False, sp + c["spam_h"] * 3600 + random.randint(300, 1800), \
            f"Page vừa bị Facebook chặn spam – nghỉ {c['spam_h']} giờ"
    # 3. khoảng cách tối thiểu trên cùng Page
    last = _last_start(pid, plat, row["id"])
    if c["page_gap"] and last and now - last < c["page_gap"]:
        return False, last + _jit(c["page_gap"], c), f"Cách bài trước trên Page chưa đủ {c['page_gap'] // 60} phút"
    # 4. giới hạn / ngày (làm nóng Page mới, giảm sau khi bị chặn)
    today = _started_today(pid, plat, _day_start(now), row["id"])
    cap, vcap = c["max_day"], c["max_video"]
    added = int(page.get("added_at") or 0)
    why = ""
    if c["warmup"] and added and now - added < c["warmup"] * 86400:
        cap, vcap, why = math.ceil(cap / 2), math.ceil(vcap / 2), f" (Page mới – đang làm nóng {c['warmup']} ngày)"
    if sp and now < sp + 3 * 86400:
        cap, vcap, why = math.ceil(cap / 2), math.ceil(vcap / 2), " (giảm vì vừa bị chặn spam)"
    if cap and len(today) >= cap:
        return False, _tomorrow(now, c), f"Đã đủ {cap} bài hôm nay trên Page{why}"
    if vcap and row["kind"] in VIDEO_KINDS and sum(1 for r in today if r["kind"] in VIDEO_KINDS) >= vcap:
        return False, _tomorrow(now, c), f"Đã đủ {vcap} video/Reels hôm nay trên Page{why}"
    # 5. link
    if c["link_day"] and _has_link(row) and sum(1 for r in today if _has_link(r)) >= c["link_day"]:
        return False, _tomorrow(now, c), f"Đã đủ {c['link_day']} bài có link hôm nay trên Page"
    # 6. các Page cùng 1 token tài khoản không đăng đồng loạt
    acc = int(page.get("account_id") or 0)
    if c["acct_gap"] and acc:
        la = _acct_last(acc)
        if la and now - la < c["acct_gap"]:
            return False, la + _jit(c["acct_gap"], c) + random.randint(0, 15), \
                f"Page cùng tài khoản vừa đăng – giãn {c['acct_gap']} giây"
    return True, 0, ""


def note_start(row, now=None):
    """Ghi nhận bài bắt đầu đăng (để các bài cùng tài khoản trong cùng lượt quét biết mà giãn ra)."""
    page = db.q("SELECT account_id FROM pages WHERE id=?", (row["page_id"],), one=True)
    acc = int((page or {}).get("account_id") or 0)
    if acc:
        with _lock:
            _mem["acct"][acc] = int(now or time.time())


def defer(row, until, msg):
    until = int(until)
    n = db.xn("UPDATE posts SET run_at=?, error=? WHERE id=? AND status='scheduled'",
              (until, f"🛡 Dời tới {datetime.fromtimestamp(until):%d/%m %H:%M} – {msg}"[:500], row["id"]))
    if n:
        db.x("INSERT INTO safety_log(at, post_id, page_id, rule, msg, defer_to) VALUES(?,?,?,?,?,?)",
             (int(time.time()), row["id"], row["page_id"], msg.split(" –")[0][:60], msg[:300], until))
        log(f"🛡 Bài #{row['id']}: dời tới {datetime.fromtimestamp(until):%d/%m %H:%M} – {msg}")
    return n


def on_spam(page_id):
    db.x("UPDATE pages SET spam_at=? WHERE id=?", (int(time.time()), page_id))


def recent(limit=100):
    db.x("DELETE FROM safety_log WHERE at < ?", (int(time.time()) - 14 * 86400,))
    rows = db.q("""SELECT s.*, g.name page_name FROM safety_log s LEFT JOIN pages g ON g.id=s.page_id
                   ORDER BY s.id DESC LIMIT ?""", (limit,))
    by = {}
    for r in db.q("SELECT rule, COUNT(*) n FROM safety_log WHERE at>=? GROUP BY rule", (int(time.time()) - 86400,)):
        by[r["rule"]] = r["n"]
    return {"items": rows, "by_rule_24h": by, "conf": conf()}


def score(pages_n, gap, same_caption, same_media, links):
    """Điểm rủi ro 0–100 cho 1 lượt đăng (hiển thị khi xếp lịch)."""
    s = 0
    if pages_n > 1:
        s += 35 if gap < 60 else 20 if gap < 300 else 8 if gap < 900 else 0
        s += 25 if same_caption else 0
        s += 20 if same_media else 0
        s += 15 if links and pages_n >= 3 else 0
    if conf()["on"]:
        s = int(s * 0.6)
    return min(100, s)
