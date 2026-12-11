"""Kiểm thử giao diện: mở app thật (không cửa sổ), bấm qua mọi tab, không được có lỗi JavaScript."""
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def server():
    env = dict(os.environ, TDUP_DATA=tempfile.mkdtemp(prefix="tdup_ui_"))
    # coi như đã kích hoạt bản quyền (chỉ trong test – không có cửa hậu nào trong bản thật)
    boot = ("import sys; sys.argv=['app.py','--no-window','--port','5191']; import core.license as L; "
            "L.status=lambda force=False:(True,'',{'lifetime':True,'days':36500}); import runpy; "
            "runpy.run_path('app.py', run_name='__main__')")
    p = subprocess.Popen([sys.executable, "-c", boot], cwd=ROOT, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = None
    for _ in range(60):
        line = p.stdout.readline()
        if "http://127.0.0.1:" in line:
            url = "http://127.0.0.1:" + line.split("http://127.0.0.1:")[1].split()[0]
            break
    assert url, "server không khởi động"
    for _ in range(50):
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except Exception:  # noqa
            time.sleep(0.1)
    yield url
    p.terminate()


def test_all_tabs_no_js_errors(server):
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1360, "height": 860})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("response", lambda r: r.status >= 400 and "/api/" in r.url and errs.append((r.status, r.url)))
        pg.goto(server)
        pg.wait_for_timeout(1200)
        for t in ["dash", "bulkv", "excel", "stats", "proxy", "pages", "diag", "compose", "queue", "reels", "aiauto", "comments", "bulk", "tele", "settings", "logs"]:
            pg.click(f"nav a[data-t={t}]")
            pg.wait_for_timeout(250)
            assert pg.is_visible(f"#s-{t}")
        # Bí mật: lưu key → tải lại → ô trống, chỉ hiện dạng che trong placeholder
        pg.click("nav a[data-t=settings]")
        pg.fill("input[data-k=gemini_key]", "AIzaSyUITESTKEY_0123456789abcdefWXYZ")
        pg.click("text=Lưu cài đặt")
        pg.wait_for_timeout(600)
        pg.reload()
        pg.wait_for_timeout(800)
        assert "AIzaSyUITESTKEY" not in pg.content()
        assert pg.input_value("input[data-k=gemini_key]") == ""
        assert "WXYZ" in pg.get_attribute("input[data-k=gemini_key]", "placeholder")
        # Lưu lại lần nữa với ô trống → key vẫn còn
        pg.click("nav a[data-t=settings]")
        pg.click("text=Lưu cài đặt")
        pg.wait_for_timeout(600)
        pg.reload()
        pg.wait_for_timeout(800)
        assert "WXYZ" in pg.get_attribute("input[data-k=gemini_key]", "placeholder")
        b.close()
    assert errs == [], errs
