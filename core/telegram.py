"""Bot Telegram – BẢNG ĐIỀU KHIỂN SuperPage Pro từ điện thoại.

• /menu (hoặc nút 🏠): bảng điều khiển dạng NÚT BẤM ngay trong tin nhắn – bấm là màn hình đổi tại chỗ, không spam tin:
  Tổng quan · Realtime (biểu đồ mini) · Đo lường · Lịch đăng (tạm dừng / tiếp tục / đăng lại bài lỗi) · Page (xem từng Page,
  bật/tắt) · Sức khoẻ (App/token/BM/Page die) · Đăng an toàn · Bình luận · Tác vụ nền · Thông báo · Cập nhật.
• Đăng bài / AI đăng: chọn đăng lên TẤT CẢ hay từng NHÓM Page, luôn phải bấm ✅ Xác nhận.
• Cảnh báo: bài lỗi, Page/token die, bản cập nhật, Page bùng view (ngưỡng chỉnh trong 🔔 Thông báo).
Chỉ nghe lệnh từ ID người gửi đã được cho phép (kể cả khi bot ở trong nhóm).
"""
import html
import json
import threading
import time
from datetime import datetime

import requests

from . import ai, db, engine
from .log import log, redact

E = html.escape
HELP = """🤖 SuperPage Pro Bot

🏠 /menu – BẢNG ĐIỀU KHIỂN (bấm nút, màn hình đổi tại chỗ)
⚡ /rt – Realtime 5 phút · 📈 /thongke – Đo lường hôm nay / tuần
📊 /baocao, /baocao7 – báo cáo 24h / 7 ngày
🗓 /lich – lịch đăng · ⏸ /tamdung · ▶️ /tieptuc – dừng / chạy lại toàn bộ lịch
📄 /pages – danh sách Page · 🔎 /tim <tên> – tìm 1 Page
✍️ /dang <nội dung> – đăng bài (chọn tất cả / nhóm, cần xác nhận)
🤖 /aidang <chủ đề> – AI viết + tạo ảnh + đăng · ✨ /ai <chủ đề> – AI viết thử
🩺 /suckhoe – App / token / BM / Page die · 🔑 /token – hạn token
🛡 /antoan – đăng an toàn · 💬 /binhluan – quét bình luận · /batauto, /tatauto
🔔 /thongbao – cảnh báo · ⬆️ /capnhat – phiên bản · 🆔 /id
👉 Không cần gõ: dùng bàn phím bên dưới hoặc /menu."""

# ---------- Bàn phím luôn hiện dưới khung chat ----------
BUTTONS = [
    [("🏠 Bảng điều khiển", "/menu"), ("⚡ Realtime", "/rt")],
    [("📊 Báo cáo 24h", "/baocao"), ("🗓 Lịch đăng", "/lich")],
    [("✍️ Đăng bài", "/dang"), ("🤖 AI viết + đăng", "/aidang")],
    [("🩺 Sức khoẻ", "/suckhoe"), ("❓ Hướng dẫn", "/help")],
]
BTN = {label: cmd for row in BUTTONS for label, cmd in row}
BTN.update({"✅ Xác nhận": "/xacnhan", "✖️ Huỷ": "/huy",
            # nút của bàn phím bản cũ (người dùng chưa nhận bàn phím mới vẫn bấm được)
            "📈 Báo cáo 7 ngày": "/baocao7", "📄 Danh sách Page": "/pages", "🗓 Lịch chờ đăng": "/lich",
            "✨ AI viết thử": "/ai", "🔑 Kiểm tra token": "/token", "💬 Quét bình luận": "/binhluan",
            "▶️ Bật auto BL": "/batauto", "⏸ Tắt auto BL": "/tatauto"})
KEYBOARD = {"keyboard": [[{"text": label} for label, _ in row] for row in BUTTONS],
            "resize_keyboard": True, "is_persistent": True, "input_field_placeholder": "Chọn lệnh hoặc /menu…"}
KB_VERSION = "3"  # tăng số này khi đổi bàn phím → bot tự gửi lại cho mọi người dùng được phép
COMMANDS = [  # menu "/" và nút Menu cạnh ô nhập tin nhắn
    ("menu", "🏠 Bảng điều khiển"), ("rt", "⚡ Realtime 5 phút"), ("thongke", "📈 Đo lường hôm nay / tuần"),
    ("baocao", "📊 Báo cáo 24h"), ("baocao7", "📊 Báo cáo 7 ngày"), ("lich", "🗓 Lịch đăng"),
    ("tamdung", "⏸ Tạm dừng toàn bộ lịch đăng"), ("tieptuc", "▶️ Tiếp tục lịch đăng"), ("pages", "📄 Danh sách Page"),
    ("tim", "🔎 Tìm Page theo tên"), ("dang", "✍️ Đăng bài"), ("aidang", "🤖 AI viết + tạo ảnh + đăng"),
    ("ai", "✨ AI viết thử"), ("suckhoe", "🩺 Sức khoẻ App / token / Page"), ("token", "🔑 Kiểm tra hạn token"),
    ("antoan", "🛡 Đăng an toàn"), ("binhluan", "💬 Quét & trả lời bình luận"), ("batauto", "▶️ Bật tự trả lời bình luận"),
    ("tatauto", "⏸ Tắt tự trả lời bình luận"), ("thongbao", "🔔 Cài đặt thông báo"), ("capnhat", "⬆️ Phiên bản & cập nhật"),
    ("xacnhan", "✅ Xác nhận lệnh đang chờ"), ("huy", "✖️ Huỷ lệnh đang chờ"), ("help", "❓ Hướng dẫn"), ("id", "🆔 Xem ID")]
NEED_ARG = {"/dang": "✍️ Gửi NỘI DUNG bài muốn đăng (bước sau chọn đăng lên tất cả hay 1 nhóm Page) – hoặc /huy:",
            "/ai": "✨ Gửi CHỦ ĐỀ để AI viết thử (hoặc /huy):",
            "/aidang": "🤖 Gửi CHỦ ĐỀ để AI viết + tạo ảnh + đăng (hoặc /huy):",
            "/tim": "🔎 Gửi TÊN (hoặc 1 phần tên) Page cần tìm:"}
_await = {}    # chat_id → lệnh đang chờ người dùng gõ nội dung
_pending = {}  # chat_id → {"exp", "desc", "do", "post": {...}}
_state = {"offset": 0, "token": None}
PAGE_SIZE = 8
SPARK = "▁▂▃▄▅▆▇█"


# ====================== gửi / sửa tin ======================
def _api(method, **kw):
    tok = db.get("tg_token")
    if not tok:
        return None
    r = requests.post(f"https://api.telegram.org/bot{tok}/{method}", json=kw, timeout=70)
    return r.json()


def allowed():
    return [c.strip() for c in (db.get("tg_chat_ids") or "").split(",") if c.strip()]


def send(text, chat_id=None, markup="kb", html_mode=False):
    """Gửi tin. Mặc định kèm bàn phím lệnh (chỉ cho người được phép). html_mode=True: văn bản đã escape, dùng thẻ <b>…"""
    text = redact(text)
    for cid in ([chat_id] if chat_id else allowed()):
        mk = KEYBOARD if markup == "kb" and str(cid) in allowed() else (None if markup == "kb" else markup)
        chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]
        for n, chunk in enumerate(chunks):
            kw = {"chat_id": cid, "text": chunk, "disable_web_page_preview": True}
            if html_mode:
                kw["parse_mode"] = "HTML"
            if mk and n == len(chunks) - 1:
                kw["reply_markup"] = mk
            try:
                _api("sendMessage", **kw)
            except Exception as e:  # noqa
                log(f"Telegram gửi lỗi: {e}", "err")


def _edit(cid, mid, text, mk):
    """Đổi nội dung tin bảng điều khiển tại chỗ. Không sửa được (tin quá cũ…) → gửi tin mới."""
    try:
        r = _api("editMessageText", chat_id=cid, message_id=mid, text=redact(text)[:4000], parse_mode="HTML",
                 reply_markup=mk, disable_web_page_preview=True) or {}
    except Exception as e:  # noqa
        r = {"ok": False, "description": str(e)}
    if not r.get("ok") and "not modified" not in str(r.get("description", "")):
        send(text, cid, markup=mk, html_mode=True)


def ik(rows):
    """[[(nhãn, callback_data), …], …] → inline keyboard."""
    return {"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in row if t] for row in rows if row]}


def show(cid, view, mid=None, arg=""):
    try:
        text, rows = VIEWS[view](arg)
    except Exception as e:  # noqa
        log(f"Telegram màn hình {view} lỗi: {e}", "err")
        text, rows = f"❌ Không mở được màn hình: {E(str(e))[:300]}", [[("🏠 Menu", "v:home")]]
    mk = ik(rows)
    if mid:
        _edit(cid, mid, text, mk)
    else:
        send(text, cid, markup=mk, html_mode=True)


# ====================== tiện ích hiển thị ======================
def n0(v):
    try:
        return f"{int(v or 0):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "0"


def pct(v):
    if v is None:
        return ""
    return f" ({'▲' if v >= 0 else '▼'}{abs(v):g}%)"


def spark(vals):
    vals = [max(0, int(v or 0)) for v in vals]
    mx = max(vals or [0])
    if not mx:
        return SPARK[0] * len(vals)
    return "".join(SPARK[min(7, int(v * 7 / mx + (0.5 if v else 0)))] for v in vals)


def hm(t):
    return datetime.fromtimestamp(int(t)).strftime("%H:%M") if t else "–"


def dmhm(t):
    return datetime.fromtimestamp(int(t)).strftime("%d/%m %H:%M") if t else "–"


def _midnight():
    d = datetime.now()
    return int(datetime(d.year, d.month, d.day).timestamp())


def _groups():
    return sorted({p["grp"] for p in db.pages() if p.get("grp")})


def _target(t):
    """'all' | 'g<chỉ số nhóm>' → (danh sách id Page đang bật, mô tả)."""
    pages = db.pages(True)
    if t and t.startswith("g"):
        gs = _groups()
        try:
            g = gs[int(t[1:])]
        except (ValueError, IndexError):
            g = None
        if g is not None:
            ids = [p["id"] for p in pages if p.get("grp") == g]
            return ids, f"nhóm «{g}» ({len(ids)} Page)"
    return [p["id"] for p in pages], f"TẤT CẢ {len(pages)} Page đang bật"


def _sched_line():
    if engine.api_blocked():
        return "⛔ Facebook đang chặn API – lịch tạm dừng tự động"
    if engine.paused():
        return "⏸ Lịch đăng đang TẠM DỪNG (bấm ▶️ Tiếp tục)"
    lt = int(db.get("last_tick") or 0)
    return "🟢 Lịch đăng đang chạy" if lt and time.time() - lt < 90 else "🔴 Bộ lập lịch chưa chạy (SuperPage Pro đang tắt?)"


def _pause_btn():
    return ("▶️ Tiếp tục lịch", "a:resume") if engine.paused() else ("⏸ Tạm dừng lịch", "a:pause")


HOME = ("🏠 Menu", "v:home")


# ====================== các màn hình ======================
def v_home(_=""):
    from . import diag, realtime, updater
    from .version import VERSION
    pages = db.pages()
    on = [p for p in pages if p["enabled"]]
    usable = engine.usable_pages()
    c = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts WHERE status IN "
                                           "('scheduled','running','checking','paused') GROUP BY status")}
    t = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts WHERE done_at>=? GROUP BY status",
                                           (_midnight(),))}
    rt = realtime.report("all", 1)
    dg = diag.summary()
    up = updater.state()
    lines = [f"🏠 <b>SuperPage Pro</b> v{VERSION} · {datetime.now():%H:%M %d/%m}", _sched_line(), "",
             f"📄 Page: <b>{len(usable)}</b>/{len(on)} hoạt động" + (f" · {len(pages) - len(on)} tắt" if len(pages) > len(on) else ""),
             f"🗓 Chờ đăng: <b>{n0(c.get('scheduled'))}</b> · đang đăng {n0(c.get('running', 0) + c.get('checking', 0))}"
             + (f" · tạm dừng {n0(c['paused'])}" if c.get("paused") else ""),
             f"✅ Hôm nay: <b>{n0(t.get('done'))}</b> đã đăng · ❌ {n0(t.get('failed'))} lỗi",
             f"⚡ Lượt xem: <b>{n0(rt['k60']['views'])}</b>/60 phút · <b>{n0(rt['today']['views'])}</b> hôm nay",
             f"👥 Follow: {n0(rt['followers'])} ({rt['today']['fdelta']:+,} hôm nay)".replace(",", "."),
             f"🛡 Đăng an toàn: {'BẬT' if db.get('safe_mode') == '1' else '⚠️ TẮT'}"]
    dead = [f"{dg[k]} {lb}" for k, lb in (("apps_dead", "App"), ("tokens_dead", "token"), ("bms_dead", "BM"),
                                          ("pages_dead", "Page")) if dg.get(k)]
    lines.append("🩺 " + ("Die: " + " · ".join(dead) if dead else "Không có App / token / Page die"))
    if up.get("available"):
        lines.append(f"⬆️ Có bản mới <b>{E(up['latest'].get('version', ''))}</b> – bấm Cập nhật")
    rows = [[("⚡ Realtime", "v:rt"), ("📈 Đo lường", "v:stats")],
            [("🗓 Lịch đăng", "v:queue"), ("📄 Page", "v:pages:0")],
            [("🩺 Sức khoẻ", "v:health"), ("🛡 An toàn", "v:safe")],
            [("💬 Bình luận", "v:cmt"), ("⚙️ Tác vụ nền", "v:jobs")],
            [("🔔 Thông báo", "v:notify"), ("⬆️ Cập nhật", "v:update")],
            [_pause_btn(), ("↻ Làm mới", "v:home")]]
    return "\n".join(lines), rows


def v_rt(scope=""):
    from . import realtime
    scope = scope or "all"
    r1, r6 = realtime.report(scope, 1), realtime.report(scope, 6)
    s6 = r6["series"]
    half = [sum(x["views"] for x in s6[i:i + 6]) for i in range(0, len(s6), 6)][-12:]
    name = "Tất cả Page"
    if scope.startswith("page:"):
        pg = db.page(scope[5:])
        name = pg["name"] if pg else scope
    p = r1["progress"]
    lines = [f"⚡ <b>Realtime</b> – {E(name)}",
             f"5 phút gần nhất: <b>{n0(r1['k5']['views'])}</b> lượt xem",
             f"60 phút: <b>{n0(r1['k60']['views'])}</b>{pct(r1.get('trend_views'))} · 💬 {n0(r1['k60']['eng'])}{pct(r1.get('trend_eng'))}",
             f"Hôm nay: 👁 {n0(r1['today']['views'])} · ➕ {r1['today']['fdelta']:+d} follow · 📝 {n0(r1['today']['new_posts'])} bài mới",
             "", "60 phút qua (mỗi cột 5 phút):", f"<code>{spark([x['views'] for x in r1['series'][-12:]])}</code>",
             "6 giờ qua (mỗi cột 30 phút):", f"<code>{spark(half)}</code>"]
    top = [t for t in r1["top"][:5] if t["views"] or t["eng"]]
    if scope == "all" and top:
        lines += ["", "🔥 <b>Nổi bật 60 phút qua</b>"] + [
            f"{i}. {E(t['name'][:30])} – {n0(t['views'])} xem" + (f" · 💬 {n0(t['eng'])}" if t["eng"] else "")
            for i, t in enumerate(top, 1)]
    lines += ["", (f"⏳ Đang đo {p['done']}/{p['total']} Page… · " if p.get("running") else "")
              + f"Đo lần cuối {hm(r1['last'])}" + (f" · lần tới {hm(r1['next'])}" if r1.get("next") else
                                                   " · <i>tự đo đang tắt</i>")]
    rows = [[("⚡ Đo ngay", "a:rtnow:" + scope), ("↻ Làm mới", "v:rt:" + scope)]]
    if scope == "all":
        rows += [[(f"📄 {t['name'][:18]}", "v:page:" + t["id"]) for t in top[:2]],
                 [(f"📄 {t['name'][:18]}", "v:page:" + t["id"]) for t in top[2:4]]]
    else:
        rows.append([("⚡ Tất cả Page", "v:rt")])
    rows.append([HOME])
    return "\n".join(lines), rows


ST_KEYS = [("views", "👁 Lượt xem"), ("reach", "👥 Người xem"), ("engage", "💬 Tương tác"), ("video", "🎬 Xem video"),
           ("net", "➕ Follow ròng"), ("posts", "📝 Bài trên FB"), ("tool_done", "🚀 Tool đã đăng")]


def _kpi_lines(k):
    out = []
    for key, lb in ST_KEYS:
        x = k.get(key) or {}
        if x.get("pending"):
            out.append(f"{lb}: ⏳ <i>Facebook chưa chốt</i>")
            continue
        out.append(f"{lb}: <b>{'≈' if x.get('est') else ''}{n0(x.get('value'))}</b>{pct(x.get('delta'))}")
    return out


def v_stats(_=""):
    from . import stats
    d, w = stats.report("all", "day"), stats.report("all", "week")
    lines = ["📈 <b>Đo lường – tất cả Page</b>", "", "<b>Hôm nay</b> (so với hôm qua)"] + _kpi_lines(d["kpi"]) + [
        "", "<b>Tuần này</b> (so với cùng kỳ tuần trước)"] + _kpi_lines(w["kpi"]) + [
        "", "<i>≈ = tạm tính (Facebook chốt số theo giờ Mỹ, trễ ~1 ngày)</i>"]
    return "\n".join(lines), [[("↻ Làm mới", "v:stats"), ("⚡ Realtime", "v:rt")], [HOME]]


def _failed_24h():
    return db.q("""SELECT p.id, p.error, p.kind, g.name FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                   WHERE p.status='failed' AND p.done_at>=? ORDER BY p.done_at DESC""", (int(time.time()) - 86400,))


def v_queue(_=""):
    c = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts GROUP BY status")}
    nxt = db.q("""SELECT p.run_at, p.platform, p.kind, p.error, g.name FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                  WHERE p.status='scheduled' ORDER BY p.run_at LIMIT 8""")
    fl = _failed_24h()
    lines = ["🗓 <b>Lịch đăng</b>", _sched_line(), "",
             f"Chờ đăng <b>{n0(c.get('scheduled'))}</b> · đang đăng {n0(c.get('running', 0) + c.get('checking', 0))}"
             f" · tạm dừng {n0(c.get('paused'))} · lỗi 24h <b>{len(fl)}</b>", "", "<b>Sắp đăng</b>"]
    lines += [f"• {dmhm(r['run_at'])} {r['platform'].upper()} {r['kind']} → {E((r['name'] or '?')[:26])}"
              + (" 🛡" if (r["error"] or "").startswith("🛡") else "") for r in nxt] or ["(trống)"]
    if fl:
        lines += ["", "<b>Lỗi gần đây</b>"] + [f"• {E((r['name'] or '?')[:22])}: {E((r['error'] or '')[:70])}" for r in fl[:4]]
    rows = [[_pause_btn(), ("↻ Làm mới", "v:queue")]]
    if fl:
        rows.append([(f"🔁 Đăng lại {len(fl)} bài lỗi 24h", "a:retry")])
    rows.append([HOME])
    return "\n".join(lines), rows


def v_pages(arg=""):
    off, _, g = (arg or "0").partition(":")
    off = max(0, int(off or 0))
    pages = db.pages()
    gs = _groups()
    title = "tất cả"
    if g:
        try:
            title = gs[int(g)]
            pages = [p for p in pages if p.get("grp") == title]
        except (ValueError, IndexError):
            g = ""
    v60 = {r["page_id"]: r["v"] for r in db.q("SELECT page_id, SUM(views) v FROM rt_slots WHERE slot>=? GROUP BY page_id",
                                               (int(time.time()) - 3600,))}
    pages.sort(key=lambda p: (-(v60.get(p["id"]) or 0), -(p["followers"] or 0)))
    part = pages[off:off + PAGE_SIZE]
    lines = [f"📄 <b>Page – {E(title)}</b> ({len(pages)}) · xếp theo lượt xem 60 phút", ""]
    for i, p in enumerate(part, off + 1):
        st = "⏸ " if not p["enabled"] else "🩺 " if p.get("dg_status") == "dead" or p.get("status") == "token_error" else ""
        lines.append(f"{i}. {st}{E(p['name'][:30])} · {n0(p['followers'])} follow · 👁 {n0(v60.get(p['id']))}/60p")
    if not part:
        lines.append("(không có Page)")
    btns = [(f"{i}. {p['name'][:16]}", "v:page:" + p["id"]) for i, p in enumerate(part, off + 1)]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    sfx = f":{g}" if g != "" else ""
    nav = []
    if off > 0:
        nav.append(("◀️ Trước", f"v:pages:{max(0, off - PAGE_SIZE)}{sfx}"))
    if off + PAGE_SIZE < len(pages):
        nav.append(("Sau ▶️", f"v:pages:{off + PAGE_SIZE}{sfx}"))
    rows.append(nav)
    rows.append([("📁 Chọn nhóm", "v:groups"), HOME])
    return "\n".join(lines), rows


def v_groups(_=""):
    gs = _groups()
    pages = db.pages()
    lines = ["📁 <b>Chọn nhóm Page</b>"] + ([] if gs else ["", "Chưa có nhóm – gán nhóm ở mục Fanpage trong SuperPage Pro."])
    btns = [(f"{g[:20]} ({sum(1 for p in pages if p.get('grp') == g)})", f"v:pages:0:{i}") for i, g in enumerate(gs[:30])]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)] + [[("📄 Tất cả Page", "v:pages:0"), HOME]]
    return "\n".join(lines), rows


def v_page(pid=""):
    from . import realtime
    p = db.page(pid)
    if not p:
        return "Không tìm thấy Page (có thể đã bị xoá).", [[("📄 Danh sách", "v:pages:0"), HOME]]
    r = realtime.report("page:" + pid, 1)
    t = {x["status"]: x["n"] for x in db.q("SELECT status, COUNT(*) n FROM posts WHERE page_id=? AND done_at>=? GROUP BY status",
                                           (pid, _midnight()))}
    nxt = db.q("SELECT run_at FROM posts WHERE page_id=? AND status='scheduled' ORDER BY run_at LIMIT 1", (pid,), one=True)
    last = db.q("SELECT done_at FROM posts WHERE page_id=? AND status='done' ORDER BY done_at DESC LIMIT 1", (pid,), one=True)
    n_sch = db.q("SELECT COUNT(*) n FROM posts WHERE page_id=? AND status='scheduled'", (pid,), one=True)["n"]
    health = "✅ Bình thường"
    if p.get("status") == "token_error":
        health = "🔑 Lỗi token – nạp lại token"
    elif p.get("dg_status") == "dead":
        health = "🩺 " + E((p.get("dg_reason") or "Page die")[:80])
    elif (p.get("paused_until") or 0) > time.time():
        health = f"⏳ Facebook tạm chặn tới {dmhm(p['paused_until'])}"
    lines = [f"📄 <b>{E(p['name'])}</b>", f"ID <code>{p['id']}</code>" + (f" · 📁 {E(p['grp'])}" if p.get("grp") else "")
             + (f" · IG @{E(p['ig_username'])}" if p.get("ig_username") else ""),
             f"Trạng thái: {'▶️ Đang bật' if p['enabled'] else '⏸ Đang tắt'} · {health}", "",
             f"👥 Follow: <b>{n0(p['followers'])}</b> ({r['today']['fdelta']:+d} hôm nay)",
             f"⚡ Lượt xem 60 phút: <b>{n0(r['k60']['views'])}</b> · hôm nay {n0(r['today']['views'])}",
             f"<code>{spark([x['views'] for x in r['series'][-12:]])}</code>",
             f"✅ Hôm nay: {n0(t.get('done'))} đã đăng · ❌ {n0(t.get('failed'))} lỗi",
             f"🗓 Chờ đăng: {n0(n_sch)} · bài tới {dmhm(nxt['run_at']) if nxt else '–'}",
             f"🕒 Đăng gần nhất: {dmhm(last['done_at']) if last else '–'}"]
    rows = [[("⏸ Tắt Page" if p["enabled"] else "▶️ Bật Page", "a:pe:" + pid), ("⚡ Realtime Page", "v:rt:page:" + pid)],
            [("↻ Làm mới", "v:page:" + pid), ("📄 Danh sách", "v:pages:0")], [HOME]]
    return "\n".join(lines), rows


def v_health(_=""):
    from . import diag
    s, pr = diag.summary(), diag.progress()
    acc = db.q("SELECT name, dg_status, dg_reason FROM accounts WHERE dg_status IN ('dead','warn') LIMIT 6")
    pg = db.q("SELECT name, dg_reason FROM pages WHERE dg_status='dead' ORDER BY name LIMIT 6")
    lines = ["🩺 <b>Sức khoẻ dàn Page</b>",
             "⛔ Facebook đang chặn API của app!" if engine.api_blocked() else "🟢 Kết nối Facebook bình thường", "",
             f"🧩 App: {s['apps']} · die <b>{s['apps_dead']}</b>",
             f"🔑 Token: {s['tokens']} · die <b>{s['tokens_dead']}</b>",
             f"🏢 BM: {s['bms']} · die <b>{s['bms_dead']}</b>",
             f"📄 Page: {s['pages']} · die <b>{s['pages_dead']}</b> · cảnh báo {s['pages_warn']}",
             f"Kiểm tra lần cuối: {dmhm(s['last'])}" + (" · ⏳ đang kiểm tra…" if pr.get("running") else "")]
    if acc:
        lines += ["", "<b>Token có vấn đề</b>"] + [f"• {E((a['name'] or '?')[:24])}: {E((a['dg_reason'] or '')[:60])}" for a in acc]
    if pg:
        lines += ["", "<b>Page die</b>"] + [f"• {E(p['name'][:24])}: {E((p['dg_reason'] or '')[:60])}" for p in pg]
    return "\n".join(lines), [[("🩺 Kiểm tra ngay", "a:diag"), ("🔑 Kiểm tra token", "a:tok")],
                              [("↻ Làm mới", "v:health"), HOME]]


def v_safe(_=""):
    from . import safety
    c, r = safety.conf(), safety.recent(1)
    by = r["by_rule_24h"]
    pr = next((k for k, v in safety.PRESETS.items() if all(db.get(a) == b for a, b in v.items())), "")
    lines = ["🛡 <b>Đăng an toàn</b> – " + ("<b>BẬT</b>" if c["on"] else "⚠️ <b>TẮT</b>"),
             f"Mức: {({'can_than': '🐢 Cẩn thận', 'can_bang': '⚖️ Cân bằng', 'nhanh': '⚡ Nhanh'}).get(pr, 'tuỳ chỉnh')}", "",
             f"Giờ nghỉ: {c['quiet'] or 'không'} · cách nhau {c['page_gap'] // 60} phút/Page",
             f"Tối đa/ngày/Page: {c['max_day']} bài · {c['max_video']} video · {c['link_day']} bài có link",
             f"Giãn cách Page cùng tài khoản: {c['acct_gap']}s · ngẫu nhiên {c['jitter']}%",
             f"Page mới làm nóng {c['warmup']} ngày · nghỉ {c['spam_h']}h sau lỗi spam", "",
             "<b>Bài được dời 24h qua</b>"] + ([f"• {E(k)}: {v}" for k, v in by.items()] or ["(không có)"])
    rows = [[("⏸ Tắt bộ lọc" if c["on"] else "▶️ Bật bộ lọc", "a:sf:" + ("0" if c["on"] else "1"))],
            [("🐢 Cẩn thận", "a:sp:can_than"), ("⚖️ Cân bằng", "a:sp:can_bang"), ("⚡ Nhanh", "a:sp:nhanh")],
            [("↻ Làm mới", "v:safe"), HOME]]
    return "\n".join(lines), rows


def v_cmt(_=""):
    on = db.get("comment_auto") == "1"
    n_rules = db.q("SELECT COUNT(*) n FROM rules", one=True)["n"]
    lines = ["💬 <b>Bình luận</b>", f"Tự trả lời / ẩn bình luận: {'<b>BẬT</b>' if on else 'TẮT'}",
             f"Số luật từ khoá: {n_rules} · quét mỗi {db.get('comment_poll_min') or '?'} phút"]
    return "\n".join(lines), [[("⏸ Tắt tự động" if on else "▶️ Bật tự động", "a:cm:" + ("0" if on else "1")),
                               ("🔎 Quét ngay", "a:scan")], [HOME]]


def v_jobs(_=""):
    from . import diag, imagegen, profile, realtime
    lines = ["⚙️ <b>Tác vụ nền</b>", ""]
    bj = db.q("SELECT id, name FROM bulk_jobs WHERE status='active' ORDER BY id DESC LIMIT 6")
    for b in bj:
        c = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts WHERE bulk_id=? GROUP BY status", (b["id"],))}
        tot = sum(c.values()) or 1
        lines.append(f"📦 {E((b['name'] or '#' + str(b['id']))[:30])}: {c.get('done', 0)}/{tot} đã đăng "
                     f"({c.get('done', 0) * 100 // tot}%) · lỗi {c.get('failed', 0)}")
    if not bj:
        lines.append("📦 Không có chiến dịch chia video đang chạy")
    pj = profile.jobs(3)
    for j in pj["items"][:2]:
        lines.append(f"🖼 Hồ sơ Page #{j['id']} ({', '.join(j['kinds'])}): ✅ {j['ok']} ❌ {j['fail']} ⏭ {j['skip']} / {j['total']}"
                     f" – {'đang chạy' if j['status'] == 'running' else 'xong' if j['status'] == 'done' else 'đã dừng'}")
    ab = imagegen.batches(3)
    for b in ab["items"][:2]:
        lines.append(f"🎨 Lô ảnh AI #{b['id']} «{E(b['keyword'][:20])}»: ✅ {b['ok']} ❌ {b['fail']} / {b['total']}"
                     f" – {'đang tạo' if b['status'] == 'running' else 'xong' if b['status'] == 'done' else 'đã dừng'}")
    rp, dp = realtime.progress(), diag.progress()
    if rp.get("running"):
        lines.append(f"⚡ Đang đo realtime {rp['done']}/{rp['total']} Page")
    if dp.get("running"):
        lines.append(f"🩺 Đang kiểm tra sức khoẻ: {E(dp.get('step') or '')}")
    return "\n".join(lines), [[("↻ Làm mới", "v:jobs"), HOME]]


def v_notify(_=""):
    th = int(db.get("tg_rt_alert") or 0)
    lines = ["🔔 <b>Thông báo Telegram</b>", "",
             f"❌ Báo khi đăng lỗi / Page, token die: {'<b>BẬT</b>' if db.get('tg_notify') == '1' else 'TẮT'}",
             f"📊 Báo cáo hằng ngày lúc: <b>{E(db.get('tg_report_time') or 'tắt')}</b> (đổi: /baocaogio 21:30, tắt: /baocaogio tat)",
             f"🔥 Báo Page bùng view: " + (f"<b>≥ {n0(th)}</b> lượt xem / 60 phút" if th else "TẮT"),
             "", "<i>Báo bùng view: mỗi Page tối đa 1 lần / 6 giờ.</i>"]
    rows = [[("⏸ Tắt báo lỗi" if db.get("tg_notify") == "1" else "▶️ Bật báo lỗi", "a:nt")],
            [(("✓ " if th == v else "") + lb, f"a:ra:{v}") for v, lb in ((0, "Tắt"), (1000, "1K"), (5000, "5K"))],
            [(("✓ " if th == v else "") + lb, f"a:ra:{v}") for v, lb in ((10000, "10K"), (50000, "50K"), (100000, "100K"))],
            [HOME]]
    return "\n".join(lines), rows


def v_update(_=""):
    from . import updater
    s = updater.state()
    lt, p = s.get("latest") or {}, s.get("progress") or {}
    lines = ["⬆️ <b>Cập nhật</b>", f"Đang dùng: <b>{E(s['current'])}</b>",
             f"Mới nhất: {E(lt.get('version') or '–')}" + (" 🆕" if s.get("available") else " ✓"),
             f"Kiểm tra lần cuối: {dmhm(s.get('checked'))}"]
    if p.get("state") == "downloading":
        lines.append(f"⏳ Đang tải {p['done'] * 100 // max(1, p['total'])}%…")
    elif p.get("state") == "ready":
        lines.append("✅ Đã tải & kiểm tra SHA-256 – sẵn sàng cài")
    elif p.get("state") == "error":
        lines.append(f"❌ {E(p.get('error') or '')[:200]}")
    if s.get("available") and lt.get("notes"):
        lines += ["", "<b>Có gì mới</b>", E(lt["notes"][:900])]
    rows = [[("🔎 Kiểm tra ngay", "a:upchk"), ("↻ Làm mới", "v:update")]]
    if s.get("available") and s.get("frozen"):
        rows.append([("⬆️ Tải & cài bản mới" if p.get("state") != "ready" else "🚀 Cài & khởi động lại", "a:upgo")])
    rows.append([HOME])
    return "\n".join(lines), rows


def v_confirm(cid=""):
    pd = _pending.get(cid)
    if not pd or pd["exp"] < time.time():
        _pending.pop(cid, None)
        return "Không có lệnh nào đang chờ xác nhận (hoặc đã quá 2 phút).", [[HOME]]
    rows = []
    if pd.get("post") is not None:
        cur = pd["post"]["target"]
        gs = _groups()
        opts = [("all", "🌐 Tất cả")] + [(f"g{i}", f"📁 {g[:14]}") for i, g in enumerate(gs[:9])]
        btns = [(("✓ " if cur == k else "") + lb, "a:tg:" + k) for k, lb in opts]
        rows += [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([("✅ Xác nhận", "a:ok"), ("✖️ Huỷ", "a:no")])
    return pd["desc"](), rows


VIEWS = {"home": v_home, "rt": v_rt, "stats": v_stats, "queue": v_queue, "pages": v_pages, "groups": v_groups,
         "page": v_page, "health": v_health, "safe": v_safe, "cmt": v_cmt, "jobs": v_jobs, "notify": v_notify,
         "update": v_update, "confirm": v_confirm}


# ====================== lệnh cần xác nhận ======================
def _ask(cid, desc, do, post=None, mid=None):
    _pending[cid] = {"exp": time.time() + 120, "desc": desc, "do": do, "post": post}
    show(cid, "confirm", mid, cid)


def _ask_post(cid, kind, arg, mid=None):
    post = {"target": "all", "kind": kind, "arg": arg}

    def desc():
        ids, lb = _target(post["target"])
        what = f"✍️ Đăng bài chữ:\n«{E(arg[:300])}»" if kind == "text" else f"🤖 AI viết + tạo ảnh + đăng về:\n«{E(arg[:200])}»"
        return (f"⚠️ <b>Xác nhận</b>\n{what}\n\n🎯 Lên: <b>{E(lb)}</b>\n"
                "Chọn nơi đăng bên dưới, rồi bấm ✅ Xác nhận trong 2 phút (✖️ Huỷ để bỏ).")

    def do():
        ids, lb = _target(post["target"])
        if not ids:
            return "⚠️ Không có Page nào đang bật trong lựa chọn này."
        if kind == "text":
            n = engine.enqueue(ids, ["fb"], "text", {"text": arg}, source="telegram")
            return f"✅ Đã xếp {len(n)} bài vào hàng đăng ({lb}, cách nhau {db.get('delay_between_pages')}s)."
        c = {"name": "Telegram", "topic": arg, "style": "ban_hang", "page_ids": json.dumps(ids), "platform": "fb",
             "with_image": 1}
        _bg(lambda: f"✅ Đã xếp {engine.run_campaign(c)} bài vào hàng đăng ({lb}).", cid)
        return f"🤖 AI đang viết + tạo ảnh cho {len(ids)} Page… (xong sẽ báo)"
    _ask(cid, desc, do, post, mid)


def _retry_failed():
    from . import reels
    n, skip = 0, 0
    for r in _failed_24h():
        ok, _why = reels.can_retry(r["id"])
        if not ok:
            skip += 1
            continue
        if db.xn("UPDATE posts SET status='scheduled', run_at=?, error=NULL, attempts=0 WHERE id=? AND status='failed'",
                 (int(time.time()), r["id"])):
            reels.reset_for_retry(r["id"])
            n += 1
    engine.respace_overdue("đăng lại từ Telegram")
    return f"🔁 Đã xếp lại {n} bài lỗi" + (f" · bỏ qua {skip} Reels có thể đã lên Facebook" if skip else "")


# ====================== nhận lệnh ======================
def _bg(fn, cid):
    def run():
        try:
            out = fn()
            if out:
                send(out, cid)
        except Exception as e:  # noqa
            send(f"❌ Lỗi: {e}", cid)
    threading.Thread(target=run, daemon=True).start()


def _guard(uid, cid):
    """→ None nếu được phép, ngược lại là câu báo lỗi."""
    from . import license
    if not license.valid():
        return "🔑 SuperPage Pro chưa kích hoạt hoặc key đã hết hạn – mở SuperPage Pro để nhập key."
    if uid not in allowed():  # kiểm tra NGƯỜI gửi (không chỉ nhóm chat) → thêm bot vào nhóm cũng không ai ra lệnh trộm được
        return f"⛔ ID {uid} chưa được phép điều khiển SuperPage Pro."
    return None


def handle(msg):
    cid = str(msg["chat"]["id"])
    uid = str((msg.get("from") or {}).get("id") or cid)
    text = (msg.get("text") or "").strip()
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/id", "/start"):
        ok = uid in allowed()
        send(f"Chat ID của bạn: {uid}\n" + ("✅ Đã được phép điều khiển. Bấm các nút bên dưới 👇\n\n" + HELP if ok else
             "⛔ Chưa được phép. Dán Chat ID này vào SuperPage Pro → Telegram → 'ID người được phép'."), cid,
             markup="kb" if ok else {"remove_keyboard": True})
        if ok and cmd == "/start" and not _guard(uid, cid):
            show(cid, "home")
        return
    bad = _guard(uid, cid)
    if bad:
        return send(bad, cid, markup={"remove_keyboard": True} if "⛔" in bad else "kb")
    if text in BTN:  # bấm nút trên bàn phím
        cmd, arg = BTN[text], ""
    elif not text.startswith("/") and cid in _await:  # nội dung cho lệnh vừa bấm
        cmd, arg = _await.pop(cid), text
    elif text.startswith("/"):
        _await.pop(cid, None)
    if cmd in NEED_ARG and not arg.strip():
        _await[cid] = cmd
        return send(NEED_ARG[cmd], cid, markup={"force_reply": True, "input_field_placeholder": "Nhập ở đây…"})
    log(f"Telegram lệnh: {text[:60]}")
    pages = db.pages(True)
    simple = {"/menu": "home", "/rt": "rt", "/thongke": "stats", "/lich": "queue", "/suckhoe": "health",
              "/antoan": "safe", "/thongbao": "notify", "/capnhat": "update", "/tacvu": "jobs"}
    if cmd in simple:
        show(cid, simple[cmd])
    elif cmd == "/help":
        send(HELP, cid)
    elif cmd in ("/baocao", "/report"):
        send("⏳ Đang tổng hợp…", cid)
        _bg(lambda: engine.report_text(24), cid)
    elif cmd == "/baocao7":
        send("⏳ Đang tổng hợp 7 ngày…", cid)
        _bg(lambda: engine.report_text(24 * 7), cid)
    elif cmd == "/pages":
        send(f"{len(pages)} Page đang bật:\n" + "\n".join(
            f"• {p['name']} ({p['followers']:,} follow){' + IG @' + p['ig_username'] if p['ig_username'] else ''}"
            for p in pages), cid)
        show(cid, "pages", arg="0")
    elif cmd == "/tim":
        q = arg.strip().lower()
        hits = [p for p in db.pages() if q in p["name"].lower() or q == p["id"]][:10]
        if len(hits) == 1:
            show(cid, "page", arg=hits[0]["id"])
        else:
            send(f"🔎 {len(hits)} Page khớp «{E(arg[:40])}»" + ("" if hits else " – thử tên khác."), cid,
                 markup=ik([[(p["name"][:30], "v:page:" + p["id"])] for p in hits] + [[HOME]]), html_mode=True)
    elif cmd == "/tamdung":
        engine.set_paused(True, "Telegram")
        send("⏸ Đã TẠM DỪNG toàn bộ lịch đăng. Bài đã hẹn giữ nguyên – gõ /tieptuc để chạy lại.", cid)
    elif cmd == "/tieptuc":
        engine.set_paused(False, "Telegram")
        send("▶️ Đã TIẾP TỤC lịch đăng. Bài bị quá giờ được giãn đều lại, không đăng dồn.", cid)
    elif cmd == "/baocaogio":
        v = arg.strip().lower()
        if v in ("tat", "tắt", "off", "0"):
            db.put("tg_report_time", "")
            return send("Đã tắt báo cáo hằng ngày.", cid)
        try:
            datetime.strptime(v, "%H:%M")
        except ValueError:
            return send("Cú pháp: /baocaogio 21:30 (hoặc /baocaogio tat)", cid)
        db.put("tg_report_time", v)
        send(f"✅ Báo cáo hằng ngày lúc {v}.", cid)
    elif cmd == "/dang":
        _ask_post(cid, "text", arg)
    elif cmd == "/aidang":
        _ask_post(cid, "ai", arg)
    elif cmd == "/xacnhan":
        pd = _pending.pop(cid, None)
        send(pd["do"]() if pd and pd["exp"] > time.time() else "Không có lệnh nào đang chờ xác nhận (hoặc đã quá 2 phút).", cid)
    elif cmd == "/huy":
        _pending.pop(cid, None)
        send("Đã huỷ.", cid)
    elif cmd == "/ai":
        send("✍️ AI đang viết…", cid)
        _bg(lambda: ai.write_post(arg), cid)
    elif cmd == "/token":
        send("⏳ Đang kiểm tra token…", cid)
        _bg(_check_tokens, cid)
    elif cmd == "/binhluan":
        send("⏳ Đang quét bình luận…", cid)
        _bg(lambda: (engine.scan_all_comments(), "✅ Quét xong (xem chi tiết ở nhật ký SuperPage Pro).")[1], cid)
    elif cmd == "/batauto":
        db.put("comment_auto", "1")
        db.put("comment_auto_since", int(time.time()))
        send("✅ Đã BẬT tự động trả lời/ẩn bình luận.", cid)
    elif cmd == "/tatauto":
        db.put("comment_auto", "0")
        send("⏸ Đã TẮT tự động trả lời/ẩn bình luận.", cid)
    else:
        send(HELP, cid)


def _check_tokens():
    r = engine.check_tokens(notify_soon=False)
    if r.get("error"):
        return "⚠️ " + r["error"]
    lines = [f"🔑 {len(r['pages'])} Page – lỗi {r['bad']}, sắp hết hạn {r['soon']}"]
    for x in r["pages"]:
        if not x["ok"] or x["msg"]:
            lines.append(f"• {x['name']}: {x['msg'][:80]}")
    return "\n".join(lines)


def handle_cb(cq):
    """Bấm nút trong bảng điều khiển (callback_query)."""
    m = cq.get("message") or {}
    cid = str((m.get("chat") or {}).get("id") or "")
    mid = m.get("message_id")
    uid = str((cq.get("from") or {}).get("id") or "")
    data = cq.get("data") or ""
    toast = ""
    bad = _guard(uid, cid)
    if bad:
        return _api("answerCallbackQuery", callback_query_id=cq.get("id"), text=bad[:190], show_alert=True)
    view, arg = None, ""
    try:
        if data.startswith("v:"):
            view, _, arg = data[2:].partition(":")
        elif data.startswith("a:"):
            act, _, arg = data[2:].partition(":")
            log(f"Telegram nút: {data[:40]}")
            if act in ("pause", "resume"):
                engine.set_paused(act == "pause", "Telegram")
                toast = "⏸ Đã tạm dừng toàn bộ lịch đăng" if act == "pause" else "▶️ Đã tiếp tục lịch đăng"
                view = "queue" if "Lịch đăng" in (m.get("text") or "")[:20] else "home"
            elif act == "rtnow":
                from . import realtime
                sc = arg or "all"
                pages = engine.usable_pages()
                if sc.startswith("page:"):
                    pages = [p for p in pages if p["id"] == sc[5:]]
                if realtime.progress()["running"]:
                    toast = "Đang đo dở – bấm Làm mới sau ít giây"
                elif pages:
                    threading.Thread(target=realtime.collect_all, args=(pages, "Telegram"), daemon=True).start()
                    toast = f"⚡ Đang đo {len(pages)} Page – bấm Làm mới sau ít giây"
                view, arg = "rt", sc if sc != "all" else ""
            elif act == "retry":
                n = len(_failed_24h())
                _ask(cid, lambda: f"🔁 <b>Xác nhận</b> đăng lại {n} bài lỗi trong 24 giờ qua?\n"
                                  "(Reels có thể đã lên Facebook sẽ tự bỏ qua để không đăng trùng)", _retry_failed, mid=mid)
            elif act == "pe":
                p = db.page(arg)
                if p:
                    db.x("UPDATE pages SET enabled=? WHERE id=?", (0 if p["enabled"] else 1, arg))
                    log(f"Telegram: {'tắt' if p['enabled'] else 'bật'} Page {p['name']}")
                    toast = "⏸ Đã tắt Page – không đăng bài cho Page này" if p["enabled"] else "▶️ Đã bật Page"
                view = "page"
            elif act == "sf":
                db.put("safe_mode", "1" if arg == "1" else "0")
                toast, view = ("🛡 Đã bật Đăng an toàn" if arg == "1" else "⚠️ Đã tắt Đăng an toàn"), "safe"
            elif act == "sp":
                from . import safety
                if arg in safety.PRESETS:
                    for k, v in safety.PRESETS[arg].items():
                        db.put(k, v)
                    log(f"🛡 Telegram: áp dụng mức đăng an toàn {arg}")
                    toast = "Đã áp dụng"
                view = "safe"
            elif act == "cm":
                db.put("comment_auto", "1" if arg == "1" else "0")
                if arg == "1":
                    db.put("comment_auto_since", int(time.time()))
                toast, view = ("Đã bật tự trả lời bình luận" if arg == "1" else "Đã tắt tự trả lời bình luận"), "cmt"
            elif act == "scan":
                _bg(lambda: (engine.scan_all_comments(), "✅ Quét bình luận xong.")[1], cid)
                toast, view = "⏳ Đang quét bình luận…", "cmt"
            elif act == "diag":
                from . import diag
                _bg(lambda: (diag.run("Telegram", notify=engine.notify), None)[1], cid)
                toast, view = "🩺 Đang kiểm tra – bấm Làm mới sau 1–2 phút", "health"
            elif act == "tok":
                _bg(_check_tokens, cid)
                toast, view = "🔑 Đang kiểm tra token…", "health"
            elif act == "nt":
                db.put("tg_notify", "0" if db.get("tg_notify") == "1" else "1")
                toast, view = "Đã lưu", "notify"
            elif act == "ra":
                db.put("tg_rt_alert", str(max(0, int(arg or 0))))
                toast, view = "Đã lưu ngưỡng báo bùng view", "notify"
            elif act == "upchk":
                from . import updater
                try:
                    s = updater.check(notify=None)
                    toast = f"Có bản mới {s['latest']['version']}" if s["available"] else "Đang dùng bản mới nhất"
                except RuntimeError as e:
                    toast = str(e)[:190]
                view = "update"
            elif act == "upgo":
                from . import updater
                st = updater.state()
                if st["progress"].get("state") == "ready":
                    _ask(cid, lambda: "🚀 <b>Xác nhận</b> cài bản mới ngay? SuperPage Pro sẽ tự đóng, cài im lặng rồi mở lại "
                                      "(lịch đăng giữ nguyên; bài đang tải lên dở được xử lý tiếp an toàn).",
                         lambda: (threading.Timer(2, updater.install).start(), "⬆️ Đang cài – app sẽ mở lại sau ít giây.")[1],
                         mid=mid)
                else:
                    try:
                        updater.download()
                        toast = "⏳ Đang tải bản cập nhật – bấm Làm mới để xem tiến độ"
                    except ValueError as e:
                        toast = str(e)[:190]
                    view = "update"
            elif act == "tg":
                pd = _pending.get(cid)
                if pd and pd.get("post") is not None:
                    pd["post"]["target"] = arg
                    pd["exp"] = time.time() + 120
                view, arg = "confirm", cid
            elif act == "ok":
                pd = _pending.pop(cid, None)
                if pd and pd["exp"] > time.time():
                    _edit(cid, mid, pd["desc"]() + "\n\n✅ <b>Đã xác nhận</b>", ik([[HOME]]))
                    send(pd["do"](), cid)
                else:
                    toast = "Lệnh đã hết hạn (quá 2 phút)"
                    view = "home"
            elif act == "no":
                _pending.pop(cid, None)
                toast, view = "Đã huỷ", "home"
        if view:
            show(cid, view, mid, arg)
    finally:
        try:
            _api("answerCallbackQuery", callback_query_id=cq.get("id"), text=toast[:190])
        except Exception:  # noqa
            pass


# ====================== khởi động ======================
def setup_bot():
    """Đăng ký menu lệnh + mô tả bot (hiện cả khi khung chat còn trống)."""
    try:
        _api("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
        _api("setChatMenuButton", menu_button={"type": "commands"})
        _api("setMyShortDescription", short_description="Bảng điều khiển SuperPage Pro: realtime, lịch đăng, Page, báo cáo.")
        _api("setMyDescription", description="🤖 Bảng điều khiển SuperPage Pro.\nBấm START hoặc gõ /menu để mở. "
                                             "Chỉ ID đã được cho phép trong SuperPage Pro mới ra lệnh được.")
    except Exception as e:  # noqa
        log(f"Telegram cài menu lệnh lỗi: {e}", "err")


def ensure_welcome():
    """Gửi bàn phím lệnh + bảng điều khiển 1 lần cho mỗi người được phép (và gửi lại khi bàn phím đổi phiên bản)."""
    try:
        sent = set(json.loads(db.get("tg_kb_sent") or "[]"))
    except ValueError:
        sent = set()
    todo = [c for c in allowed() if f"{c}:{KB_VERSION}" not in sent]
    for c in todo:
        send("✅ SuperPage Pro đã kết nối – có BẢNG ĐIỀU KHIỂN mới!\nBấm 🏠 Bảng điều khiển (hoặc gõ /menu) để xem realtime, "
             "lịch đăng, từng Page, sức khoẻ… ngay trên điện thoại 👇", c)
        sent.add(f"{c}:{KB_VERSION}")
    if todo:
        db.put("tg_kb_sent", json.dumps(sorted(sent)))


def _loop():
    while True:
        tok = db.get("tg_token")
        if not tok:
            time.sleep(10)
            continue
        if tok != _state["token"]:
            _state["token"] = tok
            try:
                me = _api("getMe") or {}
                if me.get("ok"):
                    log(f"Telegram bot @{me['result']['username']} đã kết nối")
                    setup_bot()
                else:
                    log(f"Telegram token sai: {me}", "err")
                    time.sleep(30)
                    continue
            except Exception as e:  # noqa
                log(f"Telegram lỗi kết nối: {e}", "err")
        try:
            ensure_welcome()
        except Exception as e:  # noqa
            log(f"Telegram gửi bàn phím lệnh lỗi: {e}", "err")
        try:
            j = _api("getUpdates", offset=_state["offset"], timeout=50,
                     allowed_updates=["message", "channel_post", "callback_query"]) or {}
            for u in j.get("result", []):
                _state["offset"] = u["update_id"] + 1
                try:
                    if u.get("callback_query"):
                        handle_cb(u["callback_query"])
                        continue
                    m = u.get("message") or u.get("channel_post")
                    if m and m.get("text"):
                        handle(m)
                except Exception as e:  # noqa
                    log(f"Telegram xử lý lệnh lỗi: {e}", "err")
        except Exception:  # noqa
            time.sleep(5)


def start():
    from . import realtime
    engine._notify.append(lambda t: send(t))
    realtime._alert_hooks.append(lambda t: send(t))
    threading.Thread(target=_loop, daemon=True).start()
