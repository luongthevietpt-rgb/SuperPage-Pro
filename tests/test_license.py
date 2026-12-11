"""SuperPage 2.0 – Bản quyền: key ký Ed25519 (chung hệ thống bot @mmoappstore_bot), khoá theo máy, có hạn."""
import base64
import json
import os
import time

import pytest

from core import ed25519_pure as ed
from core import engine, license as L

pytestmark = pytest.mark.real_license
SK = bytes(range(1, 33))  # khoá bí mật dùng riêng cho test
MID = "A1B2C3D4E5F60718"


def b64e(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def mk(prefix="SPAG", p="superpage", m=MID, days=30, exp=None, sk=SK, **extra):
    now = int(time.time())
    pl = {"m": m, "e": exp if exp is not None else now + days * 86400, "i": now, "d": days, "n": "Khach"}
    if p:
        pl["p"] = p
    pl.update(extra)
    raw = json.dumps(pl, separators=(",", ":")).encode()
    return f"{prefix}.{b64e(raw)}.{b64e(ed.sign(raw, sk))}"


@pytest.fixture(autouse=True)
def keypair(monkeypatch, tmp_path):
    monkeypatch.setattr(L, "PUBLIC_KEY_HEX", ed.publickey(SK).hex())
    monkeypatch.setattr(L, "machine_id", lambda: MID)
    monkeypatch.setattr(L, "LIC_FILE", str(tmp_path / "license.key"))
    monkeypatch.setattr(L, "STATE_FILE", str(tmp_path / ".sp_state"))
    L.invalidate()
    yield
    L.invalidate()


def test_locked_until_activated(client):
    r = client.get("/api/state")
    assert r.status_code == 402 and r.json["need_license"]
    st = client.get("/api/license/status").json
    assert st["ok"] is False and st["machine_id"] == "A1B2-C3D4-E5F6-0718" and "mmoappstore_bot" in st["buy_url"]
    r = client.post("/api/license/activate", json={"key": mk(days=30)})
    assert r.status_code == 200 and r.json["ok"] and r.json["info"]["days"] == 30
    assert client.get("/api/state").status_code == 200
    assert os.path.exists(L.LIC_FILE)


def test_lifetime_key():
    ok, _, info = L.activate(mk(days=36500))
    assert ok and info["lifetime"]


@pytest.mark.parametrize("key,msg", [
    (lambda: mk(m="FFFFFFFFFFFFFFFF"), "sai Mã máy"),
    (lambda: mk(exp=int(time.time()) - 10), "hết hạn"),
    (lambda: mk(prefix="DDAI", p=None), "Drama Dubber AI"),          # key Drama Dubber AI
    (lambda: mk(p=None), "không hợp lệ"),                             # thiếu sản phẩm trong phần đã ký
    (lambda: mk(p="drama"), "không hợp lệ"),
    (lambda: mk(sk=bytes(32)), "không hợp lệ"),                       # ký bằng khoá khác (tự chế)
    (lambda: mk()[:-3] + "AAA", "không hợp lệ"),                      # sửa chữ ký
    (lambda: "SPAG.abc.def", "không hợp lệ"),
])
def test_rejects_bad_keys(key, msg):
    ok, err, _ = L.activate(key())
    assert not ok and msg in err


def test_ddai_key_renamed_to_spag_is_rejected():
    k = mk(prefix="DDAI", p=None)
    ok, _, _ = L.activate("SPAG." + k.split(".", 1)[1])  # đổi tiền tố không qua được: thiếu 'p' trong phần ký
    assert not ok


def test_clock_rollback_detected(monkeypatch):
    assert L.activate(mk(days=30))[0]
    L._write_last_seen(time.time() + 10 * 86400)  # đã từng chạy ở "tương lai" → đồng hồ hiện tại bị lùi
    ok, msg, _ = L.status(force=True)
    assert not ok and "chỉnh lùi" in msg


def test_scheduler_paused_when_unlicensed(fake):
    from core import db
    db.x("INSERT INTO pages(id,name,token,enabled) VALUES('p1','P1',?,1)", (db.enc_token("EAAPAGETOKENp1xxxxxxxx"),))
    pid = db.add_post("p1", "fb", "text", {"text": "x"}, int(time.time()) - 5)
    engine._tick()
    time.sleep(0.5)
    assert db.q("SELECT status FROM posts WHERE id=?", (pid,), one=True)["status"] == "scheduled"
    L.activate(mk(days=30))
    engine._tick()
    from test_regression import _wait
    assert _wait(lambda: db.q("SELECT status FROM posts WHERE id=?", (pid,), one=True)["status"] == "done")


def test_expired_key_relocks(client):
    assert L.activate(mk(days=30))[0]
    with open(L.LIC_FILE, "w") as f:
        f.write(mk(exp=int(time.time()) - 5))
    L.invalidate()
    r = client.get("/api/posts")
    assert r.status_code == 402 and "hết hạn" in r.json["error"]
