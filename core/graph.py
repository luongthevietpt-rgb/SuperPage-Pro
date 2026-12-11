"""Facebook Graph API + Instagram Graph API (official) wrappers."""
import contextlib
import mimetypes
import os
import re
import threading
import time

import requests

from . import db
from .log import redact

class _ProxySession(requests.Session):
    """Mọi lệnh gọi Facebook tự đi qua proxy của đúng Page (nhận ra Page qua token). Page chưa gán proxy → mạng thường."""

    def request(self, method, url, **kw):
        if "proxies" not in kw:
            from . import proxy
            p = proxy.for_request(url, kw)
            if p:
                kw["proxies"] = {"http": p, "https": p}
        return super().request(method, url, **kw)


S = _ProxySession()
S.headers["User-Agent"] = "SuperPagePro/3"


class GraphError(Exception):
    """kind: token | permission | spam | rate | blocked | transient | network | uncertain | other"""

    def __init__(self, msg, code=None, sub=None, kind="other"):
        super().__init__(msg)
        self.code, self.sub, self.kind = code, sub, kind


TOKEN_SUBCODES = {458, 459, 460, 463, 464, 467, 492}
BLOCK_SUBCODES = {5258005}  # Facebook chặn quyền gọi API của App / tài khoản


def classify(code, sub=None):
    if code in (190, 102, 104) or sub in TOKEN_SUBCODES:
        return "token"
    if code == 368:
        return "spam"
    if code in (4, 17, 32, 341, 613) or (code and 80001 <= code <= 80014):
        return "rate"
    if code == 10 or (code and 200 <= code <= 299):
        return "permission"
    if code in (1, 2):
        return "transient"
    return "other"


HINT = {
    "token": "Token hết hạn/không hợp lệ → vào Fanpage bấm 'Làm mới tất cả' hoặc dán token mới.",
    "permission": "Thiếu quyền → tạo lại token và tick đủ quyền.",
    "spam": "Facebook tạm chặn vì nghi spam → Page này được cho nghỉ 6 giờ.",
    "rate": "Gọi API quá nhanh → tool sẽ thử lại sau.",
    "blocked": ("Facebook đang CHẶN quyền gọi API (App/tài khoản) → SuperPage đã tạm dừng toàn bộ đăng bài & quét bình luận. "
                "Xem cảnh báo ở developers.facebook.com (App → Alerts) và Business Suite → Chất lượng tài khoản."),
}


def _not_sent(e):
    """Lỗi xảy ra TRƯỚC khi request rời máy (chưa kết nối được) → gửi lại an toàn, không thể đăng trùng."""
    if isinstance(e, requests.ConnectTimeout):
        return True
    t = str(e)
    return isinstance(e, requests.ConnectionError) and any(
        k in t for k in ("NewConnectionError", "NameResolutionError", "Failed to resolve", "getaddrinfo failed",
                         "Failed to establish a new connection", "Unable to connect to proxy",
                         "Cannot connect to proxy", "407 Proxy Authentication Required"))


# Các phiên bản Graph API đang được Meta hỗ trợ (đối chiếu changelog 11/2026). "—" = Meta chưa công bố ngày hết hạn.
GRAPH_VERSIONS = [
    {"v": "v27.0", "released": "04/11/2026", "until": "—", "note": "Mới nhất. Không đổi API đăng bài/Reels so với v24"},
    {"v": "v26.0", "released": "29/07/2026", "until": "—", "note": "Bỏ một số kiểu gọi cũ (SuperPage không dùng)"},
    {"v": "v25.0", "released": "18/02/2026", "until": "29/07/2028", "note": ""},
    {"v": "v24.0", "released": "08/10/2025", "until": "18/02/2028", "note": "Mặc định của TD Up ≤ 1.3"},
]
DEFAULT_VERSION = "v24.0"
VERSION_RE = re.compile(r"^v\d{1,2}\.\d$")
_tl = threading.local()


def ver():
    return getattr(_tl, "ver", None) or db.get("graph_version") or DEFAULT_VERSION


@contextlib.contextmanager
def using_version(v):
    """Gọi API bằng phiên bản `v` CHỈ trong luồng hiện tại (để thử bản mới, không ảnh hưởng việc đăng đang chạy)."""
    old = getattr(_tl, "ver", None)
    _tl.ver = v
    try:
        yield
    finally:
        _tl.ver = old


def compat_test(version, page):
    """Kiểm tra tương thích phiên bản API bằng các lệnh CHỈ ĐỌC (không đăng/sửa gì) trên 1 Page thật.
    → [{name, status: ok|fail|skip|info, detail, ms}]"""
    out = []

    def step(name, fn):
        t0 = time.time()
        try:
            detail = fn()
            out.append({"name": name, "status": "skip" if detail is None else "ok", "detail": detail or "Không có dữ liệu để thử",
                        "ms": int((time.time() - t0) * 1000)})
            return detail
        except GraphError as e:
            out.append({"name": name, "status": "fail", "detail": redact(str(e))[:300], "kind": e.kind,
                        "ms": int((time.time() - t0) * 1000)})
            return None

    pid, tok, ig = page["id"], page["token"], page.get("ig_id")
    ctx = {}
    with using_version(version):
        step("Đọc thông tin Page (token Page)", lambda: page_basic(pid, tok).get("name") or "OK")

        def posts():
            d = recent_posts(pid, tok, 1)
            ctx["post"] = d[0]["id"] if d else None
            return f"{len(d)} bài · đọc được lượt thích/bình luận/chia sẻ" if d else None
        step("Đọc bài viết + thống kê (báo cáo, hộp bình luận)", posts)
        step("Đọc bình luận", lambda: (f"{len(post_comments(ctx['post'], tok, 1))} bình luận"
                                       if ctx.get("post") else None))

        def reels():
            ids = sorted(page_reel_ids(pid, tok))
            ctx["vid"] = ids[0] if ids else None
            return f"{len(ids)} Reels gần đây" if ids else "Danh sách Reels trống (endpoint vẫn hoạt động)"
        step("Danh sách Reels của Page (xác nhận đăng Reels)", reels)
        step("Đọc trạng thái video (theo dõi Reels)", lambda: (
            "status: " + str((video_status(ctx["vid"], tok) or {}).get("video_status", "?")) if ctx.get("vid") else None))
        if ig:
            step("Instagram: hạn mức đăng 24h", lambda: str((call("GET", f"{ig}/content_publishing_limit", tok,
                                                                  {"fields": "quota_usage,config"}).get("data") or [{}])[0]
                                                             .get("quota_usage", "?")) + " bài đã dùng")
            step("Instagram: đọc bài + bình luận", lambda: f"{len(ig_recent_media(ig, tok, 1))} bài")
    out.append({"name": "Đăng bài / Reels / Story", "status": "info", "ms": 0,
                "detail": "Không thử đăng thật để tránh tạo bài. Theo changelog v25–v27, Meta không đổi API đăng bài. "
                          "Bài đầu tiên sau khi chuyển phiên bản sẽ là lần kiểm chứng cuối."})
    return out


def _url(path, host="graph.facebook.com"):
    if path.startswith("http"):
        return path
    return f"https://{host}/{ver()}/{path.lstrip('/')}"


def call(method, path, token=None, params=None, data=None, files=None, host="graph.facebook.com", timeout=180):
    """Gọi Graph API.
    - GET: tự thử lại khi lỗi mạng / lỗi tạm thời / quá tải.
    - POST (đăng bài, bình luận…): CHỈ thử lại khi chắc chắn Facebook chưa nhận request
      (chưa kết nối được, hoặc bị từ chối vì quá tải) → không bao giờ đăng trùng do tool tự gửi lại.
    """
    params = dict(params or {})
    if token:
        params["access_token"] = token
    is_get = method == "GET"
    for attempt in range(3):
        last = attempt == 2
        try:
            r = S.request(method, _url(path, host), params=params if is_get else None,
                          data=(params if not is_get else None) if data is None else {**params, **data},
                          files=files, timeout=timeout)
        except requests.RequestException as e:
            safe = is_get or _not_sent(e)
            if safe and not last and not files:
                time.sleep(2 + attempt * 3)
                continue
            if safe:
                raise GraphError(redact(f"Lỗi mạng: {e}"), kind="network")
            raise GraphError(redact(f"Mất kết nối khi đang gửi – bài CÓ THỂ đã lên. Kiểm tra trên Page trước khi đăng lại. ({e})"),
                             kind="uncertain")
        try:
            j = r.json()
        except ValueError:
            j = {"raw": r.text[:300]}
        if isinstance(j, dict) and "error" in j:
            err = j["error"] if isinstance(j["error"], dict) else {"message": str(j["error"])}
            code, sub = err.get("code"), err.get("error_subcode")
            kind = classify(code, sub)
            if sub in BLOCK_SUBCODES or "api access blocked" in str(err.get("message", "")).lower():
                kind = "blocked"
            retry_ok = kind == "rate" or (is_get and kind == "transient")
            if retry_ok and not last and not files:
                time.sleep(5 + attempt * 10)
                continue
            msg = err.get("error_user_msg") or err.get("message") or str(err)
            raise GraphError(redact(f"[{code}{'/' + str(sub) if sub else ''}] {msg}"), code, sub, kind)
        if r.status_code == 413:
            raise GraphError("HTTP 413: Facebook từ chối vì dữ liệu gửi 1 lần quá lớn (video chưa được tạo)",
                             413, None, "too_large")
        if r.status_code >= 400:
            raise GraphError(redact(f"HTTP {r.status_code}: {str(j)[:300]}"),
                             kind="transient" if r.status_code >= 500 else "other")
        return j
    raise GraphError("Không gọi được API", kind="network")


def paged(path, token, params=None, limit_pages=50):
    out, url, p = [], path, dict(params or {})
    for _ in range(limit_pages):
        j = call("GET", url, token, p)
        out.extend(j.get("data", []))
        nxt = j.get("paging", {}).get("next")
        if not nxt:
            break
        url, p, token = nxt, {}, None
    return out


# ---------------- Token & pages ----------------
def long_lived_user_token(short):
    app_id, secret = db.get("app_id"), db.get("app_secret")
    if not (app_id and secret):
        return short, "Chưa nhập App ID/App Secret → dùng token như cũ (có thể hết hạn sau 1-2 giờ)."
    try:
        j = call("GET", "oauth/access_token", None, {
            "grant_type": "fb_exchange_token", "client_id": app_id,
            "client_secret": secret, "fb_exchange_token": short})
    except GraphError as e:
        # Sai App ID/Secret (VD: dán nhầm ID doanh nghiệp), token của Người dùng hệ thống (không cần đổi)…
        # → vẫn dùng token gốc để nạp Page thay vì báo lỗi cả lượt.
        return short, (f"⚠️ Không đổi được sang token dài hạn ({e}). Đã dùng token gốc. "
                       "Kiểm tra App ID/App Secret trong Cài đặt có đúng là của App tạo ra token này không "
                       "(App ID KHÁC ID doanh nghiệp). Token Người dùng hệ thống thì bỏ qua cảnh báo này.")
    return j["access_token"], "Đã đổi sang token dài hạn (~60 ngày). Page token lấy từ token này không hết hạn."


def me(token):
    return call("GET", "me", token, {"fields": "id,name"})


def fetch_pages(user_token):
    fields = ("id,name,access_token,category,picture{url},followers_count,fan_count,"
              "instagram_business_account{id,username}")
    return paged("me/accounts", user_token, {"fields": fields, "limit": 100})


def app_token():
    app_id, secret = db.get("app_id"), db.get("app_secret")
    return f"{app_id}|{secret}" if app_id and secret else None


def inspect_token(token):
    """Hỏi Facebook trạng thái token: {'is_valid', 'expires_at', 'data_access_expires_at', 'error'}. Cần App ID/Secret."""
    at = app_token()
    if not at:
        raise GraphError("Chưa nhập App ID/App Secret trong Cài đặt nên chưa kiểm tra được hạn token", kind="other")
    return call("GET", "debug_token", at, {"input_token": token}).get("data", {})


def ig_quota_check(ig, tok):
    """Instagram giới hạn số bài đăng/24h. Hết lượt → báo lỗi 'rate' để thử lại sau."""
    try:
        d = (call("GET", f"{ig}/content_publishing_limit", tok, {"fields": "quota_usage,config"}).get("data") or [{}])[0]
    except GraphError:
        return
    used, total = d.get("quota_usage") or 0, (d.get("config") or {}).get("quota_total") or 0
    if total and used >= total:
        raise GraphError(f"Instagram đã đạt giới hạn {total} bài/24 giờ – sẽ thử lại sau", kind="rate")


def debug_token(token):
    try:
        return call("GET", "debug_token", token, {"input_token": token}).get("data", {})
    except GraphError:
        return {}


# ---------------- Facebook publishing ----------------
def _file(path):
    return (os.path.basename(path), open(path, "rb"), mimetypes.guess_type(path)[0] or "application/octet-stream")


def fb_text(pid, tok, message, link=""):
    d = {"message": message}
    if link:
        d["link"] = link
    return call("POST", f"{pid}/feed", tok, d)["id"]


def fb_upload_photo(pid, tok, path_or_url, caption="", published=True):
    d = {"published": "true" if published else "false"}
    if caption:
        d["message"] = caption
    if path_or_url.startswith("http"):
        d["url"] = path_or_url
        return call("POST", f"{pid}/photos", tok, d)
    with open(path_or_url, "rb") as fh:
        return call("POST", f"{pid}/photos", tok, d,
                    files={"source": (os.path.basename(path_or_url), fh, mimetypes.guess_type(path_or_url)[0] or "image/jpeg")})


def fb_photo(pid, tok, path, caption):
    j = fb_upload_photo(pid, tok, path, caption, True)
    return j.get("post_id") or j["id"]


def fb_album(pid, tok, paths, caption):
    ids = [fb_upload_photo(pid, tok, p, "", False)["id"] for p in paths]
    d = {"message": caption}
    for i, mid in enumerate(ids):
        d[f"attached_media[{i}]"] = '{"media_fbid":"%s"}' % mid
    return call("POST", f"{pid}/feed", tok, d)["id"]


VIDEO_SIMPLE_MAX = 40 * 1024 * 1024   # video ≤ 40MB: tải 1 lần; lớn hơn: tải theo từng phần (resumable)
_HV = "graph-video.facebook.com"


def fb_video(pid, tok, path, caption, title=""):
    """Đăng video thường lên Page.
    • Video nhỏ: tải 1 lần (nhanh). Facebook trả HTTP 413 (quá lớn) → tự chuyển sang tải từng phần.
    • Video lớn (> 40MB): tải từng phần (start → transfer… → finish) – không bị 413, mất mạng giữa chừng chỉ gửi lại
      phần đang dở. Bài chỉ được tạo ở bước finish → các bước trước lỗi thì CHƯA có bài nào trên Page."""
    d = {"description": caption}
    if title:
        d["title"] = title
    if path.startswith("http"):
        d["file_url"] = path
        j = call("POST", f"{pid}/videos", tok, d, host=_HV, timeout=900)
        return j.get("id") or j.get("video_id") or str(j)
    size = os.path.getsize(path)
    if size <= VIDEO_SIMPLE_MAX:
        try:
            with open(path, "rb") as fh:
                j = call("POST", f"{pid}/videos", tok, d, files={"source": (os.path.basename(path), fh, "video/mp4")},
                         host=_HV, timeout=1800)
            return j.get("id") or j.get("video_id") or str(j)
        except GraphError as e:
            if e.kind != "too_large":
                raise
    return _fb_video_chunked(pid, tok, path, d, size)


def _fb_video_chunked(pid, tok, path, d, size):
    st = call("POST", f"{pid}/videos", tok, {"upload_phase": "start", "file_size": str(size)}, host=_HV, timeout=120)
    sid, vid = st.get("upload_session_id"), st.get("video_id")
    if not sid:
        raise GraphError(f"Facebook không mở phiên tải video: {str(st)[:200]}")
    so, eo = int(st.get("start_offset", 0)), int(st.get("end_offset", 0))
    name = os.path.basename(path)
    with open(path, "rb") as fh:
        while so < eo:
            fh.seek(so)
            chunk = fh.read(eo - so)
            for att in range(4):
                try:
                    r = call("POST", f"{pid}/videos", tok, {"upload_phase": "transfer", "upload_session_id": sid,
                                                             "start_offset": str(so)},
                             files={"video_file_chunk": (name, chunk, "application/octet-stream")}, host=_HV, timeout=600)
                    break
                except GraphError as e:
                    # bước transfer chưa tạo bài → gửi lại phần này an toàn (trừ lỗi token / quyền / bị chặn)
                    if att == 3 or e.kind in ("token", "permission", "blocked", "spam", "too_large"):
                        raise GraphError(f"Tải video bị gián đoạn ở {so * 100 // max(size, 1)}% (CHƯA đăng bài): {e}",
                                         e.code, e.sub, "network" if e.kind in ("uncertain", "transient") else e.kind)
                    time.sleep(3 + att * 5)
            nso, neo = int(r.get("start_offset", eo)), int(r.get("end_offset", eo))
            if nso <= so and nso < neo:
                raise GraphError(f"Facebook không nhận phần video tại {so} (CHƯA đăng bài): {str(r)[:200]}", kind="network")
            so, eo = nso, neo
    j = call("POST", f"{pid}/videos", tok, {"upload_phase": "finish", "upload_session_id": sid, **d}, host=_HV,
             timeout=300)
    if isinstance(j, dict) and j.get("success") is False:
        raise GraphError(f"Facebook không hoàn tất video: {str(j)[:200]}")
    return str(vid or j.get("id") or j.get("video_id") or j)


def _rupload(upload_url, tok, path):
    """Tải video lên máy chủ upload (chưa đăng). Lỗi ở bước này chưa tạo bài → thử lại an toàn."""
    size = os.path.getsize(path)
    try:
        with open(path, "rb") as fh:
            r = S.post(upload_url, data=fh, timeout=1800, headers={
                "Authorization": f"OAuth {tok}", "offset": "0", "file_size": str(size)})
    except requests.RequestException as e:
        raise GraphError(redact(f"Upload video lỗi mạng: {e}"), kind="network")
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code >= 400 or (isinstance(j, dict) and j.get("error")):
        raise GraphError(redact(f"Upload video lỗi: {str(j or r.text)[:300]}"))
    return j


# ---------------- Reels có xác nhận (dùng bởi core/reels.py) ----------------
# Tài liệu: developers.facebook.com/docs/video-api/guides/reels-publishing
#   1. POST /{page}/video_reels upload_phase=start      → video_id, upload_url   (chưa tạo bài)
#   2. POST rupload.facebook.com/video-upload/{ver}/{id} → {"success": true}       (chưa tạo bài)
#   3. POST /{page}/video_reels upload_phase=finish video_state=PUBLISHED          (YÊU CẦU XUẤT BẢN)
#   4. GET  /{video_id}?fields=status                   → uploading/processing/publishing_phase
REEL_FORMAT_CODES = {1363040, 1363127, 1363128, 1363129}  # tỉ lệ, độ phân giải, thời lượng, fps


def reel_start(pid, tok):
    st = call("POST", f"{pid}/video_reels", tok, {"upload_phase": "start"})
    vid = st.get("video_id")
    if not vid:
        raise GraphError(f"Facebook không trả video_id khi mở phiên upload: {str(st)[:200]}")
    return str(vid), st.get("upload_url") or f"https://rupload.facebook.com/video-upload/{ver()}/{vid}"


class _ProgressFile:
    """Đọc file từ `offset`, báo số byte đã gửi qua cb(bytes) → thanh tiến trình. Có __len__ để requests đặt Content-Length."""

    def __init__(self, fh, size, offset, cb):
        fh.seek(offset)
        self.fh, self.sent, self.cb, self._len = fh, offset, cb, size - offset

    def __len__(self):
        return self._len

    def read(self, n=-1):
        b = self.fh.read(256 * 1024 if n is None or n < 0 else n)
        self.sent += len(b)
        if self.cb:
            try:
                self.cb(self.sent)
            except Exception:  # noqa – lỗi hiển thị không được làm hỏng upload
                pass
        return b


def reel_upload(upload_url, tok, path, offset=0, progress=None):
    """Bước 2. Chưa tạo bài → lỗi ở đây luôn an toàn để thử lại. Hỗ trợ tiếp tục từ `offset` (bytes_transfered)."""
    headers = {"Authorization": f"OAuth {tok}"}
    try:
        if path.startswith("http"):
            r = S.post(upload_url, timeout=900, headers={**headers, "file_url": path})
        else:
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                r = S.post(upload_url, data=_ProgressFile(fh, size, offset, progress), timeout=1800,
                           headers={**headers, "offset": str(offset), "file_size": str(size),
                                    "Content-Type": "application/octet-stream"})
    except requests.RequestException as e:
        raise GraphError(redact(f"Upload video lỗi mạng: {e}"), kind="network")
    try:
        j = r.json()
    except ValueError:
        j = {"raw": (r.text or "")[:300]}
    dbg = (j.get("debug_info") or {}) if isinstance(j, dict) else {}
    if r.status_code >= 400 or (isinstance(j, dict) and (j.get("error") or j.get("success") is False)):
        err = j.get("error") if isinstance(j.get("error"), dict) else {}
        code = err.get("code")
        kind = "offset" if dbg.get("type") == "OffsetInvalidError" else (classify(code, err.get("error_subcode")) if code else "network")
        if r.status_code >= 500:
            kind = "network"
        raise GraphError(redact(f"Upload video lỗi: {dbg.get('message') or err.get('message') or str(j)[:300]}"), code, None, kind)
    return j


def reel_finish(pid, tok, vid, caption):
    """Bước 3 – YÊU CẦU XUẤT BẢN. Chỉ được gọi bởi core/reels.py sau khi đã ghi cờ finish_sent vào DB."""
    return call("POST", f"{pid}/video_reels", tok, {
        "upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED", "description": caption}, timeout=120)


def video_status(vid, tok):
    """Bước 4 – đọc trạng thái (GET, tự thử lại khi lỗi mạng). Trả về dict `status` của video."""
    return call("GET", str(vid), tok, {"fields": "status"}, timeout=30).get("status") or {}


def video_permalink(vid, tok):
    """Link bài nếu API cung cấp (không phải lúc nào cũng có) – lỗi thì trả ''."""
    try:
        u = call("GET", str(vid), tok, {"fields": "permalink_url"}, timeout=30).get("permalink_url") or ""
    except GraphError:
        return ""
    return ("https://www.facebook.com" + u) if u.startswith("/") else u


def _cap_field(kind):
    return "description" if kind in ("reel", "video") else "message"


def get_caption(obj_id, tok, kind):
    """Caption HIỆN TẠI trên Facebook của 1 bài đã đăng (video/Reels: description, bài viết/ảnh: message)."""
    f = _cap_field(kind)
    return call("GET", str(obj_id), tok, {"fields": f}, timeout=30).get(f) or ""


def edit_caption(obj_id, tok, kind, text):
    """Sửa caption của bài ĐÃ ĐĂNG (cùng ID, giữ nguyên lượt xem/tương tác). Sửa lại nhiều lần vẫn an toàn."""
    j = call("POST", str(obj_id), tok, {_cap_field(kind): text}, timeout=60)
    if isinstance(j, dict) and j.get("success") is False:
        raise GraphError("Facebook không nhận thay đổi caption")
    return j


def page_reel_ids(pid, tok, since=None):
    """Danh sách ID Reels đã xuất bản của Page (bằng chứng phụ khi trạng thái chưa rõ)."""
    p = {"fields": "id", "limit": 50}
    if since:
        p["since"] = int(since)
    return {str(x.get("id")) for x in call("GET", f"{pid}/video_reels", tok, p, timeout=30).get("data", [])}


def fb_reel(pid, tok, path, caption):
    """[Cũ – giữ để tương thích] Đăng Reels không theo dõi. Bản mới dùng core/reels.py."""
    st = call("POST", f"{pid}/video_reels", tok, {"upload_phase": "start"})
    vid = st["video_id"]
    up = st.get("upload_url") or f"https://rupload.facebook.com/video-upload/{ver()}/{vid}"
    if path.startswith("http"):
        r = S.post(up, timeout=600, headers={"Authorization": f"OAuth {tok}", "file_url": path})
        if r.status_code >= 400:
            raise GraphError(f"Upload reel lỗi: {r.text[:300]}")
    else:
        _rupload(up, tok, path)
    call("POST", f"{pid}/video_reels", tok, {
        "upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED", "description": caption})
    return vid


def fb_story(pid, tok, path):
    if _is_video(path):
        st = call("POST", f"{pid}/video_stories", tok, {"upload_phase": "start"})
        vid = st["video_id"]
        _rupload(st.get("upload_url") or f"https://rupload.facebook.com/video-upload/{ver()}/{vid}", tok, path)
        j = call("POST", f"{pid}/video_stories", tok, {"upload_phase": "finish", "video_id": vid})
        return j.get("post_id") or vid
    photo = fb_upload_photo(pid, tok, path, "", False)["id"]
    j = call("POST", f"{pid}/photo_stories", tok, {"photo_id": photo})
    return j.get("post_id") or photo


def _is_video(p):
    return os.path.splitext(p.split("?")[0])[1].lower() in (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm")


# ---------------- Instagram publishing ----------------
def public_image_url(pid, tok, path):
    """IG cần URL ảnh công khai: tải ảnh lên Page dạng ẩn (unpublished) rồi lấy link CDN."""
    if path.startswith("http"):
        return path
    photo_id = fb_upload_photo(pid, tok, path, "", False)["id"]
    imgs = call("GET", photo_id, tok, {"fields": "images"}).get("images", [])
    if not imgs:
        raise GraphError("Không lấy được link ảnh để đăng Instagram")
    return max(imgs, key=lambda i: i.get("width", 0))["source"]


def _ig_wait(cid, tok, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = call("GET", cid, tok, {"fields": "status_code,status"})
        sc = j.get("status_code")
        if sc == "FINISHED":
            return
        if sc in ("ERROR", "EXPIRED"):
            raise GraphError(f"Instagram xử lý media lỗi: {j.get('status')}")
        time.sleep(5)
    raise GraphError("Instagram xử lý video quá lâu")


def _ig_video_container(ig, tok, path, extra):
    if path.startswith("http"):
        return call("POST", f"{ig}/media", tok, {**extra, "video_url": path})["id"]
    c = call("POST", f"{ig}/media", tok, {**extra, "upload_type": "resumable"})
    cid = c["id"]
    _rupload(c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ver()}/{cid}", tok, path)
    return cid


def ig_publish(ig, tok, cid):
    ig_quota_check(ig, tok)
    return call("POST", f"{ig}/media_publish", tok, {"creation_id": cid})["id"]


def ig_image(pid, ig, tok, path, caption):
    cid = call("POST", f"{ig}/media", tok, {"image_url": public_image_url(pid, tok, path), "caption": caption})["id"]
    _ig_wait(cid, tok, 120)
    return ig_publish(ig, tok, cid)


def ig_carousel(pid, ig, tok, paths, caption):
    kids = []
    for p in paths[:10]:
        if _is_video(p):
            k = _ig_video_container(ig, tok, p, {"media_type": "VIDEO", "is_carousel_item": "true"})
        else:
            k = call("POST", f"{ig}/media", tok, {"image_url": public_image_url(pid, tok, p), "is_carousel_item": "true"})["id"]
        _ig_wait(k, tok)
        kids.append(k)
    cid = call("POST", f"{ig}/media", tok, {"media_type": "CAROUSEL", "children": ",".join(kids), "caption": caption})["id"]
    _ig_wait(cid, tok, 120)
    return ig_publish(ig, tok, cid)


def ig_reel(ig, tok, path, caption):
    cid = _ig_video_container(ig, tok, path, {"media_type": "REELS", "caption": caption, "share_to_feed": "true"})
    _ig_wait(cid, tok)
    return ig_publish(ig, tok, cid)


def ig_story(pid, ig, tok, path):
    if _is_video(path):
        cid = _ig_video_container(ig, tok, path, {"media_type": "STORIES"})
    else:
        cid = call("POST", f"{ig}/media", tok, {"media_type": "STORIES", "image_url": public_image_url(pid, tok, path)})["id"]
    _ig_wait(cid, tok)
    return ig_publish(ig, tok, cid)


# ---------------- Page profile (bulk edit) ----------------
# Quyền cần có trên token: pages_manage_metadata (đổi thông tin), pages_manage_posts (tải ảnh lên Page),
# pages_read_engagement + pages_show_list (đọc lại để xác minh).
def set_avatar(pid, tok, path):
    """Đổi ảnh đại diện: tải ảnh lên Page ở dạng ẩn → đặt làm ảnh đại diện (không đăng bài lên dòng thời gian).
    Phương án dự phòng: đặt bằng URL CDN của chính ảnh đó."""
    photo = fb_upload_photo(pid, tok, path, "", False)["id"]
    try:
        return call("POST", f"{pid}/picture", tok, {"photo": photo})
    except GraphError as e:
        if e.kind in ("token", "blocked", "spam"):
            raise
        imgs = call("GET", photo, tok, {"fields": "images"}).get("images", [])
        if not imgs:
            raise
        url = max(imgs, key=lambda i: i.get("width", 0))["source"]
        return call("POST", f"{pid}/picture", tok, {"picture": url})


def set_cover(pid, tok, path, offset_y=50):
    """Đổi ảnh bìa: tải ảnh ẩn → gán làm cover, KHÔNG tạo bài đăng & KHÔNG gửi thông báo cho người theo dõi."""
    photo = fb_upload_photo(pid, tok, path, "", False)["id"]
    return call("POST", pid, tok, {"cover": photo, "offset_y": str(int(offset_y)), "no_feed_story": "true",
                                    "no_notification": "true"})


def set_about(pid, tok, about="", description=""):
    """about = Tiểu sử (phần Giới thiệu ngắn), description = Mô tả chi tiết."""
    d = {}
    if about:
        d["about"] = about
    if description:
        d["description"] = description
    j = call("POST", pid, tok, d)
    if isinstance(j, dict) and j.get("success") is False:
        raise GraphError("Facebook không nhận thay đổi")
    return j


def read_profile(pid, tok):
    """Đọc lại hồ sơ Page để XÁC MINH thay đổi đã có hiệu lực (ảnh đại diện, ảnh bìa, tiểu sử, mô tả)."""
    try:
        j = call("GET", pid, tok, {"fields": "id,name,about,description,picture.width(320).height(320){url},cover{id,source}"},
                 timeout=30)
    except GraphError as e:
        if getattr(e, "code", None) != 100:
            raise
        j = call("GET", pid, tok, {"fields": "id,name,about,picture.width(320).height(320){url},cover{id,source}"},
                 timeout=30)
    return {"name": j.get("name") or "", "about": j.get("about") or "", "description": j.get("description") or "",
            "picture": ((j.get("picture") or {}).get("data") or {}).get("url") or "",
            "cover": (j.get("cover") or {}).get("source") or "", "cover_id": str((j.get("cover") or {}).get("id") or "")}


# ---------------- Comments ----------------
def recent_posts(pid, tok, limit=10):
    f = "id,message,created_time,permalink_url,shares,comments.summary(true).limit(0),reactions.summary(true).limit(0)"
    return call("GET", f"{pid}/posts", tok, {"fields": f, "limit": limit}).get("data", [])


def post_comments(obj, tok, limit=50):
    f = "id,message,from{id,name},created_time,is_hidden,can_hide,comment_count"
    return call("GET", f"{obj}/comments", tok, {"fields": f, "limit": limit, "order": "reverse_chronological",
                                                "filter": "stream"}).get("data", [])


def comment(obj, tok, message):
    return call("POST", f"{obj}/comments", tok, {"message": message})["id"]


def hide_comment(cid, tok, hide=True):
    return call("POST", cid, tok, {"is_hidden": "true" if hide else "false"})


def ig_recent_media(ig, tok, limit=10):
    f = "id,caption,timestamp,permalink,comments_count,like_count,media_type"
    return call("GET", f"{ig}/media", tok, {"fields": f, "limit": limit}).get("data", [])


def ig_comments(media, tok, limit=50):
    return call("GET", f"{media}/comments", tok,
                {"fields": "id,text,username,timestamp,hidden", "limit": limit}).get("data", [])


def ig_reply(cid, tok, message):
    return call("POST", f"{cid}/replies", tok, {"message": message})["id"]


def ig_comment(media, tok, message):
    return call("POST", f"{media}/comments", tok, {"message": message})["id"]


def ig_hide(cid, tok, hide=True):
    return call("POST", cid, tok, {"hide": "true" if hide else "false"})


def page_basic(pid, tok):
    return call("GET", pid, tok, {"fields": "followers_count,fan_count,name"})
