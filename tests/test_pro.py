"""SuperPage Pro 3.0 – xoá sạch dữ liệu, hồ sơ Page, AI tạo ảnh hàng loạt, realtime 5 phút, đăng an toàn, cập nhật."""
import hashlib
import json
import os
import time

import pytest

from core import db, graph, imagegen, imgprep, profile, purge, realtime, safety, updater


def _wait(fn, t=8.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05) if False else __import__("threading").Event().wait(0.05)
    return False


def _png(path, w=800, h=600):
    from PIL import Image
    Image.new("RGB", (w, h), (20, 120, 255)).save(path)
    return path


# ---------------- 🧹 xoá sạch ----------------
def _fill_page(pid):
    now = int(time.time())
    db.add_post(pid, "fb", "text", {"text": "x"}, now + 3600)
    done = db.add_post(pid, "fb", "text", {"text": "y"}, now - 60)
    db.x("UPDATE posts SET status='done' WHERE id=?", (done,))
    db.x("INSERT INTO reel_jobs(job_key, post_id, page_id, state) VALUES(?,?,?, 'PUBLISHED')", (f"k{pid}", done, pid))
    jid = db.q("SELECT id FROM reel_jobs WHERE page_id=?", (pid,), one=True)["id"]
    db.x("INSERT INTO reel_events(job_id, at, state, msg) VALUES(?,?,?,?)", (jid, now, "PUBLISHED", "ok"))
    db.x("INSERT INTO stats_daily(page_id, day, metric, value) VALUES(?,?,?,?)", (pid, "2026-12-01", "views", 5))
    db.x("INSERT INTO stats_posts(id, page_id, day) VALUES(?,?,?)", (f"{pid}_1", pid, "2026-12-01"))
    db.x("INSERT INTO rt_slots(page_id, slot, views) VALUES(?,?,?)", (pid, now - now % 300, 9))
    db.x("INSERT INTO rules(page_id, keywords, reply) VALUES(?,?,?)", (pid, "giá", "ib"))
    db.x("INSERT INTO campaigns(name, page_ids) VALUES(?,?)", ("c", json.dumps([pid, "khac"])))


def test_purge_page_leaves_no_trace(pages, client):
    _fill_page("p1")
    r = client.post("/api/data/purge", json={"what": "pages", "ids": ["p1"]}).json
    assert r["ok"] and r["pages"] == 1 and r["posts"] == 2 and r["reels"] == 1
    for t in ("posts", "reel_jobs", "stats_daily", "stats_posts", "rt_slots", "rules"):
        assert not db.q(f"SELECT 1 FROM {t} WHERE page_id='p1'"), t
    assert not db.q("SELECT 1 FROM reel_events")
    assert json.loads(db.q("SELECT page_ids FROM campaigns", one=True)["page_ids"]) == ["khac"]
    assert db.page("p1") is None and db.page("p2")
    # token Page đã bị ghi đè trong file DB (secure_delete + VACUUM)
    with open(db.DB_PATH, "rb") as f:
        assert b"EAAPAGETOKENONE" not in f.read()


def test_purge_token_removes_token_pages_and_saved_list(pages, client):
    acc = client.get("/api/accounts").json["items"][0]["id"]
    r = client.post("/api/data/purge", json={"what": "tokens", "ids": [acc], "with_pages": True}).json
    assert r["tokens"] == 1 and r["pages"] == 2
    assert not db.pages() and not db.q("SELECT 1 FROM accounts")
    assert json.loads(db.get("user_tokens_json") or "[]") == []


def test_purge_token_keep_pages(pages, client):
    acc = client.get("/api/accounts").json["items"][0]["id"]
    r = client.post("/api/data/purge", json={"what": "tokens", "ids": [acc], "with_pages": False}).json
    assert r["tokens"] == 1 and r["pages"] == 0 and len(db.pages()) == 2
    assert all(p["account_id"] == 0 for p in db.pages())


def test_purge_app_removes_app_tokens_pages_and_settings(pages, client):
    acc = client.get("/api/accounts").json["items"][0]["id"]
    db.x("UPDATE accounts SET app_id='123' WHERE id=?", (acc,))
    db.x("UPDATE pages SET app_id='123'")
    db.x("INSERT INTO dg_apps(id, name, status) VALUES('123','App A','dead')")
    ov = client.get("/api/data/overview").json
    app = [a for a in ov["apps"] if a["id"] == "123"][0]
    assert app["n_tokens"] == 1 and app["n_pages"] == 2 and app["in_settings"]
    r = client.post("/api/data/purge", json={"what": "apps", "ids": ["123"], "wipe_backups": True}).json
    assert r["apps"] == 1 and r["tokens"] == 1 and r["pages"] == 2 and r["settings"]
    assert not db.q("SELECT 1 FROM dg_apps") and not db.pages() and db.get("app_id") == "" and db.get("app_secret") == ""


def test_purge_wipes_backups(pages):
    db.backup("thu")
    assert os.listdir(db.BACKUPS)
    purge.purge_pages(["p1"])
    assert purge.finalize(True) >= 1 and not os.listdir(db.BACKUPS)


def test_old_delete_endpoint_now_purges(pages, client):
    _fill_page("p2")
    client.post("/api/pages/delete", json={"ids": ["p2"]})
    assert not db.q("SELECT 1 FROM posts WHERE page_id='p2'")


# ---------------- 🖼 chuẩn hoá ảnh ----------------
def test_imgprep_exact_sizes(tmp_path):
    src = _png(str(tmp_path / "a.png"), 1200, 500)
    for kind, (w, h) in (("avatar", (720, 720)), ("cover", (1640, 624)), ("post45", (1080, 1350))):
        out = imgprep.prepare(src, kind)
        i = imgprep.info(out)
        assert (i["w"], i["h"]) == (w, h) and i["format"] == "JPEG"
    _, warns = imgprep.check(_png(str(tmp_path / "s.png"), 100, 100), "avatar")
    assert warns and "nhỏ" in warns[0]


# ---------------- 🖼 hồ sơ Page ----------------
def test_profile_plan_template_and_limits(pages, client):
    r = client.post("/api/profile/plan", json={"page_ids": ["p1", "p2"], "fields": {
        "about": {"on": True, "mode": "template", "text": "{page} – {Chuyên|Chuyên gia} {keyword} " + "x" * 200,
                  "keyword": "điện thoại"},
        "description": {"on": True, "mode": "template", "text": "Fanpage {page} lĩnh vực {category}"}}}).json
    assert r["n"] == 2
    a = r["rows"][0]["items"]["about"]["value"]
    assert a.startswith("Tiến Đạt Mobile – Chuyên") and len(a) <= 101
    assert r["rows"][0]["items"]["description"]["value"] == "Fanpage Tiến Đạt Mobile lĩnh vực Shop"


def test_profile_run_updates_and_verifies(pages, client, fake, tmp_path, monkeypatch):
    img = _png(os.path.join(db.UPLOADS, "av.png"))
    state = {"about": "", "pic": "https://x/old.jpg"}

    def read(pid, tok):
        return {"name": "x", "about": state["about"], "description": "", "picture": state["pic"], "cover": "", "cover_id": ""}

    def set_about(pid, tok, about="", description=""):
        state["about"] = about or state["about"]
        return {"success": True}

    def set_avatar(pid, tok, path):
        assert imgprep.info(path)["w"] == 720
        state["pic"] = f"https://x/{pid}_new.jpg"
        return {"success": True}
    monkeypatch.setattr(graph, "read_profile", read)
    monkeypatch.setattr(graph, "set_about", set_about)
    monkeypatch.setattr(graph, "set_avatar", set_avatar)
    r = client.post("/api/profile/start", json={"page_ids": ["p1"], "delay_min": 3, "delay_max": 3, "fields": {
        "avatar": {"on": True, "source": "files", "files": [img]},
        "about": {"on": True, "mode": "template", "text": "Shop {page}"}}}).json
    assert r["ok"]
    assert _wait(lambda: not profile.running() and db.q("SELECT status FROM profile_jobs", one=True)["status"] == "done")
    items = {i["field"]: i for i in client.get(f"/api/profile/items?job={r['job']}").json["items"]}
    assert items["avatar"]["state"] == "ok" and items["avatar"]["verified"] == 1
    assert items["about"]["state"] == "ok" and items["about"]["verified"] == 1 and state["about"] == "Shop Tiến Đạt Mobile"
    # chống spam: đổi ảnh đại diện lần 2 trong 24h → bỏ qua (trừ khi bật force)
    p = client.post("/api/profile/plan", json={"page_ids": ["p1"], "fields": {
        "avatar": {"on": True, "source": "files", "files": [img]}}}).json
    assert "24 giờ" in p["rows"][0]["items"]["avatar"]["skip"]


def test_profile_token_error_stops_page(pages, client, fake, monkeypatch):
    def bad(*a, **k):
        raise graph.GraphError("[190] token hết hạn", 190, None, "token")
    monkeypatch.setattr(graph, "read_profile", bad)
    r = client.post("/api/profile/start", json={"page_ids": ["p1"], "fields": {
        "about": {"on": True, "mode": "template", "text": "abc"}}}).json
    assert _wait(lambda: not profile.running() and db.q("SELECT status FROM profile_jobs WHERE id=?", (r["job"],),
                                                        one=True)["status"] in ("done", "stopped"))
    assert db.q("SELECT state FROM profile_items", one=True)["state"] == "fail"


# ---------------- 🎨 AI tạo ảnh hàng loạt ----------------
def test_ai_batch_per_page_unique_prompts_and_sizes(pages, client, fake):
    db.put("gemini_key", "AIzaFAKEKEYFORTEST")
    r = client.post("/api/aiimg/create", json={"keyword": "cà phê sạch", "kind": "cover", "style": "photo",
                                               "page_ids": ["p1", "p2"], "per_page": 2, "use_page": True}).json
    assert r["ok"]
    assert _wait(lambda: not imagegen.running() and db.q("SELECT status FROM ai_batches", one=True)["status"] == "done")
    its = client.get(f"/api/aiimg/items?id={r['id']}").json["items"]
    assert len(its) == 4 and all(i["state"] == "ok" for i in its)
    assert len({i["prompt"] for i in its}) == 4                       # mỗi ảnh 1 biến thể khác nhau
    assert all(a == "21:9" for _, a in fake.ai_prompts)               # tạo đúng tỉ lệ ảnh bìa
    assert imgprep.info(its[0]["path"])["w"] == 1640
    # bỏ chọn 1 ảnh, áp dụng lô làm ảnh bìa: mỗi Page dùng ảnh của chính nó
    client.post("/api/aiimg/action", json={"action": "pick", "item": its[0]["id"], "on": False})
    pl = client.post("/api/profile/plan", json={"page_ids": ["p1", "p2"], "fields": {
        "cover": {"on": True, "source": "batch", "batch_id": r["id"]}}}).json
    got = {x["page_id"]: x["items"]["cover"]["value"] for x in pl["rows"]}
    assert got["p1"] == its[1]["path"] and got["p2"] == its[2]["path"]


def test_ai_batch_requires_key(pages, client):
    r = client.post("/api/aiimg/create", json={"keyword": "x", "page_ids": ["p1"]})
    assert r.status_code == 400 and "Gemini" in r.json["error"]


# ---------------- ⚡ realtime 5 phút ----------------
def test_realtime_deltas(pages, monkeypatch):
    data = {"fol": 1000, "posts": [{"id": "p1_1", "created_time": "2026-01-01T00:00:00+0000", "views": 100, "r": 5}]}

    def fake_call(method, path, token=None, params=None, **kw):
        return {"followers_count": data["fol"], "posts": {"data": [
            {"id": p["id"], "created_time": p["created_time"], "shares": {"count": 1},
             "reactions": {"summary": {"total_count": p["r"]}}, "comments": {"summary": {"total_count": 0}},
             "insights": {"data": [{"values": [{"value": p["views"]}]}]}} for p in data["posts"]]}}
    monkeypatch.setattr(graph, "call", fake_call)
    pg = db.page("p1")
    t0 = int(time.time()) - 600
    assert realtime.collect_page(pg, t0)                                  # lần đầu: chỉ lấy mốc
    assert not db.q("SELECT 1 FROM rt_slots")
    data["fol"] = 1010
    data["posts"][0].update(views=160, r=9)
    data["posts"].append({"id": "p1_2", "created_time": time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(t0 + 200)),
                          "views": 30, "r": 2})
    assert realtime.collect_page(pg, t0 + 300)
    s = db.q("SELECT * FROM rt_slots", one=True)
    assert s["views"] == 60 + 30 and s["reactions"] == 4 + 2 and s["fdelta"] == 10 and s["new_posts"] == 1
    rep = realtime.report("all", 6)
    assert rep["today"]["views"] == 90 and rep["k60"]["fdelta"] == 10 and rep["top"][0]["id"] == "p1"


def test_realtime_due_every_5_min():
    db.put("rt_auto", "1")
    db.put("rt_every_min", "1")                                          # tối thiểu 5 phút
    db.put("rt_last", int(time.time()) - 200)
    assert not realtime.due()
    db.put("rt_last", int(time.time()) - 301)
    assert realtime.due()


# ---------------- 🛡 đăng an toàn ----------------
def _row(pid="p1", kind="text", text="hi", at=None):
    i = db.add_post(pid, "fb", kind, {"text": text}, at or int(time.time()))
    return db.q("SELECT * FROM posts WHERE id=?", (i,), one=True)


def _started(pid, ago, kind="text"):
    i = db.add_post(pid, "fb", kind, {"text": "a"}, int(time.time()) - ago)
    db.x("UPDATE posts SET status='done', started_at=?, done_at=? WHERE id=?",
         (int(time.time()) - ago, int(time.time()) - ago, i))


def test_safety_off_allows(pages):
    db.put("safe_mode", "0")
    _started("p1", 10)
    assert safety.gate(_row())[0]


def test_safety_page_gap_and_jitter(pages):
    db.put("safe_mode", "1")
    db.put("safe_quiet", "")
    _started("p1", 60)
    ok, until, why = safety.gate(_row())
    assert not ok and "30 phút" in why and until >= int(time.time()) - 60 + 1800


def test_safety_daily_cap_and_warmup(pages):
    db.put("safe_mode", "1")
    db.put("safe_quiet", "")
    db.put("safe_page_gap_min", "0")
    db.put("safe_max_day", "4")
    db.x("UPDATE pages SET added_at=?", (int(time.time()) - 86400,))   # Page mới thêm hôm qua → giới hạn còn 2
    _started("p1", 100)
    _started("p1", 200)
    ok, until, why = safety.gate(_row())
    assert not ok and "2 bài" in why and "làm nóng" in why and until > int(time.time()) + 3600


def test_safety_quiet_hours(pages, monkeypatch):
    db.put("safe_mode", "1")
    db.put("safe_quiet", "00:00-23:59")
    ok, until, why = safety.gate(_row())
    assert not ok and "Giờ nghỉ" in why


def test_safety_same_account_spacing_and_engine_defers(pages, client, fake):
    db.put("safe_mode", "1")
    db.put("safe_quiet", "")
    db.put("safe_page_gap_min", "0")
    db.put("safe_account_gap_sec", "120")
    a, b = _row("p1"), _row("p2")
    from core import engine
    engine._tick()
    st = {r["id"]: r for r in db.q("SELECT id, status, run_at, error FROM posts")}
    started = [i for i in (a["id"], b["id"]) if st[i]["status"] != "scheduled"]
    waiting = [i for i in (a["id"], b["id"]) if st[i]["status"] == "scheduled"]
    assert len(started) == 1 and len(waiting) == 1
    assert "🛡" in st[waiting[0]]["error"] and st[waiting[0]]["run_at"] >= int(time.time()) + 100
    assert db.q("SELECT 1 FROM safety_log")


def test_safety_settings_api_validation_and_preset(client):
    assert client.post("/api/safety/settings", json={"safe_quiet": "25h"}).status_code == 400
    assert client.post("/api/safety/settings", json={"preset": "can_than"}).json["ok"]
    assert db.get("safe_page_gap_min") == "60" and db.get("safe_max_day") == "5"


# ---------------- ⬆️ cập nhật ----------------
def test_version_compare():
    assert updater.newer("v3.0.1", "3.0.0") and updater.newer("3.1", "3.0.9") and not updater.newer("v3.0.0", "3.0.0")


class _R:
    def __init__(self, j=None, text="", status=200, content=b"", url=""):
        self._j, self.text, self.status_code, self._c, self.url = j, text, status, content, url

    def json(self):
        return self._j

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        yield self._c

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_update_check_download_verifies_sha(monkeypatch):
    blob = b"MZ" + b"x" * 500
    good = hashlib.sha256(blob).hexdigest()
    rel = {"tag_name": "v9.9.9", "html_url": "https://github.com/a/b/releases/v9.9.9", "body": "Ghi chú",
           "assets": [{"name": "SuperPagePro_Setup_9.9.9.exe", "size": len(blob),
                       "browser_download_url": "https://github.com/a/b/releases/download/v9.9.9/SuperPagePro_Setup_9.9.9.exe"},
                      {"name": "SHA256SUMS.txt", "size": 10,
                       "browser_download_url": "https://github.com/a/b/releases/download/v9.9.9/SHA256SUMS.txt"}]}
    sums = {"v": f"{good}  SuperPagePro_Setup_9.9.9.exe"}

    def get(url, **kw):
        if "api.github.com" in url:
            return _R(rel)
        if url.endswith("SHA256SUMS.txt"):
            return _R(text=sums["v"])
        return _R(content=blob, url=url)
    monkeypatch.setattr(updater.requests, "get", get)
    st = updater.check()
    assert st["available"] and st["latest"]["sha256"] == good
    updater.download()
    assert _wait(lambda: updater._prog["state"] in ("ready", "error"))
    assert updater._prog["state"] == "ready" and os.path.isfile(updater._prog["path"])
    # SHA sai → từ chối
    sums["v"] = f"{'0' * 64}  SuperPagePro_Setup_9.9.9.exe"
    updater.check()
    updater.download()
    assert _wait(lambda: updater._prog["state"] in ("ready", "error") and not updater._lock.locked())
    assert updater._prog["state"] == "error" and "SHA-256" in updater._prog["error"]


def test_update_refuses_without_checksum(monkeypatch):
    db.put("update_latest", json.dumps({"version": "9.9.9", "url": "https://github.com/x.exe", "sha256": "", "file": "x.exe"}))
    with pytest.raises(ValueError, match="SHA256SUMS"):
        updater.download()
