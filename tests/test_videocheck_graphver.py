"""SuperPage 1.4 – Kiểm tra video trước khi đăng + chọn/kiểm thử phiên bản Graph API.

Video mẫu được tạo bằng ffmpeg lúc chạy test (máy không có ffmpeg → bỏ qua phần video, phần API vẫn chạy).
Kết quả đọc video đã được đối chiếu với ffprobe khi phát triển.
"""
import os
import random
import shutil
import subprocess
import threading

import pytest

from core import db, graph, videocheck as vc

FF = shutil.which("ffmpeg")
need_ff = pytest.mark.skipif(not FF, reason="cần ffmpeg để tạo video mẫu")
A48 = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-ac", "2"]


def mk(path, size="1080x1920", rate=30, dur=5, vcodec=("libx264",), audio=A48, extra=(), fmt=None):
    cmd = [FF, "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}"]
    cmd += list(audio or [])
    cmd += ["-t", str(dur), "-c:v", *vcodec, "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-crf", "40"]
    cmd += ["-c:a", "aac"] if audio and "-c:a" not in extra else []
    cmd += list(extra) + (["-f", fmt] if fmt else []) + [path]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="module")
def vids(tmp_path_factory):
    if not FF:
        pytest.skip("không có ffmpeg")
    d = tmp_path_factory.mktemp("vids")
    p = lambda n: str(d / n)  # noqa: E731
    return {
        "ok": mk(p("ok.mp4"), extra=["-movflags", "+faststart"]),
        "ngang": mk(p("ngang.mp4"), size="1920x1080"),
        "ngan": mk(p("ngan.mp4"), dur=2),
        "dai": mk(p("dai.mp4"), size="540x960", dur=95, rate=24),
        "thap": mk(p("thap.mp4"), size="480x854"),
        "fps120": mk(p("fps120.mp4"), rate=120, dur=3.5),
        "khongtieng": mk(p("khongtieng.mp4"), audio=None),
        "mono44": mk(p("mono44.mp4"), audio=["-f", "lavfi", "-i", "sine=sample_rate=44100", "-ac", "1"]),
        "mp3": mk(p("mp3.mp4"), extra=["-c:a", "libmp3lame"]),
        "mov": mk(p("quay.mov"), fmt="mov"),
        "mkv": mk(p("video.mkv"), fmt="matroska"),
    }


def levels(path, plat, kind="reel"):
    return [(i["level"], i["msg"]) for i in vc.check([path], [plat], kind)[0]["issues"]]


# ---------------- đọc thông tin video ----------------
@need_ff
@pytest.mark.parametrize("key,w,h,dur,fps,acodec,rate,ch,container", [
    ("ok", 1080, 1920, 5, 30, "AAC", 48000, 2, "MP4"),
    ("ngang", 1920, 1080, 5, 30, "AAC", 48000, 2, "MP4"),
    ("dai", 540, 960, 95, 24, "AAC", 48000, 2, "MP4"),
    ("mono44", 1080, 1920, 5, 30, "AAC", 44100, 1, "MP4"),
    ("mp3", 1080, 1920, 5, 30, "MP3", 48000, 2, "MP4"),
    ("mov", 1080, 1920, 5, 30, "AAC", 48000, 2, "MOV"),
])
def test_probe_matches_ffprobe(vids, key, w, h, dur, fps, acodec, rate, ch, container):
    i = vc.probe(vids[key])
    assert (i["width"], i["height"], i["container"], i["acodec"], i["sample_rate"], i["channels"]) == \
        (w, h, container, acodec, rate, ch)
    assert abs(i["duration"] - dur) < 0.2 and abs(i["fps"] - fps) < 0.5 and i["vcodec"] == "H.264" and not i["vfr"]


@need_ff
def test_probe_faststart_rotation_noaudio(vids, tmp_path):
    assert vc.probe(vids["ok"])["faststart"] and not vc.probe(vids["ngang"])["faststart"]
    assert vc.probe(vids["khongtieng"])["has_audio"] is False
    rot = str(tmp_path / "rot.mp4")  # video ngang + cờ xoay 90° (kiểu quay dọc trên điện thoại)
    subprocess.run([FF, "-loglevel", "error", "-y", "-display_rotation", "90", "-i", vids["ngang"], "-c", "copy", rot], check=True)
    i = vc.probe(rot)
    assert (i["width"], i["height"]) == (1080, 1920) and i["rotation"] in (90, 270)
    assert not [x for x in levels(rot, "fb") if "9:16" in x[1]]  # không báo sai tỉ lệ


# ---------------- đối chiếu thông số Meta ----------------
@need_ff
def test_ok_video_passes_both(vids):
    r = vc.check([vids["ok"]], ["fb", "ig"], "reel")[0]
    assert r["level"] == "ok" and r["issues"] == []


@need_ff
@pytest.mark.parametrize("key,plat,level,word", [
    ("ngan", "fb", "error", "tối thiểu 3 giây"),
    ("ngan", "ig", "error", "tối thiểu 3 giây"),
    ("dai", "fb", "error", "tối đa 90 giây"),
    ("thap", "fb", "error", "tối thiểu 540x960"),
    ("fps120", "fb", "error", "24–60"),
    ("fps120", "ig", "error", "23–60"),
    ("mkv", "fb", "error", "MKV"),
    ("mp3", "ig", "error", "AAC"),
    ("mp3", "fb", "warn", "AAC"),
    ("ngang", "fb", "warn", "9:16"),
    ("khongtieng", "fb", "warn", "không có tiếng"),
    ("mono44", "fb", "warn", "48 kHz"),
    ("ngang", "ig", "warn", "moov"),
    ("mov", "fb", "warn", "MP4"),
])
def test_rules(vids, key, plat, level, word):
    got = levels(vids[key], plat)
    assert any(lv == level and word in m for lv, m in got), got


@need_ff
def test_ig_reel_allows_long_but_story_limits(vids):
    assert not [m for lv, m in levels(vids["dai"], "ig", "reel") if "tối đa" in m]   # IG Reels tới 15 phút
    assert any("tối đa 60" in m for _, m in levels(vids["dai"], "ig", "story"))
    assert any("tối đa 60" in m for _, m in levels(vids["dai"], "fb", "story"))
    assert not [m for lv, m in levels(vids["ngang"], "fb", "video") if "9:16" in m]   # video thường được ngang


@need_ff
def test_corrupt_files_never_crash(vids, tmp_path):
    src = open(vids["ok"], "rb").read()
    random.seed(7)
    for n in range(200):
        b = bytearray(src[:random.choice([50, 3000, len(src) // 2, len(src)])])
        for _ in range(n % 40):
            k = random.randrange(min(len(b), 20000))
            b[k] = random.randrange(256)
        f = tmp_path / f"z{n}.mp4"
        f.write_bytes(bytes(b))
        r = vc.check([str(f)], ["fb", "ig"], "reel")
        assert r and r[0]["level"] in ("ok", "warn", "error")


def test_non_video_and_url_and_missing():
    assert vc.check(["/x/a.jpg"], ["fb"], "reel") == []
    r = vc.check(["https://cdn.example.com/v.mp4"], ["fb"], "reel")[0]
    assert r["level"] == "warn" and "link" in r["issues"][0]["msg"]
    r = vc.check(["/khong/co/file.mp4"], ["fb"], "reel")[0]
    assert r["level"] == "error"


# ---------------- tích hợp xếp lịch ----------------
@need_ff
def test_api_videocheck_and_post_warning(pages, client, vids):
    bad = os.path.join(db.UPLOADS, "ngan.mp4")
    shutil.copy(vids["ngan"], bad)
    r = client.post("/api/videocheck", json={"files": [bad, vids["ngan"]], "platforms": ["fb"], "kind": "reel"}).json
    assert len(r["items"]) == 1 and r["items"][0]["level"] == "error"  # file ngoài thư mục data bị bỏ qua
    r = client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "reel", "text": "x",
                                       "files": [bad], "gap": 0, "confirm": False}).json
    assert r["need_confirm"] and any("SẼ BỊ TỪ CHỐI" in w and "3 giây" in w for w in r["warnings"])
    assert not db.q("SELECT id FROM posts")
    good = os.path.join(db.UPLOADS, "ok.mp4")
    shutil.copy(vids["ok"], good)
    r = client.post("/api/post", json={"page_ids": ["p1"], "platforms": ["fb"], "kind": "reel", "text": "Reels mới",
                                       "files": [good], "gap": 0, "confirm": False}).json
    assert r.get("ok") and r["n"] == 1                                      # video đạt → không phải xác nhận


# ---------------- phiên bản Graph API ----------------
def test_default_and_versions_list(pages, client):
    r = client.get("/api/graph/versions").json
    assert r["current"] == "v24.0" and r["versions"][0]["v"] == "v27.0"


def test_settings_cannot_change_version_directly(pages, client):
    assert client.post("/api/settings", json={"graph_version": "v27"}).status_code == 400
    assert client.post("/api/settings", json={"graph_version": "v27.0"}).status_code == 400
    assert client.post("/api/settings", json={"graph_version": "v24.0", "delay_between_pages": "45"}).status_code == 200
    assert graph.ver() == "v24.0" and db.get("delay_between_pages") == "45"


def test_compat_test_read_only_uses_new_version(pages, client, fake):
    n0 = len(fake.calls)
    r = client.post("/api/graph/test", json={"version": "v27.0"}).json
    assert r["ok"] and r["version"] == "v27.0"
    new = fake.calls[n0:]
    assert new and all(c[0] == "GET" for c in new)                          # chỉ đọc, không đăng gì
    assert all("/v27.0/" in u for u in fake.urls[n0:])
    assert graph.ver() == "v24.0"                                           # chưa chuyển


def test_switch_requires_passing_test_then_rollback(pages, client, fake):
    r = client.post("/api/graph/switch", json={"version": "v27.0"})
    assert r.status_code == 400 and r.json.get("need_test")
    fake.fail[r"GET p\d/video_reels"] = (100, None)
    t = client.post("/api/graph/test", json={"version": "v27.0"}).json
    assert not t["ok"] and any(x["status"] == "fail" and "Reels" in x["name"] for x in t["results"])
    assert client.post("/api/graph/switch", json={"version": "v27.0"}).status_code == 400
    del fake.fail[r"GET p\d/video_reels"]
    assert client.post("/api/graph/test", json={"version": "v27.0"}).json["ok"]
    assert client.post("/api/graph/switch", json={"version": "v27.0"}).json["current"] == "v27.0"
    n0 = len(fake.urls)
    graph.page_basic("p1", db.page("p1")["token"])
    assert "/v27.0/" in fake.urls[n0]                                       # lệnh sau đó dùng bản mới
    assert client.get("/api/graph/versions").json["prev"] == "v24.0"
    client.post("/api/graph/switch", json={"version": "v24.0", "rollback": True})
    assert graph.ver() == "v24.0"


def test_using_version_is_thread_local(pages):
    seen = {}

    def other():
        seen["other"] = graph.ver()
    with graph.using_version("v27.0"):
        t = threading.Thread(target=other)
        t.start()
        t.join()
        seen["me"] = graph.ver()
    assert seen == {"other": "v24.0", "me": "v27.0"} and graph.ver() == "v24.0"


def test_reel_upload_url_follows_version(pages, client, files, fake):
    client.post("/api/graph/test", json={"version": "v27.0"})
    client.post("/api/graph/switch", json={"version": "v27.0"})
    from core import engine
    _, vid = files
    pid = db.add_post("p1", "fb", "reel", {"text": "x", "files": [vid]})
    engine._job(db.q("SELECT * FROM posts WHERE id=?", (pid,), one=True))
    assert db.q("SELECT status FROM posts WHERE id=?", (pid,), one=True)["status"] == "done"
    assert all("/v27.0/" in u for u in fake.urls if "graph.facebook.com" in u and "video_reels" in u)
