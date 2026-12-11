"""Kiểm thử bảo mật: bí mật không lộ ra giao diện / log; máy chủ local không bị lạm dụng; dữ liệu được mã hoá."""
import json
import os
import time

from core import db, engine
from conftest import A

SECRETS = {
    "app_secret": "APPSECRET_abcdef123456",
    "gemini_key": "AIzaSyFAKEGEMINIKEY_0123456789abcdefgh",
    "openai_key": "sk-FAKEOPENAIKEY0123456789abcdef",
    "tg_token": "123456789:AAFAKETELEGRAMTOKEN_0123456789abcd",
}
TOKENS = ["EAALONGUSERTOKEN1234567890abcdef", "EAAPAGETOKENONE1234567890", "EAAPAGETOKENTWO1234567890"]


def leak_strings():
    return list(SECRETS.values()) + TOKENS


def assert_no_leak(text, where=""):
    for s in leak_strings():
        assert s not in text, f"LỘ bí mật {s[:10]}… trong {where}"


def setup_secrets():
    for k, v in SECRETS.items():
        db.put(k, v)


# ---------------- GĐ1: /api/state ----------------
def test_state_hides_all_secrets(pages, client):
    setup_secrets()
    raw = client.get("/api/state").get_data(as_text=True)
    assert_no_leak(raw, "/api/state")
    s = json.loads(raw)
    assert "user_tokens_json" not in s["settings"] and s["settings"]["user_token_count"] == 1
    assert all("token" not in p for p in s["pages"])
    assert s["settings"]["gemini_key"].startswith("••••") and s["settings"]["gemini_key"].endswith("efgh")


def test_all_get_endpoints_no_leak(pages, client, files):
    setup_secrets()
    img, _ = files
    client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "photo", "text": "x", "files": [img]})
    for row in db.q("SELECT * FROM posts"):
        engine.run_post(row)
    for url in ["/api/state", "/api/posts", "/api/logs?since=0", "/api/report?hours=24", "/"]:
        assert_no_leak(client.get(url).get_data(as_text=True), url)


def test_save_blank_or_masked_keeps_secret(client):
    setup_secrets()
    masked = client.get("/api/state").json["settings"]
    client.post("/api/settings", json={"gemini_key": "", "openai_key": masked["openai_key"], "app_secret": "  ",
                                       "graph_version": "v24.0"})
    assert db.get("gemini_key") == SECRETS["gemini_key"]
    assert db.get("openai_key") == SECRETS["openai_key"]
    assert db.get("app_secret") == SECRETS["app_secret"]
    client.post("/api/settings", json={"gemini_key": "AIzaNEWKEY_99999999999"})
    assert db.get("gemini_key") == "AIzaNEWKEY_99999999999"


def test_clear_secret_and_hidden_keys_protected(client):
    setup_secrets()
    client.post("/api/settings", json={"clear": ["tg_token"]})
    assert db.get("tg_token") == ""
    db.put("user_tokens_json", json.dumps(["EAAX"]))
    client.post("/api/settings", json={"user_tokens_json": "[]", "clear": ["user_tokens_json"]})
    assert json.loads(db.get("user_tokens_json")) == ["EAAX"]


# ---------------- GĐ2: khoá máy chủ local, che token ----------------
def test_api_requires_session_token(client):
    raw = client.c  # Flask client gốc, không gắn mã phiên
    assert raw.get("/api/state", headers={"Host": "127.0.0.1:5080"}).status_code == 401
    assert raw.post("/api/post", json={}, headers={"Host": "127.0.0.1:5080", "X-TDUP-Token": "sai"}).status_code == 401
    assert client.get("/api/state").status_code == 200


def test_dns_rebinding_host_blocked(client):
    assert client.get("/", headers={"Host": "evil.example.com"}).status_code == 403
    assert client.get("/api/state", headers={"Host": "evil.example.com:5080"}).status_code == 403
    assert client.get("/", headers={"Host": "localhost:5080"}).status_code == 200


def test_foreign_origin_blocked(client):
    assert client.post("/api/settings", json={}, headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert client.post("/api/settings", json={}, headers={"Origin": "http://127.0.0.1:5080"}).status_code == 200


def test_open_and_file_restricted_to_data(client, files):
    img, _ = files
    assert client.post("/api/open", json={"path": "C:/Windows/System32/calc.exe"}).status_code == 403
    assert client.post("/api/open", json={"path": "/etc"}).status_code == 403
    assert client.post("/api/open", json={"path": db.DATA + "_xyz"}).status_code == 403
    assert client.get("/api/file?path=" + db.DATA + "/../../etc/passwd").status_code == 404
    assert client.c.get("/api/file?path=" + img + "&t=" + A.SESSION_TOKEN, headers={"Host": "127.0.0.1"}).status_code == 200


def test_network_error_does_not_leak_token(pages, client, fake, files):
    import requests
    setup_secrets()
    fake.fail[r"POST p1/feed"] = requests.ConnectionError(
        "HTTPSConnectionPool(host='graph.facebook.com'): Max retries exceeded with url: "
        "/v24.0/p1/feed?access_token=EAAPAGETOKENONE1234567890&message=hi (Caused by NewConnectionError)")
    client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "text", "text": "hi"})
    for row in db.q("SELECT * FROM posts"):
        engine.run_post(row)
    err = db.q("SELECT error FROM posts", one=True)["error"]
    assert err and "***" in err
    assert_no_leak(err, "posts.error")
    for url in ["/api/posts", "/api/logs?since=0"]:
        assert_no_leak(client.get(url).get_data(as_text=True), url)
    with open(os.path.join(db.DATA, "nhat_ky.txt"), encoding="utf-8") as f:
        assert_no_leak(f.read(), "nhat_ky.txt")
    for m, k in fake.tg:
        assert_no_leak(json.dumps(k, ensure_ascii=False), "telegram")


def test_redact_patterns():
    from core.log import redact
    setup_secrets()
    s = redact("url ?access_token=EAAB123456789012345&key=AIzaSyFAKE0123456789012345 bot123456789:AAabcdefghijklmnopqrstuvwxyz "
               "Bearer sk-abcdefghijklmnop OAuth EAAQWERTYUIOPASDFGH " + SECRETS["app_secret"])
    assert_no_leak(s)
    for bad in ("EAAB1234", "AIzaSyFAKE", "AAabcdefghij", "sk-abcdef", SECRETS["app_secret"]):
        assert bad not in s


def test_gemini_key_sent_in_header_not_url(monkeypatch):
    import core.ai as ai_mod
    import importlib
    importlib.reload(ai_mod)  # bỏ bản giả lập của fixture khác
    seen = {}

    class R:
        status_code, content = 200, b"x"

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    def fake_post(url, params=None, headers=None, json=None, timeout=None):
        seen.update(url=url, params=params, headers=headers)
        return R()
    monkeypatch.setattr(ai_mod.requests, "post", fake_post)
    db.put("gemini_key", SECRETS["gemini_key"])
    assert ai_mod.text("hi") == "ok"
    assert SECRETS["gemini_key"] not in seen["url"] and not seen["params"]
    assert seen["headers"]["x-goog-api-key"] == SECRETS["gemini_key"]


# ---------------- GĐ3: mã hoá SQLite + nâng cấp dữ liệu ----------------
def raw_db_bytes():
    import sqlite3
    c = sqlite3.connect(db.DB_PATH)
    try:
        c.execute("PRAGMA wal_checkpoint(FULL)")
    except Exception:  # noqa
        pass
    c.close()
    out = b""
    for suf in ("", "-wal"):
        if os.path.exists(db.DB_PATH + suf):
            with open(db.DB_PATH + suf, "rb") as f:
                out += f.read()
    return out


def test_secrets_and_page_tokens_encrypted_at_rest(pages):
    setup_secrets()
    raw = db.q("SELECT k, v FROM settings")
    for r in raw:
        if r["k"] in db.SECRET_KEYS and r["v"]:
            assert r["v"].startswith("enc:v1:"), r["k"]
    for r in db.q("SELECT token FROM pages"):
        assert r["token"].startswith("enc:v1:")
    blob = raw_db_bytes()
    for s in leak_strings():
        assert s.encode() not in blob, f"bí mật dạng chữ thường trong file DB: {s[:10]}"
    # đọc ra vẫn đúng
    assert db.get("gemini_key") == SECRETS["gemini_key"]
    assert db.page("p1")["token"] == "EAAPAGETOKENONE1234567890"


def test_tampered_value_does_not_crash():
    db.put("gemini_key", SECRETS["gemini_key"])
    v = db.q("SELECT v FROM settings WHERE k='gemini_key'", one=True)["v"]
    db.x("UPDATE settings SET v=? WHERE k='gemini_key'", (v[:-6] + "AAAAAA",))
    assert db.get("gemini_key") == ""  # không sập, coi như chưa nhập


def test_legacy_plaintext_still_readable():
    db.x("INSERT OR REPLACE INTO settings(k,v) VALUES('openai_key','sk-legacyplain123456789')")
    assert db.get("openai_key") == "sk-legacyplain123456789"


def make_v1_database(path):
    """Tạo DB đúng như SuperPage v1.0.0 sinh ra (chữ thường, không có schema_version)."""
    import sqlite3
    v1_schema = db.SCHEMA  # schema v1 = các bảng gốc
    c = sqlite3.connect(path)
    c.executescript(v1_schema)
    c.executemany("INSERT INTO settings(k,v) VALUES(?,?)", list(SECRETS.items()) + [
        ("user_tokens_json", json.dumps(["EAALONGUSERTOKEN1234567890abcdef"])), ("graph_version", "v23.0"),
        ("delay_between_pages", "33")])
    c.execute("INSERT INTO pages(id,name,token,enabled,grp,followers) VALUES('p1','Page Một','EAAPAGETOKENONE1234567890',1,'G1',10)")
    c.execute("INSERT INTO pages(id,name,token,enabled,grp,followers) VALUES('p2','Page Hai','EAAPAGETOKENTWO1234567890',0,'',5)")
    c.execute("INSERT INTO posts(created,run_at,page_id,platform,kind,payload,status) VALUES(1,2,'p1','fb','text','{\"text\":\"a\"}','done')")
    c.execute("INSERT INTO posts(created,run_at,page_id,platform,kind,payload,status) VALUES(1,9999999999,'p2','fb','text','{\"text\":\"b\"}','scheduled')")
    c.execute("INSERT INTO rules(page_id,keywords,reply,hide) VALUES('*','giá','ib',0)")
    c.execute("INSERT INTO campaigns(name,topic,page_ids,times) VALUES('C','t','[\"p1\"]','08:00')")
    c.execute("INSERT INTO seen(id,at) VALUES('cmX',1)")
    c.commit()
    c.close()


def snapshot():
    return {t: db.q(f"SELECT COUNT(*) n FROM {t}", one=True)["n"] for t in ("pages", "posts", "rules", "campaigns", "seen")}


def test_upgrade_from_v1_database():
    os.remove(db.DB_PATH)
    make_v1_database(db.DB_PATH)
    before_files = set(os.listdir(db.BACKUPS)) if os.path.isdir(db.BACKUPS) else set()
    db.init()
    new = set(os.listdir(db.BACKUPS)) - before_files
    assert new, "phải tạo bản sao lưu trước khi nâng cấp"
    assert int(db.get("schema_version")) == db.LATEST
    assert snapshot() == {"pages": 2, "posts": 2, "rules": 1, "campaigns": 1, "seen": 1}
    # dữ liệu giữ nguyên, bí mật đã mã hoá nhưng đọc ra đúng
    assert db.get("graph_version") == "v23.0" and db.get("delay_between_pages") == "33"
    for k, v in SECRETS.items():
        assert db.get(k) == v
    assert json.loads(db.get("user_tokens_json")) == ["EAALONGUSERTOKEN1234567890abcdef"]
    p1, p2 = db.page("p1"), db.page("p2")
    assert p1["token"] == "EAAPAGETOKENONE1234567890" and p1["grp"] == "G1" and p2["enabled"] == 0
    blob = raw_db_bytes()
    for s in leak_strings():
        assert s.encode() not in blob
    # bản sao lưu chứa đúng dữ liệu cũ → khôi phục được
    import sqlite3
    bk = sqlite3.connect(os.path.join(db.BACKUPS, sorted(new)[0]))
    assert bk.execute("SELECT token FROM pages WHERE id='p1'").fetchone()[0] == "EAAPAGETOKENONE1234567890"
    bk.close()
    # chạy init lần nữa không nâng cấp/sao lưu lại
    db.init()
    assert set(os.listdir(db.BACKUPS)) - before_files == new


def test_migration_failure_rolls_back(monkeypatch):
    os.remove(db.DB_PATH)
    make_v1_database(db.DB_PATH)
    from core import secure
    monkeypatch.setattr(secure, "dec", lambda v: "SAI")  # giả lập kiểm tra giải mã thất bại
    import pytest
    with pytest.raises(RuntimeError):
        db.init()
    monkeypatch.undo()
    r = db.q("SELECT v FROM settings WHERE k='gemini_key'", one=True)["v"]
    assert r == SECRETS["gemini_key"]  # không bị mã hoá dở dang
    assert db.q("SELECT v FROM settings WHERE k='schema_version'") == []


def test_secure_roundtrip_unicode():
    from core import secure
    for s in ["a", "Tiếng Việt có dấu 🚀", "x" * 5000]:
        e = secure.enc(s)
        assert e.startswith("enc:v1:") and secure.dec(e) == s and secure.enc(e) == e
