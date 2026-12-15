"""3.2: tự xoá video đã đăng xong (bật/tắt)."""
import json
import os
import time

from core import db, videoclean


def _video(tmp_path, name="a.mp4", txt=True):
    p = tmp_path / name
    p.write_bytes(b"\0" * 2048)
    if txt:
        (tmp_path / (os.path.splitext(name)[0] + ".txt")).write_text("caption", encoding="utf-8")
    return str(p)


def _post(path, status, done_at=None, page="p1"):
    now = int(time.time())
    db.x("INSERT INTO posts(page_id, platform, kind, payload, run_at, status, created, done_at) VALUES(?,?,?,?,?,?,?,?)",
         (page, "fb", "video", json.dumps({"text": "x", "files": [path]}), now - 3600, status, now - 3600, done_at))


def _enable(mode="permanent", t0=None):
    db.put("video_autodel", "1")
    db.put("video_autodel_mode", mode)
    db.put("vclean_cursor", t0 or int(time.time()) - 3000)


def test_off_by_default_deletes_nothing(tmp_path):
    f = _video(tmp_path)
    _post(f, "done", int(time.time()) - 600)
    assert videoclean.sweep(force=True) == 0 and os.path.exists(f)


def test_first_enable_skips_old_posts(tmp_path):
    f = _video(tmp_path)
    _post(f, "done", int(time.time()) - 600)  # đăng xong TRƯỚC khi bật
    db.put("video_autodel", "1")
    db.put("video_autodel_mode", "permanent")
    assert videoclean.sweep(force=True) == 0  # lần đầu: chỉ đặt mốc
    assert videoclean.sweep(int(time.time()) + 600, force=True) == 0 and os.path.exists(f)


def test_deletes_only_when_all_pages_done(tmp_path):
    f = _video(tmp_path)
    _enable()
    now = int(time.time())
    _post(f, "done", now - 600, "p1")
    _post(f, "scheduled", None, "p2")  # Page thứ 2 chưa đăng
    assert videoclean.sweep(now, force=True) == 0 and os.path.exists(f)
    assert videoclean.status()["waiting"] == 1
    db.x("UPDATE posts SET status='done', done_at=? WHERE page_id='p2'", (now - 300,))
    assert videoclean.sweep(now + 10, force=True) == 1
    assert not os.path.exists(f) and not os.path.exists(f[:-4] + ".txt")
    st = videoclean.status()
    assert st["count"] == 1 and st["bytes"] == 2048 and st["waiting"] == 0 and st["recent"][0]["how"] == "deleted"


def test_failed_post_keeps_video(tmp_path):
    f = _video(tmp_path)
    _enable()
    now = int(time.time())
    _post(f, "done", now - 600, "p1")
    _post(f, "failed", now - 600, "p2")  # có thể bấm đăng lại → giữ
    assert videoclean.sweep(now, force=True) == 0 and os.path.exists(f)
    db.x("UPDATE posts SET status='cancelled' WHERE page_id='p2'")
    assert videoclean.sweep(now + 10, force=True) == 1 and not os.path.exists(f)


def test_grace_period_and_txt_option(tmp_path):
    f = _video(tmp_path, "b.mp4")
    _enable()
    db.put("video_autodel_txt", "0")
    now = int(time.time())
    _post(f, "done", now - 30)  # vừa đăng xong 30 giây
    assert videoclean.sweep(now, force=True) == 0 and os.path.exists(f)
    assert videoclean.sweep(now + 200, force=True) == 1 and not os.path.exists(f)
    assert os.path.exists(str(tmp_path / "b.txt"))  # không xoá caption khi tắt tuỳ chọn


def test_never_touches_images_or_urls(tmp_path):
    img = tmp_path / "anh.jpg"
    img.write_bytes(b"x")
    _enable()
    now = int(time.time())
    db.x("INSERT INTO posts(page_id, platform, kind, payload, run_at, status, created, done_at) VALUES(?,?,?,?,?,?,?,?)",
         ("p1", "fb", "photo", json.dumps({"files": [str(img), "https://x.com/v.mp4"]}), now, "done", now, now - 600))
    assert videoclean.sweep(now, force=True) == 0 and img.exists()


def test_trash_mode(tmp_path, monkeypatch):
    moved = []
    monkeypatch.setattr(videoclean, "_to_trash", lambda p: moved.append(p) or os.remove(p) or True)  # không làm đầy Thùng rác thật
    f = _video(tmp_path, "c.mp4", txt=False)
    _enable(mode="trash")
    now = int(time.time())
    _post(f, "done", now - 600)
    assert videoclean.sweep(now, force=True) == 1 and not os.path.exists(f)
    assert videoclean.status()["recent"][0]["how"] == "trash" and moved == [f]


def test_trash_failure_keeps_file_and_retries(tmp_path, monkeypatch):
    if os.name != "nt":
        return
    monkeypatch.setattr(videoclean, "_to_trash", lambda p: False)
    f = _video(tmp_path, "d.mp4", txt=False)
    _enable(mode="trash")
    now = int(time.time())
    _post(f, "done", now - 600)
    assert videoclean.sweep(now, force=True) == 0 and os.path.exists(f)  # không lặng lẽ xoá vĩnh viễn
    assert videoclean.status()["waiting"] == 1


def test_turning_off_resets_cursor(tmp_path):
    _enable()
    videoclean.sweep(force=True)
    db.put("video_autodel", "0")
    videoclean.sweep(force=True)
    assert not db.get("vclean_cursor")


def test_api_status(client):
    r = client.get("/api/videoclean").json
    assert r["on"] is False and r["mode"] == "trash" and r["count"] == 0
