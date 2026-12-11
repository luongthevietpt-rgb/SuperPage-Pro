"""SuperPage 2.1 – Đặt chiến dịch (tên, ghi chú, dùng lại cài đặt) + sửa caption hàng loạt theo chiến dịch."""
import json
import re
import time

import pytest

from core import bulk, db, graph, recaption
from test_bulk import mk_pages, mk_videos, req
from test_regression import _wait


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(recaption, "DELAY", 0)


def _campaign(n_videos=6, done=4, ig_done=0, **kw):
    pids = mk_pages(2)
    folder = mk_videos(n_videos)
    bid, _ = bulk.create(req(folder, pids, kind="video", caption="Caption cũ link-cu", **kw), "Nồi chiên đợt 1")
    rows = db.q("SELECT id FROM posts WHERE bulk_id=? ORDER BY run_at, id", (bid,))
    for i, r in enumerate(rows[:done]):
        db.x("UPDATE posts SET status='done', result=?, done_at=? WHERE id=?", (f"vid{900 + i}", int(time.time()), r["id"]))
    for i in range(ig_done):
        db.x("""INSERT INTO posts(created,run_at,page_id,platform,kind,payload,status,result,bulk_id)
                VALUES(?,?,?,?,?,?,?,?,?)""", (0, 0, pids[0], "ig", "reel", json.dumps({"text": "x"}), "done", f"igm{i}", bid))
    return bid, pids


def _job_done(jid):
    return _wait(lambda: db.q("SELECT status FROM caption_edits WHERE id=?", (jid,), one=True)["status"] != "running")


def _edits(fake):
    return [c for c in fake.calls if c[0] == "POST" and re.match(r"vid\d+$", c[1])]


def test_create_with_name_note_rename_and_reuse(client, fake):
    pids = mk_pages(2)
    folder = mk_videos(4)
    r = client.post("/api/bulkv/create", json={**req(folder, pids, caption="Hello {page}"), "name": "Đợt 1", "note": "Shopee aff T11"})
    bid = r.json["id"]
    it = client.get("/api/bulkv").json["items"][0]
    assert it["name"] == "Đợt 1" and it["note"] == "Shopee aff T11" and it["caption"] == "Hello {page}"
    assert client.post("/api/bulkv/action", json={"id": bid, "action": "rename", "name": "Nồi chiên", "note": "link mới"}).status_code == 200
    it = client.get("/api/bulkv?q=nồi").json["items"]
    assert len(it) == 1 and it[0]["name"] == "Nồi chiên" and it[0]["note"] == "link mới"
    assert client.get("/api/bulkv?q=khongco").json["items"] == []
    assert client.post("/api/bulkv/action", json={"id": bid, "action": "rename", "name": " "}).status_code == 400
    ru = client.get(f"/api/bulkv/reuse?id={bid}").json
    assert ru["folder"] == folder and ru["page_ids"] == pids and ru["kind"] == "reel"
    assert ru["settings"]["caption"] == "Hello {page}" and ru["settings"]["gap_min"] == 120


def test_preview_counts_and_samples(client, fake):
    bid, _ = _campaign(ig_done=1)
    db.x("UPDATE posts SET status='checking' WHERE id=(SELECT id FROM posts WHERE bulk_id=? AND status='scheduled' LIMIT 1)", (bid,))
    r = client.post("/api/recap/preview", json={"id": bid, "mode": "replace", "caption": "Mới {page} #{stt}", "suffix": False}).json
    assert r["counts"] == {"done": 4, "pending": 1, "ig": 1, "busy": 1}
    assert r["done"] == 4 and r["match_done"] == 4 and r["match_pending"] == 1
    assert any("Instagram" in w for w in r["warnings"]) and any("đang đăng" in w for w in r["warnings"])
    assert r["samples"][0]["new"].startswith("Mới Page 00")
    assert client.post("/api/recap/preview", json={"id": bid, "mode": "replace", "caption": ""}).status_code == 400
    assert client.post("/api/recap/preview", json={"id": bid, "mode": "find", "find": "a", "repl": "a"}).status_code == 400
    assert client.post("/api/recap/preview", json={"id": bid, "mode": "append", "append": "x", "done": False,
                                                   "pending": False}).status_code == 400


def test_replace_all_edits_published_and_pending_with_unique_suffix(client, fake):
    bid, _ = _campaign()
    r = client.post("/api/recap/start", json={"id": bid, "mode": "replace", "caption": "Giá sốc {page}\nLink ở bio", "suffix": True})
    jid = r.json["job"]
    assert _job_done(jid)
    j = client.get(f"/api/recap/jobs?id={bid}").json["items"][0]
    assert j["status"] == "done" and j["ok"] == 4 and j["fail"] == 0 and j["pending"] == 2 and j["total"] == 4
    calls = _edits(fake)
    assert len(calls) == 4 and all(set(c[2]) == {"description"} for c in calls)
    texts = [c[2]["description"] for c in calls]
    assert len(set(texts)) == 4  # hậu tố → mỗi bài 1 bản
    assert all(t.split("\n")[0].startswith("Giá sốc Page 00") for t in texts)
    # xen kẽ Page: 2 bài liên tiếp không cùng 1 Page
    owners = [db.q("SELECT page_id FROM posts WHERE result=?", (c[1],), one=True)["page_id"] for c in calls]
    assert owners[0] != owners[1]
    for p in db.q("SELECT status, payload FROM posts WHERE bulk_id=?", (bid,)):
        pl = json.loads(p["payload"])
        assert pl["text"].startswith("Giá sốc") and pl["text_orig"].startswith("Caption cũ") and pl["cap_edit"] == jid
    assert json.loads(db.q("SELECT settings FROM bulk_jobs WHERE id=?", (bid,), one=True)["settings"])["caption"].startswith("Giá sốc")
    assert client.get("/api/bulkv").json["items"][0]["last_edit"]["ok"] == 4


def test_find_replace_reads_live_caption_and_skips_non_matching(client, fake, monkeypatch):
    bid, _ = _campaign()
    live = {"vid900": "Mua ngay link-cu ✨🔥", "vid901": "Không có link 🌟", "vid902": "link-cu\nlink-cu 💯", "vid903": "abc"}
    orig = fake.route

    def route(method, path, d):
        if method == "GET" and path in live and d.get("fields") == "description":
            return {"description": live[path]}
        return orig(method, path, d)
    monkeypatch.setattr(fake, "route", route)
    jid = client.post("/api/recap/start", json={"id": bid, "mode": "find", "find": "link-cu", "repl": "link-moi"}).json["job"]
    assert _job_done(jid)
    sent = {c[1]: c[2]["description"] for c in _edits(fake)}
    assert sent == {"vid900": "Mua ngay link-moi ✨🔥", "vid902": "link-moi\nlink-moi 💯"}  # giữ nguyên hậu tố
    j = recaption.jobs(bid)[0]
    assert (j["ok"], j["skip"], j["fail"], j["pending"]) == (2, 2, 0, 2)
    for p in db.q("SELECT payload FROM posts WHERE bulk_id=? AND status='scheduled'", (bid,)):
        assert json.loads(p["payload"])["text"] == "Caption cũ link-moi"


def test_append_is_idempotent(client, fake):
    bid, _ = _campaign(done=2)
    body = {"id": bid, "mode": "append", "append": "🛒 Mua tại {page}", "done": False}
    jid = client.post("/api/recap/start", json=body).json["job"]
    assert _job_done(jid)
    jid2 = client.post("/api/recap/start", json=body).json["job"]
    assert _job_done(jid2)
    for p in db.q("SELECT payload FROM posts WHERE bulk_id=? AND status='scheduled'", (bid,)):
        t = json.loads(p["payload"])["text"]
        assert t.count("🛒 Mua tại") == 1 and t.startswith("Caption cũ link-cu\n🛒 Mua tại Page 00")
    assert not _edits(fake)  # không chọn bài đã đăng → không gọi Facebook


def test_token_error_fails_page_and_block_stops_then_resume(client, fake, monkeypatch):
    bid, pids = _campaign(n_videos=8, done=6)
    # Page 1 lỗi token → các bài của Page đó báo lỗi, không gọi lại Facebook cho Page đó nữa
    owner = {r["result"]: r["page_id"] for r in db.q("SELECT result, page_id FROM posts WHERE bulk_id=? AND status='done'", (bid,))}
    bad = [v for v, p in owner.items() if p == pids[1]]
    fake.fail[rf"POST ({'|'.join(bad)})$"] = 190
    jid = client.post("/api/recap/start", json={"id": bid, "mode": "replace", "caption": "Mới", "suffix": False,
                                                "pending": False}).json["job"]
    assert _job_done(jid)
    j = recaption.jobs(bid)[0]
    assert j["ok"] == 3 and j["fail"] == 3 and j["status"] == "done"
    assert len([c for c in _edits(fake) if c[1] in bad]) == 1
    assert "Token" in j["errors"][-1]["msg"]

    # Facebook chặn tạm 3 lần liên tiếp → tự dừng; chạy tiếp → chỉ sửa nốt bài còn lại
    fake.fail.clear()
    fake.calls.clear()
    fake.fail[r"POST vid\d+$"] = 368
    jid = client.post("/api/recap/start", json={"id": bid, "mode": "replace", "caption": "Mới 2", "suffix": False,
                                                "pending": False}).json["job"]
    assert _job_done(jid)
    j = recaption.jobs(bid)[0]
    assert j["status"] == "stopped" and "chặn" in j["msg"] and j["fail"] == 3 and len(_edits(fake)) == 3
    fake.fail.clear()
    fake.calls.clear()
    assert client.post("/api/recap/action", json={"job": jid, "action": "resume"}).status_code == 200
    assert _job_done(jid)
    j = recaption.jobs(bid)[0]
    assert j["status"] == "done" and j["ok"] == 6 and j["fail"] == 0 and len(_edits(fake)) == 6
    fake.calls.clear()
    client.post("/api/recap/action", json={"job": jid, "action": "resume"})
    assert _job_done(jid)
    assert not _edits(fake)  # đã sửa hết → chạy tiếp lần nữa không sửa lại


def test_recover_after_restart_and_single_runner(client, fake, monkeypatch):
    bid, _ = _campaign()
    db.x("INSERT INTO caption_edits(bulk_id, created, mode, params, status) VALUES(?,?,?,?,?)",
         (bid, 1, "replace", json.dumps({"mode": "replace", "caption": "x", "done": True}), "running"))
    assert recaption.recover() == 1
    assert recaption.jobs(bid)[0]["status"] == "stopped"
    monkeypatch.setitem(recaption._running, "id", 99)
    r = client.post("/api/recap/start", json={"id": bid, "mode": "replace", "caption": "Mới"})
    assert r.status_code == 400 and "Đang có" in r.json["error"]


def test_upgrade_v8_adds_note_and_caption_edits(client):
    c = db.conn()
    c.execute("DROP TABLE caption_edits")
    c.execute("UPDATE settings SET v='8' WHERE k='schema_version'")
    c.commit()
    c.close()
    db.migrate(True)
    assert db.get("schema_version") == str(db.LATEST) and db.LATEST >= 9
    assert db.q("SELECT COUNT(*) n FROM caption_edits", one=True)["n"] == 0


def test_graph_edit_uses_message_for_text_posts(fake):
    graph.edit_caption("p1_5", "EAATOK", "text", "abc")
    graph.edit_caption("vid1", "EAATOK", "reel", "xyz")
    assert fake.calls[-2][1:3] == ("p1_5", {"message": "abc"}) and fake.calls[-1][1:3] == ("vid1", {"description": "xyz"})
