"""SuperPage Pro – quản trị dàn Fanpage Facebook & Instagram qua API chính thức của Meta."""
import hmac
import json
import os
import secrets
import sys
import threading
import time
import uuid
import webbrowser

from flask import Flask, jsonify, render_template, request, send_file

from core import (accounts, ai, bulk as bulkv, caption, db, diag, engine, excel, graph, imagegen, license, profile, proxy,
                  purge, realtime, recaption, reels, safety, stats, telegram, updater, videocheck)
from core.version import APP_NAME, VERSION
from core.log import log, redact, since

BASE = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    BASE = getattr(sys, "_MEIPASS", BASE)
app = Flask(__name__, template_folder=os.path.join(BASE, "templates"), static_folder=os.path.join(BASE, "static"))
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 ** 3
_WIN = {}  # cửa sổ pywebview (để mở hộp thoại chọn thư mục)
SESSION_TOKEN = secrets.token_urlsafe(32)  # mã phiên mới mỗi lần mở app, chỉ giao diện SuperPage biết
ALLOWED_HOSTS = ("127.0.0.1", "localhost")


def _hostname(h):
    h = (h or "").strip().lower()
    if h.startswith("["):
        return h.split("]")[0] + "]"
    return h.split(":")[0]


@app.before_request
def guard():
    """Chặn DNS-rebinding (Host lạ), trang web khác gọi vào (Origin lạ) và gọi API không có mã phiên."""
    if _hostname(request.host) not in ALLOWED_HOSTS:
        return "Forbidden host", 403
    origin = request.headers.get("Origin")
    if origin and origin != "null":
        o = origin.split("://", 1)[-1]
        if _hostname(o) not in ALLOWED_HOSTS:
            return jsonify(error="Origin không hợp lệ"), 403
    if request.path.startswith("/api/"):
        tok = request.headers.get("X-TDUP-Token", "")
        if not tok and request.path == "/api/file" and request.method == "GET":
            tok = request.args.get("t", "")
        if not hmac.compare_digest(tok, SESSION_TOKEN):
            return jsonify(error="Phiên làm việc hết hạn – hãy tải lại trang (F5) hoặc mở lại SuperPage"), 401
        if not request.path.startswith("/api/license/") and not license.valid():
            _, msg, _ = license.status()
            return jsonify(error=f"🔑 {msg}", need_license=True), 402


@app.after_request
def headers(resp):
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.path.startswith("/api/") or request.path == "/":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _inside_data(p):
    try:
        p = os.path.realpath(p)
        return os.path.commonpath([p, os.path.realpath(db.DATA)]) == os.path.realpath(db.DATA)
    except ValueError:
        return False


def J():
    return request.get_json(silent=True) or {}


def bg(fn, *a, **kw):
    def run():
        try:
            fn(*a, **kw)
        except Exception as e:  # noqa
            log(f"Lỗi: {e}", "err")
    threading.Thread(target=run, daemon=True).start()


@app.errorhandler(Exception)
def on_err(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return jsonify(error=e.description), e.code
    log(f"Lỗi: {e}", "err")
    return jsonify(error=redact(e)), 400


@app.get("/")
def index():
    return render_template("index.html", version=VERSION, app_name=APP_NAME, session_token=SESSION_TOKEN)


@app.get("/api/state")
def state():
    cnt = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts GROUP BY status")}
    return jsonify(settings=db.public_settings(), pages=[db.public_page(p) for p in db.pages()], counts=cnt,
                   proxies=[{k: x[k] for k in ("id", "label", "status", "enabled")} for x in proxy.all_proxies()],
                   rules=db.q("SELECT * FROM rules ORDER BY id DESC"),
                   campaigns=db.q("SELECT * FROM campaigns ORDER BY id DESC"), diag=diag.summary())


@app.post("/api/settings")
def save_settings():
    d = J()
    for k in d.pop("clear", None) or []:  # nút "Xoá key đã lưu"
        if k in db.SECRET_KEYS and k not in db.HIDDEN_KEYS:
            db.put(k, "")
            log(f"Đã xoá {k}")
    if "graph_version" in d:
        v = str(d["graph_version"]).strip()
        if not graph.VERSION_RE.match(v):
            return jsonify(error=f"Phiên bản Graph API '{v}' không hợp lệ (dạng đúng: v27.0)"), 400
        if v != graph.ver():
            return jsonify(error="Đổi phiên bản Graph API bằng nút 'Kiểm tra & chuyển' để tool thử trước"), 400
    for k, v in d.items():
        if k in db.HIDDEN_KEYS:
            continue
        if k in db.SECRET_KEYS and (not str(v).strip() or str(v).startswith("••••")):
            continue  # ô bí mật để trống / đang che → giữ nguyên giá trị đã lưu
        if k in db.DEFAULTS or k in ("comment_auto_since",):
            if k == "comment_auto" and v == "1" and db.get("comment_auto") != "1":
                db.put("comment_auto_since", int(time.time()))
            db.put(k, v)
    return jsonify(ok=True)


# ---------------- Pages ----------------
def _import_tokens(tokens):
    added, msgs = 0, []
    accounts.seed()
    for raw in tokens:
        t = raw.strip()
        if not t:
            continue
        acc = accounts.begin_import(t)   # gắn proxy (nếu có) TRƯỚC lệnh gọi Facebook đầu tiên
        try:
            t2, note = graph.long_lived_user_token(t)
            if t2 != t:
                accounts.set_token(acc, t2)
            who = graph.me(t2)
            pages = graph.fetch_pages(t2)
            if not pages:
                info = graph.debug_token(t2)
                if info.get("type") == "PAGE" or info.get("profile_id"):
                    pages = [{**graph.call("GET", "me", t2, {"fields": "id,name,category,picture{url},followers_count,fan_count,instagram_business_account{id,username}"}),
                              "access_token": t2}]
            for p in pages:
                ig = p.get("instagram_business_account") or {}
                old = db.page(p["id"])
                db.x("""INSERT INTO pages(id,name,token,category,picture,followers,ig_id,ig_username,enabled,grp,updated,added_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, token=excluded.token,
                        category=excluded.category, picture=excluded.picture, followers=excluded.followers,
                        ig_id=excluded.ig_id, ig_username=excluded.ig_username, updated=excluded.updated,
                        status='ok', status_msg='', paused_until=0""",
                     (p["id"], p.get("name"), db.enc_token(p["access_token"]), p.get("category"),
                      ((p.get("picture") or {}).get("data") or {}).get("url"),
                      p.get("followers_count") or p.get("fan_count") or 0, ig.get("id"), ig.get("username"),
                      old["enabled"] if old else 1, old["grp"] if old else "", int(time.time()), int(time.time())))
                added += 1
            accounts.finish_import(acc, who.get("id"), who.get("name"), [p["id"] for p in pages])
            msgs.append(f"✅ {who.get('name', '?')}: {len(pages)} Page. {note}")
            users = [u for u in json.loads(db.get("user_tokens_json") or "[]") if u != t]
            if t2 not in users:
                users.append(t2)
            db.put("user_tokens_json", json.dumps(users))
        except Exception as e:  # noqa
            accounts.fail_import(acc, e)
            msgs.append(f"❌ Token {t[:12]}…: {e}")
    proxy.invalidate()
    for m in msgs:
        log(m)
    return added, msgs


@app.post("/api/pages/import")
def pages_import():
    toks = [t for t in (J().get("tokens") or "").replace(",", "\n").splitlines() if t.strip()]
    if not toks:
        return jsonify(error="Dán ít nhất 1 access token"), 400
    n, msgs = _import_tokens(toks)
    return jsonify(ok=True, added=n, msgs=msgs)


@app.post("/api/pages/refresh")
def pages_refresh():
    toks = json.loads(db.get("user_tokens_json") or "[]")
    if not toks:
        return jsonify(error="Chưa có token nào đã lưu – hãy nhập token trước"), 400
    n, msgs = _import_tokens(toks)
    return jsonify(ok=True, added=n, msgs=msgs)


@app.post("/api/pages/check_tokens")
def pages_check_tokens():
    r = engine.check_tokens(notify_soon=False)
    if r.get("error"):
        return jsonify(error=r["error"]), 400
    return jsonify(ok=True, **r)


@app.post("/api/api_recheck")
def api_recheck():
    if not engine.api_blocked():
        return jsonify(ok=True, blocked=False)
    if engine.probe_api():
        engine.clear_api_blocked("bạn bấm kiểm tra lại")
        engine.respace_overdue("Facebook vừa mở chặn API")
        return jsonify(ok=True, blocked=False)
    return jsonify(ok=True, blocked=True)


@app.post("/api/pages/update")
def pages_update():
    d = J()
    for pid in d.get("ids", []):
        if "enabled" in d:
            db.x("UPDATE pages SET enabled=? WHERE id=?", (1 if d["enabled"] else 0, pid))
        if "grp" in d:
            db.x("UPDATE pages SET grp=? WHERE id=?", (d["grp"], pid))
    return jsonify(ok=True)


@app.post("/api/pages/delete")
def pages_delete():
    """Pro: xoá Page = XOÁ SẠCH (lịch, lịch sử, Reels, số liệu…) khỏi dữ liệu của tool."""
    d = J()
    r = purge.purge_pages(d.get("ids", []))
    wiped = purge.finalize(bool(d.get("wipe_backups")))
    log(purge.summary_text("pages", r, wiped))
    return jsonify(ok=True, **r, wiped=wiped)


# ---------------- 🧹 Quản lý & xoá sạch dữ liệu (Pro) ----------------
@app.get("/api/data/overview")
def data_overview():
    accounts.seed()
    apps = {r["id"]: dict(r) for r in db.q("SELECT * FROM dg_apps")}
    accs = accounts.all_accounts()
    for a in accs:
        aid = a.get("app_id") or ""
        if aid and aid not in apps:
            apps[aid] = {"id": aid, "name": a.get("app_name") or "", "status": "", "reason": "", "checked": 0}
    cur = (db.get("app_id") or "").strip()
    if cur and cur not in apps:
        apps[cur] = {"id": cur, "name": "App trong Cài đặt", "status": "", "reason": "", "checked": 0}
    pages = db.q("SELECT id, name, picture, grp, account_id, app_id, followers, enabled, status, dg_status FROM pages ORDER BY name")
    for x in apps.values():
        x["n_tokens"] = sum(1 for a in accs if (a.get("app_id") or "") == x["id"])
        x["n_pages"] = sum(1 for p in pages if (p.get("app_id") or "") == x["id"])
        x["in_settings"] = x["id"] == cur
    nposts = {r["page_id"]: r["n"] for r in db.q("SELECT page_id, COUNT(*) n FROM posts GROUP BY page_id")}
    for p in pages:
        p["n_posts"] = nposts.get(p["id"], 0)
    for a in accs:
        a["n_pages"] = sum(1 for p in pages if p["account_id"] == a["id"])
    size = sum(os.path.getsize(os.path.join(db.DATA, f)) for f in os.listdir(db.DATA)
               if f.startswith("tdup.db") and os.path.isfile(os.path.join(db.DATA, f)))
    bk = [f for f in os.listdir(db.BACKUPS)] if os.path.isdir(db.BACKUPS) else []
    return jsonify(apps=sorted(apps.values(), key=lambda x: (x.get("status") != "dead", x.get("name") or "")),
                   tokens=[{k: a.get(k) for k in ("id", "name", "uid", "token_mask", "app_id", "app_name", "status",
                                                   "dg_status", "n_pages", "created")} for a in accs],
                   pages=pages, db_mb=round(size / 1048576, 2), n_backups=len(bk), data_dir=db.DATA)


@app.post("/api/data/purge")
def data_purge():
    d = J()
    what, ids = d.get("what"), d.get("ids") or []
    if not ids:
        return jsonify(error="Chưa chọn mục nào"), 400
    if what == "pages":
        r = purge.purge_pages(ids)
    elif what == "tokens":
        r = purge.purge_accounts(ids, bool(d.get("with_pages", True)))
    elif what == "apps":
        r = purge.purge_apps(ids, bool(d.get("with_tokens", True)), bool(d.get("with_pages", True)))
    else:
        return jsonify(error="Loại dữ liệu không hợp lệ"), 400
    wiped = purge.finalize(bool(d.get("wipe_backups")))
    msg = purge.summary_text(what, r, wiped)
    log(msg)
    return jsonify(ok=True, msg=msg, **r, wiped=wiped)


# ---------------- Files ----------------
@app.post("/api/upload")
def upload():
    out = []
    for f in request.files.getlist("files"):
        ext = os.path.splitext(f.filename or "")[1].lower() or ".bin"
        p = os.path.join(db.UPLOADS, f"{time.strftime('%Y%m%d')}_{uuid.uuid4().hex[:8]}{ext}")
        f.save(p)
        out.append({"path": p, "name": f.filename})
    return jsonify(files=out)


@app.get("/api/file")
def file():
    p = request.args.get("path", "")
    if not p or not _inside_data(p) or not os.path.isfile(p):
        return "not found", 404
    return send_file(p)


# ---------------- Posting ----------------
@app.post("/api/post")
def post():
    d = J()
    pids = d.get("page_ids") or []
    plats = d.get("platforms") or ["fb"]
    if not pids:
        return jsonify(error="Chưa chọn Page nào"), 400
    kind = d.get("kind", "text")
    files = [f for f in (d.get("files") or []) if f]
    if kind != "text" and not files:
        return jsonify(error="Loại bài này cần chọn ảnh/video"), 400
    if not (d.get("text") or "").strip() and kind in ("text",):
        return jsonify(error="Nội dung trống"), 400
    payload = {"text": d.get("text", ""), "link": d.get("link", ""), "title": d.get("title", ""),
               "files": files, "first_comments": [c for c in (d.get("first_comments") or "").splitlines() if c.strip()]}
    if d.get("suffix") and payload["text"].strip():
        payload["suffix"] = True
    start = int(d["at"]) if d.get("at") else None
    gap = int(d["gap"]) if str(d.get("gap", "")).strip() != "" else int(db.get("delay_between_pages") or 0)
    vgap = int(float(d["video_gap_min"]) * 60) if str(d.get("video_gap_min", "")).strip() != "" else None
    mode = "split" if d.get("video_mode") == "split" else "rotate"
    plan = engine.plan_posts(pids, plats, kind, payload, start, gap, vgap, mode)
    idle = [p for p in pids if p not in {x[0] for x in plan}]
    warnings = engine.check_risks(plan, payload, gap)
    vwarn = videocheck.warnings_for([f for f in files if f.startswith("http") or _inside_data(f) or os.path.isfile(f)],
                                    plats, kind) if kind != "text" else []
    warnings = vwarn + warnings
    dups = reels.duplicate_warnings(plan)
    if dups:
        warnings = ["🔁 TRÙNG VIDEO – " + w for w in dups] + warnings
    if warnings and not d.get("confirm"):
        first, last = min(p[4] for p in plan), max(p[4] for p in plan)
        return jsonify(need_confirm=True, warnings=warnings, n=len(plan), first=first, last=last, idle=len(idle))
    if dups:  # bạn đã xem cảnh báo trùng và vẫn bấm OK → cho phép đăng lại video đó
        plan = [(a, b, c, {**pl, "allow_dup": True}, t) for a, b, c, pl, t in plan]
    if payload.get("suffix"):  # mỗi bài 1 bản caption khác nhau: thêm hậu tố ngẫu nhiên cuối mỗi dòng
        sx = caption.Suffixer(caption.parse_pool(db.get("suffix_pool") or caption.DEFAULT_POOL))
        plan = [(a, b, c, {**pl, "text": sx.make(pl.get("text") or "", a)}, t) for a, b, c, pl, t in plan]
    ids = engine.enqueue_plan(plan)
    if warnings:
        log(f"⚠️ Đã xếp {len(ids)} bài dù có cảnh báo: " + " | ".join(warnings))
    return jsonify(ok=True, n=len(ids), split=len(files) > 1 and kind in engine.ONE_FILE_KINDS, mode=mode, idle=len(idle))


@app.get("/api/posts")
def posts():
    st = request.args.get("status", "")
    sql = ("SELECT p.*, g.name page_name, COALESCE(g.status,'ok') page_status, COALESCE(g.paused_until,0) page_paused, "
           "j.id reel_job, j.state reel_state, j.permalink reel_link "
           "FROM posts p LEFT JOIN pages g ON g.id=p.page_id LEFT JOIN reel_jobs j ON j.post_id=p.id")
    conds, args = [], []
    if st:
        conds.append("p.status=?")
        args.append(st)
    if request.args.get("bulk_id"):
        conds.append("p.bulk_id=?")
        args.append(int(request.args["bulk_id"]))
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    args = tuple(args)
    sql += " ORDER BY CASE p.status WHEN 'running' THEN 0 WHEN 'checking' THEN 0 WHEN 'unknown' THEN 1 " \
           "WHEN 'scheduled' THEN 1 WHEN 'paused' THEN 1 ELSE 2 END, " \
           "CASE WHEN p.status IN ('scheduled','paused') THEN p.run_at END ASC, p.done_at DESC LIMIT 1500"
    rows = db.q(sql, args)
    for r in rows:
        p = json.loads(r.pop("payload") or "{}")
        r["text"] = (p.get("text") or "")[:160]
        r["nfiles"] = len(p.get("files") or [])
        r["video"] = p.get("video_name") or ""
    return jsonify(posts=rows)


@app.post("/api/posts/action")
def posts_action():
    d = J()
    act, ids = d.get("action"), d.get("ids") or []
    skipped = []
    for i in ids:
        if act == "delete":
            db.x("DELETE FROM posts WHERE id=? AND status NOT IN ('running','checking')", (i,))
        elif act == "retry":
            ok, why = reels.can_retry(i)  # Reels có thể đã/đang lên Facebook → không cho đăng lại
            if not ok:
                skipped.append(f"#{i}: {why}")
                continue
            if db.q("SELECT 1 FROM posts WHERE id=? AND status IN ('failed','cancelled')", (i,), one=True):
                db.x("UPDATE posts SET status='scheduled', run_at=?, error=NULL, attempts=0 WHERE id=?", (int(time.time()), i))
                reels.reset_for_retry(i)
        elif act == "now":
            db.x("UPDATE posts SET run_at=? WHERE id=? AND status='scheduled'", (int(time.time()), i))
        elif act == "cancel":
            db.x("UPDATE posts SET status='cancelled' WHERE id=? AND status IN ('scheduled','paused')", (i,))
    if act == "clear_done":
        db.x("DELETE FROM posts WHERE status IN ('done','cancelled')")  # lịch sử Reels vẫn giữ trong mục Reels
    return jsonify(ok=True, skipped=skipped)


# ---------------- Chia video hàng loạt (SuperPage 1.5) ----------------
@app.post("/api/bulkv/pick_folder")
def bulkv_pick_folder():
    w = _WIN.get("w")
    if not w:
        return jsonify(error="Không mở được hộp thoại – hãy dán đường dẫn thư mục vào ô (VD: D:\\Video\\Lo1)"), 400
    import webview
    ft = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
    if ft is None:
        ft = getattr(webview, "FOLDER_DIALOG", 20)
    r = w.create_file_dialog(ft)
    return jsonify(folder=(r[0] if isinstance(r, (list, tuple)) and r else r) or "")


@app.post("/api/bulkv/scan")
def bulkv_scan():
    d = J()
    try:
        folder, vids = bulkv.scan(d.get("folder"), bool(d.get("recursive", True)))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(folder=folder, count=len(vids), total_mb=round(sum(v["size"] for v in vids) / 1048576, 1),
                   sidecars=sum(1 for v in vids if v["caption"]),
                   items=[{"name": v["name"], "mb": round(v["size"] / 1048576, 1), "caption": bool(v["caption"])}
                          for v in vids[:300]])


@app.post("/api/bulkv/preview")
def bulkv_preview():
    try:
        _, _, info, _ = bulkv.prepare(J())
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(info)


@app.post("/api/bulkv/create")
def bulkv_create():
    d = J()
    try:
        bid, info = bulkv.create(d, d.get("name", ""))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, id=bid, n=info["n_posts"], first=info["first"], last=info["last"])


@app.get("/api/bulkv")
def bulkv_list():
    return jsonify(items=bulkv.listing(request.args.get("q", "")), recap_running=recaption.running_id())


@app.post("/api/bulkv/action")
def bulkv_action():
    d = J()
    try:
        bulkv.action(int(d.get("id") or 0), d.get("action"), d)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.get("/api/bulkv/reuse")
def bulkv_reuse():
    try:
        return jsonify(bulkv.reuse(int(request.args.get("id") or 0)))
    except ValueError as e:
        return jsonify(error=str(e)), 400


# ---------------- Sửa caption hàng loạt theo chiến dịch (SuperPage 2.1) ----------------
@app.post("/api/recap/preview")
def recap_preview():
    d = J()
    try:
        return jsonify(recaption.preview(int(d.get("id") or 0), d))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/recap/start")
def recap_start():
    d = J()
    try:
        jid = recaption.start(int(d.get("id") or 0), d)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, job=jid)


@app.post("/api/recap/action")
def recap_action():
    d = J()
    jid = int(d.get("job") or 0)
    try:
        if d.get("action") == "stop":
            recaption.stop(jid)
        elif d.get("action") == "resume":
            recaption.resume(jid)
        else:
            raise ValueError("Thao tác không hợp lệ")
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.get("/api/recap/jobs")
def recap_jobs():
    return jsonify(items=recaption.jobs(int(request.args.get("id") or 0)), running=recaption.running_id())


# ---------------- Bản quyền ----------------
@app.get("/api/license/status")
def license_status():
    return jsonify({**license.public(), "version": VERSION})


@app.post("/api/license/activate")
def license_activate():
    ok, msg, info = license.activate(J().get("key", ""))
    if not ok:
        return jsonify(error=msg), 400
    han = "vĩnh viễn" if info.get("lifetime") else f"còn {info.get('days')} ngày"
    log(f"🔑 Kích hoạt bản quyền thành công – {han}")
    return jsonify({"ok": True, **license.public()})


@app.post("/api/license/open_bot")
def license_open_bot():
    webbrowser.open(license.BUY_URL)
    return jsonify(ok=True)


# ---------------- Proxy ----------------
@app.get("/api/proxies")
def proxies_list():
    return jsonify(items=proxy.all_proxies(), checking=proxy.checking(),
                   pages_with=db.q("SELECT COUNT(*) n FROM pages WHERE proxy_id>0", one=True)["n"],
                   pages_total=db.q("SELECT COUNT(*) n FROM pages", one=True)["n"], held=proxy.held_posts())


@app.post("/api/proxies/add")
def proxies_add():
    r = proxy.add(J().get("text", ""))
    if r["added"]:
        bg(proxy.check_all, [x["id"] for x in proxy.all_proxies() if x["status"] == "new"])
    return jsonify(ok=True, **r)


# ---------------- Token (tài khoản) & proxy theo token – SuperPage 2.2 ----------------
@app.get("/api/accounts")
def accounts_list():
    accounts.seed()
    px = {p["id"]: p for p in proxy.all_proxies()}
    items = []
    for a in accounts.all_accounts():
        x = px.get(a["proxy_id"])
        items.append({**a, "proxy_label": x["label"] if x else "", "proxy_status": x["status"] if x else "",
                      "proxy_enabled": x["enabled"] if x else 0})
    return jsonify(items=items, auto=db.get("proxy_auto_token") == "1")


@app.post("/api/accounts/action")
def accounts_action():
    d = J()
    act, ids = d.get("action"), [int(i) for i in d.get("ids") or []]
    try:
        if act == "assign":
            return jsonify(ok=True, **accounts.assign(ids, d.get("mode", "even"), bool(d.get("only_ok", True)),
                                                       bool(d.get("override", True))))
        if act == "unassign":
            accounts.unassign(ids)
        elif act == "delete":
            r = purge.purge_accounts(ids, bool(d.get("with_pages", True)))
            purge.finalize(False)
            log(purge.summary_text("tokens", r))
            return jsonify(ok=True, **r)
        elif act == "auto":
            db.put("proxy_auto_token", "1" if d.get("on") else "0")
        else:
            raise ValueError("Thao tác không hợp lệ")
    except (accounts.AccountError, ValueError) as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/api/proxies/action")
def proxies_action():
    d = J()
    act, ids = d.get("action"), [int(i) for i in d.get("ids") or []]
    try:
        if act == "delete":
            proxy.delete(ids)
        elif act == "delete_bad":
            proxy.delete([x["id"] for x in proxy.all_proxies() if x["status"] == "bad"])
        elif act in ("enable", "disable"):
            proxy.set_enabled(ids, act == "enable")
        elif act == "check":
            if proxy.checking():
                return jsonify(ok=True, running=True)
            bg(proxy.check_all, ids or None, engine.notify)
        elif act == "assign":
            return jsonify(ok=True, **proxy.assign(d.get("page_ids"), d.get("mode", "even"), bool(d.get("only_ok", True))))
        elif act == "unassign":
            proxy.unassign(d.get("page_ids"))
        else:
            return jsonify(error="Thao tác không hợp lệ"), 400
    except proxy.ProxyError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


# ---------------- Đăng bằng Excel ----------------
def _open_file(p):
    if os.name == "nt":
        try:
            os.startfile(p)  # noqa
        except OSError:
            pass


def downloads_dir():
    """Thư mục Downloads của Windows (kể cả khi đã đổi chỗ sang ổ khác) → ~/Downloads → data/exports."""
    if os.name == "nt":
        try:
            import ctypes
            import uuid as _uuid
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD),
                            ("d4", ctypes.c_ubyte * 8)]
            g = _uuid.UUID("374DE290-123F-4565-9164-39C4925E467B")  # FOLDERID_Downloads
            guid = GUID(g.time_low, g.time_mid, g.time_hi_version, (ctypes.c_ubyte * 8)(*g.bytes[8:]))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                if path and os.path.isdir(path):
                    return path
        except Exception:  # noqa
            pass
    cand = os.path.join(os.path.expanduser("~"), "Downloads")
    if os.path.isdir(cand):
        return cand
    out = os.path.join(db.DATA, "exports")
    os.makedirs(out, exist_ok=True)
    return out


@app.post("/api/excel/template")
def excel_template():
    out = downloads_dir()
    d = J()
    try:
        p, n_pages, n_rows = excel.template(
            os.path.join(out, f"SuperPage_mau_dang_video_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"),
            d.get("page_ids") or [], d.get("per_page", 1))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    _open_file(p)
    return jsonify(ok=True, path=p, n_pages=n_pages, n_rows=n_rows)


def _excel_path(d):
    p = d.get("path") or ""
    if not p or not _inside_data(p) or not os.path.isfile(p):
        raise ValueError("Chưa chọn file Excel")
    return p


@app.post("/api/excel/preview")
def excel_preview():
    d = J()
    try:
        _, _, info, _ = excel.prepare(_excel_path(d), d)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(info)


@app.post("/api/excel/create")
def excel_create():
    d = J()
    try:
        bid, info = excel.create(_excel_path(d), d, d.get("name", ""))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, id=bid, n=info["n_posts"], first=info["first"], last=info["last"], bad=info["n_bad"])


# ---------------- 🩺 Báo lỗi Fanpage (App / token / BM / Page die) ----------------
@app.get("/api/diag")
def diag_report():
    return jsonify(diag.report())


@app.post("/api/diag/run")
def diag_run():
    if not db.pages() and not accounts.all_accounts():
        return jsonify(error="Chưa có token / Page nào để kiểm tra"), 400
    if diag.progress()["running"]:
        return jsonify(ok=True, running=True)
    bg(diag.run, "bấm Kiểm tra ngay", notify=engine.notify)
    return jsonify(ok=True, running=True)


@app.post("/api/diag/settings")
def diag_settings():
    d = J()
    if "auto" in d:
        db.put("diag_auto", "1" if d["auto"] else "0")
    if "every_h" in d:
        db.put("diag_every_h", str(max(1, min(24, int(d["every_h"] or 2)))))
    return jsonify(ok=True)


@app.post("/api/diag/export")
def diag_export():
    p = diag.export_xlsx(os.path.join(downloads_dir(), f"SuperPage_bao_loi_fanpage_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"))
    _open_file(p)
    return jsonify(ok=True, path=p)


# ---------------- Báo lỗi ----------------
def _tail(path, n):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except OSError:
        return []


@app.post("/api/errors/export")
def errors_export():
    """Gom mọi thông tin cần để tìm lỗi vào 1 file .txt (đã che token/mật khẩu) → gửi cho Claude."""
    lines = [f"BÁO LỖI {APP_NAME.upper()} {VERSION} – {time.strftime('%d/%m/%Y %H:%M:%S')}",
             f"Python {sys.version.split()[0]} · {sys.platform} · exe={getattr(sys, 'frozen', False)}",
             f"Dữ liệu: schema v{db.get('schema_version')} · Graph {graph.ver()}", ""]
    st = db.public_settings()
    lines.append("== CÀI ĐẶT (đã che bí mật) ==")
    lines += [f"{k} = {v}" for k, v in sorted(st.items()) if k not in ("graph_test_json",)]
    pg = db.pages()
    lines += ["", f"== PAGE: {len(pg)} ==",
              f"Token lỗi: {sum(1 for p in pg if p.get('status') == 'token_error')} · Tạm chặn: "
              f"{sum(1 for p in pg if p.get('status') == 'blocked')} · Có proxy: {sum(1 for p in pg if p.get('proxy_id'))}"]
    lines += [f"  - {p['name']} [{p['id']}]: {p.get('status')} {p.get('status_msg') or ''}" for p in pg
              if p.get("status") not in (None, "ok")][:50]
    px = proxy.all_proxies()
    lines += ["", f"== PROXY: {len(px)} ({sum(1 for x in px if x['status'] == 'bad')} lỗi) =="]
    lines += [f"  - {x['label']}: {x['status']} {x['latency']}ms {x['error'] or ''}" for x in px if x["status"] == "bad"][:50]
    cnt = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts GROUP BY status")}
    lines += ["", f"== BÀI ĐĂNG: {cnt} ==", "-- 60 bài lỗi gần nhất --"]
    for r in db.q("""SELECT p.id, p.kind, p.platform, p.error, p.done_at, g.name FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                     WHERE p.status IN ('failed','unknown') ORDER BY COALESCE(p.done_at, p.run_at) DESC LIMIT 60"""):
        lines.append(f"#{r['id']} {r['platform']} {r['kind']} {r['name']}: {r['error']}")
    lines += ["", "== LỖI TRONG NHẬT KÝ (300 dòng gần nhất có lỗi) =="]
    lines += [x.rstrip() for x in _tail(os.path.join(db.DATA, "nhat_ky.txt"), 5000)
              if any(k in x for k in ("❌", "Lỗi", "lỗi", "⛔", "🔑", "Error", "Traceback"))][-300:]
    lines += ["", "== console.txt (100 dòng cuối) =="] + [x.rstrip() for x in _tail(os.path.join(db.DATA, "console.txt"), 100)]
    lines += ["", "== loi_khoi_dong.txt =="] + [x.rstrip() for x in _tail(os.path.join(db.DATA, "loi_khoi_dong.txt"), 120)]
    out = os.path.join(db.DATA, f"bao_loi_{time.strftime('%Y%m%d_%H%M%S')}.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(redact("\n".join(str(x) for x in lines)))
    _open_file(out)
    return jsonify(ok=True, path=out, n_failed=sum(v for k, v in cnt.items() if k in ("failed", "unknown")))


# ---------------- Đo lường ----------------
@app.get("/api/stats")
def stats_report():
    a = request.args
    return jsonify(stats.report(a.get("scope", "all"), a.get("gran", "day"), a.get("n") or None, a.get("by", "page")))


@app.post("/api/stats/refresh")
def stats_refresh():
    d = J()
    pages = engine.usable_pages()
    sc = d.get("scope") or "all"
    if sc != "all":
        ids = {p["id"] for p in stats.scope_pages(sc)}
        pages = [p for p in pages if p["id"] in ids]
    if not pages:
        return jsonify(error="Không có Page nào đang hoạt động để cập nhật"), 400
    if stats.progress()["running"]:
        return jsonify(ok=True, running=True)
    bg(stats.collect_all, pages, "bấm Cập nhật ngay")
    return jsonify(ok=True, n=len(pages))


@app.get("/api/caption/pool")
def caption_pool():
    return jsonify(pool=db.get("suffix_pool") or caption.DEFAULT_POOL)


@app.post("/api/caption/preview")
def caption_preview():
    d = J()
    sx = caption.Suffixer(caption.parse_pool(d.get("pool") or db.get("suffix_pool") or caption.DEFAULT_POOL),
                          None, 1, int(d.get("max") or 2))
    if d.get("pool"):
        db.put("suffix_pool", d["pool"])
    return jsonify(items=[sx.make(d.get("text") or "", "x") for _ in range(int(d.get("n") or 3))])


# ---------------- Kiểm tra video trước khi đăng ----------------
@app.post("/api/videocheck")
def video_check():
    d = J()
    files = [f for f in (d.get("files") or []) if f and (f.startswith("http") or _inside_data(f))]
    return jsonify(items=videocheck.check(files, d.get("platforms") or ["fb"], d.get("kind") or "reel"))


# ---------------- Phiên bản Graph API ----------------
def _test_page(pid=None):
    pages = [p for p in db.pages() if p.get("token") and p.get("enabled")]
    if pid:
        pages = [p for p in pages if p["id"] == pid] or pages
    ok = [p for p in pages if (p.get("status") or "ok") == "ok"]
    return (ok or pages or [None])[0]


@app.get("/api/graph/versions")
def graph_versions():
    return jsonify(current=graph.ver(), prev=db.get("graph_version_prev") or "", versions=graph.GRAPH_VERSIONS,
                   last_test=json.loads(db.get("graph_test_json") or "{}"))


@app.post("/api/graph/test")
def graph_test():
    d = J()
    v = str(d.get("version") or "").strip()
    if not graph.VERSION_RE.match(v):
        return jsonify(error="Phiên bản không hợp lệ (dạng đúng: v27.0)"), 400
    page = _test_page(d.get("page_id"))
    if not page:
        return jsonify(error="Cần nạp ít nhất 1 Page có token để kiểm tra"), 400
    res = graph.compat_test(v, db.page(page["id"]))
    fails = [r for r in res if r["status"] == "fail"]
    blocked = any(r.get("kind") in ("blocked", "network") for r in fails)
    out = {"version": v, "page": page["name"], "at": int(time.time()), "results": res, "ok": not fails,
           "inconclusive": blocked}
    db.put("graph_test_json", json.dumps(out, ensure_ascii=False))
    log(f"🧪 Kiểm tra Graph API {v} trên Page {page['name']}: "
        f"{'ĐẠT' if not fails else f'{len(fails)} mục lỗi'}")
    return jsonify(out)


@app.post("/api/graph/switch")
def graph_switch():
    d = J()
    v = str(d.get("version") or "").strip()
    if not graph.VERSION_RE.match(v):
        return jsonify(error="Phiên bản không hợp lệ"), 400
    cur = graph.ver()
    if v == cur:
        return jsonify(ok=True, current=cur)
    t = json.loads(db.get("graph_test_json") or "{}")
    fresh = t.get("version") == v and time.time() - t.get("at", 0) < 3600
    if not d.get("rollback") and not (fresh and t.get("ok")) and not d.get("force"):
        return jsonify(error=f"Chưa có lần kiểm tra ĐẠT cho {v} trong 1 giờ qua – bấm 'Kiểm tra' trước", need_test=True), 400
    db.put("graph_version_prev", cur)
    db.put("graph_version", v)
    log(f"🔁 Đổi Graph API {cur} → {v}{' (quay lại bản cũ)' if d.get('rollback') else ''}"
        f"{' – BỎ QUA kiểm tra' if d.get('force') and not (fresh and t.get('ok')) else ''}")
    return jsonify(ok=True, current=v, prev=cur)


# ---------------- Reels: theo dõi trạng thái ----------------
@app.get("/api/reels")
def reels_list():
    return jsonify(items=reels.listing(int(request.args.get("limit", 200)), request.args.get("state", "")),
                   counts={r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM reel_jobs GROUP BY state")},
                   now=int(time.time()))


@app.get("/api/reels/<int:jid>")
def reels_detail(jid):
    j = reels.get(jid)
    if not j:
        return jsonify(error="Không thấy tác vụ"), 404
    return jsonify(job=reels.public(j, with_events=True))


@app.post("/api/reels/<int:jid>/check")
def reels_check(jid):
    st = reels.manual_check(jid)
    return jsonify(ok=True, state=st, job=reels.public(reels.get(jid)))


@app.post("/api/reels/<int:jid>/giveup")
def reels_giveup(jid):
    reels.give_up(jid)
    return jsonify(ok=True, job=reels.public(reels.get(jid)))


# ---------------- AI ----------------
@app.post("/api/ai/write")
def ai_write():
    d = J()
    return jsonify(text=ai.write_post(d.get("topic", ""), d.get("style", "ban_hang"),
                                      d.get("length", "vừa (80-150 chữ)"), d.get("hashtags", True), d.get("extra", "")))


@app.post("/api/ai/image")
def ai_image():
    d = J()
    prompt = d.get("prompt") or ""
    if d.get("from_text"):
        prompt = ai.image_prompt_for(d["from_text"])
    if not prompt.strip():
        return jsonify(error="Nhập mô tả ảnh"), 400
    p = ai.image(prompt, d.get("ratio", "vuông 1:1"))
    return jsonify(path=p, prompt=prompt)


@app.post("/api/ai/comments")
def ai_comments():
    d = J()
    return jsonify(items=ai.comment_variants(d.get("context", ""), int(d.get("n", 10))))


# ---------------- Campaigns ----------------
@app.post("/api/campaigns")
def campaign_save():
    d = J()
    vals = (d.get("name") or "Chiến dịch", d.get("topic", ""), d.get("style", "ban_hang"),
            json.dumps(d.get("page_ids") or []), d.get("platform", "fb"), d.get("times", "08:00,20:00"),
            1 if d.get("with_image") else 0, 1 if d.get("active", True) else 0)
    if d.get("id"):
        db.x("UPDATE campaigns SET name=?,topic=?,style=?,page_ids=?,platform=?,times=?,with_image=?,active=? WHERE id=?",
             vals + (d["id"],))
    else:
        db.x("INSERT INTO campaigns(name,topic,style,page_ids,platform,times,with_image,active) VALUES(?,?,?,?,?,?,?,?)", vals)
    return jsonify(ok=True)


@app.post("/api/campaigns/delete")
def campaign_del():
    db.x("DELETE FROM campaigns WHERE id=?", (J().get("id"),))
    return jsonify(ok=True)


@app.post("/api/campaigns/run")
def campaign_run():
    c = db.q("SELECT * FROM campaigns WHERE id=?", (J().get("id"),), one=True)
    if not c:
        return jsonify(error="Không thấy chiến dịch"), 404
    bg(engine.run_campaign, c, True)
    return jsonify(ok=True)


# ---------------- Comments ----------------
@app.post("/api/rules")
def rule_save():
    d = J()
    vals = (d.get("page_id") or "*", d.get("keywords", ""), d.get("reply", ""), 1 if d.get("hide") else 0,
            1 if d.get("active", True) else 0)
    if d.get("id"):
        db.x("UPDATE rules SET page_id=?,keywords=?,reply=?,hide=?,active=? WHERE id=?", vals + (d["id"],))
    else:
        db.x("INSERT INTO rules(page_id,keywords,reply,hide,active) VALUES(?,?,?,?,?)", vals)
    return jsonify(ok=True)


@app.post("/api/rules/delete")
def rule_del():
    db.x("DELETE FROM rules WHERE id=?", (J().get("id"),))
    return jsonify(ok=True)


@app.post("/api/comments/inbox")
def c_inbox():
    d = J()
    return jsonify(items=engine.inbox(d.get("page_ids") or None, int(d.get("n_posts", 5))))


@app.post("/api/comments/reply")
def c_reply():
    d = J()
    pg = db.page(d["page_id"])
    (graph.ig_reply if d.get("ig") else graph.comment)(d["id"], pg["token"], d["text"])
    return jsonify(ok=True)


@app.post("/api/comments/hide")
def c_hide():
    d = J()
    pg = db.page(d["page_id"])
    (graph.ig_hide if d.get("ig") else graph.hide_comment)(d["id"], pg["token"], bool(d.get("hide", True)))
    return jsonify(ok=True)


@app.post("/api/comments/scan")
def c_scan():
    bg(engine.scan_all_comments)
    return jsonify(ok=True)


@app.post("/api/comments/seed")
def c_seed():
    d = J()
    comments = [c for c in (d.get("comments") or "").splitlines() if c.strip()]
    if not comments or not d.get("page_ids"):
        return jsonify(error="Chọn Page và nhập ít nhất 1 bình luận"), 400
    bg(engine.seed_comments, d["page_ids"], comments, int(d.get("n_posts", 5)), bool(d.get("include_ig")),
       int(d.get("delay", 8)), int(d.get("per_post", 1)))
    return jsonify(ok=True)


# ---------------- Bulk page profile ----------------
def _bulk(kind, pids, files, about, ai_bio, keyword, ai_prompt):
    for i, pid in enumerate(pids):
        pg = db.page(pid)
        if not pg:
            continue
        try:
            if kind in ("avatar", "cover"):
                f = files[i % len(files)] if files else ai.image(
                    f"{ai_prompt}. Dành cho fanpage '{pg['name']}'", "vuông 1:1" if kind == "avatar" else "ngang 16:9")
                (graph.set_avatar if kind == "avatar" else graph.set_cover)(pid, pg["token"], f)
                if kind == "avatar":
                    try:
                        b = graph.call("GET", pid, pg["token"], {"fields": "picture{url}"})
                        db.x("UPDATE pages SET picture=? WHERE id=?", (b["picture"]["data"]["url"], pid))
                    except Exception:  # noqa
                        pass
            else:
                txt = ai.write_bio(pg["name"], pg["category"] or "", keyword) if ai_bio else about.replace("{page}", pg["name"])
                graph.set_about(pid, pg["token"], about=txt[:255])
            log(f"🛠 {pg['name']}: đã cập nhật {'ảnh đại diện' if kind == 'avatar' else 'ảnh bìa' if kind == 'cover' else 'tiểu sử'}")
        except Exception as e:  # noqa
            log(f"🛠 {pg['name']}: lỗi – {e}", "err")
        time.sleep(3)
    log(f"🛠 Cập nhật hàng loạt ({kind}) hoàn tất")


@app.post("/api/bulk")
def bulk():
    d = J()
    if not d.get("page_ids"):
        return jsonify(error="Chưa chọn Page"), 400
    kind = d.get("kind")
    if kind in ("avatar", "cover") and not d.get("files") and not d.get("ai_prompt"):
        return jsonify(error="Chọn ảnh hoặc nhập mô tả để AI tạo ảnh"), 400
    if kind == "bio" and not d.get("about") and not d.get("ai_bio"):
        return jsonify(error="Nhập tiểu sử hoặc bật AI viết"), 400
    bg(_bulk, kind, d["page_ids"], d.get("files") or [], d.get("about", ""), bool(d.get("ai_bio")),
       d.get("keyword", ""), d.get("ai_prompt", ""))
    return jsonify(ok=True)


# ---------------- 🖼 Hồ sơ Page hàng loạt (Pro) ----------------
@app.post("/api/profile/plan")
def profile_plan():
    d = J()
    try:
        return jsonify(profile.plan(d, bool(d.get("ai_preview"))))
    except (ValueError, ai.AIError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/profile/start")
def profile_start():
    try:
        return jsonify(ok=True, job=profile.start(J()))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/profile/jobs")
def profile_jobs():
    return jsonify(profile.jobs())


@app.get("/api/profile/items")
def profile_items():
    return jsonify(items=profile.items(int(request.args.get("job") or 0)))


@app.post("/api/profile/action")
def profile_action():
    d = J()
    act, jid = d.get("action"), int(d.get("job") or 0)
    try:
        if act == "stop":
            profile.stop()
        elif act == "resume":
            profile.resume(jid)
        elif act == "retry":
            profile.retry_failed(jid)
        else:
            raise ValueError("Thao tác không hợp lệ")
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/api/image/info")
def image_info():
    from core import imgprep
    out = []
    for f in (J().get("files") or [])[:50]:
        if not _inside_data(f):
            continue
        try:
            i = imgprep.info(f)
            out.append({"path": f, **i})
        except imgprep.ImageError as e:
            out.append({"path": f, "error": str(e)})
    return jsonify(items=out)


# ---------------- 🎨 AI tạo ảnh hàng loạt (Pro) ----------------
@app.post("/api/aiimg/create")
def aiimg_create():
    try:
        return jsonify(ok=True, id=imagegen.create(J()))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/aiimg/batches")
def aiimg_batches():
    return jsonify({**imagegen.batches(), **imagegen.info()})


@app.get("/api/aiimg/items")
def aiimg_items():
    return jsonify(items=imagegen.items(int(request.args.get("id") or 0)))


@app.post("/api/aiimg/action")
def aiimg_action():
    d = J()
    act, bid = d.get("action"), int(d.get("id") or 0)
    try:
        if act == "stop":
            imagegen.stop()
        elif act == "resume":
            imagegen.resume(bid)
        elif act == "regen":
            imagegen.regen(int(d.get("item") or 0))
        elif act == "pick":
            imagegen.pick(int(d.get("item") or 0), bool(d.get("on")))
        elif act == "delete":
            imagegen.delete(bid)
        elif act == "open":
            p = os.path.join(db.AI_IMG, f"lo_{bid}")
            if os.path.isdir(p):
                _open_file(p)
        else:
            raise ValueError("Thao tác không hợp lệ")
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


# ---------------- ⚡ Đo lường realtime 5 phút (Pro) ----------------
@app.get("/api/rt")
def rt_report():
    a = request.args
    return jsonify(realtime.report(a.get("scope", "all"), a.get("hours") or 6))


@app.post("/api/rt/refresh")
def rt_refresh():
    d = J()
    pages = engine.usable_pages()
    sc = d.get("scope") or "all"
    if sc != "all":
        ids = {p["id"] for p in stats.scope_pages(sc)}
        pages = [p for p in pages if p["id"] in ids]
    if not pages:
        return jsonify(error="Không có Page nào đang hoạt động"), 400
    if realtime.progress()["running"]:
        return jsonify(ok=True, running=True)
    bg(realtime.collect_all, pages, "bấm Cập nhật ngay")
    return jsonify(ok=True, n=len(pages))


@app.post("/api/rt/settings")
def rt_settings():
    d = J()
    if "auto" in d:
        db.put("rt_auto", "1" if d["auto"] else "0")
    if "every_min" in d:
        db.put("rt_every_min", str(max(5, min(60, int(d["every_min"] or 5)))))
    return jsonify(ok=True)


# ---------------- 🛡 Đăng an toàn (Pro) ----------------
SAFE_KEYS = ("safe_mode", "safe_quiet", "safe_page_gap_min", "safe_max_day", "safe_max_video_day", "safe_account_gap_sec",
             "safe_jitter_pct", "safe_warmup_days", "safe_link_day", "safe_spam_hours", "safe_profile_gap_h")
SAFE_PRESETS = {
    "can_than": {"safe_page_gap_min": "60", "safe_max_day": "5", "safe_max_video_day": "3", "safe_account_gap_sec": "180",
                 "safe_jitter_pct": "30", "safe_warmup_days": "14", "safe_link_day": "2", "safe_spam_hours": "24"},
    "can_bang": {"safe_page_gap_min": "30", "safe_max_day": "8", "safe_max_video_day": "5", "safe_account_gap_sec": "60",
                 "safe_jitter_pct": "20", "safe_warmup_days": "7", "safe_link_day": "3", "safe_spam_hours": "12"},
    "nhanh": {"safe_page_gap_min": "15", "safe_max_day": "15", "safe_max_video_day": "8", "safe_account_gap_sec": "20",
              "safe_jitter_pct": "10", "safe_warmup_days": "3", "safe_link_day": "5", "safe_spam_hours": "6"},
}


@app.get("/api/safety")
def safety_get():
    return jsonify({**safety.recent(int(request.args.get("limit") or 100)),
                    "values": {k: db.get(k) for k in SAFE_KEYS}})


@app.post("/api/safety/settings")
def safety_set():
    d = J()
    if d.get("preset") in SAFE_PRESETS:
        d = {**SAFE_PRESETS[d["preset"]], **{k: v for k, v in d.items() if k in ("safe_mode", "safe_quiet")}}
    if "safe_quiet" in d and str(d["safe_quiet"]).strip() and not safety.parse_quiet(str(d["safe_quiet"])):
        return jsonify(error="Giờ nghỉ phải có dạng HH:MM-HH:MM, VD 01:00-05:30 (để trống = không nghỉ)"), 400
    for k in SAFE_KEYS:
        if k in d:
            v = str(d[k]).strip()
            if k not in ("safe_mode", "safe_quiet"):
                try:
                    v = str(max(0, min(100000, int(float(v or 0)))))
                except ValueError:
                    return jsonify(error=f"Giá trị không hợp lệ: {k}"), 400
            db.put(k, v)
    log("🛡 Đã lưu cài đặt Đăng an toàn")
    return jsonify(ok=True)


# ---------------- ⬆️ Tự động cập nhật (Pro) ----------------
@app.get("/api/update/state")
def update_state():
    return jsonify(updater.state())


@app.post("/api/update/check")
def update_check():
    try:
        return jsonify(updater.check(notify=engine.notify))
    except RuntimeError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/update/download")
def update_download():
    try:
        updater.download()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/api/update/install")
def update_install():
    d = J()
    busy_n = db.q("SELECT COUNT(*) n FROM posts WHERE status='running'", one=True)["n"]
    if busy_n and not d.get("confirm"):
        return jsonify(need_confirm=True, msg=f"Đang có {busy_n} bài tải lên dở. Cập nhật bây giờ sẽ ngắt các bài đó "
                                              "(chúng sẽ được xử lý tiếp an toàn khi mở lại). Vẫn cập nhật?")
    try:
        updater.install()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/api/update/settings")
def update_settings():
    d = J()
    if "auto" in d:
        db.put("update_auto", "1" if d["auto"] else "0")
    return jsonify(ok=True)


# ---------------- Report / logs / telegram ----------------
@app.get("/api/report")
def rep():
    rows, cnt = engine.report(int(request.args.get("hours", 24)))
    return jsonify(rows=rows, counts=cnt)


@app.get("/api/logs")
def logs():
    return jsonify(items=since(int(request.args.get("since", 0))))


@app.post("/api/telegram/test")
def tg_test():
    telegram.send("✅ SuperPage đã kết nối Telegram thành công!\n\n" + telegram.HELP)
    return jsonify(ok=True)


@app.post("/api/telegram/report")
def tg_report():
    bg(lambda: telegram.send(engine.report_text(24)))
    return jsonify(ok=True)


@app.post("/api/open")
def open_path():
    p = J().get("path") or db.DATA
    if not _inside_data(p) or not os.path.exists(p):
        return jsonify(error="Chỉ được mở file/thư mục trong thư mục dữ liệu của SuperPage"), 403
    if os.name == "nt":
        os.startfile(p)  # noqa
    return jsonify(ok=True)


def _free_port(start=5080):
    import socket
    for p in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return start


def _fix_std_streams():
    """pythonw / exe không có console: sys.stdout = None → ghi ra file thay vì lỗi."""
    if sys.stdout is None or sys.stderr is None:
        f = open(os.path.join(db.DATA, "console.txt"), "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f


def _app_id():
    """Windows: tách SuperPage khỏi biểu tượng Python trên thanh tác vụ (để hiện đúng logo SuperPage)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SuperPagePro.App")
    except Exception:  # noqa
        pass


def _win_icon(title, ico):
    """Windows: pywebview không tự gắn icon cho cửa sổ khi chạy bằng Python → gắn logo SuperPage bằng Win32."""
    try:
        import ctypes
        u = ctypes.windll.user32
        u.LoadImageW.restype = ctypes.c_void_p
        u.FindWindowW.restype = ctypes.c_void_p
        u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = None
        for _ in range(40):
            hwnd = u.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd or not os.path.isfile(ico):
            return
        big = u.LoadImageW(None, ico, 1, 256, 256, 0x10)    # IMAGE_ICON, LR_LOADFROMFILE
        small = u.LoadImageW(None, ico, 1, 32, 32, 0x10)
        if big:
            u.SendMessageW(hwnd, 0x80, 1, big)               # WM_SETICON, ICON_BIG
        if small:
            u.SendMessageW(hwnd, 0x80, 0, small)             # ICON_SMALL
    except Exception as e:  # noqa
        log(f"Không gắn được icon cửa sổ: {e}")


def _first_run_shortcut():
    """Bản exe: lần đầu mở tự tạo lối tắt SuperPage (có logo) trên Desktop của khách."""
    if not (getattr(sys, "frozen", False) and os.name == "nt") or db.get("shortcut_done") == sys.executable:
        return
    try:
        import subprocess
        exe = sys.executable.replace("'", "''")
        ps = ("$d=[Environment]::GetFolderPath('Desktop');$l=Join-Path $d 'SuperPage Pro.lnk';"
              "if(Test-Path $l){exit};"  # đã có lối tắt (VD máy người bán) → không ghi đè
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($l);"
              f"$s.TargetPath='{exe}';$s.WorkingDirectory=(Split-Path '{exe}');$s.IconLocation='{exe},0';"
              "$s.Description='SuperPage Pro - Quan tri dan Fanpage';$s.Save()")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       timeout=30, creationflags=0x08000000, capture_output=True)
        db.put("shortcut_done", sys.executable)
    except Exception as e:  # noqa
        log(f"Không tạo được lối tắt Desktop: {e}")


def main():
    from core import instance
    _app_id()
    _fix_std_streams()
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # không ghi mỗi lượt giao diện hỏi /api (≈3 MB/ngày vào console.txt)
    if not instance.acquire():
        url = instance.running_url()
        instance.alert(APP_NAME, "SuperPage Pro (hoặc SuperPage bản cũ) đang chạy rồi (chỉ được mở 1 cửa sổ để tránh đăng trùng bài).\n"
                                "Hãy tìm cửa sổ SuperPage trên thanh tác vụ.")
        if url and "--no-window" not in sys.argv:
            webbrowser.open(url)
        return 2
    try:
        db.init()
    except Exception as e:  # noqa
        instance.alert(f"{APP_NAME} – lỗi dữ liệu", f"Không mở được dữ liệu: {e}\n\nBản sao lưu nằm trong data\\backups.")
        raise
    recaption.recover()
    profile.recover()
    imagegen.recover()
    updater.cleanup()
    try:
        accounts.seed()
    except Exception as e:  # noqa
        log(f"Đọc danh sách token lỗi: {e}", "err")
    engine.start()
    telegram.start()
    threading.Thread(target=_first_run_shortcut, daemon=True).start()
    ok, msg, info = license.status(force=True)
    log("🔑 Bản quyền: " + (("vĩnh viễn" if info.get("lifetime") else f"còn {info.get('days')} ngày") if ok else msg))
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    threading.Thread(target=lambda: app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False),
                     daemon=True).start()
    time.sleep(1.0)
    instance.save_url(url)
    log(f"{APP_NAME} {VERSION} đang chạy tại {url}")
    if "--no-window" in sys.argv:
        while True:
            time.sleep(3600)
    try:
        import webview
        _WIN["w"] = webview.create_window(f"{APP_NAME} {VERSION} – Quản trị dàn Fanpage", url, width=1440, height=900,
                                          min_size=(1100, 680), background_color="#0B0D12")
        updater._shutdown.append(lambda: _WIN["w"].destroy())
        # Windows (WinForms) chỉ nhận file .ico – đưa .png vào sẽ làm app tắt ngay không báo lỗi
        icon = os.path.join(BASE, "static", "icon.ico" if os.name == "nt" else "icon-256.png")
        if os.name == "nt":
            _WIN["w"].events.shown += lambda: _win_icon(_WIN["w"].title, icon)
        try:
            webview.start(icon=icon if os.path.isfile(icon) else None)
        except TypeError:  # pywebview cũ không có tham số icon
            webview.start()
        log(f"Đã đóng cửa sổ {APP_NAME}")
    except Exception as e:  # noqa
        log(f"Không mở được cửa sổ riêng ({e}) → mở bằng trình duyệt")
        webbrowser.open(url)
        while True:
            time.sleep(3600)
    finally:
        engine._stop.set()
        instance.release()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:  # noqa
        import traceback
        err = traceback.format_exc()
        try:
            with open(os.path.join(db.DATA, "loi_khoi_dong.txt"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + redact(err) + "\n")
            from core import instance as _i
            _i.alert("SuperPage – lỗi", "SuperPage gặp lỗi khi khởi động. Chi tiết trong data\\loi_khoi_dong.txt – gửi file này cho Claude.")
        except Exception:  # noqa
            pass
        raise
