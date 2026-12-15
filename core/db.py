"""SQLite storage for SuperPage Pro. One connection per call, guarded by a lock."""
import json
import os
import re
import sqlite3
import threading
import time

import sys

BASE = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _data_dir():
    """Nơi lưu dữ liệu (Page, token, lịch, bản quyền):
    • Có sẵn thư mục 'data' cạnh SuperPage.exe (bản của bạn / bản cũ) → dùng luôn, không mất gì.
    • Bản exe gửi khách (chỉ 1 file) → %LOCALAPPDATA%/SuperPage/data – khách để exe ở Desktop hay Downloads
      cũng không bị rải thư mục, đổi chỗ exe vẫn giữ dữ liệu."""
    if os.environ.get("TDUP_DATA"):  # dùng cho bộ test
        return os.environ["TDUP_DATA"]
    local = os.path.join(BASE, "data")
    if not getattr(sys, "frozen", False) or os.path.isdir(local):
        return local
    root = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(root, "SuperPage", "data")


DATA = _data_dir()
UPLOADS = os.path.join(DATA, "uploads")
AI_IMG = os.path.join(DATA, "ai_images")
for d in (DATA, UPLOADS, AI_IMG):
    os.makedirs(d, exist_ok=True)
DB_PATH = os.path.join(DATA, "tdup.db")
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS pages(
  id TEXT PRIMARY KEY, name TEXT, token TEXT, category TEXT, picture TEXT,
  followers INTEGER DEFAULT 0, ig_id TEXT, ig_username TEXT,
  enabled INTEGER DEFAULT 1, grp TEXT DEFAULT '', updated INTEGER);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER, run_at INTEGER,
  page_id TEXT, platform TEXT, kind TEXT, payload TEXT,
  status TEXT DEFAULT 'scheduled', result TEXT, error TEXT, done_at INTEGER, source TEXT DEFAULT 'manual');
CREATE TABLE IF NOT EXISTS rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT, page_id TEXT DEFAULT '*', keywords TEXT,
  reply TEXT, hide INTEGER DEFAULT 0, active INTEGER DEFAULT 1, hits INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY, at INTEGER);
CREATE TABLE IF NOT EXISTS campaigns(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, topic TEXT, style TEXT,
  page_ids TEXT, platform TEXT DEFAULT 'fb', times TEXT, with_image INTEGER DEFAULT 1,
  active INTEGER DEFAULT 1, last_runs TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_posts_status ON posts(status, run_at);
"""

DEFAULTS = {
    "graph_version": "v24.0",
    "app_id": "", "app_secret": "", "user_token": "",
    "ai_provider": "gemini", "gemini_key": "", "gemini_model": "gemini-3.8-flash",
    "gemini_image_model": "gemini-2.5-flash-image",
    "openai_key": "", "openai_base": "https://api.openai.com/v1",
    "openai_model": "gpt-4o-mini", "openai_image_model": "gpt-image-1",
    "tg_token": "", "tg_chat_ids": "", "tg_report_time": "21:30", "tg_notify": "1",
    "comment_poll_min": "5", "comment_auto": "0", "comment_posts_scan": "10",
    "delay_between_pages": "20", "parallel_uploads": "3", "suffix_pool": "", "stats_auto": "1", "stats_poll_min": "30", "proxy_auto_token": "1", "diag_auto": "1", "diag_every_h": "2", "api_blocked": "", "api_blocked_msg": "",
    # ---- SuperPage Pro ----
    "rt_auto": "1", "rt_every_min": "5",                       # đo lường realtime
    "safe_mode": "1", "safe_quiet": "01:00-05:30", "safe_page_gap_min": "30", "safe_max_day": "8",
    "safe_max_video_day": "5", "safe_account_gap_sec": "60", "safe_jitter_pct": "20", "safe_warmup_days": "7",
    "safe_link_day": "3", "safe_spam_hours": "12", "safe_profile_gap_h": "24",
    "update_auto": "1", "sched_paused": "0", "tg_rt_alert": "0",
    "video_autodel": "0", "video_autodel_mode": "trash", "video_autodel_txt": "1", "update_channel": "stable",
    "profile_delay_min": "8", "profile_delay_max": "20",
}


class _Conn:
    """Kết nối tự commit/rollback VÀ tự đóng (sqlite3 gốc chỉ commit, không đóng → rò rỉ khi chạy 24/7)."""

    def __enter__(self):
        self.c = conn()
        return self.c

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                self.c.commit()
            else:
                self.c.rollback()
        finally:
            self.c.close()


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA secure_delete=ON")  # ghi đè dữ liệu cũ khi sửa/xoá → token cũ không còn sót trong file
    return c


BACKUPS = os.path.join(DATA, "backups")


def backup(tag):
    """Sao lưu toàn bộ DB (an toàn khi đang chạy) → data/backups/tdup-<tag>-<thời gian>.db"""
    os.makedirs(BACKUPS, exist_ok=True)
    dst = os.path.join(BACKUPS, f"tdup-{tag}-{time.strftime('%Y%m%d-%H%M%S')}.db")
    with _lock:
        src = sqlite3.connect(DB_PATH)
        out = sqlite3.connect(dst)
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
    return dst


def _raw_get(c, k):
    r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def _m2_encrypt(c):
    """v1 → v2: mã hoá token Page + các khoá bí mật đang lưu dạng chữ thường. Không đổi cấu trúc bảng."""
    from . import secure
    plain = {}
    for k in SECRET_KEYS:
        v = _raw_get(c, k)
        if v and not secure.is_enc(v):
            plain[("s", k)] = v
            c.execute("UPDATE settings SET v=? WHERE k=?", (secure.enc(v), k))
    for pid, tok in c.execute("SELECT id, token FROM pages").fetchall():
        if tok and not secure.is_enc(tok):
            plain[("p", pid)] = tok
            c.execute("UPDATE pages SET token=? WHERE id=?", (secure.enc(tok), pid))
    for (kind, key), v in plain.items():  # kiểm tra giải mã lại đúng 100% trước khi chốt
        raw = _raw_get(c, key) if kind == "s" else c.execute("SELECT token FROM pages WHERE id=?", (key,)).fetchone()[0]
        if secure.dec(raw) != v:
            raise RuntimeError(f"Kiểm tra giải mã thất bại ({kind}:{key})")
    return len(plain)


def _add_cols(c, table, cols):
    have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
    n = 0
    for name, decl in cols:
        if name not in have:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            n += 1
    return n


def _m3_page_health(c):
    """v2 → v3: thêm cột theo dõi sức khoẻ Page (chỉ THÊM cột, dữ liệu cũ giữ nguyên)."""
    return _add_cols(c, "pages", [("status", "TEXT DEFAULT 'ok'"), ("status_msg", "TEXT DEFAULT ''"),
                                  ("paused_until", "INTEGER DEFAULT 0"), ("token_expires", "INTEGER DEFAULT 0"),
                                  ("token_checked", "INTEGER DEFAULT 0")])


def _m4_attempts(c):
    """v3 → v4: đếm số lần tự thử lại của mỗi bài (chỉ THÊM cột)."""
    return _add_cols(c, "posts", [("attempts", "INTEGER DEFAULT 0")])


def _m5_reel_jobs(c):
    """v4 → v5: bảng theo dõi từng tác vụ đăng Reels + lịch sử sự kiện. Chỉ TẠO BẢNG MỚI, bảng cũ giữ nguyên.
    Không lưu token trong 2 bảng này."""
    sql = """
    CREATE TABLE IF NOT EXISTS reel_jobs(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      job_key TEXT UNIQUE,              -- ID riêng của tác vụ (uuid)
      post_id INTEGER UNIQUE,           -- 1 bài trong lịch = đúng 1 tác vụ → không thể chạy 2 lần song song
      page_id TEXT, page_name TEXT, video_name TEXT, file_path TEXT, file_size INTEGER DEFAULT 0, fingerprint TEXT,
      caption TEXT DEFAULT '',          -- caption đã spin, dùng lại nếu phải gửi lại finish cho cùng video
      state TEXT DEFAULT 'WAITING',     -- WAITING UPLOADING UPLOADED PROCESSING PUBLISHING PUBLISHED FAILED UNKNOWN
      warn TEXT DEFAULT '',             -- cảnh báo (xử lý lâu…), không phải lỗi
      fb_video_id TEXT, fb_post_id TEXT, permalink TEXT,
      finish_sent INTEGER DEFAULT 0,    -- đã gửi yêu cầu xuất bản cho fb_video_id hiện tại (1 = KHÔNG được mở phiên mới)
      finish_count INTEGER DEFAULT 0, sessions INTEGER DEFAULT 0,
      bytes_sent INTEGER DEFAULT 0, progress INTEGER DEFAULT 0,
      fb_status TEXT DEFAULT '',        -- JSON trạng thái gần nhất Facebook trả về
      error_kind TEXT DEFAULT '', error_code TEXT DEFAULT '', error_msg TEXT DEFAULT '',
      created INTEGER, started_at INTEGER, uploaded_at INTEGER, finish_at INTEGER, published_at INTEGER,
      updated INTEGER, next_check INTEGER DEFAULT 0, checks INTEGER DEFAULT 0, watch_until INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS ix_reel_state ON reel_jobs(state, next_check);
    CREATE INDEX IF NOT EXISTS ix_reel_fp ON reel_jobs(page_id, fingerprint);
    CREATE TABLE IF NOT EXISTS reel_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, at INTEGER, state TEXT, msg TEXT);
    CREATE INDEX IF NOT EXISTS ix_reel_ev ON reel_events(job_id, id);
    """
    # executescript() tự COMMIT giữa chừng → chạy từng lệnh để cả bước nâng cấp vẫn là 1 giao dịch
    for stmt in [st.strip() for st in re.sub(r"--[^\n]*", "", sql).split(";") if st.strip()]:
        c.execute(stmt)
    return 2


def _m6_bulk_video(c):
    """v5 → v6 (SuperPage 1.5): chiến dịch chia video hàng loạt. Chỉ THÊM cột/bảng, dữ liệu cũ giữ nguyên.
    posts.bulk_id   – bài thuộc chiến dịch nào (0 = bài thường)
    posts.started_at – thời điểm THỰC TẾ bắt đầu đăng (để giữ đúng khoảng cách giữa 2 bài trên 1 Page)"""
    n = _add_cols(c, "posts", [("bulk_id", "INTEGER DEFAULT 0"), ("started_at", "INTEGER DEFAULT 0")])
    c.execute("""CREATE TABLE IF NOT EXISTS bulk_jobs(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, created INTEGER, folder TEXT,
      page_ids TEXT, platforms TEXT, kind TEXT, settings TEXT,
      n_videos INTEGER DEFAULT 0, n_posts INTEGER DEFAULT 0, status TEXT DEFAULT 'active', updated INTEGER)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_posts_bulk ON posts(bulk_id, status)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_posts_page_start ON posts(page_id, platform, started_at)")
    return n + 1


def _m7_stats(c):
    """v6 → v7 (SuperPage 1.6): bảng đo lường. Chỉ TẠO BẢNG MỚI, không đụng dữ liệu cũ. Không lưu token."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS stats_daily(page_id TEXT, day TEXT, metric TEXT, value INTEGER DEFAULT 0,
           updated INTEGER, PRIMARY KEY(page_id, day, metric))""",
        "CREATE INDEX IF NOT EXISTS ix_stats_day ON stats_daily(day)",
        "CREATE TABLE IF NOT EXISTS stats_snap(page_id TEXT, at INTEGER, followers INTEGER)",
        "CREATE INDEX IF NOT EXISTS ix_stats_snap ON stats_snap(page_id, at)",
        """CREATE TABLE IF NOT EXISTS stats_posts(id TEXT PRIMARY KEY, page_id TEXT, created INTEGER, day TEXT,
           permalink TEXT, reactions INTEGER DEFAULT 0, comments INTEGER DEFAULT 0, shares INTEGER DEFAULT 0,
           views INTEGER DEFAULT 0, updated INTEGER)""",
        "CREATE INDEX IF NOT EXISTS ix_stats_posts ON stats_posts(page_id, day)",
        """CREATE TABLE IF NOT EXISTS stats_pages(page_id TEXT PRIMARY KEY, last_at INTEGER DEFAULT 0,
           first_done INTEGER DEFAULT 0, error TEXT DEFAULT '')""",
    ):
        c.execute(stmt)
    return 4


def _m8_proxy(c):
    """v7 → v8 (SuperPage 1.7): proxy cho từng Page. Chỉ THÊM bảng/cột. Địa chỉ proxy (có mật khẩu) được mã hoá."""
    c.execute("""CREATE TABLE IF NOT EXISTS proxies(id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, label TEXT,
                 status TEXT DEFAULT 'new', latency INTEGER DEFAULT 0, exit_ip TEXT DEFAULT '', error TEXT DEFAULT '',
                 checked INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1, created INTEGER)""")
    return _add_cols(c, "pages", [("proxy_id", "INTEGER DEFAULT 0")]) + 1


def _m9_campaign_edit(c):
    """v8 → v9 (SuperPage 2.1): ghi chú chiến dịch + lịch sử sửa caption hàng loạt. Chỉ THÊM bảng/cột."""
    n = _add_cols(c, "bulk_jobs", [("note", "TEXT DEFAULT ''")])
    c.execute("""CREATE TABLE IF NOT EXISTS caption_edits(id INTEGER PRIMARY KEY AUTOINCREMENT, bulk_id INTEGER,
                 created INTEGER, mode TEXT, params TEXT, status TEXT DEFAULT 'running', total INTEGER DEFAULT 0,
                 ok INTEGER DEFAULT 0, fail INTEGER DEFAULT 0, skip INTEGER DEFAULT 0, pending INTEGER DEFAULT 0,
                 msg TEXT DEFAULT '', errors TEXT DEFAULT '[]', finished INTEGER DEFAULT 0)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_capedit_bulk ON caption_edits(bulk_id, id)")
    return n + 1


def _m10_stats_rt(c):
    """v9 → v10 (SuperPage 2.1.1): ảnh chụp số liệu từng bài theo ngày → tính số liệu HÔM NAY gần thời gian thực
    (Page Insights của Facebook chỉ chốt theo ngày giờ Mỹ, trễ ~1 ngày)."""
    c.execute("""CREATE TABLE IF NOT EXISTS stats_post_daily(post_id TEXT, page_id TEXT, day TEXT, views INTEGER DEFAULT 0,
                 reactions INTEGER DEFAULT 0, comments INTEGER DEFAULT 0, shares INTEGER DEFAULT 0, updated INTEGER,
                 PRIMARY KEY(post_id, day))""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_spd_page_day ON stats_post_daily(page_id, day)")
    return 1


def _m11_accounts(c):
    """v10 → v11 (SuperPage 2.2): danh sách TOKEN (tài khoản Facebook) + gắn proxy cho token.
    pages.account_id = token đã nạp ra Page đó; pages.proxy_src = 'token' (proxy lấy theo token) | 'manual'."""
    c.execute("""CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT DEFAULT '',
                 name TEXT DEFAULT '', token TEXT, tok_hash TEXT UNIQUE, proxy_id INTEGER DEFAULT 0,
                 n_pages INTEGER DEFAULT 0, status TEXT DEFAULT 'new', error TEXT DEFAULT '', created INTEGER,
                 updated INTEGER DEFAULT 0)""")
    n = _add_cols(c, "pages", [("account_id", "INTEGER DEFAULT 0"), ("proxy_src", "TEXT DEFAULT ''")])
    c.execute("UPDATE pages SET proxy_src='manual' WHERE COALESCE(proxy_id,0)>0 AND COALESCE(proxy_src,'')=''")
    return n + 1


def _m12_diag(c):
    """v11 → v12 (SuperPage 2.3): BÁO LỖI FANPAGE – theo dõi App / token tài khoản / BM / Page die."""
    n = _add_cols(c, "accounts", [("app_id", "TEXT DEFAULT ''"), ("app_name", "TEXT DEFAULT ''"),
                                  ("dg_status", "TEXT DEFAULT ''"), ("dg_reason", "TEXT DEFAULT ''"),
                                  ("dg_code", "TEXT DEFAULT ''"), ("dg_expires", "INTEGER DEFAULT 0"),
                                  ("dg_at", "INTEGER DEFAULT 0")])
    n += _add_cols(c, "pages", [("app_id", "TEXT DEFAULT ''"), ("biz_id", "TEXT DEFAULT ''"), ("biz_name", "TEXT DEFAULT ''"),
                                ("dg_status", "TEXT DEFAULT ''"), ("dg_cause", "TEXT DEFAULT ''"),
                                ("dg_reason", "TEXT DEFAULT ''"), ("dg_code", "TEXT DEFAULT ''"), ("dg_fix", "TEXT DEFAULT ''"),
                                ("dg_at", "INTEGER DEFAULT 0")])
    c.execute("""CREATE TABLE IF NOT EXISTS dg_apps(id TEXT PRIMARY KEY, name TEXT DEFAULT '', status TEXT DEFAULT '',
                 reason TEXT DEFAULT '', code TEXT DEFAULT '', checked INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS dg_bms(id TEXT PRIMARY KEY, name TEXT DEFAULT '', status TEXT DEFAULT '',
                 reason TEXT DEFAULT '', code TEXT DEFAULT '', checked INTEGER DEFAULT 0)""")
    return n + 2


def _m13_pro(c):
    """v12 → v13 (SuperPage Pro 3.0): hồ sơ Page hàng loạt, AI tạo ảnh hàng loạt, đo lường realtime 5 phút,
    nhật ký đăng an toàn. Chỉ TẠO BẢNG / THÊM CỘT – dữ liệu cũ giữ nguyên. Không lưu token trong các bảng này."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS profile_jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER, kind TEXT,
           params TEXT DEFAULT '{}', status TEXT DEFAULT 'running', total INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
           fail INTEGER DEFAULT 0, skip INTEGER DEFAULT 0, finished INTEGER DEFAULT 0, msg TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS profile_items(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, page_id TEXT,
           page_name TEXT DEFAULT '', field TEXT, value TEXT DEFAULT '', state TEXT DEFAULT 'pending',
           error TEXT DEFAULT '', verified INTEGER DEFAULT 0, updated INTEGER DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ix_prof_items ON profile_items(job_id, state)",
        "CREATE INDEX IF NOT EXISTS ix_prof_page ON profile_items(page_id, field, updated)",
        """CREATE TABLE IF NOT EXISTS ai_batches(id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER, keyword TEXT,
           style TEXT DEFAULT '', kind TEXT DEFAULT 'avatar', per_page INTEGER DEFAULT 1, model TEXT DEFAULT '',
           status TEXT DEFAULT 'running', total INTEGER DEFAULT 0, ok INTEGER DEFAULT 0, fail INTEGER DEFAULT 0,
           finished INTEGER DEFAULT 0, msg TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS ai_batch_items(id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER, page_id TEXT,
           page_name TEXT DEFAULT '', prompt TEXT DEFAULT '', path TEXT DEFAULT '', state TEXT DEFAULT 'pending',
           error TEXT DEFAULT '', picked INTEGER DEFAULT 1, updated INTEGER DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ix_aib_items ON ai_batch_items(batch_id, state)",
        """CREATE TABLE IF NOT EXISTS rt_post(post_id TEXT PRIMARY KEY, page_id TEXT, created INTEGER DEFAULT 0,
           views INTEGER DEFAULT 0, reactions INTEGER DEFAULT 0, comments INTEGER DEFAULT 0, shares INTEGER DEFAULT 0,
           seen_at INTEGER DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ix_rt_post_page ON rt_post(page_id)",
        """CREATE TABLE IF NOT EXISTS rt_slots(page_id TEXT, slot INTEGER, views INTEGER DEFAULT 0, reactions INTEGER DEFAULT 0,
           comments INTEGER DEFAULT 0, shares INTEGER DEFAULT 0, followers INTEGER DEFAULT 0, fdelta INTEGER DEFAULT 0,
           new_posts INTEGER DEFAULT 0, PRIMARY KEY(page_id, slot))""",
        "CREATE INDEX IF NOT EXISTS ix_rt_slot ON rt_slots(slot)",
        """CREATE TABLE IF NOT EXISTS rt_pages(page_id TEXT PRIMARY KEY, last_at INTEGER DEFAULT 0, followers INTEGER DEFAULT 0,
           error TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS safety_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, post_id INTEGER,
           page_id TEXT, rule TEXT, msg TEXT, defer_to INTEGER)""",
        "CREATE INDEX IF NOT EXISTS ix_safety_at ON safety_log(at)",
    ):
        c.execute(stmt)
    return _add_cols(c, "pages", [("added_at", "INTEGER DEFAULT 0"), ("spam_at", "INTEGER DEFAULT 0")]) + 6


MIGRATIONS = {2: _m2_encrypt, 3: _m3_page_health, 4: _m4_attempts, 5: _m5_reel_jobs, 6: _m6_bulk_video, 7: _m7_stats,
              8: _m8_proxy, 9: _m9_campaign_edit, 10: _m10_stats_rt, 11: _m11_accounts, 12: _m12_diag, 13: _m13_pro}
LATEST = max(MIGRATIONS)


def migrate(existed):
    with _lock:
        c = conn()
        try:
            cur = int(_raw_get(c, "schema_version") or 1)
        finally:
            c.close()
        if cur >= LATEST:
            return None
        bak = backup(f"truoc-nang-cap-v{cur}") if existed else None
        for v in range(cur + 1, LATEST + 1):
            c = conn()
            try:
                c.execute("BEGIN IMMEDIATE")
                n = MIGRATIONS[v](c)
                c.execute("INSERT INTO settings(k,v) VALUES('schema_version',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                          (str(v),))
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()
            c = conn()
            try:
                c.execute("VACUUM")  # dọn sạch các trang dữ liệu cũ còn chứa bản chưa mã hoá
            finally:
                c.close()
            if existed:
                try:
                    from .log import log
                    log(f"Nâng cấp dữ liệu lên phiên bản {v} xong ({n} mục). Bản sao lưu: {bak}")
                except Exception:  # noqa
                    pass
        return bak


def init():
    existed = os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0
    with _lock, _Conn() as c:
        c.executescript(SCHEMA)
    migrate(existed)
    if get("gemini_model") == "gemini-2.5-flash":  # Google đã ngừng model này cho người dùng mới
        put("gemini_model", "gemini-3.8-flash")
    with _lock:
        c = conn()
        try:
            c.execute("PRAGMA journal_mode=WAL")  # ghi an toàn hơn khi mất điện, đọc/ghi song song
        finally:
            c.close()


def q(sql, args=(), one=False):
    with _lock, _Conn() as c:
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    return (rows[0] if rows else None) if one else rows


def x(sql, args=()):
    with _lock, _Conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def xn(sql, args=()):
    """Như x() nhưng trả về SỐ DÒNG bị ảnh hưởng (UPDATE/DELETE)."""
    with _lock, _Conn() as c:
        return c.execute(sql, args).rowcount


def x_many(sql, rows):
    with _lock, _Conn() as c:
        c.executemany(sql, rows)
    return len(rows)


def get(k):
    r = q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    if not r:
        return DEFAULTS.get(k, "")
    if k in SECRET_KEYS:
        from . import secure
        return secure.dec_safe(r["v"], k)
    return r["v"]


SECRET_KEYS = ("app_secret", "gemini_key", "openai_key", "tg_token", "user_token", "user_tokens_json")
HIDDEN_KEYS = ("user_tokens_json", "user_token")  # không bao giờ gửi ra giao diện, kể cả dạng che


def mask(v):
    v = v or ""
    return "" if not v else "••••" + (v[-4:] if len(v) >= 12 else "")


def public_settings():
    """Cài đặt an toàn để gửi ra giao diện: bí mật chỉ hiện dạng ••••abcd."""
    s = all_settings()
    out = {}
    for k, v in s.items():
        if k in HIDDEN_KEYS:
            continue
        out[k] = mask(v) if k in SECRET_KEYS else v
    try:
        import json as _j
        out["user_token_count"] = len(_j.loads(s.get("user_tokens_json") or "[]"))
    except ValueError:
        out["user_token_count"] = 0
    return out


def public_page(p):
    return {k: v for k, v in p.items() if k != "token"}


def all_settings():
    s = dict(DEFAULTS)
    from . import secure
    for r in q("SELECT k,v FROM settings"):
        s[r["k"]] = secure.dec_safe(r["v"], r["k"]) if r["k"] in SECRET_KEYS else r["v"]
    return s


def put(k, v):
    if k in SECRET_KEYS:
        from .log import forget_known
        forget_known()
        from . import secure
        v = secure.enc(str(v)) if v not in (None, "") else ""
    x("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def _dec_page(p):
    if p and p.get("token"):
        from . import secure
        p["token"] = secure.dec_safe(p["token"], f"token Page {p.get('name') or p['id']}")
    return p


def page(pid):
    return _dec_page(q("SELECT * FROM pages WHERE id=?", (pid,), one=True))


def pages(enabled_only=False):
    sql = "SELECT * FROM pages" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY name"
    return [_dec_page(p) for p in q(sql)]


def set_page_status(pid, status, msg="", paused_until=None):
    """Đổi trạng thái Page (nguyên tử). Trả về trạng thái cũ, hoặc chính `status` nếu không đổi
    → nhiều luồng cùng gặp lỗi thì chỉ 1 luồng báo Telegram."""
    with _lock, _Conn() as c:
        changed = c.execute("UPDATE pages SET status=? WHERE id=? AND COALESCE(status,'ok')!=?",
                            (status, pid, status)).rowcount
        if paused_until is None:
            c.execute("UPDATE pages SET status_msg=? WHERE id=?", (msg[:300], pid))
        else:
            c.execute("UPDATE pages SET status_msg=?, paused_until=? WHERE id=?", (msg[:300], int(paused_until), pid))
    return None if changed else status


def delete_pages(ids):
    """Xoá Page khỏi tool: huỷ bài chưa đăng của Page đó (không để bài 'mồ côi' trong lịch) rồi xoá Page."""
    ids = [i for i in dict.fromkeys(ids or []) if i]
    n = 0
    for pid in ids:
        x("""UPDATE posts SET status='cancelled', error='Page đã bị xoá khỏi SuperPage'
             WHERE page_id=? AND status IN ('scheduled','paused')""", (pid,))
        n += xn("DELETE FROM pages WHERE id=?", (pid,))
    return n


def enc_token(t):
    from . import secure
    return secure.enc(t)


def add_post(page_id, platform, kind, payload, run_at=None, source="manual"):
    now = int(time.time())
    return x("INSERT INTO posts(created,run_at,page_id,platform,kind,payload,source) VALUES(?,?,?,?,?,?,?)",
             (now, int(run_at or now), page_id, platform, kind, json.dumps(payload, ensure_ascii=False), source))


def add_posts_many(rows, source="bulk"):
    """Thêm nhiều bài trong 1 giao dịch (nhanh, và hoặc thêm đủ hoặc không thêm bài nào).
    rows: [(page_id, platform, kind, payload, run_at, bulk_id)]"""
    now = int(time.time())
    with _lock, _Conn() as c:
        for pid, plat, kind, payload, run_at, bid in rows:
            c.execute("INSERT INTO posts(created,run_at,page_id,platform,kind,payload,source,bulk_id) VALUES(?,?,?,?,?,?,?,?)",
                      (now, int(run_at), pid, plat, kind, json.dumps(payload, ensure_ascii=False), source, int(bid or 0)))
    return len(rows)


def seen(cid):
    return q("SELECT 1 FROM seen WHERE id=?", (cid,), one=True) is not None


def mark_seen(cid):
    x("INSERT OR IGNORE INTO seen(id,at) VALUES(?,?)", (cid, int(time.time())))
