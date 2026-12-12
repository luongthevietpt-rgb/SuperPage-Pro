"""SuperPage 1.6 – Đo lường từng Page / nhóm Page / tất cả theo ngày, tuần, tháng."""
import time
from datetime import date, timedelta

from core import db, engine, stats
from test_regression import _wait


def _put(pid, day, **m):
    for k, v in m.items():
        db.x("INSERT OR REPLACE INTO stats_daily(page_id, day, metric, value, updated) VALUES(?,?,?,?,0)", (pid, day, k, v))


def test_collect_from_graph(pages, fake):
    assert stats.collect_all(engine.usable_pages(), "test")
    rows = db.q("SELECT * FROM stats_daily WHERE page_id='p1' AND metric='views'")
    assert len(rows) == 3 and all(r["value"] == 100 for r in rows)
    assert db.q("SELECT followers FROM stats_snap WHERE page_id='p1'", one=True)["followers"] == 1300
    p = db.q("SELECT * FROM stats_posts WHERE id='p1_5'", one=True)
    assert p["reactions"] == 7 and p["comments"] == 2 and p["shares"] == 1
    assert db.q("SELECT first_done FROM stats_pages WHERE page_id='p1'", one=True)["first_done"] == 1
    # lần sau chỉ lấy 3 ngày gần nhất
    fake.calls.clear()
    stats.collect_all(engine.usable_pages(), "test")
    ins = [c for c in fake.calls if c[1].endswith("/insights")]
    assert ins and all(int(c[2]["until"]) - int(c[2]["since"]) <= 3 * 86400 for c in ins)


def test_invalid_metric_is_dropped_not_fatal(pages, fake):
    fake.bad_metrics = {"page_video_views"}
    stats.collect_all(engine.usable_pages(), "test")
    assert "page_video_views" in stats.bad_metrics()
    assert db.q("SELECT COUNT(*) n FROM stats_daily WHERE metric='views'", one=True)["n"] == 6
    assert db.q("SELECT COUNT(*) n FROM stats_daily WHERE metric='video'", one=True)["n"] == 0


def test_buckets():
    d = date(2026, 11, 23)  # Thứ 2
    w = stats.buckets("week", 3, d)
    assert w[-1][1] == date(2026, 11, 23) and w[-1][2] == date(2026, 11, 29) and w[0][1] == date(2026, 11, 9)
    m = stats.buckets("month", 13, d)
    assert m[-1][1:] == (date(2026, 11, 1), date(2026, 11, 30)) and m[0][1] == date(2025, 11, 1)
    assert stats.buckets("month", 2, date(2026, 1, 5))[0][1:] == (date(2025, 12, 1), date(2025, 12, 31))
    assert [b[0] for b in stats.buckets("day", 2, d)] == ["22/11", "23/11"]


def test_report_page_group_all(client):
    for i, g in enumerate(["A", "A", "B"]):
        db.x("INSERT INTO pages(id,name,token,enabled,grp,followers) VALUES(?,?,?,1,?,?)", (f"s{i}", f"S{i}", "", g, 1000 * (i + 1)))
    today = date.today()
    for back in range(0, 20):
        d = (today - timedelta(days=back)).isoformat()
        for i in range(3):
            _put(f"s{i}", d, views=10 * (i + 1), engage=i + 1, follows=2, unfollows=1, followers=900 + i)
    db.x("INSERT INTO stats_posts(id,page_id,created,day,reactions,comments,shares,views) VALUES('x','s0',0,?,5,3,1,0)",
         (today.isoformat(),))
    pid = db.add_post("s1", "fb", "text", {}, int(time.time()))
    db.x("UPDATE posts SET status='done', done_at=? WHERE id=?", (int(time.time()), pid))
    r = client.get("/api/stats?scope=all&gran=day").json
    assert r["n_pages"] == 3 and len(r["labels"]) == 14
    assert r["kpi"]["views"]["value"] == 60 and r["kpi"]["views"]["partial"] and r["kpi"]["views"]["delta"] is None
    assert r["kpi"]["net"]["value"] == 3 and r["kpi"]["followers"]["value"] == 6000  # follow hiện tại (đọc trực tiếp)
    assert r["kpi"]["interactions"]["value"] == 9 and r["kpi"]["tool_done"]["value"] == 1
    assert r["rows"][0]["name"] == "S2"  # xếp theo lượt xem
    g = client.get("/api/stats?scope=all&gran=week&by=group").json
    names = {x["name"]: x for x in g["rows"]}
    assert names["A"]["n_pages"] == 2 and names["B"]["n_pages"] == 1
    assert sum(s["views"] for s in g["series"]) == 60 * 20 or g["series"][-1]["views"] == 60 * (today.weekday() + 1)
    one = client.get("/api/stats?scope=group:A&gran=month").json
    assert one["n_pages"] == 2 and one["series"][-1]["views"] == 30 * min(20, today.day)
    p = client.get("/api/stats?scope=page:s2&gran=day&n=7").json
    assert p["n_pages"] == 1 and p["series"][-1]["views"] == 30 and len(p["series"]) == 7
    assert p["series"][-1]["followers"] == 3000


def test_auto_refresh_from_scheduler(pages, fake, monkeypatch):
    db.put("stats_last", 0)
    engine._tick()
    assert _wait(lambda: int(db.get("stats_last") or 0) > 0, 10)
    assert not stats.due()  # vừa cập nhật → chưa tới lượt
    r = engine  # noqa
    assert db.q("SELECT COUNT(*) n FROM stats_daily", one=True)["n"] > 0


def test_refresh_api(client, pages, fake):
    r = client.post("/api/stats/refresh", json={})
    assert r.status_code == 200
    assert _wait(lambda: not stats.progress()["running"] and int(db.get("stats_last") or 0) > 0, 10)


def test_week_month_compare_like_for_like(client):
    db.x("INSERT INTO pages(id,name,token,enabled,followers) VALUES('w1','W','',1,10)")
    for back in range(70):
        _put("w1", (date.today() - timedelta(days=back)).isoformat(), views=10)
    for g in ("week", "month"):
        r = client.get(f"/api/stats?gran={g}").json
        assert r["kpi"]["views"]["delta"] == 0.0, g  # tuần/tháng mới đi k ngày → so với k ngày đầu kỳ trước
        assert r["like_for_like"]


def test_rows_have_post_times_and_default_sort_by_engagement(client):
    now = int(time.time())
    for i in range(3):
        db.x("INSERT INTO pages(id,name,token,enabled,grp) VALUES(?,?,?,1,'G')", (f"t{i}", f"T{i}", ""))
        _put(f"t{i}", date.today().isoformat(), engage=[5, 50, 20][i], views=[900, 10, 10][i])
    db.x("INSERT INTO stats_posts(id,page_id,created,day) VALUES('a','t0',?,?)", (now - 7200, date.today().isoformat()))
    pid = db.add_post("t1", "fb", "text", {}, now - 100)
    db.x("UPDATE posts SET status='done', done_at=? WHERE id=?", (now - 60, pid))
    db.add_post("t2", "fb", "text", {}, now + 3600)
    rows = client.get("/api/stats?gran=day").json["rows"]
    assert [r["name"] for r in rows] == ["T1", "T2", "T0"]  # tương tác nhiều nhất lên đầu
    by = {r["name"]: r for r in rows}
    assert by["T0"]["last_post"] == now - 7200 and by["T1"]["last_post"] == now - 60 and by["T2"]["last_post"] is None
    assert by["T2"]["next_post"] == now + 3600 and by["T0"]["next_post"] is None
    g = client.get("/api/stats?gran=day&by=group").json["rows"][0]
    assert g["last_post"] == now - 60 and g["next_post"] == now + 3600


# ---------------- 2.1.1: số "hôm nay" tạm tính khi Facebook chưa chốt ----------------
def _mid(d):
    from datetime import datetime
    return int(datetime.combine(d, datetime.min.time()).timestamp())


def _seed_rt():
    db.x("INSERT INTO pages(id,name,token,enabled,followers) VALUES('r0','R0','',1,13)")
    today, yday = date.today(), date.today() - timedelta(days=1)
    _put("r0", yday.isoformat(), views=100, reach=80, engage=4, video=40, follows=1, unfollows=0)
    _put("r0", today.isoformat(), views=0, reach=0, engage=0, video=0, follows=0, unfollows=0)  # Facebook chưa chốt
    db.x("INSERT INTO stats_posts(id,page_id,created,day,views) VALUES('A','r0',?,?,80)", (_mid(yday) + 3600, yday.isoformat()))
    db.x("INSERT INTO stats_posts(id,page_id,created,day,views) VALUES('B','r0',?,?,30)", (_mid(today) + 60, today.isoformat()))
    db.x("INSERT INTO stats_posts(id,page_id,created,day,views) VALUES('C','r0',?,?,9)",
         (_mid(today) - 9 * 86400, (today - timedelta(days=9)).isoformat()))
    for pid, d, v, re in [("A", yday, 50, 2), ("A", today, 80, 3), ("B", today, 30, 5), ("C", today, 9, 1)]:
        db.x("INSERT INTO stats_post_daily(post_id,page_id,day,views,reactions,comments,shares) VALUES(?,?,?,?,?,0,0)",
             (pid, "r0", d.isoformat(), v, re))
    for t, f in [(_mid(today) - 600, 10), (_mid(today) + 600, 12), (_mid(today) + 700, 13)]:
        db.x("INSERT INTO stats_snap(page_id, at, followers) VALUES('r0',?,?)", (t, f))
    return today


def test_today_estimated_from_posts_when_facebook_not_final(client):
    _seed_rt()
    r = client.get("/api/stats?scope=page:r0&gran=day").json
    k = r["kpi"]
    # A: 80−50 = 30 (+1 cảm xúc), B: đăng hôm nay 30 (+5), C: chưa có mốc hôm trước → không tính
    assert k["views"]["value"] == 60 and k["views"]["est"] and not k["views"]["pending"]
    assert k["views"]["delta"] == 20.0  # so với số tạm tính hôm qua (A đăng hôm qua: 50)
    assert k["engage"]["value"] == 6 and k["engage"]["est"]
    assert k["net"]["value"] == 3 and k["net"]["est"]
    assert k["reach"]["pending"] and k["reach"]["delta"] is None and k["video"]["pending"]
    assert set(r["pending"]) == {"views", "reach", "engage", "video"}
    assert r["est_series"][-1] == ["views", "engage", "net"] and r["est_series"][-2] == []
    assert r["series"][-2]["views"] == 100  # hôm qua: số chính thức của Facebook, không bị thay
    row = r["rows"][0]
    assert row["views"] == 60 and row["est"] == ["views", "engage", "net"]


def test_official_numbers_replace_estimate(client):
    today = _seed_rt()
    # Facebook tính dở ngày giờ Mỹ: số chính thức nhỏ hơn số tạm tính → giữ số tạm tính (lớn hơn)
    _put("r0", today.isoformat(), views=20, reach=11, engage=1)
    k = client.get("/api/stats?scope=page:r0&gran=day").json["kpi"]
    assert k["views"]["value"] == 60 and k["views"]["est"]
    assert k["reach"]["partial"] and not k["reach"]["pending"] and k["reach"]["value"] == 11 and k["reach"]["delta"] is None
    # số chính thức lớn hơn → dùng số chính thức
    _put("r0", today.isoformat(), views=500, engage=20)
    k = client.get("/api/stats?scope=page:r0&gran=day").json["kpi"]
    assert k["views"]["value"] == 500 and not k["views"]["est"] and k["views"]["partial"] and k["views"]["delta"] is None
    assert k["video"]["pending"]
    # tuần / tháng: không có trạng thái chờ
    w = client.get("/api/stats?scope=page:r0&gran=week").json
    assert w["pending"] == [] and w["kpi"]["views"]["value"] >= 500


def test_collect_snapshots_post_metrics_per_day(pages, fake):
    stats.collect_all(engine.usable_pages(), "test")
    r = db.q("SELECT * FROM stats_post_daily WHERE post_id='p1_5'", one=True)
    assert r and r["day"] == date.today().isoformat() and r["reactions"] == 7


def test_today_uses_realtime_slots_when_no_baseline(client):
    """Pro: vừa xoá / nạp lại dữ liệu → chưa có mốc từng bài của hôm qua; Đo lường lấy số Realtime 5 phút đã đo."""
    db.x("INSERT INTO pages(id,name,token,enabled,followers) VALUES('r1','R1','',1,620)")
    today = date.today()
    _put("r1", today.isoformat(), views=0, reach=0, engage=0, video=0, follows=0, unfollows=0)  # Facebook chưa chốt
    # bài cũ: chỉ có ảnh chụp hôm nay → cách tính cũ không tính được
    db.x("INSERT INTO stats_posts(id,page_id,created,day,views) VALUES('O','r1',?,?,9000)",
         (_mid(today) - 5 * 86400, (today - timedelta(days=5)).isoformat()))
    db.x("INSERT INTO stats_post_daily(post_id,page_id,day,views,reactions,comments,shares) VALUES('O','r1',?,9000,10,0,0)",
         (today.isoformat(),))
    for i, (v, r, f) in enumerate([(1200, 30, 2), (800, 10, -1), (2000, 40, 3)]):
        db.x("INSERT INTO rt_slots(page_id,slot,views,reactions,comments,shares,followers,fdelta,new_posts) "
             "VALUES('r1',?,?,?,1,1,620,?,0)", (_mid(today) + 300 * (i + 1), v, r, f))
    # slot của hôm qua không được cộng vào hôm nay
    db.x("INSERT INTO rt_slots(page_id,slot,views,reactions,comments,shares,followers,fdelta,new_posts) "
         "VALUES('r1',?,99999,0,0,0,620,0,0)", (_mid(today) - 300,))
    k = client.get("/api/stats?scope=page:r1&gran=day").json["kpi"]
    assert k["views"]["value"] == 4000 and k["views"]["est"]
    assert k["engage"]["value"] == 86 and k["engage"]["est"]
    assert k["net"]["value"] == 4 and k["net"]["est"]
