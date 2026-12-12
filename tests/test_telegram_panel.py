"""Bảng điều khiển Telegram (3.1): màn hình nút bấm, tạm dừng lịch, chọn nhóm khi đăng, cảnh báo bùng view."""
import time

from core import db, engine, realtime, telegram


def _setup():
    db.put("tg_token", "1:x")
    db.put("tg_chat_ids", "42")


def msg(t, uid=42):
    return {"chat": {"id": uid, "type": "private"}, "from": {"id": uid}, "text": t}


def cb(data, uid=42):
    return {"id": "q1", "from": {"id": uid}, "data": data,
            "message": {"message_id": 5, "chat": {"id": uid}, "text": "🏠 SuperPage Pro"}}


def _last_text(fake, method=None):
    for m, k in reversed(fake.tg):
        if (method is None or m == method) and "text" in k and m != "answerCallbackQuery":
            return k["text"]
    return ""


def test_every_view_renders(pages, fake):
    _setup()
    pid = db.pages()[0]["id"]
    for v, a in (("home", ""), ("rt", ""), ("rt", "page:" + pid), ("stats", ""), ("queue", ""), ("pages", "0"),
                 ("groups", ""), ("page", pid), ("health", ""), ("safe", ""), ("cmt", ""), ("jobs", ""),
                 ("notify", ""), ("update", "")):
        text, rows = telegram.VIEWS[v](a)
        assert text and "❌ Không mở được" not in text, v
        for row in rows:
            for label, data in row:
                assert len(data.encode()) <= 64, (v, data)


def test_menu_and_buttons_edit_in_place(pages, fake):
    _setup()
    telegram.handle(msg("/menu"))
    m, k = [x for x in fake.tg if x[0] == "sendMessage"][-1]
    assert "SuperPage Pro" in k["text"] and k["parse_mode"] == "HTML" and k["reply_markup"]["inline_keyboard"]
    telegram.handle(msg("🏠 Bảng điều khiển"))  # nút bàn phím
    assert "SuperPage Pro" in _last_text(fake)
    n = len(fake.tg)
    telegram.handle_cb(cb("v:rt"))
    calls = [x[0] for x in fake.tg[n:]]
    assert "editMessageText" in calls and "answerCallbackQuery" in calls
    assert "Realtime" in [k for m, k in fake.tg[n:] if m == "editMessageText"][0]["text"]


def test_button_from_stranger_is_refused(pages, fake):
    _setup()
    telegram.handle_cb(cb("a:pause", uid=99))
    assert not engine.paused()
    ans = [k for m, k in fake.tg if m == "answerCallbackQuery"][-1]
    assert ans["show_alert"] and "chưa được phép" in ans["text"]


def test_pause_stops_posting_and_resume(pages, fake):
    _setup()
    telegram.handle_cb(cb("a:pause"))
    assert engine.paused() and db.get("sched_paused") == "1"
    pid = db.pages()[0]["id"]
    db.x("INSERT INTO posts(page_id, platform, kind, payload, run_at, status, created) VALUES(?,?,?,?,?,?,?)",
         (pid, "fb", "text", '{"text":"x"}', int(time.time()) - 600, "scheduled", int(time.time())))
    engine._tick()
    assert db.q("SELECT status FROM posts", one=True)["status"] == "scheduled"  # không đăng khi đang dừng
    assert db.q("SELECT run_at FROM posts", one=True)["run_at"] < time.time() - 500  # không bị giãn lại khi đang dừng
    telegram.handle(msg("/tieptuc"))
    assert not engine.paused()
    assert db.q("SELECT run_at FROM posts", one=True)["run_at"] > time.time()  # tiếp tục → giãn đều, không đăng dồn


def test_post_to_group_with_confirm(pages, fake):
    _setup()
    ps = db.pages()
    db.x("UPDATE pages SET grp='Shop' WHERE id=?", (ps[0]["id"],))
    telegram.handle(msg("/dang Xin chào nhóm"))
    assert not db.q("SELECT * FROM posts") and "Xác nhận" in _last_text(fake)
    telegram.handle_cb(cb("a:tg:g0"))
    assert "Shop" in [k for m, k in fake.tg if m == "editMessageText"][-1]["text"]
    telegram.handle_cb(cb("a:ok"))
    rows = db.q("SELECT page_id FROM posts WHERE source='telegram'")
    assert [r["page_id"] for r in rows] == [ps[0]["id"]]


def test_cancel_button_and_expired(pages, fake):
    _setup()
    telegram.handle(msg("/dang abc"))
    telegram.handle_cb(cb("a:no"))
    telegram.handle_cb(cb("a:ok"))
    assert not db.q("SELECT * FROM posts")


def test_toggle_page_and_settings_buttons(pages, fake):
    _setup()
    pid = db.pages()[0]["id"]
    telegram.handle_cb(cb("a:pe:" + pid))
    assert db.page(pid)["enabled"] == 0
    telegram.handle_cb(cb("a:pe:" + pid))
    assert db.page(pid)["enabled"] == 1
    telegram.handle_cb(cb("a:sp:can_than"))
    from core import safety
    assert all(db.get(k) == v for k, v in safety.PRESETS["can_than"].items())
    telegram.handle_cb(cb("a:ra:5000"))
    assert db.get("tg_rt_alert") == "5000"
    telegram.handle_cb(cb("a:cm:1"))
    assert db.get("comment_auto") == "1"
    telegram.handle(msg("/baocaogio 20:15"))
    assert db.get("tg_report_time") == "20:15"
    telegram.handle(msg("/baocaogio 25:99"))
    assert db.get("tg_report_time") == "20:15"


def test_retry_failed_needs_confirm(pages, fake):
    _setup()
    pid = db.pages()[0]["id"]
    now = int(time.time())
    db.x("INSERT INTO posts(page_id, platform, kind, payload, run_at, status, created, done_at, error) "
         "VALUES(?,?,?,?,?,?,?,?,?)", (pid, "fb", "text", '{"text":"x"}', now - 900, "failed", now - 900, now - 800, "lỗi mạng"))
    telegram.handle_cb(cb("a:retry"))
    assert db.q("SELECT status FROM posts", one=True)["status"] == "failed"
    telegram.handle_cb(cb("a:ok"))
    assert db.q("SELECT status FROM posts", one=True)["status"] == "scheduled"


def test_find_page(pages, fake):
    _setup()
    name = db.pages()[0]["name"]
    telegram.handle(msg("/tim " + name[:5].lower()))
    assert name in _last_text(fake) or name[:16] in str(fake.tg[-1])


def test_view_spike_alert_once(pages, fake):
    _setup()
    got = []
    realtime._alert_hooks[:] = [got.append]
    pid = db.pages()[0]["id"]
    now = int(time.time())
    db.x("INSERT INTO rt_slots(page_id, slot, views) VALUES(?,?,?)", (pid, now - now % 300, 6000))
    db.put("tg_rt_alert", "0")
    assert realtime.check_alerts(now) == [] and not got
    db.put("tg_rt_alert", "5000")
    assert len(realtime.check_alerts(now)) == 1 and "bùng view" in got[0] and "6,000" in got[0]
    assert realtime.check_alerts(now + 600) == [] and len(got) == 1  # không báo lặp trong 6 giờ
    realtime._alert_hooks[:] = []


def test_report_text_has_realtime(pages, fake):
    pid = db.pages()[0]["id"]
    now = int(time.time())
    db.x("INSERT INTO rt_slots(page_id, slot, views) VALUES(?,?,?)", (pid, now - now % 300, 1234))
    db.put("rt_last", now)
    assert "Realtime hôm nay" in engine.report_text(24)
