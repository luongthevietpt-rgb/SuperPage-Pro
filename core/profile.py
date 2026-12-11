"""SuperPage Pro – HỒ SƠ PAGE HÀNG LOẠT: ảnh đại diện · ảnh bìa · tiểu sử · mô tả.

Quy trình chuẩn cho MỖI Page (chạy nền, tuần tự, nghỉ ngẫu nhiên giữa các Page để không bị coi là spam):
  1. Đọc hồ sơ hiện tại (để so sánh sau khi đổi).
  2. Chuẩn bị giá trị mới: ảnh (có sẵn / AI tạo riêng / lấy từ lô ảnh AI) → cắt đúng tỉ lệ & kích thước Facebook;
     chữ (mẫu có biến {page} {category} {keyword} + spin {a|b}, hoặc AI viết riêng) → cắt gọn theo giới hạn ký tự.
  3. Gửi lên Facebook (ảnh đổi ở dạng ẩn: KHÔNG tạo bài đăng, KHÔNG báo cho người theo dõi).
  4. ĐỌC LẠI hồ sơ để XÁC MINH thay đổi đã có hiệu lực → chỉ báo "✅ Đã xác minh" khi Facebook thật sự trả về giá trị mới.
Chống spam: mỗi Page chỉ đổi ảnh đại diện / ảnh bìa tối đa 1 lần trong `safe_profile_gap_h` giờ (mặc định 24h),
trừ khi bạn bật "Bỏ qua giới hạn". Lỗi token / bị chặn → dừng Page đó, không thử dồn dập.
"""
import json
import random
import re
import threading
import time

from . import ai, db, graph, imgprep
from .log import log, redact

FIELDS = {"avatar": "Ảnh đại diện", "cover": "Ảnh bìa", "about": "Tiểu sử", "description": "Mô tả"}
LIMIT = {"about": 101, "description": 255}
_lock = threading.Lock()
_stop = threading.Event()
_cur = {"job": 0}


def _spin(s):
    pat = re.compile(r"\{([^{}]*\|[^{}]*)\}")
    while True:
        m = pat.search(s or "")
        if not m:
            return s
        s = s[:m.start()] + random.choice(m.group(1).split("|")) + s[m.end():]


def render(tpl, pg, keyword=""):
    t = (tpl or "").replace("{page}", pg.get("name") or "").replace("{category}", pg.get("category") or "") \
        .replace("{keyword}", keyword or "").replace("{followers}", f"{int(pg.get('followers') or 0):,}".replace(",", "."))
    return re.sub(r"\s+", " ", _spin(t)).strip()


def _norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


# ---------------- chuẩn bị kế hoạch ----------------
def _images_for(spec, pages):
    """→ {page_id: đường dẫn ảnh hoặc None (AI tạo lúc chạy)}"""
    src = spec.get("source") or "files"
    out = {}
    if src == "files":
        files = [f for f in spec.get("files") or [] if f]
        if not files:
            raise ValueError("Chưa chọn ảnh")
        order = list(files)
        if spec.get("assign") == "random":
            random.shuffle(order)
        for i, p in enumerate(pages):
            out[p["id"]] = order[i % len(order)]
    elif src == "batch":
        bid = int(spec.get("batch_id") or 0)
        rows = db.q("SELECT page_id, path FROM ai_batch_items WHERE batch_id=? AND state='ok' AND picked=1 ORDER BY id",
                    (bid,))
        if not rows:
            raise ValueError("Lô ảnh AI này chưa có ảnh nào tạo xong / được chọn")
        by = {}
        for r in rows:
            by.setdefault(r["page_id"], []).append(r["path"])
        pool = [r["path"] for r in rows]
        for i, p in enumerate(pages):
            out[p["id"]] = (by.get(p["id"]) or [pool[i % len(pool)]])[0]
    elif src == "ai":
        if not (spec.get("prompt") or "").strip():
            raise ValueError("Nhập mô tả / từ khoá để AI tạo ảnh")
        for p in pages:
            out[p["id"]] = None
    else:
        raise ValueError("Nguồn ảnh không hợp lệ")
    return out


def plan(d, with_ai_text=False):
    """Xem trước: Page nào sẽ nhận ảnh / chữ gì. Chữ AI chỉ viết thật khi with_ai_text=True (tốn lượt AI)."""
    ids = [str(i) for i in dict.fromkeys(d.get("page_ids") or [])]
    pages = [p for p in (db.page(i) for i in ids) if p]
    if not pages:
        raise ValueError("Chưa chọn Page")
    fields = {k: v for k, v in (d.get("fields") or {}).items() if k in FIELDS and v and v.get("on")}
    if not fields:
        raise ValueError("Chưa bật mục nào để cập nhật (ảnh đại diện / ảnh bìa / tiểu sử / mô tả)")
    rows = []
    imgs = {k: _images_for(v, pages) for k, v in fields.items() if k in ("avatar", "cover")}
    warns = []
    for k in ("avatar", "cover"):
        if k in fields and fields[k].get("source") == "files":
            for f in dict.fromkeys(fields[k].get("files") or []):
                try:
                    _, w = imgprep.check(f, k)
                    warns += w
                except imgprep.ImageError as e:
                    warns.append(str(e))
    gap = int(db.get("safe_profile_gap_h") or 24)
    for p in pages:
        r = {"page_id": p["id"], "name": p["name"], "picture": p.get("picture"), "items": {}}
        for k, spec in fields.items():
            if k in ("avatar", "cover"):
                path = imgs[k][p["id"]]
                r["items"][k] = {"value": path or "", "ai": path is None}
                if not d.get("force") and _recent(p["id"], k, gap):
                    r["items"][k]["skip"] = f"Đã đổi {FIELDS[k].lower()} trong {gap} giờ qua (chống spam)"
            else:
                lim = min(int(spec.get("max") or LIMIT[k]), LIMIT[k])
                if spec.get("mode") == "ai":
                    v = ai.write_bio(p["name"], p.get("category") or "", spec.get("keyword") or "", lim,
                                     "bio" if k == "about" else "desc", spec.get("tone") or "") if with_ai_text else ""
                    r["items"][k] = {"value": v, "ai": not with_ai_text}
                else:
                    v = ai.fit(render(spec.get("text") or "", p, spec.get("keyword") or ""), lim)
                    if not v:
                        raise ValueError(f"Nội dung {FIELDS[k].lower()} trống")
                    r["items"][k] = {"value": v, "ai": False, "len": len(v)}
        rows.append(r)
    return {"rows": rows, "fields": list(fields), "warnings": list(dict.fromkeys(warns))[:12], "n": len(pages)}


def _recent(pid, field, hours):
    if hours <= 0:
        return False
    return bool(db.q("""SELECT 1 FROM profile_items WHERE page_id=? AND field=? AND state='ok' AND updated>=? LIMIT 1""",
                     (pid, field, int(time.time()) - hours * 3600), one=True))


# ---------------- chạy ----------------
def running():
    return _cur["job"] if _lock.locked() else 0


def start(d):
    if _lock.locked():
        raise ValueError("Đang có 1 lượt cập nhật hồ sơ Page chạy – đợi xong hoặc bấm Dừng")
    pl = plan(d, with_ai_text=False)
    fields = {k: v for k, v in (d.get("fields") or {}).items() if k in pl["fields"]}
    now = int(time.time())
    params = {"fields": fields, "force": bool(d.get("force")),
              "delay_min": int(d.get("delay_min") or db.get("profile_delay_min") or 8),
              "delay_max": int(d.get("delay_max") or db.get("profile_delay_max") or 20)}
    jid = db.x("INSERT INTO profile_jobs(created, kind, params, status, total) VALUES(?,?,?,?,?)",
               (now, ",".join(pl["fields"]), json.dumps(params, ensure_ascii=False), "running",
                sum(len(r["items"]) for r in pl["rows"])))
    rows = []
    for r in pl["rows"]:
        for k, it in r["items"].items():
            rows.append((jid, r["page_id"], r["name"], k, it.get("value") or "", "skip" if it.get("skip") else "pending",
                         it.get("skip") or "", now))
    db.x_many("""INSERT INTO profile_items(job_id, page_id, page_name, field, value, state, error, updated)
                 VALUES(?,?,?,?,?,?,?,?)""", rows)
    _launch(jid)
    return jid


def _launch(jid):
    _stop.clear()
    threading.Thread(target=_run, args=(jid,), daemon=True, name=f"sp-profile-{jid}").start()


def stop():
    _stop.set()


def resume(jid):
    j = db.q("SELECT * FROM profile_jobs WHERE id=?", (jid,), one=True)
    if not j:
        raise ValueError("Không thấy lượt cập nhật")
    if _lock.locked():
        raise ValueError("Đang có lượt khác chạy")
    db.x("UPDATE profile_items SET state='pending', error='' WHERE job_id=? AND state IN ('running','stopped')", (jid,))
    db.x("UPDATE profile_jobs SET status='running', finished=0 WHERE id=?", (jid,))
    _launch(jid)


def retry_failed(jid):
    if _lock.locked():
        raise ValueError("Đang có lượt khác chạy")
    n = db.xn("UPDATE profile_items SET state='pending', error='' WHERE job_id=? AND state='fail'", (jid,))
    if not n:
        raise ValueError("Không có mục lỗi nào để thử lại")
    db.x("UPDATE profile_jobs SET status='running', finished=0 WHERE id=?", (jid,))
    _launch(jid)
    return n


def recover():
    """Mở lại app khi đang chạy dở → đánh dấu 'đã dừng' (bấm Tiếp tục để chạy nốt, không tự chạy lại)."""
    db.x("UPDATE profile_items SET state='stopped' WHERE state IN ('running','pending') AND job_id IN "
         "(SELECT id FROM profile_jobs WHERE status='running')")
    db.x("UPDATE profile_jobs SET status='stopped', msg='SuperPage đã tắt khi đang chạy – bấm Tiếp tục' WHERE status='running'")


def _counts(jid):
    c = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM profile_items WHERE job_id=? GROUP BY state", (jid,))}
    db.x("UPDATE profile_jobs SET ok=?, fail=?, skip=? WHERE id=?", (c.get("ok", 0), c.get("fail", 0), c.get("skip", 0), jid))
    return c


def _run(jid):
    with _lock:
        _cur["job"] = jid
        try:
            _run_inner(jid)
        except Exception as e:  # noqa
            log(f"🖼 Cập nhật hồ sơ Page lỗi: {e}", "err")
            db.x("UPDATE profile_jobs SET status='stopped', msg=? WHERE id=?", (redact(str(e))[:300], jid))
        finally:
            _cur["job"] = 0


def _run_inner(jid):
    job = db.q("SELECT * FROM profile_jobs WHERE id=?", (jid,), one=True)
    params = json.loads(job["params"] or "{}")
    fields = params.get("fields") or {}
    dmin, dmax = max(3, params.get("delay_min", 8)), max(3, params.get("delay_max", 20))
    order = ("cover", "avatar", "about", "description")  # ảnh trước, chữ sau
    pages = [r["page_id"] for r in db.q("SELECT DISTINCT page_id FROM profile_items WHERE job_id=? AND state='pending' "
                                        "ORDER BY id", (jid,))]
    log(f"🖼 Bắt đầu cập nhật hồ sơ {len(pages)} Page ({', '.join(FIELDS[f] for f in fields)})")
    for i, pid in enumerate(pages):
        if _stop.is_set():
            break
        items = db.q("SELECT * FROM profile_items WHERE job_id=? AND page_id=? AND state='pending'", (jid, pid))
        items.sort(key=lambda r: order.index(r["field"]) if r["field"] in order else 9)
        pg = db.page(pid)
        if not pg or not pg.get("token"):
            for it in items:
                db.x("UPDATE profile_items SET state='fail', error=?, updated=? WHERE id=?",
                     ("Page không còn / không đọc được token", int(time.time()), it["id"]))
            continue
        try:
            before = graph.read_profile(pid, pg["token"])
        except graph.GraphError as e:
            before = {}
            if e.kind in ("token", "blocked"):
                for it in items:
                    db.x("UPDATE profile_items SET state='fail', error=?, updated=? WHERE id=?",
                         (redact(str(e))[:300], int(time.time()), it["id"]))
                log(f"🖼 {pg['name']}: bỏ qua – {e}", "err")
                _counts(jid)
                continue
        dead = False
        for it in items:
            if _stop.is_set():
                break
            if dead:
                db.x("UPDATE profile_items SET state='fail', error=?, updated=? WHERE id=?",
                     ("Bỏ qua vì lỗi token/chặn ở mục trước", int(time.time()), it["id"]))
                continue
            db.x("UPDATE profile_items SET state='running', updated=? WHERE id=?", (int(time.time()), it["id"]))
            try:
                ok, verified, note, val = _apply(pg, it, fields.get(it["field"]) or {}, before)
                db.x("UPDATE profile_items SET state=?, verified=?, error=?, value=?, updated=? WHERE id=?",
                     ("ok" if ok else "fail", 1 if verified else 0, note[:300], val or it["value"], int(time.time()), it["id"]))
                log(f"🖼 {pg['name']}: {FIELDS[it['field']]} – {'✅' if ok else '❌'} {note}", "info" if ok else "err")
            except (graph.GraphError, ai.AIError, imgprep.ImageError, OSError) as e:
                kind = getattr(e, "kind", "")
                db.x("UPDATE profile_items SET state='fail', error=?, updated=? WHERE id=?",
                     (redact(str(e))[:300], int(time.time()), it["id"]))
                log(f"🖼 {pg['name']}: {FIELDS[it['field']]} lỗi – {e}", "err")
                if kind in ("token", "blocked", "spam"):
                    dead = True
                    if kind == "spam":
                        db.x("UPDATE pages SET spam_at=? WHERE id=?", (int(time.time()), pid))
            time.sleep(1.5)
        _counts(jid)
        if i < len(pages) - 1 and not _stop.is_set():
            _stop.wait(random.uniform(dmin, max(dmin, dmax)))
    c = _counts(jid)
    st = "stopped" if _stop.is_set() else "done"
    if st == "stopped":
        db.x("UPDATE profile_items SET state='stopped' WHERE job_id=? AND state IN ('pending','running')", (jid,))
    db.x("UPDATE profile_jobs SET status=?, finished=?, msg=? WHERE id=?",
         (st, int(time.time()), "Đã dừng theo yêu cầu" if st == "stopped" else "", jid))
    log(f"🖼 Cập nhật hồ sơ Page {'đã dừng' if st == 'stopped' else 'xong'}: ✅ {c.get('ok', 0)} · "
        f"❌ {c.get('fail', 0)} · ⏭ {c.get('skip', 0)}")


def _apply(pg, it, spec, before):
    """→ (ok, verified, ghi chú, giá trị thật đã dùng)"""
    pid, tok, f = pg["id"], pg["token"], it["field"]
    if f in ("avatar", "cover"):
        src = it["value"]
        if not src:
            prompt = render(spec.get("prompt") or "", pg, spec.get("keyword") or "")
            prompt += (" Square logo-style avatar, centered subject, simple clean background."
                       if f == "avatar" else " Wide banner composition, subject centered, empty space on both sides.")
            src = ai.image(f"{prompt} For a Facebook page named '{pg['name']}'.", aspect="1:1" if f == "avatar" else "21:9")
        ready = imgprep.prepare(src, f, float(spec.get("focus_y") or 0.5))
        if f == "avatar":
            graph.set_avatar(pid, tok, ready)
        else:
            graph.set_cover(pid, tok, ready)
        verified = False
        for wait in (3, 6):
            time.sleep(wait)
            try:
                now = graph.read_profile(pid, tok)
            except graph.GraphError:
                continue
            key = "picture" if f == "avatar" else "cover"
            if now.get(key) and now.get(key) != before.get(key):
                verified = True
                before[key] = now[key]
                if f == "avatar":
                    db.x("UPDATE pages SET picture=? WHERE id=?", (now["picture"], pid))
                break
        return True, verified, ("Đã xác minh trên Facebook" if verified else
                                "Facebook đã nhận – ảnh có thể mất vài phút mới hiện"), src
    # chữ
    lim = min(int(spec.get("max") or LIMIT[f]), LIMIT[f])
    val = it["value"]
    if not val:
        val = ai.write_bio(pg["name"], pg.get("category") or "", spec.get("keyword") or "", lim,
                           "bio" if f == "about" else "desc", spec.get("tone") or "")
    val = ai.fit(val, lim)
    try:
        graph.set_about(pid, tok, **{f: val})
    except graph.GraphError as e:
        if f == "about" and getattr(e, "code", None) == 100 and len(val) > 80 and any(
                k in str(e).lower() for k in ("character", "length", "long", "ký tự")):
            val = ai.fit(val, 80)  # Page kiểu mới giới hạn phần Giới thiệu ngắn hơn → thử lại 1 lần bản ngắn
            graph.set_about(pid, tok, **{f: val})
        else:
            raise
    verified = False
    try:
        now = graph.read_profile(pid, tok)
        verified = _norm(now.get(f)) == _norm(val)
        if not verified and f == "description" and not now.get("description"):
            return True, False, "Facebook đã nhận – Page kiểu mới có thể không hiển thị trường Mô tả", val
    except graph.GraphError:
        pass
    return True, verified, ("Đã xác minh trên Facebook" if verified else "Facebook đã nhận (chưa đọc lại được để xác minh)"), val


# ---------------- hiển thị ----------------
def jobs(limit=20):
    out = db.q("SELECT * FROM profile_jobs ORDER BY id DESC LIMIT ?", (limit,))
    for j in out:
        j["params"] = None
        j["kinds"] = [FIELDS.get(k, k) for k in (j.get("kind") or "").split(",") if k]
        j["pending"] = (db.q("SELECT COUNT(*) n FROM profile_items WHERE job_id=? AND state IN ('pending','running')",
                             (j["id"],), one=True) or {}).get("n", 0)
    return {"items": out, "running": running()}


def items(jid):
    rows = db.q("SELECT * FROM profile_items WHERE job_id=? ORDER BY page_name, id", (jid,))
    for r in rows:
        r["field_vn"] = FIELDS.get(r["field"], r["field"])
        r["is_file"] = r["field"] in ("avatar", "cover")
    return rows
