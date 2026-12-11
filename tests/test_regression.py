"""Bộ test hồi quy: mọi chức năng của SuperPage v1.0.0 phải còn chạy đúng sau mỗi giai đoạn nâng cấp."""
import json
import os
import time

from core import db, engine, telegram
from conftest import A


def run_due():
    for row in db.q("SELECT * FROM posts WHERE status='scheduled' AND run_at<=?", (int(time.time()) + 10 ** 7,)):
        engine.run_post(row)


def statuses():
    return {r["id"]: (r["status"], r["error"]) for r in db.q("SELECT * FROM posts")}


# ---------------- Fanpage ----------------
def test_import_pages_and_ig(pages, client):
    assert pages["added"] == 2
    ps = {p["id"]: p for p in db.pages()}
    assert ps["p1"]["ig_id"] == "ig1" and ps["p1"]["ig_username"] == "tiendat"
    assert ps["p1"]["token"] == "EAAPAGETOKENONE1234567890"  # token dùng được để gọi API
    assert ps["p2"]["followers"] == 300


def test_import_requires_token(client, fake):
    assert client.post("/api/pages/import", json={"tokens": " "}).status_code == 400


def test_refresh_keeps_group_and_enabled(pages, client):
    client.post("/api/pages/update", json={"ids": ["p2"], "enabled": False, "grp": "Phụ kiện"})
    assert client.post("/api/pages/refresh").status_code == 200
    p2 = db.page("p2")
    assert p2["enabled"] == 0 and p2["grp"] == "Phụ kiện"


def test_delete_page(pages, client):
    client.post("/api/pages/delete", json={"ids": ["p2"]})
    assert db.page("p2") is None


def test_state_endpoint_shape(pages, client):
    s = client.get("/api/state").json
    for k in ("settings", "pages", "counts", "rules", "campaigns"):
        assert k in s
    assert {p["id"] for p in s["pages"]} == {"p1", "p2"}


# ---------------- Đăng bài ----------------
def test_all_post_kinds_fb_ig(pages, client, files, fake):
    img, vid = files
    cases = [("text", [], ["fb"]), ("photo", [img], ["fb", "ig"]), ("album", [img, img], ["fb", "ig"]),
             ("video", [vid], ["fb"]), ("reel", [vid], ["fb", "ig"]), ("story", [img], ["fb", "ig"]), ("story", [vid], ["fb"])]
    for kind, fl, plats in cases:
        r = client.post("/api/post", json={"page_ids": ["p1"], "platforms": plats, "kind": kind,
                                           "text": "{Chào|Hi} bạn", "files": fl, "gap": 0, "first_comments": "Inbox nhé"})
        assert r.status_code == 200 and r.json["n"] == len(plats), (kind, r.json)
    run_due()
    st = statuses()
    assert all(s == "done" for s, _ in st.values()), st
    assert len(st) == 11
    # spin đã được thay, không còn {…|…}
    feed = fake.posts(r"p1/feed$")
    assert feed and all("{" not in c[2].get("message", "") for c in feed)
    # bình luận đầu tiên (trừ story)
    assert len(fake.posts(r"/comments$")) >= 5


def test_ig_requires_linked_account(pages, client, files):
    img, _ = files
    client.post("/api/post", json={"page_ids": ["p2"], "platforms": ["ig"], "kind": "photo", "text": "x", "files": [img]})
    run_due()
    (st, err), = statuses().values()
    assert st == "failed" and "Instagram" in err


def test_post_validation(pages, client):
    assert client.post("/api/post", json={"page_ids": [], "kind": "text", "text": "a"}).status_code == 400
    assert client.post("/api/post", json={"page_ids": ["p1"], "kind": "photo", "text": "a"}).status_code == 400
    assert client.post("/api/post", json={"page_ids": ["p1"], "kind": "text", "text": " "}).status_code == 400


def test_schedule_and_gap(pages, client):
    at = int(time.time()) + 3600
    client.post("/api/post", json={"page_ids": ["p1", "p2"], "platforms": ["fb"], "kind": "text", "text": "a", "at": at, "gap": 120})
    runs = sorted(r["run_at"] for r in db.q("SELECT run_at FROM posts"))
    assert runs == [at, at + 120]


def test_queue_actions(pages, client):
    client.post("/api/post", json={"page_ids": ["p1", "p2"], "platforms": ["fb"], "kind": "text", "text": "a",
                                   "at": int(time.time()) + 9999, "gap": 0})
    ids = [r["id"] for r in db.q("SELECT id FROM posts ORDER BY id")]
    lst = client.get("/api/posts").json["posts"]
    assert len(lst) == 2 and lst[0]["page_name"]
    client.post("/api/posts/action", json={"action": "cancel", "ids": [ids[0]]})
    client.post("/api/posts/action", json={"action": "now", "ids": [ids[1]]})
    assert db.q("SELECT status FROM posts WHERE id=?", (ids[0],), one=True)["status"] == "cancelled"
    assert db.q("SELECT run_at FROM posts WHERE id=?", (ids[1],), one=True)["run_at"] <= time.time()
    client.post("/api/posts/action", json={"action": "retry", "ids": [ids[0]]})
    assert db.q("SELECT status FROM posts WHERE id=?", (ids[0],), one=True)["status"] == "scheduled"
    client.post("/api/posts/action", json={"action": "delete", "ids": ids})
    assert db.q("SELECT * FROM posts") == []


def test_scheduler_tick_runs_due_posts(pages, client):
    client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "text", "text": "tick", "gap": 0})
    engine._tick()
    assert _wait(lambda: db.q("SELECT status FROM posts", one=True)["status"] == "done")


def _wait(cond, t=5):
    import threading
    ev = threading.Event()
    end = __import__("time").monotonic() + t
    while __import__("time").monotonic() < end:
        if cond():
            return True
        ev.wait(0.05)
    return False


def test_spin():
    for _ in range(20):
        assert engine.spin("{a|b} {c|{d|e}}") in {"a c", "a d", "a e", "b c", "b d", "b e"}


# ---------------- Bình luận ----------------
def test_auto_reply_and_hide_rules(pages, client, fake):
    client.post("/api/rules", json={"keywords": "giá, bao nhiêu", "reply": "Chào {name}, shop ib rồi nhé||Dạ {name}"})
    client.post("/api/rules", json={"keywords": "lừa đảo", "reply": "", "hide": True})
    client.post("/api/settings", json={"comment_auto": "1"})
    db.put("comment_auto_since", int(time.time()) - 60)
    engine.scan_all_comments()
    replies = fake.posts(r"^cm1/comments$")
    assert replies and "Lan" in replies[0][2]["message"]
    assert fake.posts(r"^cm3$") and fake.posts(r"^cm3$")[0][2]["is_hidden"] == "true"
    assert not fake.posts(r"^cm2/comments$")  # không tự trả lời chính Page
    assert fake.posts(r"^igc1/replies$")  # Instagram
    n = len(fake.calls)
    engine.scan_all_comments()  # lần 2 không trả lời lại
    assert not [c for c in fake.calls[n:] if c[0] == "POST"]
    assert {r["keywords"]: r["hits"] for r in db.q("SELECT * FROM rules")}["giá, bao nhiêu"] >= 1


def test_inbox_reply_hide(pages, client, fake):
    items = client.post("/api/comments/inbox", json={"n_posts": 5}).json["items"]
    assert any(i["ig"] for i in items) and any(not i["ig"] for i in items)
    assert not [i for i in items if i["who"] == "Page" and i["page_id"] == "p1"]
    c = next(i for i in items if not i["ig"])
    assert client.post("/api/comments/reply", json={"id": c["id"], "page_id": c["page_id"], "ig": False, "text": "ok"}).status_code == 200
    assert client.post("/api/comments/hide", json={"id": c["id"], "page_id": c["page_id"], "ig": False, "hide": True}).status_code == 200
    g = next(i for i in items if i["ig"])
    assert client.post("/api/comments/hide", json={"id": g["id"], "page_id": g["page_id"], "ig": True, "hide": True}).status_code == 200
    assert fake.posts(r"^igc1$")[0][2]["hide"] == "true"


def test_seed_comments(pages, fake):
    n = engine.seed_comments(["p1"], ["hay quá", "{ib|inbox} nhé"], 2, True, 0, 1)
    assert n == 2 and fake.posts(r"^p1_5/comments$") and fake.posts(r"^m1/comments$")


def test_rules_crud(pages, client):
    client.post("/api/rules", json={"keywords": "a", "reply": "b"})
    rid = db.q("SELECT id FROM rules", one=True)["id"]
    client.post("/api/rules", json={"id": rid, "keywords": "c", "reply": "d", "active": False})
    r = db.q("SELECT * FROM rules", one=True)
    assert r["keywords"] == "c" and r["active"] == 0
    client.post("/api/rules/delete", json={"id": rid})
    assert db.q("SELECT * FROM rules") == []


# ---------------- AI & chiến dịch ----------------
def test_ai_endpoints(pages, client):
    assert "iPhone" in client.post("/api/ai/write", json={"topic": "iphone"}).json["text"]
    assert client.post("/api/ai/image", json={"from_text": "iphone"}).json["path"].endswith(".png")
    assert client.post("/api/ai/comments", json={"context": "x"}).json["items"]


def test_campaign_crud_and_run(pages, client):
    client.post("/api/campaigns", json={"name": "T", "topic": "iphone", "page_ids": ["p1", "p2"], "platform": "both",
                                        "times": "08:00", "with_image": True})
    c = db.q("SELECT * FROM campaigns", one=True)
    assert engine.run_campaign(c) == 3  # p1: fb+ig, p2: fb (không IG)
    assert {r["source"] for r in db.q("SELECT source FROM posts")} == {"ai"}
    client.post("/api/campaigns", json={"id": c["id"], "name": "T2", "topic": "x", "page_ids": ["p1"], "times": "09:00"})
    assert db.q("SELECT name FROM campaigns", one=True)["name"] == "T2"
    client.post("/api/campaigns/delete", json={"id": c["id"]})
    assert db.q("SELECT * FROM campaigns") == []


def test_campaign_time_window(pages, client, monkeypatch):
    from datetime import datetime
    hm = datetime.now().strftime("%H:%M")
    client.post("/api/campaigns", json={"name": "T", "topic": "iphone", "page_ids": ["p1"], "platform": "fb", "times": hm})
    ran = []
    monkeypatch.setattr(engine, "run_campaign", lambda c, force=False: ran.append(c["id"]))
    engine._check_campaigns()
    engine._check_campaigns()
    _wait(lambda: ran)
    assert len(ran) == 1  # chỉ chạy 1 lần mỗi khung giờ mỗi ngày


# ---------------- Sửa Page hàng loạt ----------------
def test_bulk_profile(pages, fake, files):
    img, _ = files
    A._bulk("bio", ["p1"], [], "{page} uy tín", False, "", "")
    A._bulk("avatar", ["p1"], [img], "", False, "", "")
    A._bulk("cover", ["p1"], [], "", False, "", "logo")
    assert fake.posts(r"^p1$") and fake.posts(r"^p1$")[0][2]["about"] == "Tiến Đạt Mobile uy tín"
    assert fake.posts(r"^p1/picture$")
    assert any("cover" in c[2] for c in fake.posts(r"^p1$"))


def test_bulk_validation(pages, client):
    assert client.post("/api/bulk", json={"kind": "avatar", "page_ids": ["p1"]}).status_code == 400
    assert client.post("/api/bulk", json={"kind": "bio", "page_ids": ["p1"]}).status_code == 400
    assert client.post("/api/bulk", json={"kind": "bio", "page_ids": []}).status_code == 400


# ---------------- Báo cáo & Telegram ----------------
def test_report(pages, client):
    r = client.get("/api/report?hours=24").json
    assert len(r["rows"]) == 2 and r["rows"][0]["reactions"] == 7
    txt = engine.report_text(24)
    assert "BÁO CÁO" in txt and "Tiến Đạt Mobile" in txt


def test_telegram_commands(pages, fake):
    db.put("tg_token", "123:ABC")
    db.put("tg_chat_ids", "42")
    msg = lambda cid, t: {"chat": {"id": cid, "type": "private"}, "from": {"id": cid}, "text": t}  # noqa: E731
    telegram.handle(msg(99, "/pages"))
    assert "chưa được phép" in fake.tg[-1][1]["text"]
    telegram.handle(msg(42, "/pages"))
    assert "Tiến Đạt Mobile" in fake.tg[-1][1]["text"]
    telegram.handle(msg(42, "/lich"))
    telegram.handle(msg(42, "/batauto"))
    assert db.get("comment_auto") == "1"
    telegram.handle(msg(42, "/tatauto"))
    assert db.get("comment_auto") == "0"
    telegram.handle(msg(42, "/id"))
    assert "42" in fake.tg[-1][1]["text"]


def test_telegram_dang_posts_to_all(pages, fake):
    db.put("tg_token", "123:ABC")
    db.put("tg_chat_ids", "42")
    m = lambda t: {"chat": {"id": 42, "type": "private"}, "from": {"id": 42}, "text": t}  # noqa: E731
    telegram.handle(m("/dang Xin chào"))
    if not db.q("SELECT * FROM posts"):  # bản mới yêu cầu xác nhận
        telegram.handle(m("/xacnhan"))
    assert len(db.q("SELECT * FROM posts WHERE source='telegram'")) == 2


# ---------------- Cài đặt, file, nhật ký ----------------
def test_settings_save(client):
    # Từ 1.4: đổi phiên bản Graph API phải qua "Kiểm tra & chuyển" (test_videocheck_graphver.py)
    assert client.post("/api/settings", json={"graph_version": "v25.0"}).status_code == 400
    client.post("/api/settings", json={"graph_version": "v24.0", "delay_between_pages": "45", "khong_hop_le": "x"})
    assert db.get("graph_version") == "v24.0" and db.get("delay_between_pages") == "45"
    assert db.q("SELECT * FROM settings WHERE k='khong_hop_le'") == []


def test_upload_and_file(client):
    import io
    r = client.post("/api/upload", data={"files": (io.BytesIO(b"abc"), "x.jpg")}, content_type="multipart/form-data")
    p = r.json["files"][0]["path"]
    assert os.path.isfile(p)
    assert client.get("/api/file?path=" + p).data == b"abc"
    assert client.get("/api/file?path=/etc/passwd").status_code == 404


def test_logs(client):
    from core.log import log
    log("hello-test")
    assert any("hello-test" in e["t"] for e in client.get("/api/logs?since=0").json["items"])


def test_index_renders(client):
    r = client.get("/")
    assert r.status_code == 200 and "SuperPage" in r.get_data(as_text=True)
