"""Bot Telegram: điều khiển từ xa + nhận báo cáo. Chỉ nghe lệnh từ Chat ID đã cho phép."""
import threading
import time

import requests

from . import ai, db, engine
from .log import log, redact

HELP = """🤖 SuperPage Pro Bot – các lệnh:
/baocao – báo cáo tương tác 24h tất cả Page
/baocao7 – báo cáo 7 ngày
/pages – danh sách Page đang bật
/lich – các bài đang chờ đăng
/dang <nội dung> – đăng bài chữ lên TẤT CẢ Page đang bật (cần /xacnhan)
/ai <chủ đề> – AI viết bài (xem trước, chưa đăng)
/aidang <chủ đề> – AI viết + tạo ảnh rồi đăng lên tất cả Page (cần /xacnhan)
/token – kiểm tra hạn token các Page
/binhluan – quét & tự trả lời bình luận ngay
/batauto, /tatauto – bật/tắt tự động trả lời bình luận
/id – xem Chat ID của bạn
👉 Không cần gõ: bấm các nút ở bàn phím bên dưới khung chat."""

# ---------- Bàn phím lệnh luôn hiện dưới khung chat ----------
BUTTONS = [
    [("📊 Báo cáo 24h", "/baocao"), ("📈 Báo cáo 7 ngày", "/baocao7")],
    [("📄 Danh sách Page", "/pages"), ("🗓 Lịch chờ đăng", "/lich")],
    [("✍️ Đăng bài", "/dang"), ("🤖 AI viết + đăng", "/aidang")],
    [("✨ AI viết thử", "/ai"), ("🔑 Kiểm tra token", "/token")],
    [("💬 Quét bình luận", "/binhluan"), ("▶️ Bật auto BL", "/batauto"), ("⏸ Tắt auto BL", "/tatauto")],
    [("❓ Hướng dẫn", "/help")],
]
BTN = {label: cmd for row in BUTTONS for label, cmd in row}
BTN.update({"✅ Xác nhận": "/xacnhan", "✖️ Huỷ": "/huy"})
CONFIRM_KB = {"keyboard": [[{"text": "✅ Xác nhận"}, {"text": "✖️ Huỷ"}]], "resize_keyboard": True,
              "one_time_keyboard": True, "input_field_placeholder": "Xác nhận hoặc huỷ…"}
KEYBOARD = {"keyboard": [[{"text": label} for label, _ in row] for row in BUTTONS],
            "resize_keyboard": True, "is_persistent": True, "input_field_placeholder": "Chọn lệnh bên dưới…"}
KB_VERSION = "2"  # tăng số này khi đổi bàn phím → bot tự gửi lại cho mọi người dùng được phép
COMMANDS = [  # menu "/" và nút Menu cạnh ô nhập tin nhắn
    ("baocao", "📊 Báo cáo tương tác 24h"), ("baocao7", "📈 Báo cáo 7 ngày"), ("pages", "📄 Danh sách Page"),
    ("lich", "🗓 Bài đang chờ đăng"), ("dang", "✍️ Đăng bài lên tất cả Page"), ("aidang", "🤖 AI viết + tạo ảnh + đăng"),
    ("ai", "✨ AI viết thử (chưa đăng)"), ("token", "🔑 Kiểm tra hạn token"), ("binhluan", "💬 Quét & trả lời bình luận"),
    ("batauto", "▶️ Bật tự trả lời bình luận"), ("tatauto", "⏸ Tắt tự trả lời bình luận"),
    ("xacnhan", "✅ Xác nhận lệnh đang chờ"), ("huy", "✖️ Huỷ lệnh đang chờ"), ("help", "❓ Hướng dẫn"),
    ("id", "🆔 Xem ID của bạn")]
NEED_ARG = {"/dang": "✍️ Gửi NỘI DUNG bài muốn đăng lên tất cả Page (hoặc /huy):",
            "/ai": "✨ Gửi CHỦ ĐỀ để AI viết thử (hoặc /huy):",
            "/aidang": "🤖 Gửi CHỦ ĐỀ để AI viết + tạo ảnh + đăng (hoặc /huy):"}
_await = {}  # chat_id → lệnh đang chờ người dùng gõ nội dung

_state = {"offset": 0, "token": None}


def _api(method, **kw):
    tok = db.get("tg_token")
    if not tok:
        return None
    r = requests.post(f"https://api.telegram.org/bot{tok}/{method}", json=kw, timeout=70)
    return r.json()


def allowed():
    return [c.strip() for c in (db.get("tg_chat_ids") or "").split(",") if c.strip()]


def send(text, chat_id=None, markup="kb"):
    """Gửi tin. Mặc định kèm bàn phím lệnh (chỉ cho người được phép)."""
    text = redact(text)
    for cid in ([chat_id] if chat_id else allowed()):
        mk = KEYBOARD if markup == "kb" and str(cid) in allowed() else (None if markup == "kb" else markup)
        chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]
        for n, chunk in enumerate(chunks):
            kw = {"chat_id": cid, "text": chunk, "disable_web_page_preview": True}
            if mk and n == len(chunks) - 1:
                kw["reply_markup"] = mk
            try:
                _api("sendMessage", **kw)
            except Exception as e:  # noqa
                log(f"Telegram gửi lỗi: {e}", "err")


def setup_bot():
    """Đăng ký menu lệnh + mô tả bot (hiện cả khi khung chat còn trống)."""
    try:
        _api("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
        _api("setChatMenuButton", menu_button={"type": "commands"})
        _api("setMyShortDescription", short_description="Điều khiển SuperPage Pro: đăng bài, báo cáo, bình luận cho dàn Fanpage.")
        _api("setMyDescription", description="🤖 Bot điều khiển SuperPage Pro.\nBấm START hoặc gõ /start để hiện bàn phím lệnh. "
                                             "Chỉ ID đã được cho phép trong SuperPage Pro mới ra lệnh được.")
    except Exception as e:  # noqa
        log(f"Telegram cài menu lệnh lỗi: {e}", "err")


def ensure_welcome():
    """Gửi bàn phím lệnh 1 lần cho mỗi người được phép (và gửi lại khi bàn phím đổi phiên bản)."""
    import json as _j
    try:
        sent = set(_j.loads(db.get("tg_kb_sent") or "[]"))
    except ValueError:
        sent = set()
    todo = [c for c in allowed() if f"{c}:{KB_VERSION}" not in sent]
    for c in todo:
        send("✅ SuperPage Pro đã kết nối!\nCác lệnh điều khiển luôn nằm ở bàn phím bên dưới 👇 "
             "(nếu bị ẩn, bấm biểu tượng ⌨️ cạnh ô nhập tin nhắn).", c)
        sent.add(f"{c}:{KB_VERSION}")
    if todo:
        db.put("tg_kb_sent", _j.dumps(sorted(sent)))


def _bg(fn, cid):
    def run():
        try:
            out = fn()
            if out:
                send(out, cid)
        except Exception as e:  # noqa
            send(f"❌ Lỗi: {e}", cid)
    threading.Thread(target=run, daemon=True).start()


_pending = {}  # chat_id → (hết hạn, mô tả, hàm thực hiện)


def handle(msg):
    cid = str(msg["chat"]["id"])
    uid = str((msg.get("from") or {}).get("id") or cid)
    text = (msg.get("text") or "").strip()
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/id", "/start"):
        ok = uid in allowed()
        return send(f"Chat ID của bạn: {uid}\n" + ("✅ Đã được phép điều khiển. Bấm các nút bên dưới 👇\n\n" + HELP if ok else
                    "⛔ Chưa được phép. Dán Chat ID này vào SuperPage Pro → Telegram → 'ID người được phép'."), cid,
                    markup="kb" if ok else {"remove_keyboard": True})
    from . import license
    if not license.valid():
        return send("🔑 SuperPage Pro chưa kích hoạt hoặc key đã hết hạn – mở SuperPage Pro để nhập key.", cid)
    if uid not in allowed():  # kiểm tra NGƯỜI gửi (không chỉ nhóm chat) → thêm bot vào nhóm cũng không ai ra lệnh trộm được
        return send(f"⛔ ID {uid} chưa được phép điều khiển SuperPage Pro.", cid, markup={"remove_keyboard": True})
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
    ids = [p["id"] for p in pages]
    if cmd == "/help":
        send(HELP, cid)
    elif cmd in ("/baocao", "/report"):
        send("⏳ Đang tổng hợp…", cid)
        _bg(lambda: engine.report_text(24), cid)
    elif cmd == "/baocao7":
        send("⏳ Đang tổng hợp 7 ngày…", cid)
        _bg(lambda: engine.report_text(24 * 7), cid)
    elif cmd == "/pages":
        send(f"{len(pages)} Page đang bật:\n" + "\n".join(
            f"• {p['name']} ({p['followers']:,} follow){' + IG @' + p['ig_username'] if p['ig_username'] else ''}" for p in pages), cid)
    elif cmd == "/lich":
        rows = db.q("SELECT p.*, g.name FROM posts p LEFT JOIN pages g ON g.id=p.page_id WHERE p.status='scheduled' ORDER BY p.run_at LIMIT 30")
        send("⏳ Bài chờ đăng:\n" + ("\n".join(
            f"• {time.strftime('%d/%m %H:%M', time.localtime(r['run_at']))} {r['platform'].upper()} {r['kind']} → {r['name']}" for r in rows)
            or "(trống)"), cid)
    elif cmd == "/dang":
        if not arg:
            return send("Cú pháp: /dang <nội dung bài>", cid)
        def do(arg=arg):
            n = engine.enqueue(ids, ["fb"], "text", {"text": arg}, source="telegram")
            return f"✅ Đã xếp {len(n)} bài vào hàng đăng (cách nhau {db.get('delay_between_pages')}s)."
        _pending[cid] = (time.time() + 120, do)
        send(f"⚠️ Sẽ đăng lên {len(ids)} Page:\n«{arg[:300]}»\n\nBấm ✅ Xác nhận trong 2 phút để đăng, ✖️ Huỷ để bỏ.", cid,
             markup=CONFIRM_KB)
    elif cmd == "/xacnhan":
        exp, do = _pending.pop(cid, (0, None))
        send(do() if do and exp > time.time() else "Không có lệnh nào đang chờ xác nhận (hoặc đã quá 2 phút).", cid)
    elif cmd == "/huy":
        _pending.pop(cid, None)
        send("Đã huỷ.", cid)
    elif cmd == "/ai":
        if not arg:
            return send("Cú pháp: /ai <chủ đề>", cid)
        send("✍️ AI đang viết…", cid)
        _bg(lambda: ai.write_post(arg), cid)
    elif cmd == "/aidang":
        if not arg:
            return send("Cú pháp: /aidang <chủ đề>", cid)
        c = {"name": "Telegram", "topic": arg, "style": "ban_hang", "page_ids": __import__("json").dumps(ids),
             "platform": "fb", "with_image": 1}

        def do(c=c):
            send(f"🤖 AI đang viết + tạo ảnh cho {len(ids)} Page…", cid)
            _bg(lambda: f"✅ Đã xếp {engine.run_campaign(c)} bài vào hàng đăng.", cid)
            return "⏳ Đang chạy…"
        _pending[cid] = (time.time() + 120, do)
        send(f"⚠️ AI sẽ viết và đăng lên {len(ids)} Page về: «{arg[:200]}»\nBấm ✅ Xác nhận trong 2 phút để chạy, ✖️ Huỷ để bỏ.", cid,
             markup=CONFIRM_KB)
    elif cmd == "/token":
        send("⏳ Đang kiểm tra token…", cid)

        def chk():
            r = engine.check_tokens(notify_soon=False)
            if r.get("error"):
                return "⚠️ " + r["error"]
            lines = [f"🔑 {len(r['pages'])} Page – lỗi {r['bad']}, sắp hết hạn {r['soon']}"]
            for x in r["pages"]:
                if not x["ok"] or x["msg"]:
                    lines.append(f"• {x['name']}: {x['msg'][:80]}")
            return "\n".join(lines)
        _bg(chk, cid)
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
            j = _api("getUpdates", offset=_state["offset"], timeout=50) or {}
            for u in j.get("result", []):
                _state["offset"] = u["update_id"] + 1
                m = u.get("message") or u.get("channel_post")
                if m and m.get("text"):
                    try:
                        handle(m)
                    except Exception as e:  # noqa
                        log(f"Telegram xử lý lệnh lỗi: {e}", "err")
        except Exception:  # noqa
            time.sleep(5)


def start():
    engine._notify.append(lambda t: send(t))
    threading.Thread(target=_loop, daemon=True).start()
