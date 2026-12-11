"""SuperPage 2.1 – SỬA CAPTION HÀNG LOẠT theo chiến dịch.

Chọn 1 chiến dịch → sửa caption của TẤT CẢ bài trong chiến dịch đó, cả bài ĐÃ ĐĂNG lẫn bài CHƯA ĐĂNG:
  • Bài đã đăng (Facebook): sửa thẳng trên bài cũ qua Graph API (giữ nguyên ID, lượt xem, tương tác).
  • Bài chưa đăng: sửa caption trong lịch → tới giờ sẽ đăng bằng caption mới.
  • Instagram: Meta KHÔNG cho sửa caption qua API → bỏ qua (báo rõ số bài).

3 kiểu sửa:
  replace – thay toàn bộ bằng caption mới (biến {page} {ten_video} {stt}, spin {a|b}, tự thêm hậu tố mỗi bài 1 bản)
  find    – tìm & thay 1 đoạn (VD đổi link affiliate cũ → link mới). Bài đã đăng: tool đọc caption THẬT trên
            Facebook rồi mới thay, giữ nguyên phần còn lại (kể cả hậu tố). Bài không chứa đoạn cần tìm → bỏ qua.
  append  – thêm 1 dòng vào cuối caption (bài đã có dòng đó rồi → bỏ qua, chạy lại không bị lặp).

An toàn:
  • Chạy nền, lần lượt từng bài, xen kẽ giữa các Page, nghỉ ~1,2 giây/bài → không dồn 1 Page.
  • Facebook chặn tạm / quá tải 3 lần liên tiếp → tự dừng, bấm "Chạy tiếp" sau.
  • Tắt tool giữa chừng → lượt sửa chuyển sang "Đã dừng", bấm "Chạy tiếp" sẽ sửa NỐT các bài còn lại
    (bài đã sửa được đánh dấu, không sửa lại lần 2).
"""
import json
import os
import random
import threading
import time

from . import caption as cap, db, graph, license
from .engine import notify, spin
from .log import log, redact

MODES = ("replace", "find", "append")
MODE_VN = {"replace": "Thay toàn bộ caption", "find": "Tìm & thay", "append": "Thêm dòng cuối"}
DELAY = 1.2
MAX_ERRORS = 200
BLOCK_STOP = 3
_lock = threading.Lock()
_running = {"id": 0}
_stop = {}


# ---------------- tuỳ chọn ----------------
def options(d):
    mode = d.get("mode") if d.get("mode") in MODES else "replace"
    try:
        smax = max(1, min(4, int(d.get("suffix_max") or 2)))
    except (TypeError, ValueError):
        smax = 2
    o = {"mode": mode,
         "caption": str(d.get("caption") or "").strip(),
         "find": str(d.get("find") or ""),
         "repl": str(d.get("repl") or ""),
         "append": str(d.get("append") or "").strip(),
         "suffix": bool(d.get("suffix", True)) and mode == "replace",
         "suffix_pool": str(d.get("suffix_pool") or cap.DEFAULT_POOL),
         "suffix_max": smax,
         "done": bool(d.get("done", True)),
         "pending": bool(d.get("pending", True)),
         "seed": int(d.get("seed") or random.randint(1, 2 ** 31))}
    if mode == "replace" and not o["caption"]:
        raise ValueError("Chưa nhập caption mới")
    if mode == "find":
        if not o["find"].strip():
            raise ValueError("Chưa nhập đoạn cần tìm")
        if o["find"] == o["repl"]:
            raise ValueError("Đoạn thay thế giống hệt đoạn cần tìm")
    if mode == "append" and not o["append"]:
        raise ValueError("Chưa nhập dòng cần thêm")
    if not (o["done"] or o["pending"]):
        raise ValueError("Chọn ít nhất 1 loại bài để sửa (đã đăng / chưa đăng)")
    for k in ("caption", "append", "repl"):
        if len(o[k]) > 5000:
            raise ValueError("Caption quá dài (tối đa 5000 ký tự)")
    return o


# ---------------- bài của chiến dịch ----------------
def _cls(p):
    st = p["status"]
    if st == "done":
        if p["platform"] == "ig":
            return "ig"
        return "done" if (p["result"] or "").strip() and "{" not in (p["result"] or "") else "noid"
    if st in ("scheduled", "paused"):
        return "pending"
    if st in ("running", "checking", "unknown"):
        return "busy"
    return "other"


def _posts(bid):
    rows = db.q("""SELECT id, page_id, platform, kind, status, result, payload, run_at FROM posts
                   WHERE bulk_id=? ORDER BY run_at, id""", (bid,))
    seen = {}
    for r in rows:
        key = (r["page_id"], r["platform"])
        r["k"] = seen.get(key, 0)
        seen[key] = r["k"] + 1
        try:
            r["pl"] = json.loads(r["payload"] or "{}")
        except ValueError:
            r["pl"] = {}
        r["cls"] = _cls(r)
    return rows


def _render(tpl, p, page_name):
    stem = os.path.splitext(os.path.basename(p["pl"].get("video_name") or ""))[0]
    return (tpl.replace("{page}", page_name or "").replace("{ten_video}", stem)
            .replace("{stt}", str(p["k"] + 1))).strip()


def transform(o, old, p, page_name, sfx=None):
    """→ caption mới, hoặc None nếu bài này không cần sửa."""
    old = old or ""
    if o["mode"] == "replace":
        new = _render(o["caption"], p, page_name)
        if sfx:
            new = sfx.make(new, p["page_id"])
    elif o["mode"] == "find":
        if o["find"] not in old:
            return None
        new = old.replace(o["find"], o["repl"])
    else:
        add = _render(o["append"], p, page_name)
        if add and add in old:
            return None
        new = (old.rstrip() + "\n" + add) if old.strip() else add
    return new if new != old else None


def _suffixer(o):
    if not o["suffix"]:
        return None
    return cap.Suffixer(cap.parse_pool(o["suffix_pool"]), o["seed"] + 3, 1, o["suffix_max"])


def _job_bulk(bid):
    row = db.q("SELECT * FROM bulk_jobs WHERE id=?", (bid,), one=True)
    if not row:
        raise ValueError("Không thấy chiến dịch")
    return row


def preview(bid, d):
    o = options(d)
    _job_bulk(bid)
    posts = _posts(bid)
    names = {p["id"]: p["name"] for p in db.pages()}
    cnt = {}
    for p in posts:
        cnt[p["cls"]] = cnt.get(p["cls"], 0) + 1
    sfx = _suffixer(o)
    samples, match_done, match_pending = [], 0, 0
    for p in posts:
        if p["cls"] not in ("done", "pending"):
            continue
        if (p["cls"] == "done" and not o["done"]) or (p["cls"] == "pending" and not o["pending"]):
            continue
        old = p["pl"].get("text", "")
        new = transform(o, old, p, names.get(p["page_id"], ""), sfx)
        if new is None:
            continue
        if p["cls"] == "done":
            match_done += 1
        else:
            match_pending += 1
        if len(samples) < 6:
            samples.append({"page": names.get(p["page_id"], p["page_id"]), "state": p["cls"],
                            "old": old[:400], "new": spin(new)[:400]})
    n_done = cnt.get("done", 0) if o["done"] else 0
    eta = int((n_done * (DELAY + 0.8 + (0.6 if o["mode"] != "replace" else 0))))
    warns = []
    if cnt.get("ig"):
        warns.append(f"{cnt['ig']} bài Instagram: Meta không cho sửa caption qua API → bỏ qua.")
    if cnt.get("busy"):
        warns.append(f"{cnt['busy']} bài đang đăng / chờ Facebook xác nhận → bỏ qua, sửa lại sau khi xong.")
    if cnt.get("noid"):
        warns.append(f"{cnt['noid']} bài đã đăng nhưng không có ID bài → không sửa được.")
    if o["mode"] == "find":
        warns.append("Bài đã đăng: tool đọc caption THẬT trên Facebook rồi mới thay – số bài khớp ở trên chỉ là ước tính.")
    if _running["id"]:
        warns.append("Đang có 1 lượt sửa caption khác chạy – chờ xong mới bắt đầu được lượt mới.")
    return {"counts": cnt, "done": n_done, "pending": cnt.get("pending", 0) if o["pending"] else 0,
            "match_done": match_done, "match_pending": match_pending, "eta_sec": eta,
            "samples": samples, "warnings": warns, "seed": o["seed"], "mode_vn": MODE_VN[o["mode"]]}


# ---------------- chạy ----------------
def start(bid, d):
    o = options(d)
    brow = _job_bulk(bid)
    with _lock:
        if _running["id"]:
            raise ValueError("Đang có 1 lượt sửa caption chạy – chờ xong hoặc bấm Dừng")
        total = sum(1 for p in _posts(bid) if p["cls"] == "done") if o["done"] else 0
        jid = db.x("""INSERT INTO caption_edits(bulk_id, created, mode, params, status, total) VALUES(?,?,?,?,?,?)""",
                   (bid, int(time.time()), o["mode"], json.dumps(o, ensure_ascii=False), "running", total))
        _running["id"] = jid
    log(f"📝 Sửa caption chiến dịch '{brow['name']}' ({MODE_VN[o['mode']]}): {total} bài đã đăng"
        + (" + bài chưa đăng" if o["pending"] else ""))
    threading.Thread(target=_run, args=(jid,), daemon=True, name="sp-recaption").start()
    return jid


def resume(jid):
    row = db.q("SELECT * FROM caption_edits WHERE id=?", (jid,), one=True)
    if not row:
        raise ValueError("Không thấy lượt sửa caption")
    if row["status"] == "running":
        raise ValueError("Lượt này đang chạy")
    with _lock:
        if _running["id"]:
            raise ValueError("Đang có 1 lượt sửa caption chạy – chờ xong hoặc bấm Dừng")
        db.x("UPDATE caption_edits SET status='running', fail=0, skip=0, errors='[]', msg='', finished=0 WHERE id=?", (jid,))
        _running["id"] = jid
    threading.Thread(target=_run, args=(jid,), daemon=True, name="sp-recaption").start()
    return jid


def stop(jid):
    ev = _stop.get(jid)
    if ev:
        ev.set()
        return True
    db.x("UPDATE caption_edits SET status='stopped', msg='Đã dừng' WHERE id=? AND status='running'", (jid,))
    return False


def recover():
    """Gọi khi mở tool: lượt sửa đang chạy dở lúc tắt tool → 'Đã dừng' (bấm Chạy tiếp để sửa nốt)."""
    return db.xn("""UPDATE caption_edits SET status='stopped', msg='SuperPage đã tắt giữa chừng – bấm “Chạy tiếp” để sửa nốt'
                   WHERE status='running'""")


def _round_robin(items):
    by = {}
    for p in items:
        by.setdefault(p["page_id"], []).append(p)
    out, lists = [], list(by.values())
    i = 0
    while lists:
        lst = lists[i % len(lists)]
        out.append(lst.pop(0))
        if not lst:
            lists.remove(lst)
        else:
            i += 1
    return out


def _save_payload(p, new, jid, where_status):
    pl = dict(p["pl"])
    pl.setdefault("text_orig", pl.get("text", ""))
    pl["text"] = new
    pl["cap_edit"] = jid
    return db.xn(f"UPDATE posts SET payload=? WHERE id=? AND status IN ({where_status})",
                (json.dumps(pl, ensure_ascii=False), p["id"]))


def _run(jid):
    ev = _stop[jid] = threading.Event()
    row = db.q("SELECT * FROM caption_edits WHERE id=?", (jid,), one=True)
    o = json.loads(row["params"] or "{}")
    bid = row["bulk_id"]
    bname = (db.q("SELECT name FROM bulk_jobs WHERE id=?", (bid,), one=True) or {}).get("name", f"#{bid}")
    ok, fail, skip, pend = row["ok"] or 0, 0, 0, row["pending"] or 0
    errors, status, msg = [], "done", ""

    def save(final=False):
        db.x("""UPDATE caption_edits SET ok=?, fail=?, skip=?, pending=?, errors=?, status=?, msg=?, finished=?
                WHERE id=?""", (ok, fail, skip, pend, json.dumps(errors[:MAX_ERRORS], ensure_ascii=False),
                                status if final else "running", msg, int(time.time()) if final else 0, jid))

    try:
        pages = {p["id"]: p for p in db.pages()}
        names = {k: v.get("name") or k for k, v in pages.items()}
        posts = _posts(bid)
        sfx = _suffixer(o)
        # 1) bài CHƯA ĐĂNG: sửa trong lịch (không gọi Facebook)
        if o.get("pending"):
            for p in posts:
                if p["cls"] != "pending" or p["pl"].get("cap_edit") == jid:
                    continue
                new = transform(o, p["pl"].get("text", ""), p, names.get(p["page_id"], ""), sfx)
                if new is not None and _save_payload(p, new, jid, "'scheduled','paused'"):
                    pend += 1
            save()
        # 2) bài ĐÃ ĐĂNG trên Facebook: sửa qua Graph API, xen kẽ các Page
        if o.get("done"):
            todo = _round_robin([p for p in posts if p["cls"] == "done" and p["pl"].get("cap_edit") != jid])
            bad_page, blocks = {}, 0
            for p in todo:
                if ev.is_set():
                    status, msg = "stopped", "Đã dừng theo yêu cầu – bấm “Chạy tiếp” để sửa nốt"
                    break
                if not license.valid():
                    status, msg = "stopped", "Bản quyền hết hạn – gia hạn rồi bấm “Chạy tiếp”"
                    break
                pid = p["page_id"]
                pg = pages.get(pid)
                name = names.get(pid, pid)
                if pid in bad_page or not pg or not pg.get("token"):
                    fail += 1
                    errors.append({"page": name, "id": p["result"],
                                   "msg": bad_page.get(pid) or "Page không còn trong danh sách / chưa có token"})
                    continue
                try:
                    old = graph.get_caption(p["result"], pg["token"], p["kind"]) if o["mode"] != "replace" \
                        else p["pl"].get("text", "")
                    new = transform(o, old, p, name, sfx)
                    if new is None:
                        skip += 1
                    else:
                        if o["mode"] != "find":
                            new = spin(new)
                        graph.edit_caption(p["result"], pg["token"], p["kind"], new)
                        _save_payload(p, new, jid, "'done'")
                        ok += 1
                    blocks = 0
                except graph.GraphError as e:
                    fail += 1
                    errors.append({"page": name, "id": p["result"], "msg": redact(str(e))[:300]})
                    if e.kind == "token":
                        bad_page[pid] = "Token Page lỗi – nạp lại token rồi bấm “Chạy tiếp”"
                    if e.kind in ("blocked", "spam", "rate"):
                        blocks += 1
                        if blocks >= BLOCK_STOP:
                            status = "stopped"
                            msg = "Facebook đang chặn tạm / quá tải – tự dừng. Chờ vài giờ rồi bấm “Chạy tiếp”"
                            break
                except Exception as e:  # noqa
                    fail += 1
                    errors.append({"page": name, "id": p["result"], "msg": redact(str(e))[:300]})
                save()
                ev.wait(DELAY)
        if status == "done" and o.get("mode") == "replace" and o.get("pending"):
            _remember_caption(bid, o["caption"])
    except Exception as e:  # noqa
        status, msg = "stopped", redact(f"Lỗi: {e}")[:300]
        log(f"📝 Sửa caption lỗi: {e}", "err")
    finally:
        save(final=True)
        _stop.pop(jid, None)
        with _lock:
            if _running["id"] == jid:
                _running["id"] = 0
    line = (f"📝 Sửa caption '{bname}': ✅ {ok} bài đã đăng" + (f", 📅 {pend} bài chưa đăng" if pend else "")
            + (f", ⏭ {skip} bỏ qua" if skip else "") + (f", ❌ {fail} lỗi" if fail else "")
            + (f" – {msg}" if msg else ""))
    log(line, "err" if fail or status != "done" else "info")
    notify(line)


def _remember_caption(bid, text):
    row = db.q("SELECT settings FROM bulk_jobs WHERE id=?", (bid,), one=True)
    if not row:
        return
    try:
        s = json.loads(row["settings"] or "{}")
    except ValueError:
        s = {}
    s["caption"] = text
    db.x("UPDATE bulk_jobs SET settings=? WHERE id=?", (json.dumps(s, ensure_ascii=False), bid))


def jobs(bid, limit=10):
    out = []
    for r in db.q("SELECT * FROM caption_edits WHERE bulk_id=? ORDER BY id DESC LIMIT ?", (bid, limit)):
        p = json.loads(r["params"] or "{}")
        out.append({"id": r["id"], "created": r["created"], "finished": r["finished"], "mode": r["mode"],
                    "mode_vn": MODE_VN.get(r["mode"], r["mode"]), "status": r["status"], "total": r["total"],
                    "ok": r["ok"], "fail": r["fail"], "skip": r["skip"], "pending": r["pending"], "msg": r["msg"],
                    "errors": json.loads(r["errors"] or "[]")[:50],
                    "what": (p.get("caption") or (f"{p.get('find')} → {p.get('repl')}" if r["mode"] == "find" else p.get("append")) or "")[:160]})
    return out


def latest(bid):
    j = jobs(bid, 1)
    return j[0] if j else None


def running_id():
    return _running["id"]
