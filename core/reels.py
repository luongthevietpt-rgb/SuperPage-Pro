"""Đăng Facebook Reels CÓ XÁC NHẬN + chống đăng trùng.

Quy trình (mỗi bài Reels trong lịch đăng = đúng 1 tác vụ trong bảng reel_jobs):

  WAITING ─start─▶ UPLOADING ─rupload xong─▶ UPLOADED ─gửi finish─▶ PUBLISHING ─▶ PROCESSING ─▶ PUBLISHED
                                                                │                                 ▲
                                                                └─ mất kết nối / timeout ─▶ UNKNOWN ─┘ (kiểm tra lại, KHÔNG gửi lại)
  Bất kỳ bước nào có bằng chứng lỗi từ Facebook ─▶ FAILED

Nguyên tắc chống trùng (đã đối chiếu tài liệu Reels Publishing API):
  • Bài trùng chỉ có thể sinh ra khi MỞ PHIÊN UPLOAD MỚI (video_id mới) rồi xuất bản nó.
    Gửi lại finish trên CÙNG video_id không tạo được bài thứ 2.
  • Vì vậy: một khi đã gửi finish (finish_sent=1), tác vụ KHÔNG BAO GIỜ tự mở phiên mới. Kết quả chưa rõ
    → UNKNOWN → chỉ đọc trạng thái (GET) cho tới khi có bằng chứng.
  • Chỉ đánh PUBLISHED khi Facebook trả publishing_phase hoàn tất + publish_status=published,
    hoặc video_id xuất hiện trong danh sách Reels đã xuất bản của Page.
  • Cờ finish_sent được GHI VÀO DB TRƯỚC khi gửi request → tắt app/mất điện giữa chừng vẫn biết.
"""
import hashlib
import json
import os
import threading
import time
import uuid

from . import db, graph
from .log import log, redact

STATES = ("WAITING", "UPLOADING", "UPLOADED", "PROCESSING", "PUBLISHING", "PUBLISHED", "FAILED", "UNKNOWN")
STATE_VN = {"WAITING": "Chờ đăng", "UPLOADING": "Đang tải lên", "UPLOADED": "Facebook đã nhận video",
            "PROCESSING": "Facebook đang xử lý", "PUBLISHING": "Đang xuất bản", "PUBLISHED": "Đã xuất bản",
            "FAILED": "Thất bại", "UNKNOWN": "Chưa xác định"}
WATCHED = ("PUBLISHING", "PROCESSING", "UNKNOWN")   # đã gửi finish → chỉ được ĐỌC trạng thái
KIND_VN = {"network": "Lỗi mạng", "uncertain": "Không nhận được phản hồi", "token": "Lỗi token",
           "permission": "Lỗi quyền truy cập", "format": "Lỗi định dạng video", "content": "Lỗi xử lý nội dung",
           "rate": "Vượt giới hạn gọi API", "spam": "Bị chặn vì nghi spam", "blocked": "Facebook chặn API",
           "duplicate": "Trùng video", "quota": "Đạt giới hạn 30 Reels/24h", "timeout": "Xử lý quá lâu",
           "offset": "Upload bị gián đoạn", "other": "Lỗi khác"}

# ---- nhịp kiểm tra (giây) – vừa đủ nhanh, không làm vượt giới hạn API ----
INLINE_POLLS = (5, 5, 10, 10, 15, 15)       # ~60s kiểm tra ngay sau khi gửi finish (trong luồng đăng)
POLL_STEPS = (20, 30, 60, 60, 120, 180, 300)  # sau đó giao cho bộ theo dõi nền, giãn dần tới 5 phút
SLOW_WARN = 15 * 60                         # >15 phút chưa xong → cảnh báo (KHÔNG kết luận thất bại)
SLOW_POLL = 15 * 60                         # >2 giờ → 15 phút kiểm tra 1 lần
SLOW_AFTER = 2 * 3600
WATCH_MAX = 24 * 3600                       # theo dõi tự động tối đa 24h, sau đó cần bạn bấm kiểm tra
MAX_CHECKS_PER_ROUND = 10                   # mỗi vòng (15s) đọc tối đa 10 video
MANUAL_MIN_GAP = 10                         # bấm "Kiểm tra lại" tối đa 1 lần/10s mỗi tác vụ
DUP_DAYS = 30
DAILY_API_LIMIT = 30                        # Meta: 30 bài đăng qua API / Page / 24h
MAX_REFINISH = 2

hooks = {}            # engine gắn: published(job), failed(job), unknown(job)
_busy = set()         # tác vụ đang được 1 luồng xử lý (chỉ 1 tiến trình nhờ khoá instance)
_busy_lock = threading.Lock()
_live = {}            # job_id → bytes đã gửi (cập nhật liên tục cho thanh tiến trình, không ghi DB mỗi lần)
_last_manual = {}


class ReelError(graph.GraphError):
    pass


# ---------------- tiện ích DB ----------------
def get(job_id):
    return db.q("SELECT * FROM reel_jobs WHERE id=?", (job_id,), one=True)


def for_post(post_id):
    return db.q("SELECT * FROM reel_jobs WHERE post_id=?", (post_id,), one=True)


def events(job_id, limit=200):
    return db.q("SELECT at, state, msg FROM reel_events WHERE job_id=? ORDER BY id DESC LIMIT ?", (job_id, limit))


def _event(job_id, state, msg):
    db.x("INSERT INTO reel_events(job_id, at, state, msg) VALUES(?,?,?,?)",
         (job_id, int(time.time()), state, redact(msg)[:1000]))


def _set(job_id, state=None, msg=None, **cols):
    cols["updated"] = int(time.time())
    if state:
        cols["state"] = state
    sets = ", ".join(f"{k}=?" for k in cols)
    db.x(f"UPDATE reel_jobs SET {sets} WHERE id=?", tuple(cols.values()) + (job_id,))
    if msg:
        _event(job_id, state or (get(job_id) or {}).get("state", ""), msg)


def _claim(job_id):
    with _busy_lock:
        if job_id in _busy:
            return False
        _busy.add(job_id)
        return True


def _release(job_id):
    with _busy_lock:
        _busy.discard(job_id)


def fingerprint(path):
    """Dấu vân tay video để phát hiện trùng: kích thước + SHA1 của 4 MB đầu và 1 MB cuối (nhanh với file lớn)."""
    if not path:
        return ""
    if path.startswith("http"):
        return "url:" + hashlib.sha1(path.encode()).hexdigest()
    try:
        size = os.path.getsize(path)
        h = hashlib.sha1(str(size).encode())
        with open(path, "rb") as f:
            h.update(f.read(4 * 1024 * 1024))
            if size > 5 * 1024 * 1024:
                f.seek(-1024 * 1024, 2)
                h.update(f.read())
        return f"f:{size}:{h.hexdigest()}"
    except OSError:
        return "p:" + hashlib.sha1(os.path.abspath(path).encode()).hexdigest()


def ensure_job(row, page, payload, caption=""):
    """Lấy (hoặc tạo) tác vụ cho 1 bài trong lịch. post_id UNIQUE → 2 luồng không thể tạo 2 tác vụ."""
    j = for_post(row["id"])
    if j:
        return j
    path = (payload.get("files") or [""])[0]
    now = int(time.time())
    db.x("""INSERT OR IGNORE INTO reel_jobs(job_key, post_id, page_id, page_name, video_name, file_path, file_size,
            fingerprint, caption, state, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
         (uuid.uuid4().hex, row["id"], row["page_id"], (page or {}).get("name") or row["page_id"],
          payload.get("video_name") or os.path.basename(path.split("?")[0]) or "video",
          path, os.path.getsize(path) if path and os.path.isfile(path) else 0, fingerprint(path), caption,
          "WAITING", now, now))
    j = for_post(row["id"])
    _event(j["id"], "WAITING", f"Tạo tác vụ {j['job_key'][:8]} cho bài #{row['id']}")
    return j


# ---------------- phân loại lỗi ----------------
FORMAT_WORDS = ("resolution", "aspect", "duration", "frame rate", "fps", "codec", "format", "too short", "too long",
                "độ phân giải", "tỉ lệ", "thời lượng")


def error_kind(e=None, msg=""):
    code = getattr(e, "code", None)
    kind = getattr(e, "kind", None) or "other"
    text = (msg or str(e or "")).lower()
    if code in graph.REEL_FORMAT_CODES or any(w in text for w in FORMAT_WORDS):
        return "format"
    if kind == "transient":
        return "network"
    return kind


def _phase(st, name):
    p = st.get(name) or {}
    return p if isinstance(p, dict) else {}


def _err_text(p):
    e = p.get("error") or p.get("errors")
    if isinstance(e, dict):
        return e.get("message") or json.dumps(e, ensure_ascii=False)[:300]
    if isinstance(e, list) and e:
        return "; ".join((x.get("message") if isinstance(x, dict) else str(x)) for x in e)[:300]
    return str(e) if e else ""


def _done(s):
    return (s or "") in ("complete", "completed")


def evaluate(st):
    """Diễn giải `status` Facebook trả về → (state, message, bytes_transfered, progress).
    Chỉ trả PUBLISHED khi có bằng chứng xuất bản. Không đủ bằng chứng → giữ nguyên/PROCESSING/PUBLISHING."""
    vs = (st.get("video_status") or "").lower()
    up, pr, pb = _phase(st, "uploading_phase"), _phase(st, "processing_phase"), _phase(st, "publishing_phase")
    sent = int(up.get("bytes_transfered") or up.get("bytes_transferred") or 0)
    prog = int(st.get("processing_progress") or 0)
    for name, p in (("tải lên", up), ("xử lý", pr), ("xuất bản", pb)):
        if (p.get("status") or "") == "error" or _err_text(p):
            return "FAILED", f"Facebook báo lỗi ở bước {name}: {_err_text(p) or 'không rõ chi tiết'}", sent, prog
    if vs in ("error", "upload_failed", "expired"):
        return "FAILED", {"error": "Facebook xử lý video thất bại", "upload_failed": "Upload thất bại",
                          "expired": "Phiên upload đã hết hạn"}[vs] + f" (video_status={vs})", sent, prog
    ps = (pb.get("publish_status") or "").lower()
    if ps == "error":
        return "FAILED", "Facebook báo xuất bản lỗi (publish_status=error)", sent, prog
    if _done(pb.get("status")) and ps in ("published", ""):
        if ps == "published":
            return "PUBLISHED", "Facebook xác nhận đã xuất bản (publishing_phase hoàn tất, publish_status=published)", sent, prog
        return "PUBLISHING", "Bước xuất bản hoàn tất nhưng chưa có publish_status – đối chiếu danh sách Reels của Page", sent, prog
    if ps == "draft" and _done(pb.get("status")):
        return "UNKNOWN", "Facebook đang giữ video ở dạng NHÁP (draft) – chưa xuất bản", sent, prog
    if (pb.get("status") or "") == "in_progress" or ps == "scheduled":
        return "PUBLISHING", "Facebook đang xuất bản", sent, prog
    if (pr.get("status") or "") == "in_progress" or vs == "processing":
        return "PROCESSING", f"Facebook đang xử lý video{f' ({prog}%)' if prog else ''}", sent, prog
    if vs == "ready" or _done(pr.get("status")):
        return "PROCESSING", "Video đã xử lý xong, chờ Facebook xuất bản", sent, prog
    if vs in ("uploading",) or (up.get("status") or "") == "in_progress":
        return "UPLOADING", "Facebook ghi nhận upload chưa xong", sent, prog
    if vs == "upload_complete" or _done(up.get("status")):
        return "UPLOADED", "Facebook đã nhận đủ video", sent, prog
    return "", "Chưa đọc được trạng thái rõ ràng", sent, prog


# ---------------- bước đăng (chạy trong luồng đăng bài) ----------------
def _check_duplicate(job, payload):
    if payload.get("allow_dup") or not job.get("fingerprint"):
        return
    other = db.q("""SELECT id, state, post_id FROM reel_jobs WHERE page_id=? AND fingerprint=? AND id!=?
                    AND (state IN ('UPLOADING','UPLOADED','PROCESSING','PUBLISHING','UNKNOWN')
                         OR (state='PUBLISHED' AND published_at>=?)) ORDER BY id DESC LIMIT 1""",
                 (job["page_id"], job["fingerprint"], job["id"], int(time.time()) - DUP_DAYS * 86400), one=True)
    if other:
        why = "đã ĐĂNG lên Page này" if other["state"] == "PUBLISHED" else f"đang được đăng (tác vụ #{other['id']}, {STATE_VN[other['state']]})"
        raise ReelError(f"Video này {why} – bỏ qua để tránh đăng trùng. Muốn đăng lại thì đưa vào hàng đợi và bấm "
                        "xác nhận khi tool cảnh báo trùng.", kind="duplicate")


def _check_quota(job):
    n = db.q("""SELECT COUNT(*) n FROM reel_jobs WHERE page_id=? AND id!=? AND finish_sent=1
                AND COALESCE(finish_at, 0) >= ? AND state != 'FAILED'""",
             (job["page_id"], job["id"], int(time.time()) - 86400), one=True)["n"]
    if n >= DAILY_API_LIMIT:
        raise ReelError(f"Page đã xuất bản {n} Reels qua API trong 24 giờ (Meta giới hạn {DAILY_API_LIMIT}) – dời bài 1 giờ",
                        kind="quota")


def _progress_cb(job_id):
    last = {"t": 0}

    def cb(sent):
        _live[job_id] = sent
        if time.time() - last["t"] > 2:
            last["t"] = time.time()
            db.x("UPDATE reel_jobs SET bytes_sent=?, updated=? WHERE id=?", (sent, int(time.time()), job_id))
    return cb


def _new_session(job, page):
    """Mở phiên upload MỚI. Chỉ được gọi khi finish_sent=0 (chưa từng yêu cầu xuất bản video nào của tác vụ)."""
    assert not job["finish_sent"], "Không được mở phiên mới khi đã gửi yêu cầu xuất bản"
    vid, up = graph.reel_start(page["id"], page["token"])
    _set(job["id"], "UPLOADING", f"Mở phiên upload, Facebook cấp video_id {vid}",
         fb_video_id=vid, sessions=(job["sessions"] or 0) + 1, bytes_sent=0, started_at=int(time.time()),
         error_kind="", error_code="", error_msg="", warn="", fb_status="")
    return vid, up


def _upload(job, page, vid, up, offset=0):
    _live[job["id"]] = offset
    path = job["file_path"]
    try:
        graph.reel_upload(up, page["token"], path, offset, _progress_cb(job["id"]))
    except graph.GraphError as e:
        if e.kind == "offset" and offset == 0:  # Facebook đã có 1 phần → hỏi offset rồi gửi tiếp 1 lần
            st = graph.video_status(vid, page["token"])
            _, _, sent, _ = evaluate(st)
            if sent:
                _event(job["id"], "UPLOADING", f"Tiếp tục upload từ byte {sent}")
                return _upload(job, page, vid, up, sent)
        raise
    size = job["file_size"] or 0
    _set(job["id"], "UPLOADED", "Upload xong – Facebook đã tiếp nhận video", bytes_sent=size, uploaded_at=int(time.time()))
    _live.pop(job["id"], None)


def _precheck(job, page, vid):
    """Sau upload, đọc trạng thái 1 lần: lỗi định dạng/độ phân giải có thể đã hiện → dừng, không gửi xuất bản."""
    try:
        st = graph.video_status(vid, page["token"])
    except graph.GraphError as e:
        if e.kind in ("token", "blocked", "permission"):
            raise
        return  # không đọc được thì vẫn xuất bản – trạng thái sẽ được kiểm tra sau finish
    state, msg, _, _ = evaluate(st)
    _set(job["id"], fb_status=json.dumps(st, ensure_ascii=False)[:2000])
    if state == "FAILED":
        raise ReelError(msg, kind=error_kind(msg=msg) if error_kind(msg=msg) == "format" else "content")


def _send_finish(job, page, caption):
    """Gửi YÊU CẦU XUẤT BẢN. Ghi finish_sent=1 vào DB TRƯỚC khi gửi."""
    vid = job["fb_video_id"]
    n = (job["finish_count"] or 0) + 1
    _set(job["id"], "PUBLISHING", f"Gửi yêu cầu xuất bản video {vid} (lần {n})",
         finish_sent=1, finish_count=n, finish_at=int(time.time()), watch_until=int(time.time()) + WATCH_MAX)
    try:
        r = graph.reel_finish(page["id"], page["token"], vid, caption)
    except graph.GraphError as e:
        if e.kind in ("uncertain", "network", "transient") or e.code in (1, 2):
            # Không biết Facebook đã nhận hay chưa → KHÔNG gửi lại, chuyển sang kiểm tra trạng thái
            _set(job["id"], "UNKNOWN", f"Không nhận được phản hồi khi xuất bản ({e}) → sẽ kiểm tra lại trạng thái, không gửi lại",
                 error_kind="uncertain", error_msg=str(e)[:500], next_check=int(time.time()) + 20)
            return "UNKNOWN"
        kind = error_kind(e)
        if kind in ("token", "blocked", "spam", "rate", "permission"):
            # Facebook TRẢ LỜI từ chối rõ ràng → yêu cầu không được thực hiện → an toàn cho phép thử lại sau
            # trên CÙNG video_id (finish_sent về 0 nhưng giữ video_id – phiên upload vẫn dùng được).
            _set(job["id"], "UPLOADED", f"Facebook từ chối yêu cầu xuất bản: {e}", finish_sent=0,
                 error_kind=kind, error_code=str(e.code or ""), error_msg=str(e)[:500])
            raise
        _set(job["id"], "FAILED", f"Facebook từ chối xuất bản: {e}", error_kind=kind,
             error_code=str(e.code or ""), error_msg=str(e)[:500])
        raise ReelError(str(e), e.code, e.sub, kind)
    if isinstance(r, dict) and r.get("success") is False:
        _set(job["id"], "UNKNOWN", f"Facebook trả success=false khi xuất bản: {str(r)[:200]} → kiểm tra lại trạng thái",
             error_kind="other", next_check=int(time.time()) + 20)
        return "UNKNOWN"
    if isinstance(r, dict) and r.get("post_id"):
        _set(job["id"], fb_post_id=str(r["post_id"]))
    _event(job["id"], "PUBLISHING", "Facebook đã nhận yêu cầu xuất bản (success) – chờ xác nhận xuất bản thật")
    return "PUBLISHING"


def run(row, page, payload, caption):
    """Đăng 1 bài Reels. Gọi từ engine.run_post.
    Trả về ('PUBLISHED', job) | ('WATCH', job) (đã gửi xuất bản, đang chờ xác nhận).
    Ném GraphError khi thất bại TRƯỚC khi yêu cầu xuất bản (an toàn để thử lại) hoặc khi Facebook báo lỗi rõ ràng."""
    job = ensure_job(row, page, payload, caption)
    if not _claim(job["id"]):
        raise ReelError("Tác vụ đang được xử lý ở luồng khác", kind="duplicate")
    try:
        job = get(job["id"])
        if job["state"] == "PUBLISHED":
            return "PUBLISHED", job
        if job["finish_sent"] or job["state"] in WATCHED:
            # Đã từng gửi xuất bản → tuyệt đối không mở phiên mới; chỉ kiểm tra
            check(job["id"], source="đăng lại bài đã gửi xuất bản", claimed=True)
            job = get(job["id"])
            return ("PUBLISHED" if job["state"] == "PUBLISHED" else "WATCH"), job
        _check_duplicate(job, payload)
        _check_quota(job)
        if not job["finish_count"]:
            _set(job["id"], caption=caption)  # chưa xuất bản lần nào → dùng caption của lần chạy này
        vid, up = job["fb_video_id"], None
        resumed = False
        if vid and job["state"] in ("UPLOADING", "UPLOADED"):
            # Phiên cũ chưa xuất bản (tắt app giữa chừng / bị từ chối trước đó) → dùng lại nếu còn hợp lệ
            try:
                st = graph.video_status(vid, page["token"])
                state, msg, sent, _ = evaluate(st)
                if state in ("UPLOADED", "PROCESSING") or (state == "UPLOADING" and sent):
                    resumed = True
                    if state == "UPLOADING":
                        up = f"https://rupload.facebook.com/video-upload/{graph.ver()}/{vid}"
                        _event(job["id"], "UPLOADING", f"Khôi phục phiên {vid}, tải tiếp từ byte {sent}")
                        _upload(job, page, vid, up, sent)
                    else:
                        _set(job["id"], "UPLOADED", f"Khôi phục phiên {vid}: Facebook đã có đủ video ({msg})")
                elif state == "FAILED":
                    _event(job["id"], job["state"], f"Phiên cũ {vid} không dùng được ({msg}) → mở phiên mới")
            except graph.GraphError as e:
                if e.kind in ("token", "blocked"):
                    raise
                _event(job["id"], job["state"], f"Không đọc được phiên cũ {vid} ({e}) → mở phiên mới")
        if not resumed:
            job = get(job["id"])
            vid, up = _new_session(job, page)
            job = get(job["id"])
            _upload(job, page, vid, up)
        job = get(job["id"])
        _precheck(job, page, vid)
        res = _send_finish(get(job["id"]), page, caption)
        if res == "PUBLISHING":
            for wait in INLINE_POLLS:  # kiểm tra ngay ~1 phút; lâu hơn thì giao bộ theo dõi nền
                time.sleep(wait)
                if check(job["id"], source="ngay sau khi xuất bản", claimed=True) in ("PUBLISHED", "FAILED"):
                    break
        job = get(job["id"])
        if job["state"] == "FAILED":
            raise ReelError(job["error_msg"] or "Facebook báo lỗi", kind=job["error_kind"] or "content")
        if job["state"] != "PUBLISHED":
            _set(job["id"], next_check=int(time.time()) + POLL_STEPS[0])
        return ("PUBLISHED" if job["state"] == "PUBLISHED" else "WATCH"), job
    except graph.GraphError as e:
        job = get(job["id"])
        if job["state"] not in WATCHED + ("PUBLISHED", "FAILED"):
            # Lỗi TRƯỚC khi yêu cầu xuất bản: chưa có bài nào trên Page → thử lại an toàn.
            kind = error_kind(e)
            if kind == "uncertain":
                kind = "network"  # mất kết nối khi start/upload: chưa xuất bản gì → coi như lỗi mạng (được thử lại)
            final = kind in ("format", "content", "duplicate", "permission", "other")
            keep = job["fb_video_id"] and job["state"] in ("UPLOADING", "UPLOADED")  # phiên còn dùng lại được
            _set(job["id"], "FAILED" if final else (job["state"] if keep else "WAITING"),
                 f"{KIND_VN.get(kind, kind)}: {e}", error_kind=kind, error_code=str(e.code or ""), error_msg=str(e)[:500])
            raise ReelError(str(e), e.code, e.sub, kind)
        raise
    finally:
        _live.pop(job["id"], None)
        _release(job["id"])


# ---------------- kiểm tra trạng thái (bộ theo dõi nền + nút "Kiểm tra lại") ----------------
def _next_delay(job):
    age = time.time() - (job["finish_at"] or time.time())
    if age > SLOW_AFTER:
        return SLOW_POLL
    return POLL_STEPS[min(job["checks"] or 0, len(POLL_STEPS) - 1)]


def _confirm_in_list(job, page):
    try:
        ids = graph.page_reel_ids(page["id"], page["token"], (job["finish_at"] or 0) - 3600)
    except graph.GraphError:
        return False
    return str(job["fb_video_id"]) in ids


def _publish_done(job_id, page, how):
    job = get(job_id)
    link = graph.video_permalink(job["fb_video_id"], page["token"]) if page and page.get("token") else ""
    _set(job_id, "PUBLISHED", f"✅ {how}" + (f" – link: {link}" if link else ""), permalink=link,
         published_at=int(time.time()), warn="", error_kind="", error_code="", error_msg="", next_check=0,
         progress=100)
    if hooks.get("published"):
        hooks["published"](get(job_id))


def check(job_id, source="tự động", claimed=False, manual=False):
    """Đọc trạng thái 1 lần (chỉ GET – không bao giờ gửi xuất bản). Trả về state mới."""
    job = get(job_id)
    if not job or not job["fb_video_id"]:
        return job and job["state"]
    if job["state"] in ("PUBLISHED",) and not manual:
        return job["state"]
    if not claimed and not _claim(job_id):
        return job["state"]
    try:
        page = db.page(job["page_id"])
        if not page or not page.get("token"):
            _set(job_id, warn="Không có token Page để kiểm tra – nạp lại token", next_check=int(time.time()) + SLOW_POLL)
            return job["state"]
        now = int(time.time())
        try:
            st = graph.video_status(job["fb_video_id"], page["token"])
        except graph.GraphError as e:
            kind = error_kind(e)
            msg = f"Không đọc được trạng thái ({source}): {KIND_VN.get(kind, kind)} – {e}"
            if kind == "token":
                msg += " → chờ token mới rồi kiểm tra tiếp (không đăng lại)"
            _set(job_id, warn=msg[:300], checks=(job["checks"] or 0) + 1,
                 next_check=now + (SLOW_POLL if kind in ("token", "blocked", "permission") else _next_delay(job)))
            _event(job_id, job["state"], msg)
            if job["state"] in WATCHED:
                _maybe_give_up(get(job_id))
            return job["state"]
        state, msg, sent, prog = evaluate(st)
        cols = dict(fb_status=json.dumps(st, ensure_ascii=False)[:2000], checks=(job["checks"] or 0) + 1, progress=prog)
        if state == "PUBLISHING" and "đối chiếu" in msg and _confirm_in_list(job, page):
            state, msg = "PUBLISHED", "Video có trong danh sách Reels đã xuất bản của Page"
        if state == "PUBLISHED":
            _set(job_id, **cols)
            _publish_done(job_id, page, f"Facebook xác nhận ({source}): {msg}")
            return "PUBLISHED"
        if state == "FAILED":
            kind = error_kind(msg=msg)
            kind = kind if kind == "format" else "content"
            _set(job_id, "FAILED", f"❌ {msg}", error_kind=kind, error_msg=msg[:500], next_check=0, **cols)
            if hooks.get("failed"):
                hooks["failed"](get(job_id))
            return "FAILED"
        if not job["finish_sent"]:
            _set(job_id, **cols)
            return job["state"]
        if state in ("UPLOADED", "UPLOADING", "") and job["state"] == "UNKNOWN":
            # Đã gửi finish nhưng Facebook chưa bắt đầu xuất bản. Sau 10 phút → kết quả của lần gửi trước ĐÃ RÕ
            # (không được nhận). Cho phép gửi lại finish trên CÙNG video_id (không thể sinh bài thứ 2), tối đa 2 lần.
            if now - (job["finish_at"] or now) >= 600 and (job["finish_count"] or 0) < MAX_REFINISH \
                    and (st.get("video_status") or "") not in ("error", "expired", "upload_failed"):
                _set(job_id, **cols)
                _event(job_id, "UNKNOWN", "Facebook xác nhận CHƯA nhận yêu cầu xuất bản trước → gửi lại cho cùng video_id")
                try:
                    _send_finish(get(job_id), page, job["caption"] or "")
                except graph.GraphError as e:
                    if get(job_id)["state"] == "FAILED":
                        if hooks.get("failed"):
                            hooks["failed"](get(job_id))
                    else:  # bị từ chối tạm thời (token, giới hạn…) → vẫn coi là đã gửi, theo dõi tiếp, không mở phiên mới
                        _set(job_id, "UNKNOWN", f"Gửi lại yêu cầu xuất bản bị từ chối ({e}) – sẽ kiểm tra lại sau",
                             finish_sent=1, next_check=now + SLOW_POLL)
                return get(job_id)["state"]
            new_state, note = "UNKNOWN", f"Facebook chưa ghi nhận yêu cầu xuất bản ({msg}) – tiếp tục theo dõi"
        elif state in ("UPLOADED", "UPLOADING", ""):
            # Đã gửi finish (Facebook trả success) nhưng chưa bắt đầu xuất bản → KHÔNG lùi về UPLOADED.
            # Quá 10 phút vẫn vậy → UNKNOWN (lần kiểm tra sau được phép gửi lại finish cho cùng video_id).
            if now - (job["finish_at"] or now) >= 600:
                new_state, note = "UNKNOWN", f"Đã 10 phút Facebook vẫn chưa bắt đầu xuất bản ({msg})"
            else:
                new_state, note = job["state"], f"Chờ Facebook bắt đầu xuất bản ({msg})"
        else:
            new_state, note = (state or job["state"]), msg
            if job["state"] == "UNKNOWN" and state:
                note = f"Đã xác định lại được trạng thái: {msg}"
        age = now - (job["finish_at"] or now)
        warn = ""
        if age > SLOW_WARN:
            warn = f"Facebook xử lý đã {age // 60} phút – lâu hơn bình thường. Tool vẫn tiếp tục theo dõi, chưa kết luận thất bại."
        changed = new_state != job["state"]
        _set(job_id, new_state, note if (changed or manual) else None, warn=warn,
             next_check=now + _next_delay(job), **cols)
        if warn and not job["warn"]:
            _event(job_id, new_state, "⚠️ " + warn)
        _maybe_give_up(get(job_id))
        return get(job_id)["state"]
    finally:
        if not claimed:
            _release(job_id)


def _maybe_give_up(job):
    """Quá 24h theo dõi mà vẫn chưa có bằng chứng → UNKNOWN, dừng tự động (không kết luận thất bại)."""
    if job and job["state"] in WATCHED and job["watch_until"] and time.time() > job["watch_until"]:
        _set(job["id"], "UNKNOWN", "Đã theo dõi 24 giờ chưa có xác nhận → dừng tự động. Mở Page kiểm tra, "
             "hoặc bấm 'Kiểm tra lại'.", next_check=0, error_kind="timeout")
        if hooks.get("unknown"):
            hooks["unknown"](get(job["id"]))


def due_jobs(limit=MAX_CHECKS_PER_ROUND):
    now = int(time.time())
    return db.q("""SELECT j.id FROM reel_jobs j LEFT JOIN pages g ON g.id=j.page_id
                   WHERE j.state IN ('PUBLISHING','PROCESSING','UNKNOWN') AND j.next_check>0 AND j.next_check<=?
                     AND COALESCE(g.status,'ok')!='token_error'
                   ORDER BY j.next_check LIMIT ?""", (now, limit))


_watching = threading.Lock()


def watch():
    """Bộ theo dõi nền (engine gọi mỗi 15s, trong luồng phụ). Mỗi vòng tối đa MAX_CHECKS_PER_ROUND lệnh GET."""
    if not _watching.acquire(blocking=False):
        return 0
    try:
        n = 0
        for r in due_jobs():
            try:
                check(r["id"])
            except Exception as e:  # noqa
                log(f"Theo dõi Reels #{r['id']} lỗi: {e}", "err")
            n += 1
        return n
    finally:
        _watching.release()


def manual_check(job_id):
    if time.time() - _last_manual.get(job_id, 0) < MANUAL_MIN_GAP:
        raise ReelError(f"Vừa kiểm tra xong – đợi {MANUAL_MIN_GAP} giây rồi bấm lại")
    _last_manual[job_id] = time.time()
    job = get(job_id)
    if not job:
        raise ReelError("Không thấy tác vụ")
    if job["state"] == "UNKNOWN" and not job["next_check"]:
        _set(job_id, watch_until=int(time.time()) + WATCH_MAX)  # bấm kiểm tra → theo dõi tự động thêm 24h
    st = check(job_id, source="bạn bấm kiểm tra lại", manual=True)
    if st in WATCHED and not get(job_id)["next_check"]:
        _set(job_id, next_check=int(time.time()) + POLL_STEPS[0])
    return st


def give_up(job_id):
    """Bạn xác nhận video KHÔNG lên Page → FAILED để có thể đăng lại. Kiểm tra lần cuối trước khi cho phép."""
    job = get(job_id)
    if not job:
        raise ReelError("Không thấy tác vụ")
    if job["state"] not in ("UNKNOWN",):
        raise ReelError("Chỉ dùng cho tác vụ 'Chưa xác định'")
    if job["fb_video_id"] and check(job_id, source="kiểm tra lần cuối trước khi bỏ", manual=True) == "PUBLISHED":
        raise ReelError("Facebook vừa xác nhận video ĐÃ xuất bản – không đánh dấu thất bại")
    _set(job_id, "FAILED", "Bạn xác nhận video không lên Page → đánh dấu thất bại (có thể bấm Đăng lại)",
         error_kind=job["error_kind"] or "timeout", next_check=0)
    if hooks.get("failed"):
        hooks["failed"](get(job_id), notify=False)
    return "FAILED"


def can_retry(post_id):
    """Nút 'Đăng lại': chặn nếu bài có thể đã/đang lên Facebook."""
    job = for_post(post_id)
    if not job:
        return True, ""
    if job["state"] == "PUBLISHED":
        return False, "Reels này đã được Facebook xác nhận xuất bản – không đăng lại để tránh trùng"
    if job["state"] in WATCHED:
        return False, f"Reels đang ở trạng thái '{STATE_VN[job['state']]}' – hãy bấm 'Kiểm tra lại' trước"
    return True, ""


def reset_for_retry(post_id):
    """Đăng lại bài FAILED: giữ lịch sử, xoá video_id cũ (chưa từng xuất bản thành công) để mở phiên mới."""
    job = for_post(post_id)
    if job and job["state"] == "FAILED":
        _set(job["id"], "WAITING", "Bạn bấm Đăng lại → tác vụ chờ đăng (phiên mới)", fb_video_id=None, finish_sent=0,
             finish_count=0, bytes_sent=0, progress=0, warn="", error_kind="", error_code="", error_msg="",
             next_check=0, checks=0, fb_status="")


# ---------------- khôi phục khi mở app ----------------
def recover_on_start():
    """Gọi 1 lần khi app mở, trước khi bộ lập lịch chạy. Trả về {post_id: 'scheduled' | 'checking'}."""
    out, now = {}, int(time.time())
    for j in db.q("SELECT * FROM reel_jobs WHERE state NOT IN ('PUBLISHED','FAILED')"):
        if j["finish_sent"] or j["state"] in WATCHED:
            # Đã (có thể đã) gửi yêu cầu xuất bản → chỉ được kiểm tra, tuyệt đối không đăng lại
            if j["state"] in ("PROCESSING", "UNKNOWN"):
                _set(j["id"], next_check=now + 5, watch_until=max(j["watch_until"] or 0, now + 3600))
            else:
                _set(j["id"], "UNKNOWN", "App bị tắt khi đang chờ Facebook xác nhận xuất bản → kiểm tra lại trạng thái, "
                     "không đăng lại", next_check=now + 5, watch_until=max(j["watch_until"] or 0, now + 3600))
            out[j["post_id"]] = "checking"
        else:
            # Chưa yêu cầu xuất bản → chưa có bài trên Page → đăng tiếp an toàn (dùng lại phiên upload nếu còn)
            if j["state"] != "WAITING":
                _event(j["id"], j["state"], "App bị tắt khi đang upload → sẽ tải tiếp (chưa xuất bản nên không thể trùng)")
            out[j["post_id"]] = "scheduled"
    return out


# ---------------- cảnh báo trùng khi xếp lịch ----------------
def duplicate_warnings(plan):
    """plan: [(page_id, platform, kind, payload, run_at)] → danh sách cảnh báo trùng Reels."""
    warns, seen = [], {}
    names = {p["id"]: p["name"] for p in db.pages()}
    for pid, plat, kind, p, _ in plan:
        if plat != "fb" or kind != "reel":
            continue
        path = (p.get("files") or [""])[0]
        fp = fingerprint(path)
        key = (pid, fp)
        nm = names.get(pid, pid)
        vn = os.path.basename(path.split("?")[0])
        if key in seen:
            warns.append(f"Video '{vn}' xuất hiện 2 lần cho Page {nm} trong lần xếp lịch này.")
            continue
        seen[key] = 1
        j = db.q("""SELECT state FROM reel_jobs WHERE page_id=? AND fingerprint=? AND (state!='FAILED')
                    AND (state!='PUBLISHED' OR published_at>=?) ORDER BY id DESC LIMIT 1""",
                 (pid, fp, int(time.time()) - DUP_DAYS * 86400), one=True)
        if j:
            warns.append(f"Video '{vn}' {'ĐÃ ĐĂNG' if j['state'] == 'PUBLISHED' else 'đang được đăng'} trên Page {nm}"
                         f" ({STATE_VN.get(j['state'], j['state'])}).")
            continue
        for r in db.q("""SELECT payload FROM posts WHERE page_id=? AND platform='fb' AND kind='reel'
                         AND status IN ('scheduled','running','checking')""", (pid,)):
            try:
                f2 = (json.loads(r["payload"] or "{}").get("files") or [""])[0]
            except ValueError:
                continue
            if f2 and (f2 == path or fingerprint(f2) == fp):
                warns.append(f"Video '{vn}' đã có sẵn trong hàng đợi của Page {nm}.")
                break
    return warns


# ---------------- dữ liệu cho giao diện ----------------
def public(job, with_events=False):
    d = {k: job[k] for k in ("id", "job_key", "post_id", "page_id", "page_name", "video_name", "file_size", "state",
                             "warn", "fb_video_id", "fb_post_id", "permalink", "finish_sent", "finish_count",
                             "sessions", "progress", "error_kind", "error_code", "error_msg", "created", "started_at",
                             "uploaded_at", "finish_at", "published_at", "updated", "next_check", "checks")}
    d["bytes_sent"] = _live.get(job["id"], job["bytes_sent"] or 0)
    d["state_vn"] = STATE_VN.get(job["state"], job["state"])
    d["error_vn"] = KIND_VN.get(job["error_kind"], job["error_kind"]) if job["error_kind"] else ""
    d["link"] = job["permalink"] or (f"https://www.facebook.com/reel/{job['fb_video_id']}"
                                     if job["state"] == "PUBLISHED" and job["fb_video_id"] else "")
    d["link_from_api"] = bool(job["permalink"])
    d["busy"] = job["id"] in _busy
    if with_events:
        d["events"] = events(job["id"])
        try:
            d["fb_status"] = json.loads(job["fb_status"] or "{}")
        except ValueError:
            d["fb_status"] = {}
    return d


def listing(limit=200, state=""):
    sql, args = "SELECT * FROM reel_jobs", []
    if state:
        sql += " WHERE state=?"
        args.append(state)
    sql += """ ORDER BY CASE WHEN state IN ('UPLOADING','UPLOADED','PUBLISHING','PROCESSING') THEN 0
                            WHEN state='UNKNOWN' THEN 1 WHEN state='WAITING' THEN 2 ELSE 3 END, id DESC LIMIT ?"""
    args.append(int(limit))
    return [public(j) for j in db.q(sql, tuple(args))]
