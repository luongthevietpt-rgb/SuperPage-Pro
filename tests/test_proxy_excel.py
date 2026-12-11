"""SuperPage 1.7 – Proxy cho từng Page, đăng hàng loạt bằng Excel, xuất báo lỗi."""
import json
import os
import tempfile
import time
from datetime import datetime, timedelta

import pytest
import requests

from core import db, engine, excel, graph, proxy
from test_bulk import mk_pages, mk_videos


# ---------------- Proxy ----------------
@pytest.mark.parametrize("line,url", [
    ("1.2.3.4:8080", "http://1.2.3.4:8080"),
    ("1.2.3.4:8080:user:p@ss", "http://user:p%40ss@1.2.3.4:8080"),
    ("user:pass@1.2.3.4:8080", "http://user:pass@1.2.3.4:8080"),
    ("user:pass:proxy.vn:3128", "http://user:pass@proxy.vn:3128"),
    ("socks5://u:p@5.6.7.8:1080", "socks5h://u:p@5.6.7.8:1080"),
    ("https://9.9.9.9:443", "http://9.9.9.9:443"),          # https:// của nhà cung cấp = proxy HTTP
    ("1.2.3.4 8080 u pw", "http://u:pw@1.2.3.4:8080"),
    ("1.2.3.4:8080 u:pw", "http://u:pw@1.2.3.4:8080"),
    ("1.2.3.4|8080|u|pw", "http://u:pw@1.2.3.4:8080"),
    ("1.2.3.4:8080@user:1234", "http://user:1234@1.2.3.4:8080"),
    ("u:p@ss@1.2.3.4:80", "http://u:p%40ss@1.2.3.4:80"),
    ('"1.2.3.4:80",', "http://1.2.3.4:80"),
    ("\ufeff1.2.3.4:80:u:p:q", "http://u:p%3Aq@1.2.3.4:80"),
    ("[2001:db8::1]:8080:u:p", "http://u:p@[2001:db8::1]:8080"),
    ("http://u:p@proxy.vn:8000/", "http://u:p@proxy.vn:8000"),
])
def test_parse(line, url):
    assert proxy.parse(line) == url


@pytest.mark.parametrize("bad", ["1.2.3.4", "1.2.3.4:99999", "ftp://1.2.3.4:21", "a:b:c", "bad line here"])
def test_parse_bad(bad):
    with pytest.raises(proxy.ProxyError):
        proxy.parse(bad)


def test_add_encrypted_dedup_and_label(client):
    r = client.post("/api/proxies/add", json={"text": "1.1.1.1:80:u:secretpw\n1.1.1.1:80:u:secretpw\nxx\n2.2.2.2:81"}).json
    assert r["added"] == 2 and r["dup"] == 1 and len(r["errors"]) == 1
    raw = db.q("SELECT url, label FROM proxies ORDER BY id")
    assert all("secretpw" not in x["url"] for x in raw)                # mật khẩu proxy được mã hoá
    assert raw[0]["label"] == "http://u:•••@1.1.1.1:80"
    items = client.get("/api/proxies").json["items"]
    assert "url" not in items[0] and items[0]["label"].endswith("1.1.1.1:80")


def test_assign_even_and_fill(client):
    pids = mk_pages(10)
    proxy.add("1.1.1.1:80\n2.2.2.2:80\n3.3.3.3:80")
    r = client.post("/api/proxies/action", json={"action": "assign", "page_ids": pids, "mode": "even"}).json
    assert r["assigned"] == 10 and (r["min"], r["max"]) == (3, 4)
    loads = sorted(x["n_pages"] for x in proxy.all_proxies())
    assert loads == [3, 3, 4]
    more = mk_pages(0) or []
    db.x("INSERT INTO pages(id,name,token,enabled) VALUES('z1','Z1','',1),('z2','Z2','',1)")
    r = client.post("/api/proxies/action", json={"action": "assign", "page_ids": pids + ["z1", "z2"], "mode": "fill"}).json
    assert r["assigned"] == 2  # chỉ Page chưa có proxy
    assert sorted(x["n_pages"] for x in proxy.all_proxies()) == [4, 4, 4]
    client.post("/api/proxies/action", json={"action": "unassign", "page_ids": ["z1"]})
    assert db.q("SELECT proxy_id FROM pages WHERE id='z1'", one=True)["proxy_id"] == 0
    # proxy chết không được dùng khi chia (mặc định chỉ proxy đang sống)
    db.x("UPDATE proxies SET status='bad' WHERE id=1")
    client.post("/api/proxies/action", json={"action": "assign", "page_ids": pids, "mode": "even"})
    assert {r["proxy_id"] for r in db.q("SELECT proxy_id FROM pages WHERE id LIKE 'pg%'")} == {2, 3}
    client.post("/api/proxies/action", json={"action": "delete", "ids": [2]})
    assert db.q("SELECT COUNT(*) n FROM pages WHERE proxy_id=2", one=True)["n"] == 0


def test_every_graph_call_of_a_page_uses_its_proxy(monkeypatch):
    db.x("INSERT INTO pages(id,name,token,enabled) VALUES('a','A',?,1),('b','B',?,1)",
         (db.enc_token("EAATOKENAAAAAAAAAAAA"), db.enc_token("EAATOKENBBBBBBBBBBBB")))
    proxy.add("socks5://u:p@5.6.7.8:1080")
    proxy.assign(["a"], "even", only_ok=False)
    seen = []
    monkeypatch.setattr(requests.Session, "request", lambda self, m, u, **kw: seen.append(kw.get("proxies")))
    s = graph._ProxySession()
    s.request("GET", "https://graph.facebook.com/x", params={"access_token": "EAATOKENAAAAAAAAAAAA"})
    s.post("https://rupload.facebook.com/v", headers={"Authorization": "OAuth EAATOKENAAAAAAAAAAAA"})  # upload video
    s.request("POST", "https://graph.facebook.com/x", data={"access_token": "EAATOKENAAAAAAAAAAAA"})
    s.request("GET", "https://graph.facebook.com/x", params={"access_token": "EAATOKENBBBBBBBBBBBB"})  # Page không proxy
    p = "socks5h://u:p@5.6.7.8:1080"
    assert seen == [{"http": p, "https": p}] * 3 + [None]


def test_dead_proxy_holds_posts_not_direct(pages, fake):
    proxy.add("1.1.1.1:80")
    proxy.assign(["p1"], "even", only_ok=False)
    db.x("UPDATE proxies SET status='bad'")
    a = db.add_post("p1", "fb", "text", {"text": "x"}, int(time.time()) - 5)
    b = db.add_post("p2", "fb", "text", {"text": "y"}, int(time.time()) - 5)
    engine._tick()
    from test_regression import _wait
    assert _wait(lambda: db.q("SELECT status FROM posts WHERE id=?", (b,), one=True)["status"] == "done")
    assert db.q("SELECT status FROM posts WHERE id=?", (a,), one=True)["status"] == "scheduled"  # giữ lại
    db.x("UPDATE proxies SET status='ok'")
    engine._tick()
    assert _wait(lambda: db.q("SELECT status FROM posts WHERE id=?", (a,), one=True)["status"] == "done")


class _R:
    def __init__(self, code=200, text='{"error":{"message":"x"}}', headers=None, ip="1.1.1.1"):
        self.status_code, self.text, self.headers, self._ip = code, text, headers or {"x-fb-trace-id": "a"}, ip

    def json(self):
        return {"ip": self._ip}


def test_proxy_check_marks_status(monkeypatch):
    proxy.add("1.1.1.1:80\n2.2.2.2:80\n3.3.3.3:80\n4.4.4.4:80\n5.5.5.5:80")
    calls = []

    def fake_get(url, proxies=None, timeout=None):
        px = proxies["https"]
        calls.append((px, url))
        if "2.2.2.2" in px:
            raise requests.ConnectTimeout("timed out")
        if "3.3.3.3" in px:
            raise requests.exceptions.ProxyError("Tunnel connection failed: 403 Forbidden")
        if "4.4.4.4" in px:   # proxy trả trang của nó, không phải Facebook
            return _R(200, "<html>Proxy login</html>", {"server": "squid"})
        if "5.5.5.5" in px and "facebook" not in url:   # không đọc được IP → vẫn sống (chỉ cần vào được Facebook)
            raise requests.ConnectTimeout("timed out")
        return _R()
    monkeypatch.setattr(proxy.requests, "get", fake_get)
    msgs = []
    db.x("UPDATE proxies SET status='ok'")
    proxy.check_all(notify=msgs.append)
    st = {x["label"]: x for x in proxy.all_proxies()}
    assert st["http://1.1.1.1:80"]["status"] == "ok" and st["http://1.1.1.1:80"]["exit_ip"] == "1.1.1.1"
    assert st["http://2.2.2.2:80"]["status"] == "bad" and "chết" in st["http://2.2.2.2:80"]["error"]
    assert len([c for c in calls if "2.2.2.2" in c[0]]) == 2   # chậm → thử lại 1 lần rồi mới báo lỗi
    assert "whitelist" in st["http://3.3.3.3:80"]["error"]
    assert st["http://4.4.4.4:80"]["status"] == "bad"
    assert st["http://5.5.5.5:80"]["status"] == "ok" and st["http://5.5.5.5:80"]["exit_ip"] == ""
    assert msgs and "CHẾT" in msgs[0]
    assert not proxy.due()


@pytest.mark.parametrize("err,want", [
    ("HTTPSConnectionPool(...): Tunnel connection failed: 407 Proxy Authentication Required", "Sai user/mật khẩu"),
    ("SOCKSHTTPSConnectionPool: 0x01: Authentication failed", "SOCKS5"),
    ("[WinError 10061] No connection could be made because the target machine actively refused it", "từ chối"),
    ("Failed to resolve 'abc.xyz' ([Errno 11001] getaddrinfo failed)", "Không tìm thấy"),
    ("[SSL: WRONG_VERSION_NUMBER] wrong version number", "SSL"),
    ("Read timed out. (read timeout=20)", "chết"),
    ("('Connection aborted.', RemoteDisconnected('Remote end closed connection'))", "ngắt kết nối"),
])
def test_friendly_errors(err, want):
    assert want in proxy.friendly(Exception(err))


def test_new_proxies_added_during_check_are_checked_right_after(monkeypatch):
    import threading
    proxy.add("1.1.1.1:80")
    gate, seen = threading.Event(), []

    def slow(p):
        seen.append(p["id"])
        if p["id"] == 1:
            gate.wait(5)
        db.x("UPDATE proxies SET status='ok' WHERE id=?", (p["id"],))
        return True, 1, ""
    monkeypatch.setattr(proxy, "check_one", slow)
    t = threading.Thread(target=proxy.check_all)
    t.start()
    from test_regression import _wait
    assert _wait(lambda: proxy.checking())
    proxy.add("2.2.2.2:80")
    assert proxy.check_all([2]) is None      # đang kiểm tra lượt khác → xếp hàng, không bỏ qua
    gate.set()
    t.join(5)
    assert seen == [1, 2] and {x["status"] for x in proxy.all_proxies()} == {"ok"}


def test_held_posts_shown_when_proxy_dead(client, pages):
    proxy.add("1.1.1.1:80")
    proxy.assign(["p1"], "even", only_ok=False)
    db.x("UPDATE proxies SET status='bad'")
    db.add_post("p1", "fb", "text", {"text": "x"}, int(time.time()) - 5)
    db.add_post("p1", "fb", "text", {"text": "y"}, int(time.time()) + 9999)   # chưa tới giờ → không tính
    assert client.get("/api/proxies").json["held"] == {"posts": 1, "pages": 1}


# ---------------- Excel ----------------
def _xlsx(rows, header=("Page", "Video", "Caption", "Thời gian đăng", "Loại", "Nền tảng", "Bình luận đầu")):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Lich dang"
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    p = os.path.join(db.UPLOADS, f"t{time.time_ns()}.xlsx")
    wb.save(p)
    return p


def _opts(**kw):
    d = {"gap_min": 60, "start": int(time.time()) + 600, "kind": "reel", "platforms": ["fb"], "caption": "Caption mặc định",
         "skip_bad": False, "suffix": False, "seed": 5, "append": True}
    d.update(kw)
    return d


def test_template_roundtrip(client):
    mk_pages(3)
    r = client.post("/api/excel/template").json
    from openpyxl import load_workbook
    wb = load_workbook(r["path"])
    assert wb.sheetnames == ["Lich dang", "Danh sach Page", "Huong dan"]
    assert [c.value for c in wb["Lich dang"][1]] == ["Tên Page", "Nội dung đăng", "Tên video"]
    assert wb["Danh sach Page"]["A2"].value == "Page 000" and wb["Danh sach Page"]["B2"].value == "pg000"
    with pytest.raises(ValueError, match="chưa điền video"):
        excel.prepare(r["path"], _opts())


def test_template_only_selected_pages_and_prefilled_rows(client):
    mk_pages(5)
    assert client.post("/api/excel/template", json={"page_ids": []}).status_code == 200  # trống = mọi Page
    r = client.post("/api/excel/template", json={"page_ids": ["pg003", "pg001"], "per_page": 3}).json
    assert r["n_pages"] == 2 and r["n_rows"] == 6
    from openpyxl import load_workbook
    wb = load_workbook(r["path"])
    assert [c.value for c in wb["Danh sach Page"]["A"]][1:] == ["Page 003", "Page 001"]
    assert [wb["Lich dang"].cell(i, 1).value for i in range(2, 8)] == ["Page 003", "Page 001"] * 3
    assert wb["Lich dang"].cell(8, 1).value is None
    # điền video cho 2 dòng, các dòng sẵn còn lại bỏ trống → bỏ qua, không báo lỗi
    vd = mk_videos(3)
    wb["Lich dang"]["C2"] = os.path.join(vd, "video1.mp4")
    wb["Lich dang"]["C3"] = os.path.join(vd, "video2.mp4")
    wb["Lich dang"]["A9"], wb["Lich dang"]["C9"] = "Page 004", os.path.join(vd, "video3.mp4")  # Page không chọn
    wb.save(r["path"])
    info = excel.prepare(r["path"], _opts(page_ids=["pg003", "pg001"]))[2]
    assert info["ok_rows"] == 2 and info["blank_rows"] == 4 and info["n_bad"] == 1
    assert "không nằm trong các Page đã chọn" in info["bad_rows"][0]["error"]
    assert excel.prepare(r["path"], _opts())[2]["ok_rows"] == 3  # không chọn Page → nhận mọi Page


def test_excel_preview_and_create(client):
    mk_pages(3)
    vd = mk_videos(6)
    v = lambda i: os.path.join(vd, f"video{i}.mp4")  # noqa
    t1 = datetime.now().replace(second=0, microsecond=0) + timedelta(days=1)
    p = _xlsx([
        ("Page 000", v(1), "Caption riêng 1", t1, "Reels", "Facebook", "Link ở bio"),
        ("pg001", "video2.mp4", "", "", "", "", ""),                       # tên file + thư mục gốc, giờ tự xếp
        ("page 000", v(3), None, None, "video", "fb", None),               # tên không phân biệt hoa thường
        ("Page 000", v(4), None, t1.strftime("%d/%m/%Y %H:%M"), None, None, None),
        ("Page không có", v(5), None, None, None, None, None),            # lỗi Page
        ("Page 002", os.path.join(vd, "khong_co.mp4"), None, None, None, None, None),  # lỗi file
        ("Page 002", v(6), None, "31/02/2026 10:00", None, None, None),   # lỗi ngày
        ("Page 002", v(6), None, None, None, "Instagram", None),          # Page chưa có IG
        (None, None, None, None, None, None, None),                       # dòng trống → bỏ qua
    ])
    r = client.post("/api/excel/preview", json={"path": p, "base_folder": vd, **_opts()}).json
    assert r["total_rows"] == 8 and r["ok_rows"] == 4 and r["n_bad"] == 4, r
    errs = {b["row"]: b["error"] for b in r["bad_rows"]}
    assert "không tìm thấy Page" in errs[6] and "không thấy file" in errs[7] and "không đúng dạng" in errs[8]
    assert "Instagram" in errs[9]
    assert any("dưới 60 phút" in w for w in r["warnings"])  # dòng 2 và 5 cùng giờ trên Page 000
    c = client.post("/api/excel/create", json={"path": p, "base_folder": vd, **_opts()}).json
    assert c["ok"] and c["n"] == 4 and c["bad"] == 4
    rows = db.q("SELECT * FROM posts WHERE bulk_id=? ORDER BY id", (c["id"],))
    pl = {json.loads(x["payload"])["excel_row"]: (x, json.loads(x["payload"])) for x in rows}
    assert pl[2][0]["run_at"] == int(t1.timestamp()) and pl[2][1]["text"] == "Caption riêng 1"
    assert pl[2][1]["first_comments"] == ["Link ở bio"]
    assert pl[3][1]["text"] == "Caption mặc định" and pl[3][0]["page_id"] == "pg001"
    assert pl[4][0]["kind"] == "video" and pl[4][0]["run_at"] >= int(t1.timestamp()) + 3600  # nối tiếp sau bài đã hẹn
    assert json.loads(db.q("SELECT settings FROM bulk_jobs WHERE id=?", (c["id"],), one=True)["settings"])["source"] == "excel"
    blocked = client.post("/api/excel/create", json={"path": p, "base_folder": vd, **_opts(skip_invalid=False)})
    assert blocked.status_code == 400 and "dòng lỗi" in blocked.json["error"]


def test_excel_csv_and_suffix():
    mk_pages(2)
    vd = mk_videos(4)
    p = os.path.join(db.UPLOADS, "lich.csv")
    with open(p, "w", encoding="utf-8-sig") as f:
        f.write("Fanpage;Đường dẫn video;Nội dung\n")
        for i in range(1, 5):
            f.write(f"Page 00{i % 2};{os.path.join(vd, f'video{i}.mp4')};Dòng A\n")
    _, plan, info, _ = excel.prepare(p, _opts(suffix=True, caption=""))
    assert info["ok_rows"] == 4 and len({x["caption"] for x in plan}) == 4
    assert all(x["caption"].startswith("Dòng A ") for x in plan)
    by = {}
    for x in plan:
        by.setdefault(x["page_id"], []).append(x["run_at"])
    assert all(b - a >= 3600 for ts in by.values() for a, b in zip(sorted(ts), sorted(ts)[1:]))


def test_excel_rejects_bad_files(client):
    p = os.path.join(db.UPLOADS, "x.xls")
    open(p, "wb").write(b"x")
    assert "xlsx" in client.post("/api/excel/preview", json={"path": p}).json["error"]
    p2 = _xlsx([("a", "b")], header=("Ten", "Gi do"))
    assert "tiêu đề" in client.post("/api/excel/preview", json={"path": p2}).json["error"]
    assert client.post("/api/excel/preview", json={"path": "/etc/passwd"}).status_code == 400


# ---------------- Báo lỗi ----------------
def test_error_export_redacted(client, pages, fake):
    pid = db.add_post("p1", "fb", "text", {"text": "x"}, int(time.time()))
    db.x("UPDATE posts SET status='failed', error='[190] token EAAXYZSECRET1234567890abc hết hạn' WHERE id=?", (pid,))
    r = client.post("/api/errors/export").json
    txt = open(r["path"], encoding="utf-8").read()
    assert "BÁO LỖI SUPERPAGE" in txt and "#%d" % pid in txt and r["n_failed"] == 1
    assert "EAAXYZSECRET" not in txt and "APPSECRET_abcdef123456" not in txt



def test_three_column_file_auto_schedule_from_start(client):
    """File chỉ 3 cột (Tên Page | Nội dung đăng | Tên video): bấm Bắt đầu → mỗi Page cứ 2 tiếng 1 video."""
    mk_pages(2)
    vd = mk_videos(6, sub=True)  # video nằm trong thư mục con lo0/lo1/lo2
    p = _xlsx([("Page 000", "Nồi chiên #giadung", "video1.mp4"), ("Page 001", "Máy xay", "video2"),
               ("Page 000", "", "video4"), ("Page 001", "Quạt mini", "VIDEO5.MP4"), ("Page 000", "X", "khong_co"),
               ("Page 000", None, None)],
              header=("Tên Page", "Nội dung đăng", "Tên video"))
    start = int(time.time()) + 3600
    o = _opts(base_folder=vd, start=start, gap_min=120, jitter_min=0, per_day=0, win_from="", win_to="")
    _, plan, info, _ = excel.prepare(p, o)
    assert info["ok_rows"] == 4 and info["n_bad"] == 1 and info["blank_rows"] == 1
    assert "không thấy video 'khong_co'" in info["bad_rows"][0]["error"]
    p0 = sorted((x for x in plan if x["page_id"] == "pg000"), key=lambda x: x["run_at"])
    assert [x["video"]["name"] for x in p0] == ["video1.mp4", "video4.mp4"]      # đúng thứ tự dòng
    assert p0[0]["run_at"] == start and p0[1]["run_at"] - p0[0]["run_at"] == 7200  # 2 tiếng/video
    assert p0[1]["caption"] == "Caption mặc định"                               # trống → mặc định
    p1 = sorted((x for x in plan if x["page_id"] == "pg001"), key=lambda x: x["run_at"])
    assert p1[0]["run_at"] == start + 3600                                       # 2 Page rải đều trong 2 tiếng
    same = excel.prepare(p, {**o, "spread": "same"})[1]
    assert sorted({x["run_at"] for x in same if x["k"] == 0}) == [start]         # các Page đăng cùng lúc
    now = excel.prepare(p, {**o, "start_mode": "now"})[1]
    assert abs(min(x["run_at"] for x in now) - time.time()) < 120                # bắt đầu ngay khi bấm
    c = client.post("/api/excel/create", json={"path": p, **o, "spread": "same"}).json
    st = json.loads(db.q("SELECT settings FROM bulk_jobs WHERE id=?", (c["id"],), one=True)["settings"])
    assert st["stagger_eff"] == 0 and st["gap_min"] == 120


def test_video_name_ambiguous(client):
    mk_pages(1)
    vd = tempfile.mkdtemp()
    for sub in ("a", "b"):
        os.makedirs(os.path.join(vd, sub))
        open(os.path.join(vd, sub, "clip.mp4"), "wb").write(b"v" * 64)
    p = _xlsx([("Page 000", "", "clip")], header=("Tên Page", "Nội dung đăng", "Tên video"))
    info = excel.prepare(p, _opts(base_folder=vd))[2]
    assert "có 2 video tên 'clip'" in info["bad_rows"][0]["error"]
    info = excel.prepare(p, _opts())[2]
    assert "Thư mục chứa video" in info["bad_rows"][0]["error"]
