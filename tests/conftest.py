"""Hạ tầng test: dữ liệu tạm, giả lập Facebook Graph API / AI / Telegram (không gọi mạng thật)."""
import json
import os
import re
import sys
import tempfile
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("TDUP_DATA", tempfile.mkdtemp(prefix="tdup_test_"))

from core import ai, db, engine, graph, telegram  # noqa: E402
import app as A  # noqa: E402

NOW_ISO = lambda: time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime())  # noqa: E731


class Resp:
    def __init__(self, j, code=200):
        self._j, self.status_code = j, code
        self.text = json.dumps(j)
        self.content = self.text.encode()

    def json(self):
        return self._j


class FakeGraph:
    """Trả lời giống Graph API. Có thể ép lỗi theo đường dẫn: fake.fail[regex] = (code, subcode) hoặc Exception."""

    def __init__(self):
        self.calls, self.fail, self.n, self.urls = [], {}, 0, []
        # Reels: trạng thái video theo video_id. Hàm/dict/list; mặc định = xuất bản xong ngay sau finish.
        self.vstatus, self.finished, self.reel_list, self.vdefault = {}, set(), set(), None
        self.bad_metrics, self.insight_value = set(), 100  # Đo lường: chỉ số Facebook đã bỏ, giá trị mỗi ngày

    PUBLISHED = {"video_status": "ready", "uploading_phase": {"status": "complete"},
                 "processing_phase": {"status": "complete"},
                 "publishing_phase": {"status": "complete", "publish_status": "published", "publish_time": 1}}
    NOT_STARTED = {"video_status": "upload_complete", "uploading_phase": {"status": "complete"},
                   "processing_phase": {"status": "not_started"}, "publishing_phase": {"status": "not_started"}}

    def video_status(self, vid):
        v = self.vstatus.get(vid)
        if callable(v):
            return v()
        if isinstance(v, list):  # lần lượt từng trạng thái, phần tử cuối lặp lại
            return v.pop(0) if len(v) > 1 else v[0]
        if v is not None:
            return v
        if self.vdefault is not None:  # áp cho mọi video (khi chưa biết trước video_id)
            return self.vdefault(vid) if callable(self.vdefault) else self.vdefault
        return self.PUBLISHED if vid in self.finished else self.NOT_STARTED

    def posts(self, path_re):
        return [c for c in self.calls if c[0] == "POST" and re.search(path_re, c[1])]

    def request(self, method, url, params=None, data=None, files=None, timeout=None, headers=None, **kw):
        d = dict(params or {})
        d.update(data if isinstance(data, dict) else {})
        self.urls.append(url)  # giữ URL gốc để kiểm tra phiên bản Graph API
        path = re.sub(r"https://[^/]+/v[\d.]+/", "", url)
        path = path.split("?")[0]
        self.n += 1
        self.calls.append((method, path, {k: v for k, v in d.items() if k != "access_token"}, d.get("access_token"), headers or {}))
        for pat, err in self.fail.items():
            if re.search(pat, f"{method} {path}"):
                if isinstance(err, BaseException):
                    raise err
                code, sub = err if isinstance(err, tuple) else (err, None)
                e = {"message": f"Lỗi giả lập {code}", "code": code}
                if sub:
                    e["error_subcode"] = sub
                return Resp({"error": e}, 400)
        return Resp(self.route(method, path, d))

    def route(self, method, path, d):
        n = self.n
        if "rupload" in path:
            return {"success": True}
        if path == "oauth/access_token":
            return {"access_token": "EAALONGUSERTOKEN1234567890abcdef"}
        if path == "debug_token":
            return {"data": {"is_valid": True, "expires_at": 0, "data_access_expires_at": int(time.time()) + 80 * 86400}}
        if path == "me" and method == "GET":
            return {"id": "u1", "name": "Đạt"}
        if path == "me/accounts":
            return {"data": [
                {"id": "p1", "name": "Tiến Đạt Mobile", "access_token": "EAAPAGETOKENONE1234567890", "category": "Shop",
                 "followers_count": 1200, "picture": {"data": {"url": "https://x/p1.jpg"}},
                 "instagram_business_account": {"id": "ig1", "username": "tiendat"}},
                {"id": "p2", "name": "Phụ kiện ĐT", "access_token": "EAAPAGETOKENTWO1234567890", "fan_count": 300}]}
        if path.endswith("/photos"):
            return {"id": f"ph{n}", "post_id": f"p1_{n}"}
        if re.match(r"ph\d+$", path):
            return {"images": [{"width": 100, "source": "https://cdn/x.jpg"}]}
        if path.endswith("/feed"):
            return {"id": f"p1_{n}"}
        if path.endswith("/videos") and d.get("upload_phase") == "start":
            size = int(d["file_size"])
            self.vsess = {"size": size, "chunk": getattr(self, "vchunk", 1000), "got": 0}
            return {"video_id": f"vid{n}", "upload_session_id": "sess1", "start_offset": "0",
                    "end_offset": str(min(size, self.vsess["chunk"]))}
        if path.endswith("/videos") and d.get("upload_phase") == "transfer":
            v = self.vsess
            so = int(d["start_offset"])
            assert so == v["got"], "gửi sai thứ tự phần video"
            v["got"] = so + min(v["chunk"], v["size"] - so)
            return {"start_offset": str(v["got"]), "end_offset": str(min(v["size"], v["got"] + v["chunk"]))}
        if path.endswith("/videos") and d.get("upload_phase") == "finish":
            assert self.vsess["got"] == self.vsess["size"], "finish khi chưa tải đủ"
            self.vfinish = d
            return {"success": True}
        if path.endswith("/videos"):
            return {"id": f"vid{n}"}
        if path.endswith("/video_reels") and method == "GET":
            return {"data": [{"id": v} for v in sorted(self.reel_list)]}
        if path.endswith("/video_reels") and d.get("upload_phase") == "start":
            return {"video_id": f"v{n}", "upload_url": f"https://rupload.facebook.com/video-upload/v24.0/v{n}"}
        if path.endswith("/video_reels") and d.get("upload_phase") == "finish":
            self.finished.add(d.get("video_id"))
            return {"success": True}
        if method == "GET" and re.match(r"v\d+$", path):
            if d.get("fields") == "status":
                return {"status": self.video_status(path), "id": path}
            if d.get("fields") == "permalink_url":
                return {"permalink_url": f"/reel/{path}"}
        if path.endswith("/video_reels") or path.endswith("/video_stories"):
            return {"video_id": "v1", "success": True, "upload_url": "https://rupload.facebook.com/video-upload/v24.0/v1"}
        if path.endswith("/photo_stories"):
            return {"post_id": f"st{n}", "success": True}
        if path.endswith("/content_publishing_limit"):
            return {"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]}
        if path.endswith("/media") and method == "POST":
            return {"id": f"c{n}", "uri": f"https://rupload.facebook.com/ig-api-upload/v24.0/c{n}"}
        if path.endswith("/media"):
            return {"data": [{"id": "m1", "comments_count": 1, "caption": "cap", "permalink": "https://ig/m1"}]}
        if re.match(r"c\d+$", path):
            return {"status_code": "FINISHED"}
        if path.endswith("media_publish"):
            return {"id": f"igpost{n}"}
        if path.endswith("/insights"):
            ms = [m for m in str(d.get("metric", "")).split(",") if m]
            if any(m in self.bad_metrics for m in ms):
                return {"error": {"message": "(#100) The value must be a valid insights metric", "code": 100}}
            out = []
            for m in ms:
                vals = []
                for i in range(3, 0, -1):  # 3 ngày gần nhất, end_time = 07:00 UTC ngày hôm sau (giờ Mỹ)
                    t = time.gmtime(time.time() - (i - 1) * 86400)
                    vals.append({"value": 5000 if m == "page_follows" else self.insight_value,
                                 "end_time": time.strftime("%Y-%m-%dT07:00:00+0000", t)})
                out.append({"name": m, "period": "day", "values": vals})
            return {"data": out}
        if path.endswith("/posts"):
            return {"data": [{"id": "p1_5", "created_time": NOW_ISO(), "message": "Bài cũ", "permalink_url": "https://fb/p1_5",
                              "comments": {"summary": {"total_count": 2}}, "reactions": {"summary": {"total_count": 7}},
                              "shares": {"count": 1}}]}
        if path == "m1/comments" and method == "GET":
            return {"data": [{"id": "igc1", "text": "giá sao bạn", "username": "khach_ig", "timestamp": NOW_ISO()}]}
        if path.endswith("/comments") and method == "GET":
            return {"data": [
                {"id": "cm1", "message": "giá bao nhiêu shop", "from": {"id": "x", "name": "Lan"}, "created_time": NOW_ISO()},
                {"id": "cm2", "message": "đẹp", "from": {"id": "p1", "name": "Page"}, "created_time": NOW_ISO()},
                {"id": "cm3", "message": "lừa đảo", "from": {"id": "y", "name": "Tèo"}, "created_time": NOW_ISO()}]}
        if path.endswith("/comments") or path.endswith("/replies"):
            return {"id": f"newc{n}"}
        if method == "GET" and re.match(r"p\d$", path):
            return {"followers_count": 1300, "fan_count": 1300, "name": "x", "picture": {"data": {"url": "https://x/new.jpg"}}}
        return {"success": True}

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


@pytest.fixture
def fake(monkeypatch):
    f = FakeGraph()
    monkeypatch.setattr(graph.S, "request", f.request)
    monkeypatch.setattr(graph.S, "post", f.post)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(ai, "text", lambda p, system="": "Bài AI về iPhone 📱 #iphone")

    def fake_img(p, r="", out_dir=None, aspect=None):
        os.makedirs(out_dir or db.AI_IMG, exist_ok=True)
        path = os.path.join(out_dir or db.AI_IMG, f"ai_test_{len(f.ai_prompts)}.png")
        f.ai_prompts.append((p, aspect))
        try:
            from PIL import Image
            Image.new("RGB", (800, 600), (255, 120, 0)).save(path)
        except ImportError:
            with open(path, "wb") as fh:
                fh.write(b"\x89PNG")
        return path
    f.ai_prompts = []
    monkeypatch.setattr(ai, "image", fake_img)
    sent = []
    monkeypatch.setattr(telegram, "_api", lambda m, **k: sent.append((m, k)) or {"ok": True})
    f.tg = sent
    return f


@pytest.fixture(autouse=True)
def licensed(request, monkeypatch):
    """Mặc định coi như đã kích hoạt bản quyền. Test có @pytest.mark.real_license dùng kiểm tra key thật."""
    from core import license as LIC
    LIC.invalidate()
    if not request.node.get_closest_marker("real_license"):
        monkeypatch.setattr(LIC, "status", lambda force=False: (True, "", {"lifetime": True, "days": 36500}))
    yield


@pytest.fixture(autouse=True)
def fresh_db():
    """Mỗi test bắt đầu với DB trống."""
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init()
    engine._running.clear()
    today = time.strftime("%Y-%m-%d")
    db.put("token_check_day", today)  # không chạy việc hằng ngày nền trong lúc test (test riêng sẽ bật)
    db.put("daily_day", today)
    db.put("stats_last", int(time.time()))  # không tự cập nhật đo lường nền (test riêng sẽ bật)
    db.put("proxy_checked", int(time.time()))  # không tự kiểm tra proxy thật trong test
    db.put("safe_mode", "0")  # Pro: bộ lọc Đăng an toàn tắt trong test cũ (có test riêng ở test_pro.py)
    db.put("rt_last", int(time.time()))  # không tự đo realtime nền
    db.put("update_auto", "0")  # không gọi GitHub trong test
    from core import safety
    safety._mem["acct"].clear()  # bộ nhớ giãn cách theo tài khoản không được rò giữa các test
    engine._last.update(daily=today, tick=0, comments=0)
    yield
    for _ in range(100):  # chờ các bài đang đăng dở ở luồng nền xong rồi mới sang test sau
        if not engine._running:
            break
        threading.Event().wait(0.05)


class Client:
    """Bọc Flask test client; tự gắn header xác thực của giao diện (nếu app có)."""

    def __init__(self):
        self.c = A.app.test_client()

    def headers(self, extra=None):
        h = {"Host": "127.0.0.1:5080"}
        tok = getattr(A, "SESSION_TOKEN", None)
        if tok:
            h["X-TDUP-Token"] = tok
        h.update(extra or {})
        return h

    def get(self, url, headers=None, **kw):
        return self.c.get(url, headers=self.headers(headers), **kw)

    def post(self, url, headers=None, **kw):
        # Từ 1.2.x /api/post hỏi xác nhận khi có cảnh báo spam; test chức năng mặc định bấm "OK"
        # (test riêng về cảnh báo truyền confirm=False để kiểm tra bước hỏi).
        if url == "/api/post" and isinstance(kw.get("json"), dict) and "confirm" not in kw["json"]:
            kw["json"] = {**kw["json"], "confirm": True}
        return self.c.post(url, headers=self.headers(headers), **kw)


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def files():
    img = os.path.join(db.UPLOADS, "a.jpg")
    vid = os.path.join(db.UPLOADS, "v.mp4")
    with open(img, "wb") as f:
        f.write(b"jpg")
    with open(vid, "wb") as f:
        f.write(b"v" * 100)
    return img, vid


@pytest.fixture
def pages(client, fake):
    db.put("app_id", "123")
    db.put("app_secret", "APPSECRET_abcdef123456")
    r = client.post("/api/pages/import", json={"tokens": "EAASHORTUSERTOKEN123456789"})
    assert r.status_code == 200, r.json
    return r.json
