"""SuperPage 2.3 – 🩺 Báo lỗi Fanpage: chỉ đúng App / token tài khoản / BM / Page nào die."""
import os

import pytest

from core import db, diag, graph

USER = "EAALONGUSERTOKEN1234567890abcdef"
P1, P2 = "EAAPAGETOKENONE1234567890", "EAAPAGETOKENTWO1234567890"


class Rules:
    """Ép phản hồi Facebook theo (đường dẫn, token)."""

    def __init__(self, fake):
        self.fake, self.err, self.extra = fake, {}, {}
        orig_req, orig_route = fake.request, fake.route

        def route(method, path, d):
            if path in self.extra:
                v = self.extra[path]
                return v(d) if callable(v) else v
            if path == "debug_token":
                return {"data": {"is_valid": True, "app_id": "777", "application": "App Đăng Bài",
                                 "expires_at": 0, "scopes": ["pages_show_list", "pages_manage_posts",
                                                             "pages_read_engagement", "business_management"]}}
            return orig_route(method, path, d)
        fake.route = route

        def request(method, url, params=None, data=None, **kw):
            d = dict(params or {})
            d.update(data if isinstance(data, dict) else {})
            path = url.split("?")[0].rsplit("/v", 1)[-1].split("/", 1)[-1] if "graph" in url else url
            tok = d.get("access_token")
            for (p, t), e in self.err.items():
                if (p is None or p == path) and (t is None or t == tok):
                    from tests.conftest import Resp
                    fake.calls.append((method, path, d, tok, {}))
                    return Resp({"error": e}, 400)
            return orig_req(method, url, params=params, data=data, **kw)
        fake.request = request
        import core.graph as g
        g.S.request = request

    def fail(self, path, tok, code=190, sub=None, msg="Lỗi"):
        e = {"code": code, "message": msg}
        if sub:
            e["error_subcode"] = sub
        self.err[(path, tok)] = e


@pytest.fixture
def fb(fake, pages, monkeypatch):
    r = Rules(fake)
    monkeypatch.setattr(graph.S, "request", fake.request)
    return r


def _run():
    sent = []
    diag.run("test", notify=sent.append)
    return sent


def test_all_alive(fb, client):
    sent = _run()
    r = client.get("/api/diag").json
    s = r["summary"]
    assert (s["apps_dead"], s["tokens_dead"], s["bms_dead"], s["pages_dead"]) == (0, 0, 0, 0)
    assert s["pages"] == 2 and s["last"] > 0 and not sent
    a = r["accounts"][0]
    assert a["dg_status"] == "ok" and a["app_id"] == "777" and a["app_name"] == "App Đăng Bài" and "2 Page" in a["dg_reason"]
    assert r["apps"][0]["id"] == "777" and r["apps"][0]["status"] == "ok" and r["apps"][0]["n_pages"] == 2
    assert r["pages"] == [] and r["checked_pages"] == 2
    assert USER not in str(r) and P1 not in str(r)


def test_checkpoint_token_names_exact_account(fb, client):
    for t in (USER, P1, P2):
        fb.fail(None, t, 190, 459, "Error validating access token: The user is enrolled in a blocking, logged-in checkpoint")
    sent = _run()
    r = client.get("/api/diag").json
    a = r["accounts"][0]
    assert a["dg_status"] == "dead" and "CHECKPOINT" in a["dg_reason"] and a["dg_code"] == "190/459"
    assert a["n_dead"] == 2
    assert {p["dg_cause"] for p in r["pages"]} == {"token"} and all("Đạt" in p["dg_reason"] for p in r["pages"])
    assert r["summary"]["tokens_dead"] == 1 and r["summary"]["pages_dead"] == 2
    assert len(sent) == 1 and "🔑 Token DIE: Đạt" in sent[0] and "CHECKPOINT" in sent[0] and "2 Page" in sent[0]
    # lần sau vẫn die → không báo lại
    assert _run() == []
    # sống lại → báo sống lại
    fb.err.clear()
    sent = _run()
    assert len(sent) == 1 and "Sống lại" in sent[0]


def test_password_changed_and_page_ok_still_warns(fb, client):
    fb.fail("debug_token", USER, 190, 460, "Session invalidated because the user changed their password")
    _run()
    r = client.get("/api/diag").json
    assert r["accounts"][0]["dg_status"] == "dead" and "MẬT KHẨU" in r["accounts"][0]["dg_reason"]
    # token Page vẫn chạy → Page chỉ cảnh báo, nguyên nhân = token tài khoản
    assert {p["dg_status"] for p in r["pages"]} == {"warn"} and {p["dg_cause"] for p in r["pages"]} == {"token"}
    assert r["summary"]["pages_dead"] == 0


def test_app_deleted(fb, client):
    _run()  # lượt đầu: biết token thuộc App 777
    for t in (USER, P1, P2):
        fb.fail(None, t, 190, None, "Error validating application. Application has been deleted.")
    sent = _run()
    r = client.get("/api/diag").json
    app = r["apps"][0]
    assert app["id"] == "777" and app["status"] == "dead" and app["name"] == "App Đăng Bài"
    assert r["accounts"][0]["dg_status"] == "dead"
    assert {p["dg_cause"] for p in r["pages"]} == {"app"} and all("App Đăng Bài" in p["dg_reason"] for p in r["pages"])
    assert "🧩 App DIE: App Đăng Bài (ID 777)" in sent[0] and "2 Page" in sent[0]


def test_bm_disabled(fb, client):
    fb.extra["p1"] = {"id": "p1", "name": "Tiến Đạt Mobile", "is_published": True, "business": {"id": "b9", "name": "BM Shop"}}
    fb.extra["p2"] = {"id": "p2", "name": "Phụ kiện ĐT", "is_published": True}
    fb.extra["b9"] = {"id": "b9", "name": "BM Shop", "is_disabled_for_integrity_reasons": True}
    sent = _run()
    r = client.get("/api/diag").json
    bm = r["bms"][0]
    assert bm["id"] == "b9" and bm["status"] == "dead" and bm["n_pages"] == 1
    p = {x["id"]: x for x in r["pages"]}
    assert list(p) == ["p1"] and p["p1"]["dg_cause"] == "bm" and "BM Shop" in p["p1"]["dg_reason"]
    assert "🏢 BM DIE: BM Shop (ID b9)" in sent[0]


def test_page_own_error_and_unpublished(fb, client):
    fb.fail("p1", P1, 190, 492, "The session is invalid because the user is not an admin of the page")
    fb.extra["p2"] = {"id": "p2", "name": "Phụ kiện ĐT", "is_published": False}
    sent = _run()
    r = client.get("/api/diag").json
    p = {x["id"]: x for x in r["pages"]}
    assert p["p1"]["dg_status"] == "dead" and p["p1"]["dg_cause"] == "page" and "quản trị" in p["p1"]["dg_reason"]
    assert "quyền quản trị" in p["p1"]["dg_fix"]
    assert p["p2"]["dg_status"] == "warn" and "ẨN" in p["p2"]["dg_reason"]
    assert r["accounts"][0]["dg_status"] == "ok"
    assert "📄 1 Page lỗi riêng: Tiến Đạt Mobile" in sent[0]


def test_network_error_is_unknown_not_dead(fb, client, fake):
    import requests
    fb.err.clear()
    orig = fake.request

    def boom(method, url, **kw):
        raise requests.ConnectionError("proxy chết")
    graph.S.request = boom
    sent = _run()
    graph.S.request = orig
    r = client.get("/api/diag").json
    assert r["summary"]["tokens_dead"] == 0 and r["summary"]["pages_dead"] == 0 and not sent
    assert r["accounts"][0]["dg_status"] == "unknown"


def test_api_run_settings_export_and_state_badge(fb, client):
    assert client.post("/api/diag/run", json={}).json["running"]
    import time
    for _ in range(50):
        if not diag.progress()["running"] and db.get("diag_done"):
            break
        time.sleep(0.05)
    client.post("/api/diag/settings", json={"auto": False, "every_h": 6})
    assert db.get("diag_auto") == "0" and db.get("diag_every_h") == "6" and not diag.due()
    assert client.get("/api/state").json["diag"]["pages"] == 2
    p = client.post("/api/diag/export", json={}).json["path"]
    assert p.endswith(".xlsx") and os.path.isfile(p)
    from openpyxl import load_workbook
    wb = load_workbook(p)
    assert wb.sheetnames == ["Ung dung (App)", "Token tai khoan", "BM", "Page loi"]
    os.remove(p)


def test_due_and_soon():
    db.put("diag_auto", "1")
    db.put("diag_every_h", "2")
    import time
    db.put("diag_last", int(time.time()))
    assert not diag.due()
    diag.soon(10)
    assert not diag.due() and diag.due(time.time() + 601)


@pytest.mark.parametrize("code,sub,msg,cause,word", [
    (190, 458, "x", "token", "gỡ quyền App"), (190, 463, "x", "token", "HẾT HẠN"), (190, 464, "x", "token", "chưa xác minh"),
    (190, 467, "x", "token", "KHÔNG HỢP LỆ"), (190, None, "Error validating application. Application has been deleted.", "app", "App"),
    (190, None, "The user account has been disabled", "token", "VÔ HIỆU"), (368, None, "x", "page", "HẠN CHẾ"),
    (10, None, "Requires pages_manage_posts", "perm", "Thiếu quyền"),
])
def test_explain(code, sub, msg, cause, word):
    x = diag.explain(graph.GraphError(msg, code, sub, graph.classify(code, sub) if hasattr(graph, "classify") else "token"))
    assert x["cause"] == cause and word in x["reason"], x
