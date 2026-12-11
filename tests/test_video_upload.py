"""SuperPage 2.2.2 – đăng video thường: video lớn tải TỪNG PHẦN (hết lỗi HTTP 413), 413 tự chuyển sang tải từng phần."""
import os
import tempfile

import pytest
import requests

from conftest import Resp
from core import graph


def _vid(size):
    fd, p = tempfile.mkstemp(suffix=".mp4")
    with os.fdopen(fd, "wb") as f:
        f.write(os.urandom(size))
    return p


def _phases(fake):
    return [c[2].get("upload_phase") or ("simple" if c[1].endswith("/videos") else c[1]) for c in fake.calls
            if c[1].endswith("/videos")]


def test_small_video_single_upload(fake):
    assert graph.fb_video("p1", "EAATOK", _vid(500), "cap") .startswith("vid")
    assert _phases(fake) == ["simple"]


def test_big_video_uploaded_in_chunks(fake, monkeypatch):
    monkeypatch.setattr(graph, "VIDEO_SIMPLE_MAX", 1000)
    fake.vchunk = 700
    vid = graph.fb_video("p1", "EAATOK", _vid(2500), "Caption ✨", "Tiêu đề")
    assert vid.startswith("vid")
    assert _phases(fake) == ["start", "transfer", "transfer", "transfer", "transfer", "finish"]
    assert fake.vfinish["description"] == "Caption ✨" and fake.vfinish["title"] == "Tiêu đề"
    assert fake.vsess["got"] == 2500


def test_413_on_single_upload_falls_back_to_chunks(fake, monkeypatch):
    orig = fake.request

    def req(method, url, **kw):
        d = dict(kw.get("data") or {})
        if url.endswith("/videos") and not d.get("upload_phase"):
            fake.calls.append((method, "p1/videos", {}, None, {}))
            return Resp({"raw": ""}, 413)
        return orig(method, url, **kw)
    monkeypatch.setattr(graph.S, "request", req)
    fake.vchunk = 400
    assert graph.fb_video("p1", "EAATOK", _vid(900), "cap").startswith("vid")
    assert _phases(fake) == ["simple", "start", "transfer", "transfer", "transfer", "finish"]


def test_chunk_network_error_is_retried_without_posting_twice(fake, monkeypatch):
    monkeypatch.setattr(graph, "VIDEO_SIMPLE_MAX", 10)
    monkeypatch.setattr(graph.time, "sleep", lambda s: None)
    fake.vchunk = 300
    orig, boom = fake.request, {"n": 0}

    def req(method, url, **kw):
        d = dict(kw.get("data") or {})
        if d.get("upload_phase") == "transfer" and d.get("start_offset") == "300" and boom["n"] < 2:
            boom["n"] += 1
            raise requests.ConnectionError("Connection aborted.")
        return orig(method, url, **kw)
    monkeypatch.setattr(graph.S, "request", req)
    assert graph.fb_video("p1", "EAATOK", _vid(800), "cap").startswith("vid")
    assert _phases(fake).count("finish") == 1 and boom["n"] == 2


def test_chunk_keeps_failing_raises_not_posted(fake, monkeypatch):
    monkeypatch.setattr(graph, "VIDEO_SIMPLE_MAX", 10)
    monkeypatch.setattr(graph.time, "sleep", lambda s: None)
    fake.fail[r"POST p1/videos"] = requests.ConnectionError("reset")
    orig = fake.request

    def req(method, url, **kw):
        d = dict(kw.get("data") or {})
        if d.get("upload_phase") == "start":
            fake.fail.clear()
            r = orig(method, url, **kw)
            fake.fail[r"POST p1/videos"] = requests.ConnectionError("reset")
            return r
        return orig(method, url, **kw)
    monkeypatch.setattr(graph.S, "request", req)
    with pytest.raises(graph.GraphError) as e:
        graph.fb_video("p1", "EAATOK", _vid(800), "cap")
    assert "CHƯA đăng" in str(e.value) and e.value.kind == "network"
    assert "finish" not in _phases(fake)


def test_413_message_is_friendly(fake, monkeypatch):
    monkeypatch.setattr(graph.S, "request", lambda *a, **k: Resp({"raw": ""}, 413))
    with pytest.raises(graph.GraphError) as e:
        graph.call("POST", "p1/feed", "EAATOK", {"message": "x"})
    assert e.value.kind == "too_large" and "quá lớn" in str(e.value)
