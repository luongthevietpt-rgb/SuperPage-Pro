"""GĐ4: phân loại lỗi Graph API, không đăng trùng, token hết hạn, Page bị chặn, giới hạn Instagram."""
import time

import pytest
import requests

from core import db, engine, graph
from test_regression import _wait


def add(client, pid="p1", plats=("fb",), kind="text", files=()):
    client.post("/api/post", json={"page_ids": [pid], "platforms": list(plats), "kind": kind, "text": "x",
                                   "files": list(files), "gap": 0})
    return db.q("SELECT * FROM posts ORDER BY id DESC", one=True)


def run(row):
    return engine.run_post(db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True))


@pytest.mark.parametrize("code,sub,kind", [
    (190, None, "token"), (190, 463, "token"), (102, None, "token"), (100, 460, "token"), (368, None, "spam"),
    (4, None, "rate"), (17, None, "rate"), (32, None, "rate"), (613, None, "rate"), (80001, None, "rate"),
    (10, None, "permission"), (200, None, "permission"), (1, None, "transient"), (2, None, "transient"), (100, None, "other")])
def test_classify(code, sub, kind):
    assert graph.classify(code, sub) == kind


def test_post_not_resent_on_read_timeout(pages, client, fake):
    fake.fail[r"POST p1/feed"] = requests.ReadTimeout("Read timed out")
    row = add(client)
    assert not run(row)
    assert len(fake.posts(r"p1/feed$")) == 1, "POST bị gửi lại → nguy cơ đăng trùng"
    r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
    assert r["status"] == "failed" and "CÓ THỂ đã lên" in r["error"]


def test_post_retried_when_never_sent(pages, client, fake):
    calls = {"n": 0}
    orig = fake.request

    def flaky(method, url, **kw):
        if method == "POST" and url.endswith("p1/feed") and calls["n"] == 0:
            calls["n"] += 1
            raise requests.ConnectionError("Failed to establish a new connection: NewConnectionError")
        return orig(method, url, **kw)
    graph.S.request = flaky
    row = add(client)
    assert run(row)
    assert db.q("SELECT status FROM posts WHERE id=?", (row["id"],), one=True)["status"] == "done"


def test_get_retried_on_network_error(pages, fake):
    calls = {"n": 0}
    orig = fake.request

    def flaky(method, url, **kw):
        if method == "GET" and calls["n"] < 2:
            calls["n"] += 1
            raise requests.ReadTimeout("timeout")
        return orig(method, url, **kw)
    graph.S.request = flaky
    assert graph.page_basic("p1", "T")["followers_count"] == 1300


def test_post_rate_limit_retried(pages, client, fake):
    n = {"c": 0}
    orig = fake.request

    def rl(method, url, **kw):
        if method == "POST" and url.endswith("p1/feed") and n["c"] == 0:
            n["c"] += 1
            from conftest import Resp
            return Resp({"error": {"code": 4, "message": "Application request limit reached"}}, 400)
        return orig(method, url, **kw)
    graph.S.request = rl
    assert run(add(client))


def test_post_transient_code_not_retried(pages, client, fake):
    fake.fail[r"POST p1/feed"] = 2
    row = add(client)
    assert not run(row)
    assert len(fake.posts(r"p1/feed$")) == 1


def test_token_expired_pauses_page_and_keeps_posts(pages, client, fake):
    db.put("tg_token", "1:x")
    db.put("tg_chat_ids", "42")
    import core.telegram as tg
    tg.start() if not engine._notify else None
    fake.fail[r"POST p1/feed"] = (190, 463)
    row = add(client)
    row2 = add(client)
    assert not run(row)
    p = db.page("p1")
    assert p["status"] == "token_error" and "190" in p["status_msg"]
    r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
    assert r["status"] == "scheduled", "bài phải được giữ lại chờ token, không mất"
    # bộ lập lịch không chạy bài của Page token lỗi
    n = len(fake.calls)
    engine._tick()
    time.sleep(0)
    assert not [c for c in fake.calls[n:] if c[1] == "p1/feed"]
    assert db.q("SELECT status FROM posts WHERE id=?", (row2["id"],), one=True)["status"] == "scheduled"
    # báo Telegram đúng 1 lần dù lỗi nhiều lần
    assert not run(db.q("SELECT * FROM posts WHERE id=?", (row2["id"],), one=True)) or True
    tok_msgs = [k for m, k in fake.tg if "Token Page" in k.get("text", "")]
    assert len(tok_msgs) == 1
    # nạp lại token → Page hoạt động lại, bài tự đăng
    del fake.fail[r"POST p1/feed"]
    client.post("/api/pages/refresh")
    assert db.page("p1")["status"] == "ok"
    engine._tick()
    assert _wait(lambda: db.q("SELECT COUNT(*) n FROM posts WHERE status='done'", one=True)["n"] == 2)


def test_spam_block_pauses_page_6h(pages, client, fake):
    fake.fail[r"POST p1/feed"] = 368
    row = add(client)
    assert not run(row)
    p = db.page("p1")
    assert p["status"] == "blocked" and p["paused_until"] > time.time() + 5 * 3600
    r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
    assert r["status"] == "scheduled" and r["run_at"] > time.time() + 5 * 3600
    assert "p1" not in [x["id"] for x in engine.usable_pages()]


def test_success_restores_page_status(pages, client):
    db.set_page_status("p1", "blocked", "x", 0)
    assert run(add(client))
    assert db.page("p1")["status"] == "ok"


def test_missing_token_is_token_error(pages, client):
    db.x("UPDATE pages SET token='enc:v1:kf:AAAA' WHERE id='p1'")  # không giải mã được
    assert not run(add(client))
    assert db.page("p1")["status"] == "token_error"


def test_check_tokens_expiry_and_invalid(pages, client, fake, monkeypatch):
    soon = int(time.time()) + 3 * 86400
    monkeypatch.setattr(graph, "inspect_token", lambda t: (
        {"is_valid": True, "expires_at": 0, "data_access_expires_at": soon} if "ONE" in t else
        {"is_valid": False, "error": {"code": 190, "subcode": 460, "message": "Password changed"}}))
    r = client.post("/api/pages/check_tokens").json
    assert r["bad"] == 1 and r["soon"] == 1
    assert db.page("p1")["token_expires"] == soon and db.page("p2")["status"] == "token_error"
    st = client.get("/api/state").json
    assert {p["id"]: p["status"] for p in st["pages"]} == {"p1": "ok", "p2": "token_error"}


def test_check_tokens_needs_app_secret(client):
    db.put("app_secret", "")
    assert client.post("/api/pages/check_tokens").status_code == 400


def test_ig_quota_reached(pages, client, fake, files):
    img, _ = files
    orig = fake.route

    def route(method, path, d):
        if path.endswith("content_publishing_limit"):
            return {"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]}
        return orig(method, path, d)
    fake.route = route
    row = add(client, plats=("ig",), kind="photo", files=[img])
    assert not run(row)
    assert "giới hạn" in db.q("SELECT error FROM posts WHERE id=?", (row["id"],), one=True)["error"]
    assert not fake.posts(r"media_publish$")


def test_upgrade_v2_to_v3_keeps_data(pages):
    db.x("UPDATE settings SET v='2' WHERE k='schema_version'")
    db.init()  # cột đã có → không lỗi, không mất dữ liệu
    assert int(db.get("schema_version")) == db.LATEST and len(db.pages()) == 2


def test_import_falls_back_when_app_secret_wrong(client, fake):
    db.put("app_id", "1044533472016516")  # nhầm ID doanh nghiệp
    db.put("app_secret", "sai")
    fake.fail[r"GET oauth/access_token"] = 101
    r = client.post("/api/pages/import", json={"tokens": "EAASYSTEMUSERTOKEN123456789"})
    assert r.status_code == 200 and r.json["added"] == 2
    assert any("Không đổi được" in m for m in r.json["msgs"])
    assert db.page("p1")["token"] == "EAAPAGETOKENONE1234567890"
