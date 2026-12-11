"""SuperPage Pro – AI TẠO ẢNH HÀNG LOẠT CHO NHIỀU PAGE THEO TỪ KHOÁ (Google Gemini / Imagen).

Mỗi Page nhận ảnh RIÊNG (không trùng nhau → không bị Facebook coi là nội dung hàng loạt): tool ghép từ khoá +
phong cách + tên/lĩnh vực của Page + 1 biến thể bố cục/ánh sáng khác nhau cho từng ảnh.
Ảnh được tạo đúng tỉ lệ (1:1 đại diện, 21:9 bìa, 4:5 / 1:1 bài đăng) rồi chuẩn hoá đúng kích thước Facebook.
Xong có thể: xem & bỏ chọn ảnh không ưng → tạo lại từng ảnh → "Áp dụng làm ảnh đại diện / ảnh bìa" (chuyển sang
Hồ sơ Page, mỗi Page dùng đúng ảnh của nó) hoặc mở thư mục ảnh để dùng đăng bài.

Gói miễn phí của Gemini giới hạn số ảnh/phút & /ngày → tool chạy 2 luồng, tự chờ khi Google báo 429 rồi thử lại.
"""
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import ai, db, imgprep
from .log import log, redact

KINDS = {"avatar": ("1:1", "avatar", "Ảnh đại diện"), "cover": ("21:9", "cover", "Ảnh bìa"),
         "post": ("1:1", "post", "Ảnh bài đăng vuông"), "post45": ("4:5", "post45", "Ảnh bài đăng dọc 4:5")}
STYLES = {
    "": "",
    "photo": "professional photography, natural light, sharp focus, realistic",
    "flat": "modern flat vector illustration, clean shapes, minimal",
    "3d": "high-end 3D render, soft studio lighting, glossy materials",
    "minimal": "minimalist, lots of negative space, elegant, premium brand look",
    "vibrant": "vibrant colors, energetic, eye-catching social media style",
    "luxury": "luxury premium aesthetic, dark background, gold accents, cinematic lighting",
}
VARIANTS = ["close-up composition", "wide composition", "top-down view", "soft morning light", "golden hour light",
            "studio backdrop", "outdoor scene", "pastel palette", "bold contrast palette", "warm color palette",
            "cool color palette", "bokeh background", "symmetrical layout", "dynamic diagonal layout",
            "lifestyle context", "product hero shot", "textured background", "gradient background"]
WORKERS = 2
_stop = threading.Event()
_run = {"batch": 0}
_lock = threading.Lock()


def build_prompt(keyword, style, kind, page=None, extra="", variant=""):
    k = KINDS[kind][2]
    hint = {"avatar": "square profile picture for a brand page, single centered subject, recognizable at small size",
            "cover": "wide cover banner for a brand page, main subject in the center third, calm empty areas left and right",
            "post": "square social media post image", "post45": "vertical 4:5 social media post image"}[kind]
    parts = [f"{hint}.", f"Topic / keyword: {keyword}."]
    if page:
        parts.append(f"Brand page name: {page.get('name')}" + (f", category: {page['category']}" if page.get("category") else "")
                     + ". Do not write the name as text.")
    if STYLES.get(style):
        parts.append(f"Style: {STYLES[style]}.")
    if variant:
        parts.append(f"Variation: {variant}.")
    if extra:
        parts.append(extra.strip())
    parts.append("No text, no letters, no watermark, no logos of real brands. Safe for all audiences.")
    return " ".join(parts), k


def create(d):
    if _lock.locked():
        raise ValueError("Đang có 1 lô ảnh AI chạy – đợi xong hoặc bấm Dừng")
    kw = (d.get("keyword") or "").strip()
    if not kw:
        raise ValueError("Nhập từ khoá để AI tạo ảnh")
    kind = d.get("kind") if d.get("kind") in KINDS else "avatar"
    style = d.get("style") if d.get("style") in STYLES else ""
    per = max(1, min(4, int(d.get("per_page") or 1)))
    ids = [str(i) for i in dict.fromkeys(d.get("page_ids") or [])]
    pages = [p for p in (db.page(i) for i in ids) if p]
    no_page = not pages
    if no_page:
        n = max(1, min(50, int(d.get("count") or 4)))
        pages = [{"id": "", "name": "", "category": ""}] * n
        per = 1
    if len(pages) * per > 500:
        raise ValueError("Tối đa 500 ảnh mỗi lô")
    if db.get("ai_provider") != "openai" and not db.get("gemini_key"):
        raise ValueError("Chưa nhập Gemini API key (Cài đặt → AI)")
    model = db.get("openai_image_model") if db.get("ai_provider") == "openai" else db.get("gemini_image_model")
    bid = db.x("INSERT INTO ai_batches(created, keyword, style, kind, per_page, model, status, total) VALUES(?,?,?,?,?,?,?,?)",
               (int(time.time()), kw[:300], style, kind, per, model or "", "running", len(pages) * per))
    rows = []
    vs = VARIANTS[:]
    random.shuffle(vs)
    i = 0
    for p in pages:
        for _ in range(per):
            prompt, _k = build_prompt(kw, style, kind, None if no_page or not d.get("use_page") else p,
                                      d.get("extra") or "", vs[i % len(vs)])
            rows.append((bid, p["id"], p.get("name") or f"Ảnh {i + 1}", prompt, "pending", int(time.time())))
            i += 1
    db.x_many("INSERT INTO ai_batch_items(batch_id, page_id, page_name, prompt, state, updated) VALUES(?,?,?,?,?,?)", rows)
    _launch(bid)
    return bid


def _launch(bid):
    _stop.clear()
    threading.Thread(target=_runner, args=(bid,), daemon=True, name=f"sp-aiimg-{bid}").start()


def stop():
    _stop.set()


def running():
    return _run["batch"] if _lock.locked() else 0


def _dir(bid):
    return os.path.join(db.AI_IMG, f"lo_{bid}")


def _one(bid, kind, it):
    if _stop.is_set():
        return
    db.x("UPDATE ai_batch_items SET state='running', updated=? WHERE id=?", (int(time.time()), it["id"]))
    try:
        raw = ai.image(it["prompt"], aspect=KINDS[kind][0], out_dir=os.path.join(_dir(bid), "goc"))
        out = imgprep.prepare(raw, KINDS[kind][1])
        dst = os.path.join(_dir(bid), f"{it['id']}_{kind}.jpg")
        os.replace(out, dst)
        db.x("UPDATE ai_batch_items SET state='ok', path=?, error='', updated=? WHERE id=?", (dst, int(time.time()), it["id"]))
    except Exception as e:  # noqa
        db.x("UPDATE ai_batch_items SET state='fail', error=?, updated=? WHERE id=?",
             (redact(str(e))[:300], int(time.time()), it["id"]))
        if "429" in str(e) or "hạn mức" in str(e):
            time.sleep(20)


def _runner(bid):
    with _lock:
        _run["batch"] = bid
        try:
            b = db.q("SELECT * FROM ai_batches WHERE id=?", (bid,), one=True)
            todo = db.q("SELECT * FROM ai_batch_items WHERE batch_id=? AND state IN ('pending','stopped') ORDER BY id", (bid,))
            log(f"🎨 AI tạo {len(todo)} ảnh – từ khoá: {b['keyword']}")
            os.makedirs(_dir(bid), exist_ok=True)
            with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                list(ex.map(lambda it: _one(bid, b["kind"], it), todo))
            c = _counts(bid)
            st = "stopped" if _stop.is_set() else "done"
            if st == "stopped":
                db.x("UPDATE ai_batch_items SET state='stopped' WHERE batch_id=? AND state IN ('pending','running')", (bid,))
            db.x("UPDATE ai_batches SET status=?, finished=? WHERE id=?", (st, int(time.time()), bid))
            log(f"🎨 Lô ảnh AI #{bid} {'đã dừng' if st == 'stopped' else 'xong'}: ✅ {c.get('ok', 0)} · ❌ {c.get('fail', 0)}")
        except Exception as e:  # noqa
            log(f"🎨 Lô ảnh AI lỗi: {e}", "err")
            db.x("UPDATE ai_batches SET status='stopped', msg=? WHERE id=?", (redact(str(e))[:300], bid))
        finally:
            _run["batch"] = 0


def _counts(bid):
    c = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM ai_batch_items WHERE batch_id=? GROUP BY state", (bid,))}
    db.x("UPDATE ai_batches SET ok=?, fail=? WHERE id=?", (c.get("ok", 0), c.get("fail", 0), bid))
    return c


def resume(bid):
    if _lock.locked():
        raise ValueError("Đang có lô khác chạy")
    n = db.xn("UPDATE ai_batch_items SET state='pending', error='' WHERE batch_id=? AND state IN ('fail','stopped')", (bid,))
    if not n:
        raise ValueError("Không còn ảnh nào cần tạo lại")
    db.x("UPDATE ai_batches SET status='running', finished=0 WHERE id=?", (bid,))
    _launch(bid)
    return n


def regen(item_id):
    """Tạo lại 1 ảnh (biến thể mới)."""
    it = db.q("SELECT * FROM ai_batch_items WHERE id=?", (item_id,), one=True)
    if not it:
        raise ValueError("Không thấy ảnh")
    if _lock.locked():
        raise ValueError("Đợi lô ảnh đang chạy xong")
    b = db.q("SELECT * FROM ai_batches WHERE id=?", (it["batch_id"],), one=True)
    prompt = it["prompt"].rsplit(" Variation:", 1)[0] + f" Variation: {random.choice(VARIANTS)}." \
        if " Variation:" in it["prompt"] else it["prompt"] + f" Variation: {random.choice(VARIANTS)}."
    db.x("UPDATE ai_batch_items SET prompt=?, state='pending' WHERE id=?", (prompt, item_id))
    db.x("UPDATE ai_batches SET status='running' WHERE id=?", (b["id"],))
    _launch(b["id"])


def pick(item_id, on):
    db.x("UPDATE ai_batch_items SET picked=? WHERE id=?", (1 if on else 0, int(item_id)))


def delete(bid):
    """Xoá lô ảnh + toàn bộ file ảnh của lô."""
    if running() == bid:
        raise ValueError("Lô đang chạy – bấm Dừng trước")
    import shutil
    shutil.rmtree(_dir(bid), ignore_errors=True)
    db.x("DELETE FROM ai_batch_items WHERE batch_id=?", (bid,))
    db.x("DELETE FROM ai_batches WHERE id=?", (bid,))


def batches(limit=30):
    out = db.q("SELECT * FROM ai_batches ORDER BY id DESC LIMIT ?", (limit,))
    for b in out:
        b["kind_vn"] = KINDS.get(b["kind"], ("", "", b["kind"]))[2]
        b["folder"] = _dir(b["id"])
    return {"items": out, "running": running()}


def items(bid):
    return db.q("SELECT id, page_id, page_name, prompt, path, state, error, picked FROM ai_batch_items WHERE batch_id=? "
                "ORDER BY id", (bid,))


def recover():
    db.x("UPDATE ai_batch_items SET state='stopped' WHERE state IN ('running','pending') AND batch_id IN "
         "(SELECT id FROM ai_batches WHERE status='running')")
    db.x("UPDATE ai_batches SET status='stopped', msg='SuperPage đã tắt khi đang chạy – bấm Tiếp tục' WHERE status='running'")


def info():
    return {"kinds": {k: v[2] for k, v in KINDS.items()}, "styles": list(STYLES)}


