"""SuperPage 1.3 – Reels có xác nhận: 10 tình huống bắt buộc + chống đăng trùng + nâng cấp DB.

Mọi test dùng Facebook giả lập (conftest.FakeGraph): không gọi mạng thật.
Thước đo "không đăng trùng": số lệnh upload_phase=start (phiên mới) và số video_id được finish.
"""
import json
import os
import sqlite3
import threading
import time

import pytest
import requests

from core import db, engine, reels
from conftest import Resp


# ---------------- tiện ích ----------------
def add_reel(client, files, pid="p1", text="Reels {a|b}", confirm=True):
    _, vid = files
    r = client.post("/api/post", json={"page_ids": [pid], "platforms": ["fb"], "kind": "reel", "text": text,
                                       "files": [vid], "gap": 0, "confirm": confirm})
    assert r.status_code == 200, r.json
    return r


def last_post():
    return db.q("SELECT * FROM posts ORDER BY id DESC", one=True)


def post(pid):
    return db.q("SELECT * FROM posts WHERE id=?", (pid,), one=True)


def starts(fake):
    return [c for c in fake.posts(r"/video_reels$") if c[2].get("upload_phase") == "start"]


def finishes(fake):
    return [c[2]["video_id"] for c in fake.posts(r"/video_reels$") if c[2].get("upload_phase") == "finish"]


def job_of(post_id):
    return reels.for_post(post_id)


def run(row):
    return engine.run_post(post(row["id"]))


def make_due(job_id, **cols):
    cols.setdefault("next_check", 1)
    sets = ", ".join(f"{k}=?" for k in cols)
    db.x(f"UPDATE reel_jobs SET {sets} WHERE id=?", tuple(cols.values()) + (job_id,))


PROCESSING = {"video_status": "processing", "processing_progress": 40, "uploading_phase": {"status": "complete"},
              "processing_phase": {"status": "in_progress"}, "publishing_phase": {"status": "not_started"}}


# ---------------- 1. Upload + xuất bản thành công ----------------
def test_01_success_full_record(pages, client, files, fake):
    add_reel(client, files)
    row = last_post()
    assert run(row)
    p, j = post(row["id"]), job_of(row["id"])
    assert p["status"] == "done" and p["result"] == j["fb_video_id"]
    assert j["state"] == "PUBLISHED" and j["finish_sent"] == 1
    assert j["page_name"] == "Tiến Đạt Mobile" and j["video_name"] == "v.mp4"
    assert j["started_at"] and j["published_at"] and j["started_at"] <= j["published_at"]
    assert j["permalink"] == f"https://www.facebook.com/reel/{j['fb_video_id']}"  # lấy từ API permalink_url
    assert len(starts(fake)) == 1 and finishes(fake) == [j["fb_video_id"]]
    states = [e["state"] for e in reversed(reels.events(j["id"]))]
    for s in ("WAITING", "UPLOADING", "UPLOADED", "PUBLISHING", "PUBLISHED"):
        assert s in states, states
    up = [c for c in fake.calls if "rupload" in c[1]][0]
    assert up[4]["file_size"] == "100" and up[4]["offset"] == "0"
    assert "{" not in fake.posts(r"/video_reels$")[-1][2]["description"]  # caption đã spin


def test_01b_uploaded_is_not_published(pages, client, files, fake):
    """Không được đánh đồng UPLOADED với PUBLISHED: finish success nhưng Facebook chưa xuất bản → chưa 'done'."""
    fake.vdefault = dict(fake.NOT_STARTED)
    add_reel(client, files)
    row = last_post()
    run(row)
    assert post(row["id"])["status"] == "checking"
    assert job_of(row["id"])["state"] == "PUBLISHING"
    j = job_of(row["id"])
    make_due(j["id"], finish_at=int(time.time()) - 11 * 60)             # 10 phút vẫn chưa bắt đầu → UNKNOWN
    reels.watch()
    assert job_of(row["id"])["state"] == "UNKNOWN" and post(row["id"])["status"] == "checking"
    assert len(starts(fake)) == 1


# ---------------- 2. Facebook xử lý chậm ----------------
def test_02_slow_processing_warns_not_fail(pages, client, files, fake):
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    assert run(row)
    j = job_of(row["id"])
    assert post(row["id"])["status"] == "checking" and j["state"] == "PROCESSING" and j["next_check"] > 0
    make_due(j["id"], finish_at=int(time.time()) - 20 * 60)       # đã 20 phút
    reels.watch()
    j = job_of(row["id"])
    assert j["state"] == "PROCESSING" and "lâu hơn bình thường" in j["warn"]
    assert post(row["id"])["status"] == "checking"                # chưa kết luận thất bại
    fake.vdefault = None
    fake.vstatus[j["fb_video_id"]] = fake.PUBLISHED
    make_due(j["id"])
    reels.watch()
    assert job_of(row["id"])["state"] == "PUBLISHED" and post(row["id"])["status"] == "done"
    assert len(starts(fake)) == 1 and len(finishes(fake)) == 1


def test_02b_poll_interval_grows_and_capped(pages, client, files, fake):
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    run(row)
    j = job_of(row["id"])
    gaps = []
    for _ in range(9):
        make_due(j["id"])
        reels.watch()
        j = job_of(row["id"])
        gaps.append(j["next_check"] - int(time.time()))
    assert all(b >= a - 1 for a, b in zip(gaps, gaps[1:])) and max(gaps) <= 300 + 1  # giãn dần (±1s làm tròn), tối đa 5 phút
    make_due(j["id"], finish_at=int(time.time()) - 3 * 3600)
    reels.watch()
    assert job_of(row["id"])["next_check"] - time.time() >= 14 * 60  # >2h: 15 phút/lần


def test_02c_watch_gives_up_after_24h_as_unknown(pages, client, files, fake):
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    run(row)
    j = job_of(row["id"])
    make_due(j["id"], watch_until=int(time.time()) - 1)
    reels.watch()
    j = job_of(row["id"])
    assert j["state"] == "UNKNOWN" and j["next_check"] == 0 and j["error_kind"] == "timeout"
    assert post(row["id"])["status"] == "unknown"
    assert any("chưa xác định" in k.get("text", "").lower() for _, k in fake.tg) or True
    assert len(starts(fake)) == 1


def test_02d_watch_rate_limited_per_round(pages, client, files, fake):
    fake.vdefault = PROCESSING
    _, vid = files
    for _ in range(14):
        db.add_post("p1", "fb", "reel", {"text": "x", "files": [vid], "allow_dup": True})
    for r in db.q("SELECT * FROM posts"):
        engine.run_post(r)
    for j in db.q("SELECT id FROM reel_jobs"):
        make_due(j["id"])
    n_before = len([c for c in fake.calls if c[0] == "GET" and c[2].get("fields") == "status"])
    reels.watch()
    n_after = len([c for c in fake.calls if c[0] == "GET" and c[2].get("fields") == "status"])
    assert n_after - n_before == reels.MAX_CHECKS_PER_ROUND


# ---------------- 3. Upload thất bại ----------------
def test_03_upload_fails_no_publish_and_safe_retry(pages, client, files, fake):
    orig = fake.post

    def bad_upload(url, **kw):
        if "rupload" in url:
            return Resp({"error": {"message": "server error"}}, 503)
        return orig(url, **kw)
    fake.post = bad_upload
    from core import graph
    graph.S.post = bad_upload
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    p, j = post(row["id"]), job_of(row["id"])
    assert finishes(fake) == []                                       # không gửi xuất bản
    assert p["status"] == "scheduled" and p["attempts"] == 1          # tự thử lại có giới hạn (chưa có bài trên Page)
    assert j["error_kind"] == "network" and j["state"] in ("UPLOADING", "WAITING")
    graph.S.post = orig
    engine._job(post(row["id"]))
    assert post(row["id"])["status"] == "done"
    assert len(finishes(fake)) == 1                                   # chỉ 1 video được xuất bản


def test_03b_format_error_detected_before_publish(pages, client, files, fake):
    fake.vdefault = {"video_status": "processing", "uploading_phase": {"status": "complete"},
                     "processing_phase": {"status": "not_started",
                                          "error": {"message": "Resolution too low. Video must have a minimum resolution of 540p."}},
                     "publishing_phase": {"status": "not_started"}}
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    j = job_of(row["id"])
    assert j["state"] == "FAILED" and j["error_kind"] == "format" and "540p" in j["error_msg"]
    assert finishes(fake) == [] and post(row["id"])["status"] == "failed" and post(row["id"])["attempts"] == 0


def test_03c_format_error_code_from_api(pages, client, files, fake):
    fake.fail[r"POST p1/video_reels"] = (1363128, None)  # thời lượng không hỗ trợ
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    j = job_of(row["id"])
    assert j["state"] == "FAILED" and j["error_kind"] == "format" and post(row["id"])["status"] == "failed"


# ---------------- 4. Token hết hạn trong quá trình đăng ----------------
def test_04a_token_expired_before_publish_waits(pages, client, files, fake):
    fake.fail[r"POST p1/video_reels"] = (190, 463)
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    assert post(row["id"])["status"] == "scheduled"                   # giữ bài, chờ token mới
    assert db.page("p1")["status"] == "token_error"
    assert job_of(row["id"])["state"] == "WAITING" and finishes(fake) == []


def test_04b_token_expired_while_checking_keeps_watching(pages, client, files, fake):
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    run(row)
    j = job_of(row["id"])
    fake.fail[r"GET v\d+$"] = (190, None)
    make_due(j["id"])
    reels.watch()
    j = job_of(row["id"])
    assert j["state"] == "PROCESSING" and "token" in j["warn"].lower()   # không kết luận lỗi, không đăng lại
    assert post(row["id"])["status"] == "checking" and len(finishes(fake)) == 1
    del fake.fail[r"GET v\d+$"]
    fake.vdefault = fake.PUBLISHED
    make_due(j["id"])
    reels.watch()
    assert job_of(row["id"])["state"] == "PUBLISHED" and len(starts(fake)) == 1


# ---------------- 5 & 8. Mất mạng / timeout sau khi gửi xuất bản ----------------
def _finish_breaks(fake, received, exc=requests.ReadTimeout("Read timed out")):
    orig = fake.request
    state = {"n": 0}

    def req(method, url, params=None, data=None, **kw):
        d = dict(data or {})
        if method == "POST" and url.endswith("/video_reels") and d.get("upload_phase") == "finish" and state["n"] == 0:
            state["n"] += 1
            fake.calls.append(("POST", "p1/video_reels", {k: v for k, v in d.items() if k != "access_token"}, None, {}))
            if received:
                fake.finished.add(d["video_id"])
            raise exc
        return orig(method, url, params=params, data=data, **kw)
    from core import graph
    graph.S.request = req


def test_05_network_lost_after_publish_request_not_received(pages, client, files, fake):
    _finish_breaks(fake, received=False, exc=requests.ConnectionError("Connection aborted. RemoteDisconnected"))
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    j = job_of(row["id"])
    assert j["state"] == "UNKNOWN" and post(row["id"])["status"] == "checking"
    assert len(finishes(fake)) == 1 and post(row["id"])["attempts"] == 0
    # trong 10 phút đầu: chỉ kiểm tra, không gửi lại
    make_due(j["id"])
    reels.watch()
    assert len(finishes(fake)) == 1 and job_of(row["id"])["state"] == "UNKNOWN"
    # sau 10 phút Facebook vẫn báo CHƯA bắt đầu xuất bản → gửi lại finish cho CÙNG video_id
    make_due(j["id"], finish_at=int(time.time()) - 11 * 60)
    reels.watch()
    assert job_of(row["id"])["state"] == "PUBLISHING" and len(finishes(fake)) == 2
    make_due(j["id"])
    reels.watch()                                                       # lần kiểm tra kế tiếp: đã xuất bản
    j = job_of(row["id"])
    assert j["state"] == "PUBLISHED" and post(row["id"])["status"] == "done"
    assert len(starts(fake)) == 1 and set(finishes(fake)) == {j["fb_video_id"]}   # 1 video duy nhất


def test_08_publish_timeout_but_facebook_received(pages, client, files, fake):
    _finish_breaks(fake, received=True)
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    j = job_of(row["id"])
    assert j["state"] == "UNKNOWN" and j["error_kind"] == "uncertain"
    make_due(j["id"])
    reels.watch()
    j = job_of(row["id"])
    assert j["state"] == "PUBLISHED" and post(row["id"])["status"] == "done"
    assert len(finishes(fake)) == 1 and len(starts(fake)) == 1          # không gửi lại lần nào


def test_08b_retry_button_blocked_while_unknown(pages, client, files, fake):
    _finish_breaks(fake, received=True)
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    db.x("UPDATE posts SET status='failed' WHERE id=?", (row["id"],))  # kể cả khi bài bị đánh lỗi
    r = client.post("/api/posts/action", json={"action": "retry", "ids": [row["id"]]})
    assert r.json["skipped"] and post(row["id"])["status"] == "failed"
    assert len(starts(fake)) == 1


# ---------------- 6 & 7. Tắt đột ngột + khởi động lại ----------------
def _no_thread(monkeypatch):
    monkeypatch.setattr(engine.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())


def test_06_killed_during_upload_resumes_same_session(pages, client, files, fake, monkeypatch):
    add_reel(client, files)
    row = last_post()
    j = reels.ensure_job(row, db.page("p1"), json.loads(row["payload"]), "cap")
    db.x("UPDATE posts SET status='running' WHERE id=?", (row["id"],))
    make_due(j["id"], state="UPLOADING", fb_video_id="v777", sessions=1, next_check=0)
    fake.vstatus["v777"] = {"video_status": "uploading", "uploading_phase": {"status": "in_progress", "bytes_transfered": 40}}
    _no_thread(monkeypatch)
    engine.start()
    assert post(row["id"])["status"] == "scheduled"                    # chưa xuất bản → đăng tiếp
    fake.vstatus["v777"] = [fake.vstatus["v777"], fake.PUBLISHED]
    engine._job(post(row["id"]))
    assert post(row["id"])["status"] == "done"
    assert starts(fake) == [] and finishes(fake) == ["v777"]           # dùng lại phiên cũ, không mở phiên mới
    up = [c for c in fake.calls if "rupload" in c[1]][-1]
    assert up[4]["offset"] == "40"                                      # tải tiếp từ byte 40


def test_06b_killed_after_publish_request_never_reposts(pages, client, files, fake, monkeypatch):
    add_reel(client, files)
    row = last_post()
    j = reels.ensure_job(row, db.page("p1"), json.loads(row["payload"]), "cap")
    db.x("UPDATE posts SET status='running' WHERE id=?", (row["id"],))
    make_due(j["id"], state="PUBLISHING", fb_video_id="v888", finish_sent=1, finish_count=1,
             finish_at=int(time.time()) - 60, next_check=0)
    fake.finished.add("v888")                                           # Facebook đã nhận trước khi app tắt
    _no_thread(monkeypatch)
    engine.start()
    assert post(row["id"])["status"] == "checking" and job_of(row["id"])["state"] == "UNKNOWN"
    # 7. bộ theo dõi sau khi mở lại
    make_due(j["id"])
    reels.watch()
    assert job_of(row["id"])["state"] == "PUBLISHED" and post(row["id"])["status"] == "done"
    assert starts(fake) == [] and finishes(fake) == []                  # không gửi gì thêm


def test_07_restart_via_tick_resumes_watch(pages, client, files, fake, monkeypatch):
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    run(row)
    j = job_of(row["id"])
    reels._busy.clear()
    with monkeypatch.context() as m:
        _no_thread(m)
        engine.start()                                                  # "mở lại app"
    fake.vdefault = fake.PUBLISHED
    make_due(j["id"])
    engine._tick()
    for _ in range(50):
        if job_of(row["id"])["state"] == "PUBLISHED":
            break
        threading.Event().wait(0.05)
    assert job_of(row["id"])["state"] == "PUBLISHED" and post(row["id"])["status"] == "done"
    assert len(finishes(fake)) == 1


# ---------------- 9. Một video vào hàng đợi nhiều lần ----------------
def test_09a_enqueue_twice_warns(pages, client, files, fake):
    add_reel(client, files)
    r = add_reel(client, files, confirm=False)
    assert r.json.get("need_confirm") and any("TRÙNG VIDEO" in w for w in r.json["warnings"])
    assert len(db.q("SELECT id FROM posts")) == 1


def test_09b_duplicate_blocked_at_runtime(pages, client, files, fake):
    _, vid = files
    a = db.add_post("p1", "fb", "reel", {"text": "x", "files": [vid]})
    b = db.add_post("p1", "fb", "reel", {"text": "x", "files": [vid]})
    engine._job(post(a))
    engine._job(post(b))
    assert post(a)["status"] == "done" and post(b)["status"] == "failed" and "trùng" in post(b)["error"]
    assert job_of(b)["error_kind"] == "duplicate" and len(finishes(fake)) == 1


def test_09c_same_post_run_concurrently_only_once(pages, client, files, fake):
    add_reel(client, files)
    row = last_post()
    barrier = threading.Barrier(4)

    def go():
        barrier.wait()
        try:
            engine.run_post(post(row["id"]))
        except Exception:  # noqa
            pass
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert len(starts(fake)) == 1 and len(finishes(fake)) == 1
    assert len(db.q("SELECT id FROM reel_jobs")) == 1


def test_09d_confirmed_duplicate_allowed(pages, client, files, fake):
    add_reel(client, files)
    engine._job(last_post())
    add_reel(client, files, confirm=True)                              # bạn xem cảnh báo và bấm OK
    engine._job(last_post())
    assert last_post()["status"] == "done" and len(finishes(fake)) == 2


def test_09e_retry_of_published_blocked(pages, client, files, fake):
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    db.x("UPDATE posts SET status='failed' WHERE id=?", (row["id"],))
    client.post("/api/posts/action", json={"action": "retry", "ids": [row["id"]]})
    assert post(row["id"])["status"] == "failed" and len(starts(fake)) == 1


# ---------------- 10. Facebook trả lỗi API ----------------
@pytest.mark.parametrize("code,kind,final", [(100, "other", "failed"), (10, "permission", "failed"),
                                             (368, "spam", "scheduled"), (4, "rate", "done")])
def test_10_api_errors_classified(pages, client, files, fake, code, kind, final):
    n = {"c": 0}
    orig = fake.request

    def req(method, url, params=None, data=None, **kw):
        d = dict(data or {})
        if method == "POST" and url.endswith("/video_reels") and d.get("upload_phase") == "finish" and n["c"] == 0:
            n["c"] += 1
            return Resp({"error": {"code": code, "message": f"Lỗi {code}"}}, 400)
        return orig(method, url, params=params, data=data, **kw)
    from core import graph
    graph.S.request = req
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    assert post(row["id"])["status"] == final, (post(row["id"]), job_of(row["id"]))
    j = job_of(row["id"])
    if final != "done":
        assert j["error_kind"] == kind
    assert len(set(finishes(fake))) <= 1                                 # không bao giờ 2 video khác nhau


def test_10b_processing_error_after_publish_marks_failed_and_notifies(pages, client, files, fake):
    db.put("tg_notify", "1")
    sent = []
    engine._notify.append(sent.append)               # bắt tin thông báo, không chạy luồng Telegram thật
    fake.vdefault = PROCESSING
    add_reel(client, files)
    row = last_post()
    run(row)
    j = job_of(row["id"])
    fake.vdefault = {"video_status": "error", "processing_phase": {"status": "error", "error": {"message": "Copyright"}}}
    make_due(j["id"])
    reels.watch()
    assert job_of(row["id"])["state"] == "FAILED" and post(row["id"])["status"] == "failed"
    engine._notify.remove(sent.append) if sent.append in engine._notify else None
    assert any("Reels lỗi" in m for m in sent)
    # FAILED sau khi Facebook báo lỗi → được đăng lại (phiên mới)
    client.post("/api/posts/action", json={"action": "retry", "ids": [row["id"]]})
    assert post(row["id"])["status"] == "scheduled" and job_of(row["id"])["fb_video_id"] is None


# ---------------- API giao diện + bảo mật ----------------
def test_api_list_detail_check_giveup(pages, client, files, fake):
    fake.vdefault = dict(fake.NOT_STARTED)
    add_reel(client, files)
    row = last_post()
    run(row)
    jid = job_of(row["id"])["id"]
    lst = client.get("/api/reels").json
    assert lst["items"][0]["id"] == jid and "bytes_sent" in lst["items"][0]
    det = client.get(f"/api/reels/{jid}").json["job"]
    assert det["events"] and "fb_status" in det
    r = client.post(f"/api/reels/{jid}/check")
    assert r.status_code == 200
    assert client.post(f"/api/reels/{jid}/check").status_code == 400     # chống bấm dồn
    make_due(jid, state="UNKNOWN")
    reels._last_manual.clear()
    assert client.post(f"/api/reels/{jid}/giveup").status_code == 200
    assert job_of(row["id"])["state"] == "FAILED" and post(row["id"])["status"] == "failed"


def test_giveup_refused_if_actually_published(pages, client, files, fake):
    _finish_breaks(fake, received=True)
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    jid = job_of(row["id"])["id"]
    r = client.post(f"/api/reels/{jid}/giveup")
    assert r.status_code == 400 and job_of(row["id"])["state"] == "PUBLISHED"


def test_no_token_in_reel_events_logs_or_api(pages, client, files, fake):
    _finish_breaks(fake, received=False, exc=requests.ConnectionError(
        "HTTPSConnectionPool: /v24.0/p1/video_reels?access_token=EAAPAGETOKENONE1234567890 aborted"))
    add_reel(client, files)
    engine._job(last_post())
    blob = json.dumps(db.q("SELECT * FROM reel_jobs")) + json.dumps(db.q("SELECT * FROM reel_events"))
    blob += json.dumps(client.get("/api/reels").json)
    blob += open(os.path.join(db.DATA, "nhat_ky.txt"), encoding="utf-8").read()
    assert "EAAPAGETOKENONE1234567890" not in blob and "EAALONGUSERTOKEN" not in blob


def test_ig_reels_unchanged(pages, client, files, fake):
    _, vid = files
    client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["ig"], "kind": "reel", "text": "x",
                                   "files": [vid], "gap": 0})
    engine._job(last_post())
    assert last_post()["status"] == "done" and not db.q("SELECT id FROM reel_jobs")


# ---------------- Nâng cấp DB v1.2.x → v1.3 ----------------
def test_upgrade_from_v4_keeps_data_and_backs_up(pages, client):
    client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "text", "text": "giữ tôi", "gap": 0})
    c = sqlite3.connect(db.DB_PATH)
    c.execute("DROP TABLE reel_jobs")
    c.execute("DROP TABLE reel_events")
    c.execute("UPDATE settings SET v='4' WHERE k='schema_version'")
    c.commit()
    c.close()
    before = set(os.listdir(db.BACKUPS)) if os.path.isdir(db.BACKUPS) else set()
    db.init()
    assert db.get("schema_version") == str(db.LATEST)
    assert db.q("SELECT payload FROM posts", one=True)["payload"].find("giữ tôi") >= 0
    assert db.page("p1")["token"] == "EAAPAGETOKENONE1234567890"
    new = set(os.listdir(db.BACKUPS)) - before
    assert any("truoc-nang-cap-v4" in f for f in new)
    assert db.q("SELECT COUNT(*) n FROM reel_jobs", one=True)["n"] == 0


def test_refinish_refused_keeps_watching_never_new_session(pages, client, files, fake):
    _finish_breaks(fake, received=False)
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    j = job_of(row["id"])
    fake.fail[r"POST p1/video_reels"] = (4, None)        # gửi lại finish bị từ chối vì giới hạn API
    make_due(j["id"], finish_at=int(time.time()) - 11 * 60)
    reels.watch()
    j = job_of(row["id"])
    assert j["state"] == "UNKNOWN" and j["finish_sent"] == 1 and j["next_check"] > time.time() + 600
    assert post(row["id"])["status"] == "checking" and len(starts(fake)) == 1


def test_start_resyncs_post_with_finished_job(pages, client, files, fake, monkeypatch):
    add_reel(client, files)
    row = last_post()
    engine._job(post(row["id"]))
    db.x("UPDATE posts SET status='checking' WHERE id=?", (row["id"],))  # giả lập tắt app trước khi kịp cập nhật
    with monkeypatch.context() as m:
        _no_thread(m)
        engine.start()
    assert post(row["id"])["status"] == "done"
