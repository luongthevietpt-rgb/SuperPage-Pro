"""Đăng bài, lịch đăng, chiến dịch AI, tự động bình luận, báo cáo."""
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import ai, bulk, db, diag, graph, proxy, realtime, reels, safety, stats, videoclean
from .log import log, redact

KIND_VN = {"text": "Bài viết", "photo": "Ảnh", "album": "Album", "video": "Video", "reel": "Reels", "story": "Story"}
_pool = ThreadPoolExecutor(max_workers=4)
_notify = []  # callbacks(text) – Telegram gắn vào đây


def notify(msg):
    msg = redact(msg)
    for cb in list(_notify):
        try:
            cb(msg)
        except Exception as e:  # noqa
            log(f"Gửi thông báo lỗi: {e}", "err")


def spin(s):
    """Spintax {a|b|c} → chọn ngẫu nhiên, hỗ trợ lồng nhau."""
    pat = re.compile(r"\{([^{}]*\|[^{}]*)\}")
    while True:
        m = pat.search(s or "")
        if not m:
            return s
        s = s[:m.start()] + random.choice(m.group(1).split("|")) + s[m.end():]


# ---------------- Publish one target ----------------
def publish(page, platform, kind, p):
    pid, tok = page["id"], page["token"]
    text = spin(p.get("text", ""))
    files = p.get("files") or []
    if platform == "ig":
        ig = page.get("ig_id")
        if not ig:
            raise graph.GraphError("Page này chưa liên kết tài khoản Instagram Business/Creator")
        if kind == "story":
            return graph.ig_story(pid, ig, tok, files[0])
        if not files:
            raise graph.GraphError("Instagram bắt buộc có ảnh hoặc video")
        if kind in ("video", "reel"):
            return graph.ig_reel(ig, tok, files[0], text)
        if len(files) > 1:
            return graph.ig_carousel(pid, ig, tok, files, text)
        if graph._is_video(files[0]):
            return graph.ig_reel(ig, tok, files[0], text)
        return graph.ig_image(pid, ig, tok, files[0], text)
    # Facebook
    if kind == "text" or not files:
        return graph.fb_text(pid, tok, text, p.get("link", ""))
    if kind == "story":
        return graph.fb_story(pid, tok, files[0])
    if kind == "reel":
        return graph.fb_reel(pid, tok, files[0], text)
    if kind == "video":
        return graph.fb_video(pid, tok, files[0], text, p.get("title", ""))
    if kind == "album" or len(files) > 1:
        return graph.fb_album(pid, tok, files, text)
    return graph.fb_photo(pid, tok, files[0], text)


# ---------------- Sức khoẻ Page / token ----------------
_last_kind = {}
SPAM_PAUSE = 6 * 3600


# ---------------- Facebook chặn API toàn bộ ----------------
BLOCK_RECHECK = 3600  # 1 giờ thử kết nối lại 1 lần


def paused():
    """Người dùng bấm "Tạm dừng toàn bộ lịch đăng" (giao diện / Telegram) → không đăng bài nào, lịch giữ nguyên."""
    return db.get("sched_paused") == "1"


def set_paused(on, by=""):
    db.put("sched_paused", "1" if on else "0")
    log(("⏸ Đã TẠM DỪNG toàn bộ lịch đăng" if on else "▶ Đã TIẾP TỤC lịch đăng") + (f" ({by})" if by else ""))
    if not on:
        respace_overdue("vừa tiếp tục sau khi tạm dừng")


def api_blocked():
    return bool(db.get("api_blocked"))


def set_api_blocked(msg):
    if api_blocked():
        return False
    db.put("api_blocked", int(time.time()))
    db.put("api_blocked_msg", str(msg)[:300])
    log(f"⛔ Facebook chặn API: {msg} → TẠM DỪNG toàn bộ đăng bài & quét bình luận", "err")
    notify(f"⛔ Facebook đang chặn quyền gọi API của SuperPage ({msg}).\n"
           "SuperPage đã TẠM DỪNG toàn bộ việc đăng bài và quét bình luận để không làm tình trạng nặng thêm. "
           "Bài đã hẹn được giữ lại, không mất.\n"
           "Xem lý do: developers.facebook.com → App → Alerts và Business Suite → Chất lượng tài khoản. "
           "Tool sẽ tự thử kết nối lại mỗi giờ.")
    return True


def clear_api_blocked(reason="kết nối lại thành công"):
    if not api_blocked():
        return False
    db.put("api_blocked", "")
    db.put("api_blocked_msg", "")
    log(f"✅ Facebook API hoạt động trở lại ({reason}) → tiếp tục đăng bài")
    notify(f"✅ Facebook API đã hoạt động trở lại ({reason}). SuperPage tiếp tục chạy lịch đăng (bài quá giờ sẽ được giãn đều).")
    return True


def probe_api():
    """Thử 1 lệnh đọc nhẹ để biết Facebook đã mở chặn chưa."""
    for pg in db.pages(True):
        if not pg.get("token"):
            continue
        try:
            graph.page_basic(pg["id"], pg["token"])
            return True
        except graph.GraphError as e:
            if e.kind == "blocked":
                return False
            continue  # lỗi khác (token 1 Page…) → thử Page tiếp theo
    return False


def page_error(page, e):
    """Ghi nhận lỗi theo loại: token hỏng → dừng Page; bị chặn spam → cho nghỉ 6 giờ. Báo Telegram khi trạng thái đổi."""
    kind = getattr(e, "kind", "other")
    if kind == "blocked":
        set_api_blocked(str(e))
        return kind
    if not page:
        return kind
    if kind == "token":
        old = db.set_page_status(page["id"], "token_error", str(e))
        if old != "token_error":
            log(f"🔑 {page['name']}: token lỗi – tạm dừng đăng bài của Page này cho tới khi nạp lại token", "err")
            notify(f"🔑 Token Page '{page['name']}' đã hết hạn/không hợp lệ.\n{graph.HINT['token']}\n"
                   f"Các bài đã hẹn của Page này sẽ chờ (không bị mất).\n"
                   f"🩺 Tool sẽ tự chẩn đoán xem do App / token tài khoản / BM hay Page trong ~10 phút.")
            diag.soon()
    elif kind == "spam":
        safety.on_spam(page["id"])
        old = db.set_page_status(page["id"], "blocked", str(e), time.time() + SPAM_PAUSE)
        if old != "blocked":
            log(f"⛔ {page['name']}: Facebook tạm chặn (368) – nghỉ 6 giờ", "err")
            notify(f"⛔ Page '{page['name']}' bị Facebook tạm chặn vì nghi spam.\nTool cho Page này nghỉ 6 giờ. "
                   "Nên giảm tần suất/tăng khoảng cách đăng.")
    elif kind == "permission":
        db.x("UPDATE pages SET status_msg=? WHERE id=?", (str(e)[:300], page["id"]))
    return kind


def page_ok(page):
    if page and page.get("status") not in (None, "ok"):
        db.set_page_status(page["id"], "ok", "", 0)
        log(f"✅ {page['name']}: hoạt động bình thường trở lại")


def check_tokens(notify_soon=True):
    """Kiểm tra hạn token mọi Page (cần App ID/Secret). Cảnh báo trước 7 ngày."""
    if not graph.app_token():
        return {"error": "Chưa nhập App ID/App Secret trong Cài đặt"}
    res, soon, bad = [], [], []
    now = time.time()
    for pg in db.pages():
        r = {"id": pg["id"], "name": pg["name"], "ok": True, "expires": 0, "msg": ""}
        try:
            if not pg["token"]:
                raise graph.GraphError("Không đọc được token (dữ liệu chép từ máy khác?) – hãy nạp lại", kind="token")
            d = graph.inspect_token(pg["token"])
            exps = [t for t in (d.get("expires_at"), d.get("data_access_expires_at")) if t]
            r["expires"] = min(exps) if exps else 0
            if not d.get("is_valid", False):
                er = d.get("error") or {}
                raise graph.GraphError(f"[{er.get('code', 190)}] {er.get('message', 'Token không hợp lệ')}",
                                       er.get("code", 190), er.get("subcode"), "token")
            db.x("UPDATE pages SET token_expires=?, token_checked=? WHERE id=?", (r["expires"], int(now), pg["id"]))
            if pg.get("status") == "token_error":
                page_ok(pg)
            if r["expires"] and r["expires"] - now < 7 * 86400:
                soon.append(r)
                r["msg"] = "Sắp hết hạn"
        except graph.GraphError as e:
            r.update(ok=False, msg=str(e))
            if e.kind == "token":
                page_error(pg, e)
                bad.append(r)
        res.append(r)
    if notify_soon and soon:
        notify("⏰ Token sắp hết hạn (<7 ngày):\n" + "\n".join(
            f"• {r['name']}: {datetime.fromtimestamp(r['expires']):%d/%m/%Y}" for r in soon)
            + f"\n{graph.HINT['token']}")
    log(f"🔑 Kiểm tra token: {len(res)} Page, {len(bad)} lỗi, {len(soon)} sắp hết hạn")
    return {"pages": res, "bad": len(bad), "soon": len(soon)}


def run_post(row):
    page = db.page(row["page_id"])
    p = json.loads(row["payload"] or "{}")
    name = page["name"] if page else row["page_id"]
    tag = f"{'IG' if row['platform'] == 'ig' else 'FB'} {KIND_VN.get(row['kind'], row['kind'])} → {name}"
    try:
        if not page:
            raise graph.GraphError("Page không còn trong danh sách")
        if not page.get("token"):
            raise graph.GraphError("Không đọc được token của Page (dữ liệu chép từ máy khác?) – hãy nạp lại token",
                                   kind="token")
        if row["platform"] == "fb" and row["kind"] == "reel" and (p.get("files") or []):
            return _run_reel(row, page, p, tag)
        rid = publish(page, row["platform"], row["kind"], p)
        page_ok(page)
        db.x("UPDATE posts SET status='done', result=?, error=NULL, done_at=? WHERE id=?", (str(rid), int(time.time()), row["id"]))
        log(f"✅ {tag} (id {rid})")
        _first_comments(row, page, p, rid)
        return True
    except Exception as e:  # noqa
        kind = page_error(page, e)
        _last_kind[row["id"]] = kind
        hint = graph.HINT.get(kind, "")
        msg = redact(f"{e}{' → ' + hint if hint and hint not in str(e) else ''}")
        if kind in ("token", "blocked"):
            # Không đánh lỗi bài: giữ nguyên trong hàng chờ, sẽ tự đăng khi token được nạp lại
            db.x("UPDATE posts SET status='scheduled', error=? WHERE id=?", (msg[:500], row["id"]))
            log(f"⏸ {tag}: chờ token mới – {e}", "err")
            return False
        if kind == "spam":
            db.x("UPDATE posts SET status='scheduled', error=?, run_at=? WHERE id=?",
                 (msg[:500], int(time.time()) + SPAM_PAUSE, row["id"]))
            log(f"⏸ {tag}: Page bị tạm chặn, dời bài 6 giờ – {e}", "err")
            return False
        if kind == "quota":
            db.x("UPDATE posts SET status='scheduled', error=?, run_at=? WHERE id=?",
                 (msg[:500], int(time.time()) + 3600, row["id"]))
            log(f"⏸ {tag}: {e}", "err")
            return False
        db.x("UPDATE posts SET status='failed', error=?, done_at=? WHERE id=?", (msg[:500], int(time.time()), row["id"]))
        log(f"❌ {tag}: {e}", "err")
        return False


def _first_comments(row, page, p, rid):
    for c in [c for c in (p.get("first_comments") or []) if c.strip()]:
        try:
            time.sleep(3)
            if row["platform"] == "ig":
                graph.ig_comment(rid, page["token"], spin(c))
            elif row["kind"] != "story":
                graph.comment(rid, page["token"], spin(c))
        except Exception as e:  # noqa
            log(f"  Bình luận đầu tiên lỗi: {e}", "err")


# ---------------- Facebook Reels có xác nhận (core/reels.py) ----------------
def _run_reel(row, page, p, tag):
    """Đăng Reels qua core/reels. Chỉ đánh 'done' khi Facebook XÁC NHẬN đã xuất bản.
    Đã gửi xuất bản nhưng chưa có xác nhận → bài ở trạng thái 'checking', bộ theo dõi nền kiểm tra tiếp."""
    job = reels.for_post(row["id"])
    caption = (job or {}).get("caption") or spin(p.get("text", ""))
    state, job = reels.run(row, page, p, caption)
    page_ok(page)
    if state == "PUBLISHED":
        _reel_published(job, page=page, log_tag=tag)
        return True
    db.x("UPDATE posts SET status='checking', result=?, error=? WHERE id=?",
         (job["fb_video_id"], f"Đã gửi xuất bản – chờ Facebook xác nhận ({reels.STATE_VN.get(job['state'])})", row["id"]))
    log(f"⏳ {tag}: đã gửi xuất bản video {job['fb_video_id']}, đang chờ Facebook xác nhận (tác vụ #{job['id']})")
    return True


def _reel_published(job, page=None, log_tag=None):
    row = db.q("SELECT * FROM posts WHERE id=?", (job["post_id"],), one=True)
    if not row:
        return
    if row["status"] == "done":  # đã xử lý rồi (VD bấm kiểm tra lại bài đã xong) → không bình luận lần 2
        return
    db.x("UPDATE posts SET status='done', result=?, error=NULL, done_at=? WHERE id=?",
         (job["fb_video_id"], job["published_at"] or int(time.time()), row["id"]))
    tag = log_tag or f"FB Reels → {job['page_name']}"
    log(f"✅ {tag} – Facebook xác nhận đã xuất bản (video {job['fb_video_id']})")
    page = page or db.page(row["page_id"])
    if page:
        try:
            _first_comments(row, page, json.loads(row["payload"] or "{}"), job["fb_video_id"])
        except Exception as e:  # noqa
            log(f"  Bình luận đầu tiên lỗi: {e}", "err")


def _reel_failed(job, notify_user=True, **kw):
    if kw.get("notify") is False:
        notify_user = False
    msg = f"{reels.KIND_VN.get(job['error_kind'], 'Lỗi')}: {job['error_msg'] or ''}"[:500]
    db.x("UPDATE posts SET status='failed', error=?, done_at=? WHERE id=? AND status IN ('checking','unknown','running')",
         (msg, int(time.time()), job["post_id"]))
    log(f"❌ FB Reels → {job['page_name']}: {msg}", "err")
    if notify_user and db.get("tg_notify") == "1":
        notify(f"❌ Reels lỗi sau khi gửi xuất bản: {job['page_name']} – {job['video_name']}\n{msg[:300]}")


def _reel_unknown(job):
    db.x("UPDATE posts SET status='unknown', error=? WHERE id=? AND status IN ('checking','running')",
         ("Chưa xác định được kết quả sau 24 giờ theo dõi – mở Page kiểm tra hoặc bấm 'Kiểm tra lại' ở mục Reels",
          job["post_id"]))
    log(f"❓ FB Reels → {job['page_name']}: chưa xác định được kết quả (video {job['fb_video_id']})", "err")
    notify(f"❓ Reels chưa xác định được kết quả: {job['page_name']} – {job['video_name']} (video {job['fb_video_id']}).\n"
           "Tool KHÔNG tự đăng lại. Mở Page để kiểm tra, rồi vào SuperPage → Reels → 'Kiểm tra lại'.")


reels.hooks.update(published=_reel_published, failed=_reel_failed, unknown=_reel_unknown)


def enqueue(page_ids, platforms, kind, payload, start_at=None, gap=None, source="manual"):
    """Tạo bài cho nhiều page/nền tảng, cách nhau `gap` giây để tránh spam."""
    gap = int(gap if gap is not None else db.get("delay_between_pages") or 0)
    t = int(start_at or time.time())
    ids = []
    for pid in page_ids:
        for plat in platforms:
            ids.append(db.add_post(pid, plat, kind, payload, t, source))
        t += gap
    return ids


# ---------------- Lập kế hoạch đăng + cảnh báo spam ----------------
ONE_FILE_KINDS = ("reel", "video", "story")  # mỗi bài chỉ mang được 1 file
SAFE_PAGE_GAP = 300          # < 5 phút giữa các Page → cảnh báo
DAILY_LIMIT = {"reel": 3, "video": 3, "story": 10}
DAILY_LIMIT_ANY = 5
URL_RE = re.compile(r"https?://\S+", re.I)


def plan_posts(page_ids, platforms, kind, payload, start_at=None, gap=None, video_gap=None, video_mode="rotate"):
    """Trả về danh sách (page_id, platform, kind, payload, run_at).
    Reels/Video/Story chọn nhiều file → mỗi file thành 1 bài riêng, xoay vòng để cùng lúc
    các Page đăng video KHÁC nhau, các đợt cách nhau `video_gap` giây."""
    gap = int(gap if gap is not None else db.get("delay_between_pages") or 0)
    start = int(start_at or time.time())
    files = payload.get("files") or []
    out = []
    if kind in ONE_FILE_KINDS and len(files) > 1 and video_mode == "split":
        # Chia: mỗi video chỉ đăng 1 lần, chia lần lượt cho các Page (video 1 → Page 1, video 2 → Page 2…)
        vgap = int(video_gap if video_gap is not None else 3600)
        count = {}
        for i, f in enumerate(files):
            j = i % len(page_ids)
            k = count.get(j, 0)  # video thứ k của Page j (khi số video > số Page)
            count[j] = k + 1
            p = dict(payload, files=[f])
            for plat in platforms:
                out.append((page_ids[j], plat, kind, p, start + k * vgap + j * gap))
        out.sort(key=lambda x: x[4])
    elif kind in ONE_FILE_KINDS and len(files) > 1:
        vgap = int(video_gap if video_gap is not None else 3600)
        n = len(files)
        for i in range(n):
            for j, pid in enumerate(page_ids):
                p = dict(payload, files=[files[(i + j) % n]])
                for plat in platforms:
                    out.append((pid, plat, kind, p, start + i * vgap + j * gap))
    else:
        for j, pid in enumerate(page_ids):
            for plat in platforms:
                out.append((pid, plat, kind, payload, start + j * gap))
    return out


def check_risks(plan, payload, gap):
    """Cảnh báo các kiểu đăng dễ bị Facebook coi là spam (không chặn, chỉ nhắc)."""
    warns = []
    pages = list(dict.fromkeys(p[0] for p in plan))
    kind = plan[0][2] if plan else ""
    text = payload.get("text") or ""
    has_spin = bool(re.search(r"\{[^{}]*\|[^{}]*\}", text))
    if len(pages) > 1 and int(gap or 0) < SAFE_PAGE_GAP:
        warns.append(f"Các Page chỉ cách nhau {int(gap or 0)} giây – nên đặt ít nhất {SAFE_PAGE_GAP // 60} phút "
                     "(15–30 phút càng an toàn) khi đăng cùng nội dung lên nhiều Page.")
    if len(pages) > 1 and text.strip() and not has_spin and not payload.get("suffix"):
        warns.append(f"Cùng 1 caption cho {len(pages)} Page – nên dùng spin {{a|b|c}} hoặc AI viết riêng cho từng Page.")
    used = {f for p in plan for f in (p[3].get("files") or [])}
    if len(pages) > 1 and len(used) == 1:
        warns.append(f"Cùng 1 ảnh/video cho {len(pages)} Page – nội dung trùng lặp hàng loạt dễ bị giảm tiếp cận.")
    links = URL_RE.findall(text) + ([payload["link"]] if payload.get("link") else [])
    if links and len(pages) >= 3:
        warns.append(f"Cùng 1 link trên {len(pages)} Page – link bị chia sẻ hàng loạt dễ bị Facebook chặn hoặc gắn cờ.")
    # số bài mỗi Page trong cùng 1 ngày (kể cả bài đã có sẵn trong lịch)
    over = {}
    for pid, plat, k, _, t in plan:
        day = datetime.fromtimestamp(t).strftime("%Y-%m-%d")
        over.setdefault((pid, plat, day), 0)
        over[(pid, plat, day)] += 1
    names = {p["id"]: p["name"] for p in db.pages()}
    heavy = set()
    for (pid, plat, day), n_new in over.items():
        d0 = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
        rows = db.q("""SELECT kind FROM posts WHERE page_id=? AND platform=? AND status IN ('scheduled','running','checking','unknown','done')
                       AND COALESCE(CASE WHEN status='done' THEN done_at END, run_at) BETWEEN ? AND ?""",
                    (pid, plat, d0, d0 + 86399))
        same = n_new + sum(1 for r in rows if r["kind"] == kind)
        total = n_new + len(rows)
        lim = DAILY_LIMIT.get(kind)
        if (lim and same > lim) or total > DAILY_LIMIT_ANY:
            heavy.add(f"{names.get(pid, pid)} ({day[8:]}/{day[5:7]}: {total} bài)")
    if heavy:
        warns.append("Đăng dày trong 1 ngày (nên ≤3 Reels, ≤5 bài/ngày/Page): " + ", ".join(sorted(heavy)[:8])
                     + ("…" if len(heavy) > 8 else ""))
    return warns


def enqueue_plan(plan, source="manual"):
    return [db.add_post(pid, plat, k, p, t, source) for pid, plat, k, p, t in plan]


# ---------------- AI campaigns ----------------
def run_campaign(c, force=False):
    pids = json.loads(c["page_ids"] or "[]")
    plats = ["fb", "ig"] if c["platform"] == "both" else [c["platform"] or "fb"]
    log(f"🤖 Chiến dịch AI '{c['name']}': viết bài cho {len(pids)} page…")
    img = None
    if c["with_image"]:
        try:
            img = ai.image(ai.image_prompt_for(c["topic"]))
        except Exception as e:  # noqa
            log(f"  Tạo ảnh AI lỗi: {e}", "err")
    gap = int(db.get("delay_between_pages") or 0)
    t = int(time.time())
    n = 0
    for pid in pids:
        pg = db.page(pid)
        if not pg:
            continue
        try:
            text = ai.write_post(c["topic"], c["style"] or "ban_hang", extra=f"Bài đăng cho Fanpage '{pg['name']}'.")
        except Exception as e:  # noqa
            log(f"  AI viết bài lỗi ({pg['name']}): {e}", "err")
            continue
        payload = {"text": text, "files": [img] if img else []}
        for plat in plats:
            if plat == "ig" and (not img or not pg["ig_id"]):
                continue
            db.add_post(pid, plat, "photo" if img else "text", payload, t, "ai")
            n += 1
        t += gap
    log(f"🤖 '{c['name']}': đã xếp {n} bài vào lịch đăng")
    return n


def _check_campaigns():
    now = datetime.now()
    today, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    for c in db.q("SELECT * FROM campaigns WHERE active=1"):
        last = json.loads(c["last_runs"] or "{}")
        for t in [s.strip() for s in (c["times"] or "").split(",") if s.strip()]:
            if last.get(t) == today:
                continue
            try:
                th, tm = map(int, t.split(":"))
            except ValueError:
                continue
            mins = (now.hour * 60 + now.minute) - (th * 60 + tm)
            if 0 <= mins <= 30:
                last[t] = today
                db.x("UPDATE campaigns SET last_runs=? WHERE id=?", (json.dumps(last), c["id"]))
                _pool.submit(run_campaign, c)


# ---------------- Comments ----------------
def _rule_for(pid, msg):
    low = (msg or "").lower()
    for r in db.q("SELECT * FROM rules WHERE active=1 AND (page_id='*' OR page_id=?) ORDER BY page_id DESC, id", (pid,)):
        kws = [k.strip().lower() for k in (r["keywords"] or "").split(",") if k.strip()]
        if "*" in kws or any(k in low for k in kws):
            return r
    return None


def _apply_rule(r, page, c, is_ig):
    tok = page["token"]
    name = (c.get("username") if is_ig else (c.get("from") or {}).get("name")) or ""
    if r["reply"]:
        rep = spin(random.choice(r["reply"].split("||"))).replace("{name}", name)
        (graph.ig_reply if is_ig else graph.comment)(c["id"], tok, rep)
    if r["hide"]:
        (graph.ig_hide if is_ig else graph.hide_comment)(c["id"], tok, True)
    db.x("UPDATE rules SET hits=hits+1 WHERE id=?", (r["id"],))
    log(f"💬 {page['name']}: {'trả lời' if r['reply'] else ''}{' + ẩn' if r['hide'] else ''} bình luận của {name}: {(c.get('message') or c.get('text') or '')[:50]}")


def _ts(s):
    try:
        return int(datetime.strptime(s.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except Exception:  # noqa
        return 0


_cfail = {}


def _handle_comment(page, c, text, is_ig):
    """Trả lời/ẩn theo luật. Chỉ đánh dấu 'đã xử lý' khi thành công (hoặc đã thử 3 lần) → lỗi mạng không làm sót khách."""
    r = _rule_for(page["id"], text)
    if not r:
        db.mark_seen(c["id"])
        return
    try:
        _apply_rule(r, page, c, is_ig)
        db.mark_seen(c["id"])
        _cfail.pop(c["id"], None)
    except graph.GraphError as e:
        n = _cfail[c["id"]] = _cfail.get(c["id"], 0) + 1
        if n >= 3 or e.kind in ("token", "permission", "other", "uncertain"):
            db.mark_seen(c["id"])
            _cfail.pop(c["id"], None)
        log(f"💬 {page['name']}: xử lý bình luận lỗi (lần {n}): {e}", "err")
        if e.kind in ("token", "spam"):
            raise


def scan_page_comments(page, since):
    n_posts = int(db.get("comment_posts_scan") or 10)
    tok = page["token"]
    try:
        for post in graph.recent_posts(page["id"], tok, n_posts):
            if not (post.get("comments", {}).get("summary", {}).get("total_count")):
                continue
            for c in graph.post_comments(post["id"], tok, 50):
                if db.seen(c["id"]):
                    continue
                if (c.get("from") or {}).get("id") == page["id"] or _ts(c.get("created_time", "")) < since:
                    db.mark_seen(c["id"])
                    continue
                _handle_comment(page, c, c.get("message"), False)
        if page.get("ig_id"):
            for m in graph.ig_recent_media(page["ig_id"], tok, n_posts):
                if not m.get("comments_count"):
                    continue
                for c in graph.ig_comments(m["id"], tok, 50):
                    if db.seen(c["id"]):
                        continue
                    if c.get("username") == page.get("ig_username") or _ts(c.get("timestamp", "")) < since:
                        db.mark_seen(c["id"])
                        continue
                    _handle_comment(page, c, c.get("text"), True)
    except Exception as e:  # noqa
        page_error(page, e)
        log(f"Quét bình luận {page['name']} lỗi: {e}", "err")


def usable_pages():
    """Page đang bật, token còn tốt và không trong thời gian bị chặn."""
    if api_blocked():
        return []
    now = time.time()
    return [p for p in db.pages(True) if p.get("status") != "token_error" and (p.get("paused_until") or 0) <= now]


def scan_all_comments():
    since = int(db.get("comment_auto_since") or time.time())
    list(_pool.map(lambda p: scan_page_comments(p, since), usable_pages()))


def inbox(page_ids=None, n_posts=5):
    """Gộp bình luận mới nhất của nhiều page về một chỗ."""
    pages = [p for p in db.pages(True) if not page_ids or p["id"] in page_ids]
    out = []

    def one(pg):
        res = []
        try:
            for post in graph.recent_posts(pg["id"], pg["token"], n_posts):
                if not post.get("comments", {}).get("summary", {}).get("total_count"):
                    continue
                for c in graph.post_comments(post["id"], pg["token"], 25):
                    if (c.get("from") or {}).get("id") == pg["id"]:
                        continue
                    res.append({"id": c["id"], "page_id": pg["id"], "page": pg["name"], "ig": False,
                                "who": (c.get("from") or {}).get("name", "Ẩn danh"), "text": c.get("message", ""),
                                "time": c.get("created_time", ""), "hidden": c.get("is_hidden", False),
                                "post": (post.get("message") or "")[:80], "link": post.get("permalink_url", "")})
            if pg.get("ig_id"):
                for m in graph.ig_recent_media(pg["ig_id"], pg["token"], n_posts):
                    if not m.get("comments_count"):
                        continue
                    for c in graph.ig_comments(m["id"], pg["token"], 25):
                        if c.get("username") == pg.get("ig_username"):
                            continue
                        res.append({"id": c["id"], "page_id": pg["id"], "page": "IG @" + (pg.get("ig_username") or ""),
                                    "ig": True, "who": c.get("username", ""), "text": c.get("text", ""),
                                    "time": c.get("timestamp", ""), "hidden": c.get("hidden", False),
                                    "post": (m.get("caption") or "")[:80], "link": m.get("permalink", "")})
        except Exception as e:  # noqa
            log(f"Lấy bình luận {pg['name']} lỗi: {e}", "err")
        return res

    for r in _pool.map(one, pages):
        out.extend(r)
    out.sort(key=lambda c: c["time"], reverse=True)
    return out


def seed_comments(page_ids, comments, n_posts=5, include_ig=False, delay=8, per_post=1):
    """Rải bình luận (dưới tên Page) vào các bài gần nhất của chính Page – kể cả bài cũ."""
    comments = [c for c in comments if c.strip()]
    total = 0
    for pid in page_ids:
        pg = db.page(pid)
        if not pg:
            continue
        try:
            targets = [("fb", p["id"]) for p in graph.recent_posts(pid, pg["token"], n_posts)]
            if include_ig and pg["ig_id"]:
                targets += [("ig", m["id"]) for m in graph.ig_recent_media(pg["ig_id"], pg["token"], n_posts)]
            for plat, obj in targets:
                for c in random.sample(comments, min(per_post, len(comments))):
                    try:
                        (graph.ig_comment if plat == "ig" else graph.comment)(obj, pg["token"], spin(c))
                        total += 1
                        time.sleep(max(2, delay + random.uniform(-2, 3)))
                    except Exception as e:  # noqa
                        log(f"  Bình luận vào {obj} lỗi: {e}", "err")
            log(f"💬 Rải bình luận {pg['name']}: xong {len(targets)} bài")
        except Exception as e:  # noqa
            log(f"Rải bình luận {pg['name']} lỗi: {e}", "err")
    log(f"💬 Rải bình luận hoàn tất: {total} bình luận")
    return total


# ---------------- Report ----------------
def page_stats(pg, hours=24):
    since = time.time() - hours * 3600
    st = {"id": pg["id"], "name": pg["name"], "followers": pg["followers"], "posts": 0,
          "reactions": 0, "comments": 0, "shares": 0, "error": ""}
    try:
        b = graph.page_basic(pg["id"], pg["token"])
        st["followers"] = b.get("followers_count") or b.get("fan_count") or 0
        db.x("UPDATE pages SET followers=? WHERE id=?", (st["followers"], pg["id"]))
        for p in graph.recent_posts(pg["id"], pg["token"], 25):
            if _ts(p.get("created_time", "")) < since:
                continue
            st["posts"] += 1
            st["reactions"] += p.get("reactions", {}).get("summary", {}).get("total_count", 0)
            st["comments"] += p.get("comments", {}).get("summary", {}).get("total_count", 0)
            st["shares"] += (p.get("shares") or {}).get("count", 0)
    except Exception as e:  # noqa
        st["error"] = str(e)[:120]
    return st


def report(hours=24):
    rows = list(_pool.map(lambda p: page_stats(p, hours), db.pages(True)))
    since = int(time.time() - hours * 3600)
    q = db.q("SELECT status, COUNT(*) n FROM posts WHERE done_at>=? GROUP BY status", (since,))
    cnt = {r["status"]: r["n"] for r in q}
    return rows, cnt


def report_text(hours=24):
    rows, cnt = report(hours)
    rows.sort(key=lambda r: r["reactions"] + r["comments"], reverse=True)
    tot = {k: sum(r[k] for r in rows) for k in ("followers", "posts", "reactions", "comments", "shares")}
    pending = len(db.q("SELECT id FROM posts WHERE status='scheduled'"))
    lines = [f"📊 BÁO CÁO SUPERPAGE – {hours}h qua ({datetime.now():%d/%m %H:%M})",
             f"Pages: {len(rows)} | Follow: {tot['followers']:,}",
             f"Bài đăng mới: {tot['posts']} | ❤️ {tot['reactions']:,} | 💬 {tot['comments']:,} | 🔁 {tot['shares']:,}",
             f"Tool đăng: ✅ {cnt.get('done', 0)}  ❌ {cnt.get('failed', 0)}  ⏳ chờ {pending}",
             ""]
    try:
        rt = realtime.report("all", 24)
        if rt.get("last"):
            lines += [f"⚡ Realtime hôm nay: 👁 {rt['today']['views']:,} lượt xem · 💬 {rt['today']['eng']:,} tương tác · "
                      f"➕ {rt['today']['fdelta']:+,} follow · 📝 {rt['today']['new_posts']} bài mới"]
            top = [t for t in rt["top"][:3] if t["views"]]
            if top:
                lines.append("🔥 Nổi bật 60 phút qua: " + ", ".join(f"{t['name'][:22]} ({t['views']:,})" for t in top))
            lines.append("")
    except Exception:  # noqa – báo cáo vẫn gửi được khi phần realtime lỗi
        pass
    lines.append("Top page:")
    for r in rows[:15]:
        lines.append(f"• {r['name'][:28]}: {r['followers']:,} follow, {r['posts']} bài, ❤️{r['reactions']} 💬{r['comments']}"
                     + (f" ⚠️{r['error'][:40]}" if r["error"] else ""))
    return "\n".join(lines)


# ---------------- Main loop ----------------
_running = set()
_running_bulk = set()  # bài chiến dịch chia video đang chiếm luồng tải lên
_workers = 3
_last = {"comments": 0, "report": "", "tick": 0, "daily": "", "probe": 0}
_post_pool = ThreadPoolExecutor(max_workers=3)  # riêng cho đăng bài – không bị việc nền (quét BL, AI, báo cáo) chặn
RETRY_KINDS = ("rate", "network")  # chỉ những lỗi chắc chắn CHƯA đăng
BACKOFF = (120, 600, 1800)
OVERDUE = 300


def respace_overdue(reason=""):
    """Bài quá hạn > 5 phút (tắt máy, máy ngủ, Page vừa được mở lại…) → giãn đều lại, không đăng dồn."""
    if paused():  # đang tạm dừng toàn bộ: giữ nguyên, khi bấm Tiếp tục mới giãn lại 1 lần
        return 0
    now = int(time.time())
    # Bài thuộc chiến dịch chia video được bulk.catch_up() xếp lại riêng theo từng Page (giữ khoảng cách)
    rows = db.q("""SELECT p.id FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                   WHERE p.status='scheduled' AND p.run_at < ? AND COALESCE(p.bulk_id,0)=0
                     AND COALESCE(g.status,'ok')!='token_error' AND COALESCE(g.paused_until,0)<=? AND """ + proxy.BAD_PROXY_SQL + """
                   ORDER BY p.run_at, p.id""", (now - OVERDUE, now))
    rows = [r for r in rows if r["id"] not in _running]
    if not rows:
        return 0
    gap = max(30, int(db.get("delay_between_pages") or 0))
    for i, r in enumerate(rows):
        db.x("UPDATE posts SET run_at=? WHERE id=? AND status='scheduled'", (now + 30 + i * gap, r["id"]))
    end = datetime.fromtimestamp(now + 30 + (len(rows) - 1) * gap)
    msg = f"⏱ {len(rows)} bài bị quá giờ{(' (' + reason + ')') if reason else ''} → giãn lại cách nhau {gap}s, xong lúc {end:%H:%M}"
    log(msg)
    if len(rows) >= 5:
        notify(msg)
    return len(rows)


def _finish_failed(row, kind):
    """Sau khi run_post thất bại: tự thử lại nếu là lỗi an toàn (chưa đăng), có giới hạn số lần."""
    r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
    if not r or r["status"] != "failed":
        return False
    att = r.get("attempts") or 0
    if kind in RETRY_KINDS and att < len(BACKOFF):
        when = int(time.time()) + BACKOFF[att]
        db.x("UPDATE posts SET status='scheduled', run_at=?, attempts=?, error=? WHERE id=?",
             (when, att + 1, f"Thử lại lần {att + 1}/{len(BACKOFF)} lúc {datetime.fromtimestamp(when):%H:%M} – {r['error'] or ''}"[:500], r["id"]))
        log(f"↻ Bài #{r['id']} sẽ thử lại lúc {datetime.fromtimestamp(when):%H:%M}")
        return True
    return False


def _job(r):
    try:
        db.x("UPDATE posts SET started_at=? WHERE id=?", (int(time.time()), r["id"]))  # giờ bắt đầu THỰC TẾ
        ok = run_post(r)
        if not ok:
            kind = _last_kind.pop(r["id"], "other")
            if not _finish_failed(r, kind):
                st = db.q("SELECT status, error FROM posts WHERE id=?", (r["id"],), one=True) or {}
                if st.get("status") == "failed" and db.get("tg_notify") == "1":
                    pg = db.page(r["page_id"]) or {"name": r["page_id"]}
                    notify(f"❌ Đăng lỗi: {pg['name']} ({r['platform'].upper()} {r['kind']})\n{(st.get('error') or '')[:200]}")
    except Exception as e:  # noqa
        log(f"Lỗi xử lý bài #{r['id']}: {e}", "err")
    finally:
        _running.discard(r["id"])
        _running_bulk.discard(r["id"])


def _daily():
    day = datetime.now().strftime("%Y-%m-%d")
    if _last["daily"] == day or db.get("daily_day") == day:
        _last["daily"] = day
        return
    _last["daily"] = day
    db.put("daily_day", day)
    try:
        bak = db.backup("hang-ngay")
        keep = sorted(f for f in os.listdir(db.BACKUPS) if f.startswith("tdup-hang-ngay-"))
        for f in keep[:-7]:
            os.remove(os.path.join(db.BACKUPS, f))
        log(f"💾 Sao lưu hằng ngày: {os.path.basename(bak)}")
    except Exception as e:  # noqa
        log(f"Sao lưu hằng ngày lỗi: {e}", "err")
    db.x("DELETE FROM seen WHERE at < ?", (int(time.time()) - 60 * 86400,))
    try:
        from . import imgprep
        imgprep.cleanup(14)
    except Exception:  # noqa
        pass


def _step(name, fn):
    try:
        fn()
    except Exception as e:  # noqa
        log(f"Lỗi bộ lập lịch ({name}): {e}", "err")


def _tick():
    from . import license
    if not license.valid():  # chưa kích hoạt / hết hạn → tạm dừng mọi việc tự động (bài đã hẹn giữ nguyên)
        return
    now = int(time.time())
    if _last["tick"] and now - _last["tick"] > OVERDUE:
        _step("giãn bài", lambda: respace_overdue("máy ngủ/treo"))
    _last["tick"] = now
    db.put("last_tick", now)
    if not api_blocked() and not paused():
        _step("chiến dịch chia video", lambda: bulk.catch_up(now))
    _step("giãn bài", respace_overdue)

    def blocked():
        if api_blocked() and now - int(_last.get("probe") or 0) >= BLOCK_RECHECK:
            _last["probe"] = now
            if probe_api():
                clear_api_blocked("tự kiểm tra định kỳ")
                respace_overdue("Facebook vừa mở chặn API")
    _step("kiểm tra chặn API", blocked)

    def posts():
        if api_blocked() or paused():
            return
        due = db.q("""SELECT p.* FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                      WHERE p.status='scheduled' AND p.run_at<=?
                        AND COALESCE(g.status,'ok')!='token_error' AND COALESCE(g.paused_until,0)<=? AND """ + proxy.BAD_PROXY_SQL + """
                      ORDER BY p.run_at, p.id LIMIT 60""", (now, now))
        for row in due:
            if row["id"] in _running:
                continue
            if row.get("bulk_id"):
                # Chiến dịch chia video: không xếp hàng quá số luồng tải lên (giờ đăng thực tế = giờ trong lịch),
                # và kiểm tra lại khoảng cách / khung giờ / Page đang bận ngay trước khi đăng
                if len(_running_bulk) >= _workers:
                    continue
                try:
                    if not bulk.gate(row, now):
                        continue
                except Exception as e:  # noqa
                    log(f"Kiểm tra lịch chiến dịch lỗi (bài #{row['id']}): {e}", "err")
                    continue
            # 🛡 Đăng an toàn: giờ nghỉ, khoảng cách, giới hạn/ngày, Page cùng tài khoản… → dời bài, không huỷ
            try:
                ok, until, why = safety.gate(row, now)
            except Exception as e:  # noqa – lỗi bộ lọc không được làm kẹt việc đăng
                ok, until, why = True, 0, ""
                log(f"Bộ lọc đăng an toàn lỗi (bài #{row['id']}): {e}", "err")
            if not ok:
                safety.defer(row, until, why)
                continue
            safety.note_start(row, now)
            if row.get("bulk_id"):
                _running_bulk.add(row["id"])
            _running.add(row["id"])
            db.x("UPDATE posts SET status='running' WHERE id=?", (row["id"],))
            _post_pool.submit(_job, row)
    _step("đăng bài", posts)

    def reel_watch():
        if not api_blocked() and reels.due_jobs(1):
            _pool.submit(reels.watch)
    _step("theo dõi Reels", reel_watch)
    _step("chiến dịch AI", _check_campaigns)
    _step("xoá video đã đăng", lambda: videoclean.sweep(now))

    def bulk_done():
        for name, ok, bad in bulk.finish_check():
            notify(f"🏁 Chiến dịch chia video '{name}' đã chạy xong: ✅ {ok} video đã đăng, ❌ {bad} lỗi.")
    _step("hoàn tất chiến dịch", bulk_done)

    def stats_job():
        if not api_blocked() and stats.due(now):
            threading.Thread(target=stats.collect_all, args=(usable_pages(),), daemon=True, name="sp-stats").start()
    _step("đo lường", stats_job)

    def rt_job():
        if not api_blocked() and realtime.due(now):
            threading.Thread(target=realtime.collect_all, args=(usable_pages(),), daemon=True, name="sp-rt").start()
    _step("đo lường realtime", rt_job)

    def update_job():
        from . import updater
        if updater.due(now):
            threading.Thread(target=updater.check, kwargs={"notify": notify}, daemon=True, name="sp-update").start()
    _step("kiểm tra cập nhật", update_job)

    def proxy_job():
        if proxy.due(now):
            threading.Thread(target=proxy.check_all, kwargs={"notify": notify}, daemon=True, name="sp-proxy").start()
    _step("kiểm tra proxy", proxy_job)

    def diag_job():
        if not api_blocked() and diag.due(now):
            threading.Thread(target=diag.run, args=("tự động",), kwargs={"notify": notify}, daemon=True,
                             name="sp-diag").start()
    _step("báo lỗi Fanpage", diag_job)

    def comments():
        if db.get("comment_auto") == "1" and not api_blocked():
            every = max(1, int(db.get("comment_poll_min") or 5)) * 60
            if now - _last["comments"] >= every:
                _last["comments"] = now
                _pool.submit(scan_all_comments)
    _step("bình luận", comments)

    def tokens():
        day = datetime.now().strftime("%Y-%m-%d")
        if datetime.now().hour >= 9 and db.get("token_check_day") != day and graph.app_token() and not api_blocked():
            db.put("token_check_day", day)
            _pool.submit(check_tokens)
    _step("kiểm tra token", tokens)

    def report():
        rt = (db.get("tg_report_time") or "").strip()
        if not (rt and db.get("tg_token")):
            return
        key = datetime.now().strftime("%Y-%m-%d ") + rt
        hm = datetime.now().strftime("%H:%M")
        try:
            h, m = map(int, rt.split(":"))
        except ValueError:
            return
        late = (datetime.now().hour * 60 + datetime.now().minute) - (h * 60 + m)
        if 0 <= late <= 60 and _last["report"] != key and db.get("report_sent") != key:
            _last["report"] = key
            db.put("report_sent", key)
            _pool.submit(lambda: notify(report_text(24)))
        return hm
    _step("báo cáo", report)
    _step("hằng ngày", _daily)


_stop = threading.Event()


def start():
    global _post_pool, _workers
    try:
        _workers = max(1, min(8, int(db.get("parallel_uploads") or 3)))
    except ValueError:
        _workers = 3
    if _workers != 3:
        _post_pool = ThreadPoolExecutor(max_workers=_workers)
    # Reels: khôi phục theo tác vụ đã lưu (biết chính xác đã gửi xuất bản hay chưa) thay vì đánh lỗi
    rec = reels.recover_on_start()
    for pid, st in rec.items():
        if st == "checking":
            db.x("UPDATE posts SET status='checking', error=? WHERE id=? AND status IN ('running','checking')",
                 ("App vừa mở lại – đang kiểm tra Facebook đã xuất bản chưa (không đăng lại)", pid))
        else:
            db.x("UPDATE posts SET status='scheduled', run_at=? WHERE id=? AND status='running'", (int(time.time()), pid))
    # Đồng bộ lại nếu app tắt đúng lúc tác vụ đã có kết quả mà lịch đăng chưa kịp cập nhật
    for r in db.q("""SELECT j.* FROM reel_jobs j JOIN posts p ON p.id=j.post_id
                     WHERE p.status IN ('running','checking','unknown') AND j.state IN ('PUBLISHED','FAILED')"""):
        (_reel_published if r["state"] == "PUBLISHED" else _reel_failed)(r)
    if rec:
        log(f"♻️ Khôi phục {len(rec)} tác vụ Reels: {sum(v == 'checking' for v in rec.values())} đang chờ xác nhận, "
            f"{sum(v == 'scheduled' for v in rec.values())} chưa xuất bản → đăng tiếp")
    n = db.q("SELECT COUNT(*) n FROM posts WHERE status='running'", one=True)["n"]
    db.x("UPDATE posts SET status='failed', error='Bị gián đoạn do tắt app khi đang đăng (kiểm tra lại trên Page trước khi đăng lại)' WHERE status='running'")
    if n:
        log(f"⚠️ {n} bài đang đăng dở khi tắt app → đánh dấu lỗi để bạn kiểm tra (không tự đăng lại để tránh trùng)", "err")
    try:
        bulk.catch_up()
    except Exception as e:  # noqa
        log(f"Xếp lại chiến dịch chia video lỗi: {e}", "err")
    respace_overdue("app vừa mở")

    def loop():
        while not _stop.is_set():
            try:
                _tick()
            except Exception as e:  # noqa
                log(f"Lỗi vòng lặp: {e}", "err")
            _stop.wait(15)
    threading.Thread(target=loop, daemon=True, name="tdup-scheduler").start()
    log("Bộ lập lịch đã chạy")
