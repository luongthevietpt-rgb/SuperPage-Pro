"""SuperPage 1.5 – Chia video hàng loạt: 1000 video / 100 Page, lịch do tool tự đăng, giữ khoảng cách chính xác."""
import json
import os
import tempfile
import time
from datetime import datetime

import pytest

from core import bulk, db, engine
from test_regression import _wait

GAP = 120  # phút


def mk_pages(n, ig_every=0):
    for i in range(n):
        db.x("INSERT INTO pages(id,name,token,enabled,ig_id) VALUES(?,?,?,1,?)",
             (f"pg{i:03d}", f"Page {i:03d}", db.enc_token(f"EAATOKEN{i:03d}xxxxxxxxxx"),
              f"ig{i}" if ig_every and i % ig_every == 0 else None))
    return [f"pg{i:03d}" for i in range(n)]


def mk_videos(n, sub=False, sidecar_every=0):
    d = tempfile.mkdtemp(prefix="sp_vid_")
    for i in range(n):
        folder = os.path.join(d, f"lo{i % 3}") if sub else d
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"video{i + 1}.mp4"), "wb") as f:
            f.write(b"v" * 64)
        if sidecar_every and i % sidecar_every == 0:
            with open(os.path.join(folder, f"video{i + 1}.txt"), "w", encoding="utf-8") as f:
                f.write(f"Caption riêng {i + 1} #reels")
    return d


def req(folder, pids, **kw):
    d = {"folder": folder, "page_ids": pids, "platforms": ["fb"], "kind": "reel", "gap_min": GAP,
         "start": int(time.time()) + 600, "skip_bad": False, "append": True, "seed": 42, "suffix": False}
    d.update(kw)
    return d


def test_1000_videos_100_pages_even_and_exact():
    pids = mk_pages(100)
    folder = mk_videos(1000)
    o, plan, info, pages = bulk.prepare(req(folder, pids))
    assert info["n_posts"] == 1000 and info["per_page_min"] == info["per_page_max"] == 10
    # mỗi video đúng 1 lần
    assert len({p["video"]["path"] for p in plan}) == 1000
    # trong 1 Page: cách nhau đúng 120 phút
    by = {}
    for p in plan:
        by.setdefault(p["page_id"], []).append(p["run_at"])
    for ts in by.values():
        ts.sort()
        assert all(b - a == GAP * 60 for a, b in zip(ts, ts[1:]))
    # rải đều giữa các Page: 100 Page trong 120 phút → lệch nhau 72 giây, không có 2 bài cùng lúc
    firsts = sorted(ts[0] for ts in by.values())
    assert all(b - a == 72 for a, b in zip(firsts, firsts[1:]))
    assert len({p["run_at"] for p in plan}) == 1000
    assert info["peak_per_hour"] <= 51
    # video 1 → Page 0, video 2 → Page 1 … (sắp xếp tự nhiên: video2 trước video10)
    first_of = {p["page_id"]: p for p in plan if p["k"] == 0}
    assert first_of["pg000"]["video"]["name"] == "video1.mp4" and first_of["pg001"]["video"]["name"] == "video2.mp4"


def test_uneven_count_differs_at_most_one():
    pids = mk_pages(7)
    _, plan, info, _ = bulk.prepare(req(mk_videos(23), pids))
    assert info["per_page_max"] - info["per_page_min"] <= 1 and info["n_posts"] == 23


def test_window_and_daily_cap():
    pids = mk_pages(10)
    _, plan, info, _ = bulk.prepare(req(mk_videos(200), pids, gap_min=60, win_from="08:00", win_to="22:00", per_day=5))
    per_day = {}
    for p in plan:
        dt = datetime.fromtimestamp(p["run_at"])
        assert 8 * 60 <= dt.hour * 60 + dt.minute <= 22 * 60, dt
        k = (p["page_id"], dt.date())
        per_day[k] = per_day.get(k, 0) + 1
    assert max(per_day.values()) <= 5
    assert info["n_days"] >= 4


def test_jitter_only_adds_and_preview_equals_create(client, fake):
    pids = mk_pages(5)
    folder = mk_videos(20)
    d = req(folder, pids, jitter_min=15)
    _, plan, info, _ = bulk.prepare(d)
    by = {}
    for p in plan:
        by.setdefault(p["page_id"], []).append(p["run_at"])
    for ts in by.values():
        ts.sort()
        assert all(GAP * 60 <= b - a <= (GAP + 15) * 60 for a, b in zip(ts, ts[1:]))
    r = client.post("/api/bulkv/create", json=d)
    assert r.status_code == 200, r.json
    rows = db.q("SELECT run_at FROM posts WHERE bulk_id=? ORDER BY run_at", (r.json["id"],))
    assert [x["run_at"] for x in rows] == sorted(p["run_at"] for p in plan)  # cùng seed → đúng như bản xem trước


def test_append_after_existing_schedule():
    pids = mk_pages(2)
    late = int(time.time()) + 10 * 3600
    db.add_post("pg000", "fb", "reel", {"files": ["x.mp4"]}, late)
    _, plan, _, _ = bulk.prepare(req(mk_videos(4), pids))
    p0 = sorted(p["run_at"] for p in plan if p["page_id"] == "pg000")
    assert p0[0] >= late + GAP * 60


def test_caption_template_and_sidecar():
    pids = mk_pages(2)
    folder = mk_videos(4, sidecar_every=2)
    _, plan, _, _ = bulk.prepare(req(folder, pids, caption="{caption} | {ten_video} – {page} #{stt}"))
    caps = {os.path.basename(p["video"]["name"]): p["caption"] for p in plan}
    assert caps["video1.mp4"] == "Caption riêng 1 #reels | video1 – Page 000 #1"
    assert caps["video2.mp4"] == "| video2 – Page 001 #1"


def test_scan_recursive_and_natural_sort(client):
    folder = mk_videos(12, sub=True)
    r = client.post("/api/bulkv/scan", json={"folder": folder})
    assert r.json["count"] == 12
    r = client.post("/api/bulkv/scan", json={"folder": folder, "recursive": False})
    assert r.json["count"] == 0
    r = client.post("/api/bulkv/scan", json={"folder": folder + "_khong_co"})
    assert r.status_code == 400 and "Không tìm thấy" in r.json["error"]
    _, vids = bulk.scan(mk_videos(12))
    assert [v["name"] for v in vids][:3] == ["video1.mp4", "video2.mp4", "video3.mp4"]
    assert vids[-1]["name"] == "video12.mp4"


def test_skip_bad_videos():
    pids = mk_pages(2)
    with pytest.raises(ValueError, match="lỗi định dạng"):
        bulk.prepare(req(mk_videos(3), pids, skip_bad=True))  # file giả → không phải MP4 thật


def _create(n_pages=3, n_vid=9, **kw):
    pids = mk_pages(n_pages)
    bid, info = bulk.create(req(mk_videos(n_vid), pids, **kw))
    return bid, pids


def test_gate_waits_when_page_busy_and_keeps_gap():
    bid, pids = _create()
    now = int(time.time())
    rows = db.q("SELECT * FROM posts WHERE bulk_id=? AND page_id='pg000' ORDER BY run_at", (bid,))
    # Page đang tải lên 1 video khác → chưa đăng
    other = db.add_post("pg000", "fb", "text", {"text": "x"}, now)
    db.x("UPDATE posts SET status='running' WHERE id=?", (other,))
    db.x("UPDATE posts SET run_at=? WHERE id=?", (now, rows[0]["id"]))
    assert bulk.gate(db.q("SELECT * FROM posts WHERE id=?", (rows[0]["id"],), one=True), now) is False
    # bài trước của Page vừa bắt đầu 10 phút trước → dời đủ 120 phút, các bài sau bị đẩy theo
    db.x("UPDATE posts SET status='done', started_at=? WHERE id=?", (now - 600, other))
    assert bulk.gate(db.q("SELECT * FROM posts WHERE id=?", (rows[0]["id"],), one=True), now) is False
    ts = [r["run_at"] for r in db.q("SELECT run_at FROM posts WHERE bulk_id=? AND page_id='pg000' ORDER BY run_at", (bid,))]
    assert ts[0] == now - 600 + GAP * 60
    assert all(b - a >= GAP * 60 for a, b in zip(ts, ts[1:]))
    # đủ khoảng cách → đăng
    db.x("UPDATE posts SET started_at=? WHERE id=?", (now - GAP * 60 - 1, other))
    assert bulk.gate(db.q("SELECT * FROM posts WHERE id=?", (rows[0]["id"],), one=True), now) is True


def test_gate_respects_window():
    bid, _ = _create(win_from="08:00", win_to="09:00")
    r = db.q("SELECT * FROM posts WHERE bulk_id=? ORDER BY run_at LIMIT 1", (bid,), one=True)
    night = int(datetime.now().replace(hour=23, minute=0, second=0, microsecond=0).timestamp())
    assert bulk.gate(r, night) is False
    t = db.q("SELECT run_at FROM posts WHERE id=?", (r["id"],), one=True)["run_at"]
    assert datetime.fromtimestamp(t).hour == 8 and t > night


def test_overdue_catch_up_no_burst_and_not_global_respace():
    bid, pids = _create(n_pages=2, n_vid=8)
    now = int(time.time())
    # máy tắt 1 ngày: toàn bộ lịch thành quá giờ
    db.x("UPDATE posts SET run_at=run_at-? WHERE bulk_id=?", (2 * 86400, bid))
    assert engine.respace_overdue("test") == 0  # bộ giãn chung không đụng vào bài chiến dịch
    assert bulk.catch_up(now) > 0
    for pid in pids:
        ts = [r["run_at"] for r in db.q("SELECT run_at FROM posts WHERE bulk_id=? AND page_id=? ORDER BY run_at", (bid, pid))]
        assert ts[0] >= now + 60 and all(b - a >= GAP * 60 for a, b in zip(ts, ts[1:]))


def test_pause_resume_cancel(client):
    bid, _ = _create()
    assert client.post("/api/bulkv/action", json={"id": bid, "action": "pause"}).status_code == 200
    assert db.q("SELECT COUNT(*) n FROM posts WHERE bulk_id=? AND status='paused'", (bid,), one=True)["n"] == 9
    client.post("/api/bulkv/action", json={"id": bid, "action": "resume"})
    assert db.q("SELECT COUNT(*) n FROM posts WHERE bulk_id=? AND status='scheduled'", (bid,), one=True)["n"] == 9
    items = client.get("/api/bulkv").json["items"]
    assert items[0]["status"] == "active" and items[0]["counts"]["scheduled"] == 9
    client.post("/api/bulkv/action", json={"id": bid, "action": "cancel"})
    assert db.q("SELECT COUNT(*) n FROM posts WHERE bulk_id=? AND status='cancelled'", (bid,), one=True)["n"] == 9
    assert len(client.get(f"/api/posts?bulk_id={bid}").json["posts"]) == 9
    client.post("/api/bulkv/action", json={"id": bid, "action": "delete"})
    assert not db.q("SELECT * FROM bulk_jobs")


def test_tick_posts_one_per_page_and_limits_parallel(pages, fake):
    """Chạy thật qua bộ lập lịch: đủ giờ thì đăng, mỗi Page không bao giờ 2 video cùng lúc, đăng xong → hoàn tất."""
    folder = mk_videos(4)
    bid, info = bulk.create(req(folder, ["p1", "p2"], kind="video", gap_min=60))
    now = int(time.time())
    db.x("UPDATE posts SET run_at=? WHERE bulk_id=?", (now - 5, bid))  # tất cả tới giờ cùng lúc
    engine._tick()
    assert _wait(lambda: not engine._running)
    done = db.q("SELECT page_id, started_at FROM posts WHERE bulk_id=? AND status='done'", (bid,))
    assert sorted(r["page_id"] for r in done) == ["p1", "p2"]  # mỗi Page đúng 1 bài
    engine._tick()  # lượt sau: bài thứ 2 của mỗi Page chưa đủ khoảng cách → tự dời, không đăng
    assert _wait(lambda: not engine._running)
    left = db.q("SELECT page_id, run_at FROM posts WHERE bulk_id=? AND status='scheduled'", (bid,))
    assert len(left) == 2 and all(r["run_at"] >= now + 60 * 60 - 30 for r in left)  # bài 2 dời đủ 60 phút
    db.x("UPDATE posts SET run_at=?, status='done' WHERE bulk_id=? AND status='scheduled'", (now, bid))
    engine._tick()
    assert db.q("SELECT status FROM bulk_jobs WHERE id=?", (bid,), one=True)["status"] == "done"


def test_preview_api_and_warnings(client):
    pids = mk_pages(3)
    r = client.post("/api/bulkv/preview", json=req(mk_videos(200), pids, gap_min=20))
    assert r.status_code == 200, r.json
    j = r.json
    assert j["n_posts"] == 200 and j["total_videos"] == 200 and j["rows"][0]["n"] in (66, 67)
    assert any("30 Reels" in w for w in j["warnings"]) and any("20 phút" in w for w in j["warnings"])
    r = client.post("/api/bulkv/preview", json=req(mk_videos(2), []))
    assert r.status_code == 400 and "Page" in r.json["error"]
    r = client.post("/api/bulkv/preview", json=req(mk_videos(2), pids, win_from="25:00", win_to="10:00"))
    assert r.status_code == 400


def test_ig_skipped_for_pages_without_ig():
    pids = mk_pages(4, ig_every=2)
    _, plan, info, _ = bulk.prepare(req(mk_videos(8), pids, platforms=["fb", "ig"]))
    assert sum(1 for p in plan if p["platform"] == "ig") == 4  # 2 Page có IG × 2 video
    assert any("Instagram" in w for w in info["warnings"])


def test_upgrade_from_v5_keeps_data(client, fake):
    import sqlite3
    db.add_post("p9", "fb", "text", {"text": "giữ tôi"}, int(time.time()) + 999)
    c = sqlite3.connect(db.DB_PATH)
    c.execute("DROP TABLE bulk_jobs")
    c.execute("DROP INDEX ix_posts_bulk")
    c.execute("DROP INDEX ix_posts_page_start")
    for col in ("bulk_id", "started_at"):
        try:
            c.execute(f"ALTER TABLE posts DROP COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    c.execute("UPDATE settings SET v='5' WHERE k='schema_version'")
    c.commit()
    c.close()
    before = set(os.listdir(db.BACKUPS)) if os.path.isdir(db.BACKUPS) else set()
    db.init()
    assert db.get("schema_version") == str(db.LATEST)
    r = db.q("SELECT * FROM posts", one=True)
    assert "giữ tôi" in r["payload"] and r["bulk_id"] == 0 and r["started_at"] == 0
    assert db.q("SELECT COUNT(*) n FROM bulk_jobs", one=True)["n"] == 0
    assert any("truoc-nang-cap-v5" in f for f in set(os.listdir(db.BACKUPS)) - before)


def test_window_across_midnight():
    c = bulk.Clock("18:00", "02:00")
    d0 = bulk.day0(time.time())
    assert c.fit(d0 + 12 * 3600) == d0 + 18 * 3600           # 12:00 → 18:00
    assert c.fit(d0 + 23 * 3600) == d0 + 23 * 3600           # 23:00 ở trong khung
    assert c.fit(d0 + 1 * 3600) == d0 + 1 * 3600             # 01:00 ở trong khung
    assert c.fit(d0 + 3 * 3600, off=600) == d0 + 18 * 3600 + 600
    assert bulk.Clock("07:00", "07:00").win is None          # Từ = Đến → cả ngày



def test_one_caption_for_all_with_unique_suffix_per_line():
    pids = mk_pages(10)
    cap_txt = "Nồi chiên {siêu|cực} tiện\n\n#giadung #noichien"
    _, plan, _, _ = bulk.prepare(req(mk_videos(100, sidecar_every=3), pids, caption=cap_txt, suffix=True))
    caps = [p["caption"] for p in plan]
    for c in caps:
        lines = c.split("\n")
        assert lines[0].startswith("Nồi chiên {siêu|cực} tiện ") and lines[0] != "Nồi chiên {siêu|cực} tiện"
        assert lines[1] == ""                                     # dòng trống giữ nguyên
        assert lines[2].startswith("#giadung #noichien ")         # mỗi dòng có chữ đều có hậu tố
        assert "Caption riêng" not in c                          # 1 caption chung, không lấy file .txt
    by_page = {}
    for p in plan:
        by_page.setdefault(p["page_id"], []).append(p["caption"])
    assert all(len(v) == len(set(v)) for v in by_page.values())  # không 2 bài nào trên 1 Page giống hệt nhau
    assert len(set(caps)) >= 95
    _, plan2, _, _ = bulk.prepare(req(mk_videos(5), pids[:2], caption="Chào", suffix=True, seed=7))
    _, plan3, _, _ = bulk.prepare(req(mk_videos(5), pids[:2], caption="Chào", suffix=True, seed=7))
    assert [p["caption"] for p in plan2] == [p["caption"] for p in plan3]  # xem trước = lúc tạo


def test_custom_suffix_pool_and_sidecar_priority():
    pids = mk_pages(2)
    folder = mk_videos(4, sidecar_every=2)
    _, plan, _, _ = bulk.prepare(req(folder, pids, caption="Caption chung", suffix=True, suffix_pool="AA BB",
                                     suffix_max=1, use_sidecar=True))
    caps = {os.path.basename(p["video"]["name"]): p["caption"] for p in plan}
    assert caps["video1.mp4"].split(" ")[-1] in ("AA", "BB") and caps["video1.mp4"].startswith("Caption riêng 1")
    assert caps["video2.mp4"] in ("Caption chung AA", "Caption chung BB")
    assert db.get("suffix_pool") == ""  # xem trước không ghi cài đặt


def test_compose_suffix(client, pages, fake):
    r = client.post("/api/post", json={"page_ids": ["p1", "p2"], "platforms": ["fb"], "kind": "text",
                                        "text": "Dòng 1\nDòng 2", "gap": 600, "suffix": True,
                                        "at": int(time.time()) + 3600})
    assert r.status_code == 200 and r.json.get("ok"), r.json
    texts = [json.loads(x["payload"])["text"] for x in db.q("SELECT payload FROM posts ORDER BY id")]
    assert len(texts) == 2 and texts[0] != texts[1]
    assert all(t.split("\n")[0].startswith("Dòng 1 ") and t.split("\n")[1].startswith("Dòng 2 ") for t in texts)
