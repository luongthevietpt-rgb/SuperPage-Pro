"""GĐ5: lịch đăng chạy liên tục – thử lại an toàn, giãn bài quá hạn, 1 phiên bản, sao lưu, nhật ký, Telegram xác nhận."""
import os
import subprocess
import sys
import tempfile
import time

import requests

from core import db, engine, telegram
from conftest import ROOT
from test_regression import _wait


def add(client, n=1, at=None, gap=0, pid="p1"):
    client.post("/api/post", json={"page_ids": [pid] * n, "platforms": ["fb"], "kind": "text", "text": "x",
                                   "gap": gap, **({"at": at} if at else {})})
    return db.q("SELECT * FROM posts ORDER BY id")


def test_network_failure_retries_with_backoff_then_fails(pages, client, fake):
    fake.fail[r"POST p1/feed"] = requests.ConnectionError("Failed to establish a new connection: NewConnectionError")
    row = add(client)[0]
    for i in range(3):
        r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
        engine._job(r)
        r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
        assert r["status"] == "scheduled" and r["attempts"] == i + 1
        assert r["run_at"] >= time.time() + engine.BACKOFF[i] - 5
    engine._job(db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True))
    assert db.q("SELECT status FROM posts WHERE id=?", (row["id"],), one=True)["status"] == "failed"


def test_uncertain_failure_never_auto_retried(pages, client, fake):
    fake.fail[r"POST p1/feed"] = requests.ReadTimeout("Read timed out")
    row = add(client)[0]
    engine._job(row)
    r = db.q("SELECT * FROM posts WHERE id=?", (row["id"],), one=True)
    assert r["status"] == "failed" and r["attempts"] == 0


def test_manual_retry_resets_attempts(pages, client):
    row = add(client)[0]
    db.x("UPDATE posts SET status='failed', attempts=3 WHERE id=?", (row["id"],))
    client.post("/api/posts/action", json={"action": "retry", "ids": [row["id"]]})
    assert db.q("SELECT attempts FROM posts WHERE id=?", (row["id"],), one=True)["attempts"] == 0


def test_overdue_posts_are_respaced_not_burst(pages, client):
    db.put("delay_between_pages", "60")
    rows = add(client, n=10, at=int(time.time()) - 8 * 3600, gap=10)
    assert engine.respace_overdue("test") == 10
    runs = [r["run_at"] for r in db.q("SELECT run_at FROM posts ORDER BY id")]
    assert runs == sorted(runs) and runs[0] >= time.time() + 20
    assert all(b - a == 60 for a, b in zip(runs, runs[1:]))
    assert len(rows) == 10


def test_recent_posts_not_respaced(pages, client):
    add(client, n=3, at=int(time.time()) - 60)
    assert engine.respace_overdue() == 0


def test_start_marks_interrupted_and_respaces(pages, client, monkeypatch):
    rows = add(client, n=2, at=int(time.time()) - 3600)
    db.x("UPDATE posts SET status='running' WHERE id=?", (rows[0]["id"],))
    monkeypatch.setattr(engine.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    engine.start()
    a, b = db.q("SELECT * FROM posts ORDER BY id")
    assert a["status"] == "failed" and "gián đoạn" in a["error"]
    assert b["status"] == "scheduled" and b["run_at"] > time.time()


def test_load_500_posts_each_posted_once(pages, client, fake):
    add(client, n=250, pid="p1")
    add(client, n=250, pid="p2")
    for _ in range(60):
        engine._tick()
        if _wait(lambda: not engine._running, 2) and not db.q("SELECT id FROM posts WHERE status!='done' LIMIT 1"):
            break
    st = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts GROUP BY status")}
    assert st == {"done": 500}, st
    feeds = fake.posts(r"p\d/feed$")
    assert len(feeds) == 500, "có bài bị đăng 2 lần hoặc bị sót"


def test_tick_survives_component_failure(pages, client, monkeypatch):
    add(client)
    monkeypatch.setattr(engine, "_check_campaigns", lambda: 1 / 0)
    monkeypatch.setattr(engine, "respace_overdue", lambda reason="": 1 / 0)
    engine._tick()
    assert _wait(lambda: db.q("SELECT status FROM posts", one=True)["status"] == "done")


def test_comment_retried_after_network_error(pages, client, fake):
    client.post("/api/rules", json={"keywords": "giá", "reply": "ib nhé"})
    db.put("comment_auto_since", int(time.time()) - 60)
    fake.fail[r"POST cm1/comments"] = requests.ConnectionError("Failed to establish a new connection")
    engine.scan_page_comments(db.page("p1"), int(time.time()) - 60)
    assert not db.seen("cm1")
    del fake.fail[r"POST cm1/comments"]
    n_fail = len(fake.posts(r"^cm1/comments$"))  # các lần gửi thất bại (chưa rời máy)
    engine.scan_page_comments(db.page("p1"), int(time.time()) - 60)
    assert db.seen("cm1")
    engine.scan_page_comments(db.page("p1"), int(time.time()) - 60)
    assert len(fake.posts(r"^cm1/comments$")) == n_fail + 1  # đúng 1 lần thành công, không trả lời lặp


def test_daily_backup_and_prune(pages):
    os.makedirs(db.BACKUPS, exist_ok=True)
    for i in range(9):
        open(os.path.join(db.BACKUPS, f"tdup-hang-ngay-2026010{i}-000000.db"), "w").close()
    db.x("INSERT INTO seen(id,at) VALUES('old',1)")
    engine._last["daily"] = ""
    db.put("daily_day", "")
    engine._daily()
    daily = [f for f in os.listdir(db.BACKUPS) if f.startswith("tdup-hang-ngay-")]
    assert len(daily) == 7
    assert not db.seen("old")


def test_log_rotation(monkeypatch):
    from core import log as L
    monkeypatch.setattr(L, "MAX_LOG", 200)
    for i in range(30):
        L.log(f"dòng nhật ký số {i} " + "x" * 20)
    assert os.path.exists(L.LOG_FILE + ".1") and os.path.getsize(L.LOG_FILE) < 400


def test_wal_mode():
    assert db.q("PRAGMA journal_mode", one=True)["journal_mode"] == "wal"


def test_telegram_requires_confirmation_and_sender(pages, fake):
    db.put("tg_token", "1:x")
    db.put("tg_chat_ids", "42")
    grp = {"chat": {"id": -100, "type": "group"}, "from": {"id": 7}, "text": "/dang hack"}
    telegram.handle(grp)
    assert "chưa được phép" in fake.tg[-1][1]["text"] and not db.q("SELECT * FROM posts")
    me = lambda t: {"chat": {"id": -100, "type": "group"}, "from": {"id": 42}, "text": t}  # noqa: E731
    telegram.handle(me("/dang Xin chào"))
    assert not db.q("SELECT * FROM posts") and "Xác nhận" in fake.tg[-1][1]["text"]
    telegram.handle(me("/huy"))
    telegram.handle(me("/xacnhan"))
    assert not db.q("SELECT * FROM posts")
    telegram.handle(me("/dang Xin chào"))
    telegram.handle(me("/xacnhan"))
    assert len(db.q("SELECT * FROM posts")) == 2


def test_report_sent_once_in_window(pages, fake, monkeypatch):
    from datetime import datetime, timedelta
    db.put("tg_token", "1:x")
    db.put("tg_chat_ids", "42")
    if not engine._notify:
        telegram.start()
    db.put("tg_report_time", (datetime.now() - timedelta(minutes=5)).strftime("%H:%M"))
    engine._last["report"] = ""
    engine._tick()
    engine._tick()
    assert _wait(lambda: [1 for m, k in fake.tg if "BÁO CÁO" in k.get("text", "")])
    assert len([1 for m, k in fake.tg if "BÁO CÁO" in k.get("text", "")]) == 1


def test_single_instance(tmp_path):
    env = dict(os.environ, TDUP_DATA=str(tmp_path))
    a = subprocess.Popen([sys.executable, "app.py", "--no-window"], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            if os.path.exists(os.path.join(tmp_path, "instance.json")):
                break
            time.sleep(0.1) if False else _wait(lambda: False, 0.1)
        b = subprocess.run([sys.executable, "app.py", "--no-window"], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=30)
        assert b.returncode == 2 and "đang chạy rồi" in b.stdout
    finally:
        a.terminate()
        a.wait(10)
    # bản đầu đã tắt → mở lại được
    c = subprocess.Popen([sys.executable, "app.py", "--no-window"], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert _wait(lambda: c.poll() is None and "đang chạy tại" in open(os.path.join(tmp_path, "nhat_ky.txt"),
                                                                           encoding="utf-8").read().split("SuperPage")[-1], 15)
    finally:
        c.terminate()
        c.wait(10)
