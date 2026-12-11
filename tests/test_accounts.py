"""SuperPage 2.2 – gắn proxy cho TOKEN (tài khoản Facebook), chia đều proxy cho token."""
import json

import pytest

from core import accounts, db, graph, proxy


@pytest.fixture
def routes(fake, monkeypatch):
    """Ghi lại proxy được chọn cho từng lệnh gọi Facebook (bộ định tuyến thật, mạng giả)."""
    out = []
    orig = graph.S.request

    def rec(method, url, **kw):
        out.append((url.split("?")[0].rsplit("/", 1)[-1] if "graph" in url else url, proxy.for_request(url, kw)))
        return orig(method, url, **kw)
    monkeypatch.setattr(graph.S, "request", rec)
    return out


def _proxies(n, status="ok"):
    proxy.add("\n".join(f"10.0.0.{i}:80{i}0" for i in range(1, n + 1)))
    db.x("UPDATE proxies SET status=?", (status,))
    return {p["id"]: f"http://10.0.0.{p['id']}:80{p['id']}0" for p in proxy.all_proxies()}


def _import(client, tok="EAASHORTUSERTOKEN123456789"):
    db.put("app_id", "123")
    db.put("app_secret", "APPSECRET_abcdef123456")
    r = client.post("/api/pages/import", json={"tokens": tok})
    assert r.status_code == 200, r.json
    return r.json


def test_new_token_gets_proxy_before_first_facebook_call(client, routes):
    urls = _proxies(2)
    _import(client)
    # đổi token dài hạn, đọc tài khoản, đọc danh sách Page: TẤT CẢ đi qua proxy của token (không lộ IP thật)
    assert routes and all(r[1] == urls[1] for r in routes), routes
    a = client.get("/api/accounts").json["items"]
    assert len(a) == 1 and a[0]["name"] == "Đạt" and a[0]["uid"] == "u1" and a[0]["proxy_id"] == 1
    assert a[0]["pages_now"] == 2 and a[0]["status"] == "ok" and "EAALON" in a[0]["token_mask"]
    assert "token" not in a[0]
    pg = {p["id"]: p for p in db.pages()}
    assert pg["p1"]["proxy_id"] == pg["p2"]["proxy_id"] == 1 and pg["p1"]["proxy_src"] == "token"
    # Page token cũng đi proxy đó
    assert proxy.for_token(pg["p1"]["token"]) == urls[1]
    assert json.loads(db.get("user_tokens_json")) == ["EAALONGUSERTOKEN1234567890abcdef"]


def test_auto_off_and_no_proxy_uses_normal_network(client, routes):
    _proxies(1)
    client.post("/api/accounts/action", json={"action": "auto", "on": False})
    _import(client)
    assert all(r[1] is None for r in routes)
    assert client.get("/api/accounts").json["items"][0]["proxy_id"] == 0


def test_assign_spreads_proxies_evenly_over_tokens(client, fake):
    db.put("proxy_auto_token", "0")
    _proxies(2)
    ids = [accounts.begin_import(f"EAATOKEN{i}xxxxxxxxxxxxxxxxx") for i in range(5)]
    for i, a in enumerate(ids):
        db.x("INSERT INTO pages(id,name,token,enabled,account_id) VALUES(?,?,?,1,?)",
             (f"pg{i}", f"Page {i}", db.enc_token(f"EAAPAGE{i}yyyyyyyyyyyyyyy"), a))
    db.x("UPDATE pages SET proxy_id=2, proxy_src='manual' WHERE id='pg0'")   # Page có proxy riêng
    r = client.post("/api/accounts/action", json={"action": "assign", "ids": ids, "override": False}).json
    assert r["assigned"] == 5 and (r["min"], r["max"]) == (2, 3)
    acc = {a["id"]: a["proxy_id"] for a in client.get("/api/accounts").json["items"]}
    assert sorted(acc.values()) == [1, 1, 1, 2, 2]
    pg = {p["id"]: p for p in db.pages()}
    assert pg["pg0"]["proxy_id"] == 2 and pg["pg0"]["proxy_src"] == "manual"        # giữ proxy riêng
    assert all(pg[f"pg{i}"]["proxy_id"] == acc[ids[i]] for i in range(1, 5))
    # ghi đè: Page theo đúng proxy của token
    client.post("/api/accounts/action", json={"action": "assign", "ids": ids[:1], "mode": "fill", "override": True})
    assert db.q("SELECT proxy_id, proxy_src FROM pages WHERE id='pg0'", one=True) == {"proxy_id": acc[ids[0]],
                                                                                      "proxy_src": "token"}
    # bỏ proxy của token → Page theo token về mạng thường
    client.post("/api/accounts/action", json={"action": "unassign", "ids": ids[1:2]})
    assert db.q("SELECT proxy_id FROM pages WHERE id='pg1'", one=True)["proxy_id"] == 0
    # proxy bị xoá → token đang dùng proxy đó về "chưa có proxy"
    proxy.delete([1])
    assert all(a["proxy_id"] in (0, 2) for a in client.get("/api/accounts").json["items"])
    assert client.post("/api/accounts/action", json={"action": "assign", "ids": []}).status_code == 400


def test_only_alive_proxies_and_no_proxy_error(client, fake):
    db.put("proxy_auto_token", "0")
    _proxies(2)
    db.x("UPDATE proxies SET status='bad' WHERE id=1")
    a = accounts.begin_import("EAATOKENAAAAAAAAAAAAAAAAAAA")
    b = accounts.begin_import("EAATOKENBBBBBBBBBBBBBBBBBBB")
    accounts.assign([a, b], only_ok=True)
    assert {x["proxy_id"] for x in accounts.all_accounts()} == {2}
    db.x("UPDATE proxies SET status='bad'")
    with pytest.raises(accounts.AccountError):
        accounts.assign([a], only_ok=True)


def test_reimport_same_account_with_new_token_merges(client, fake):
    _proxies(2)
    _import(client, "EAAFIRSTTOKEN11111111111111")
    first = client.get("/api/accounts").json["items"]
    _import(client, "EAASECONDTOKEN2222222222222")   # cùng tài khoản u1 (Facebook trả cùng id)
    items = client.get("/api/accounts").json["items"]
    assert len(items) == 1 and items[0]["proxy_id"] == first[0]["proxy_id"]
    assert json.loads(db.get("user_tokens_json")) == ["EAALONGUSERTOKEN1234567890abcdef"]


def test_failed_token_shows_error_and_can_be_deleted(client, fake):
    fake.fail[r"GET me$"] = 190
    _import(client, "EAABADTOKEN333333333333333333")
    a = client.get("/api/accounts").json["items"][0]
    assert a["status"] == "error" and a["error"]
    fake.fail[r"GET me/accounts$"] = 190
    r = client.post("/api/accounts/action", json={"action": "delete", "ids": [a["id"]]}).json
    assert r["tokens"] == 1 and r["pages"] == 0 and r["unknown"]
    assert client.get("/api/accounts").json["items"] == []


def test_delete_token_purges_its_pages_and_all_their_posts(client, fake):
    import time
    _import(client)                                       # token u1 → p1, p2
    db.x("INSERT INTO pages(id,name,token,enabled,account_id) VALUES('p9','Khác','x',1,99)")  # Page của token khác
    sched = db.add_post("p1", "fb", "text", {"text": "chưa đăng"}, int(time.time()) + 3600)
    done = db.add_post("p1", "fb", "text", {"text": "đã đăng"}, int(time.time()) - 60)
    db.x("UPDATE posts SET status='done' WHERE id=?", (done,))
    acc = client.get("/api/accounts").json["items"][0]["id"]
    r = client.post("/api/accounts/action", json={"action": "delete", "ids": [acc]}).json
    assert r == {"ok": True, "tokens": 1, "pages": 2, "posts": 2, "unknown": []}
    assert [p["id"] for p in db.pages()] == ["p9"]
    # Pro: xoá sạch – không còn bài (kể cả lịch sử) của Page đã xoá
    assert not db.q("SELECT id FROM posts WHERE id IN (?,?)", (sched, done))
    assert json.loads(db.get("user_tokens_json")) == []


def test_delete_unsynced_old_token_asks_facebook_for_its_pages(client, fake):
    _import(client)
    db.x("UPDATE pages SET account_id=0")                 # như token nạp từ bản cũ, chưa đồng bộ
    db.x("INSERT INTO pages(id,name,token,enabled,account_id) VALUES('p7','Không thuộc token','x',1,0)")
    acc = client.get("/api/accounts").json["items"][0]["id"]
    r = client.post("/api/accounts/action", json={"action": "delete", "ids": [acc]}).json
    assert r["pages"] == 2 and sorted(p["id"] for p in db.pages()) == ["p7"]


def test_seed_old_saved_tokens_and_migrate(client):
    db.put("user_tokens_json", json.dumps(["EAAOLDTOKEN1aaaaaaaaaaaaaaaa", "EAAOLDTOKEN2bbbbbbbbbbbbbbbb"]))
    items = client.get("/api/accounts").json["items"]
    assert [a["name"] for a in items] == ["Token 1", "Token 2"] and all(a["status"] == "new" for a in items)
    assert len(client.get("/api/accounts").json["items"]) == 2   # không thêm trùng
    c = db.conn()
    c.execute("UPDATE settings SET v='10' WHERE k='schema_version'")
    c.commit()
    c.close()
    db.migrate(True)
    assert db.LATEST >= 11


def test_route_token_in_next_page_url_and_exchange(client):
    db.put("proxy_auto_token", "0")
    urls = _proxies(1)
    a = accounts.begin_import("EAAUSERTOKENZZZZZZZZZZZZZZZ")
    accounts.assign([a])
    nxt = "https://graph.facebook.com/v24.0/me/accounts?access_token=EAAUSERTOKENZZZZZZZZZZZZZZZ&after=xx"
    assert proxy.for_request(nxt, {}) == urls[1]                                   # link trang sau
    assert proxy.for_request("u", {"params": {"fb_exchange_token": "EAAUSERTOKENZZZZZZZZZZZZZZZ",
                                              "client_secret": "s"}}) == urls[1]   # đổi token dài hạn
    assert proxy.for_request("u", {"params": {"access_token": "123|secret",
                                              "input_token": "EAAUSERTOKENZZZZZZZZZZZZZZZ"}}) == urls[1]
    assert proxy.for_request("u", {"params": {"access_token": "EAAOTHER"}}) is None
