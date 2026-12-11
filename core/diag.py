"""SuperPage 2.3 – 🩺 BÁO LỖI FANPAGE: chỉ ra CHÍNH XÁC cái gì die – Ứng dụng (App), token tài khoản, BM hay Page.

Quy trình 1 lượt kiểm tra (chỉ ĐỌC, không đăng / sửa gì):
  1. Token tài khoản: debug_token chính nó → còn sống? thuộc App nào? hạn tới khi nào? đủ quyền chưa?
     + danh sách Page tài khoản đó còn quản lý (me/accounts).
  2. Page: đọc Page bằng token Page → còn dùng được? đang ẩn? thuộc BM nào?
  3. BM: đọc trạng thái BM (is_disabled_for_integrity_reasons) bằng token tài khoản / Page còn sống.
  4. App: App bị xoá / hạn chế (nhận ra từ lỗi Facebook trả về) → mọi token & Page dùng App đó bị ảnh hưởng.
  5. Quy về NGUYÊN NHÂN GỐC cho từng Page theo thứ tự: App die → Token tài khoản die → BM die → lỗi riêng của Page.
  6. Thứ gì VỪA die so với lượt trước → báo Telegram 1 tin tổng hợp.
Lỗi mạng / proxy khi kiểm tra → "Chưa xác định" (không báo die nhầm).
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import accounts, db, graph
from .log import log

REQUIRED_SCOPES = ("pages_show_list", "pages_manage_posts", "pages_read_engagement")
_lock = threading.Lock()
_prog = {"running": False, "done": 0, "total": 0, "step": "", "started": 0, "finished": 0}

# ---------------- giải nghĩa lỗi Facebook ----------------
APP_PAT = ("application has been deleted", "error validating application", "app not active", "app is not active",
           "not currently accessible", "app has been disabled", "application is disabled", "application has been disabled",
           "app has been deleted", "application does not exist", "app is restricted", "application has been restricted",
           "app has been restricted", "app was deleted", "invalid application id", "app id is invalid")
BM_PAT = ("business manager has been", "business account has been", "business has been disabled",
          "business is disabled", "business account is disabled", "business account restricted",
          "business has been restricted", "business is restricted", "business account has been restricted")
ACC_DISABLED_PAT = ("account has been disabled", "user account is disabled", "account is disabled", "user is disabled",
                    "account has been locked", "user has been banned")

SUB = {
    458: ("Tài khoản đã gỡ quyền App (App bị xoá khỏi tài khoản)",
          "Tạo token mới và bấm Cho phép App khi Facebook hỏi quyền"),
    459: ("Tài khoản dính CHECKPOINT – Facebook yêu cầu xác minh",
          "Đăng nhập facebook.com bằng tài khoản này, xác minh xong rồi lấy token mới"),
    460: ("Tài khoản ĐỔI MẬT KHẨU (hoặc Facebook reset phiên) → token bị huỷ",
          "Đăng nhập lại, lấy token mới, dán vào Fanpage → Nạp Page"),
    463: ("Token HẾT HẠN", "Lấy token mới (nhập App ID/App Secret trong Cài đặt để có token dài hạn)"),
    464: ("Tài khoản chưa xác minh (unconfirmed user)", "Xác minh email/SĐT cho tài khoản rồi lấy token mới"),
    467: ("Token KHÔNG HỢP LỆ – đã đăng xuất / Facebook huỷ phiên", "Lấy token mới, dán vào Fanpage → Nạp Page"),
    492: ("Tài khoản KHÔNG CÒN QUYỀN QUẢN TRỊ Page (hoặc phiên không hợp lệ)",
          "Cấp lại quyền quản trị Page cho tài khoản này rồi nạp lại token"),
}


def explain(e, scope="token"):
    """GraphError → {cause: app|token|bm|page|perm|net, dead, reason, fix, code}."""
    code, sub, kind = getattr(e, "code", None), getattr(e, "sub", None), getattr(e, "kind", "other")
    msg = str(e)
    low = msg.lower()
    tag = f"{code or ''}{'/' + str(sub) if sub else ''}"
    if kind in ("network", "uncertain", "transient", "rate"):
        return {"cause": "net", "dead": False, "reason": "Chưa kiểm tra được (mạng / proxy / Facebook bận): " + msg[:160],
                "fix": "Bấm Kiểm tra lại sau", "code": tag}
    if any(p in low for p in APP_PAT):
        return {"cause": "app", "dead": True, "reason": "ỨNG DỤNG (App) bị xoá / vô hiệu hoá / hạn chế",
                "fix": "Tạo App mới ở developers.facebook.com, lấy token mới bằng App mới (Graph API Explorer → chọn App mới)",
                "code": tag, "raw": msg[:300]}
    if any(p in low for p in BM_PAT):
        return {"cause": "bm", "dead": True, "reason": "BM (Business Manager) bị vô hiệu hoá / hạn chế",
                "fix": "Kháng nghị ở business.facebook.com → Business Support Home, hoặc chuyển Page sang BM khác",
                "code": tag, "raw": msg[:300]}
    if any(p in low for p in ACC_DISABLED_PAT):
        return {"cause": "token", "dead": True, "reason": "Tài khoản Facebook bị VÔ HIỆU HOÁ / khoá",
                "fix": "Kháng nghị tài khoản hoặc thêm admin khác cho Page rồi nạp token của admin đó",
                "code": tag, "raw": msg[:300]}
    if sub in SUB and (code == 190 or kind == "token"):
        r, f = SUB[sub]
        if scope == "page" and sub == 492:
            r = "Token Page bị huỷ – tài khoản không còn quyền quản trị Page này"
        return {"cause": "token" if scope != "page" else "page", "dead": True, "reason": r, "fix": f, "code": tag,
                "raw": msg[:300]}
    if code == 190 or kind == "token":
        if "checkpoint" in low:
            r, f = SUB[459]
        elif "password" in low:
            r, f = SUB[460]
        elif "expired" in low:
            r, f = SUB[463]
        else:
            r, f = ("Token không hợp lệ" if scope != "page" else "Token Page không hợp lệ (bị huỷ)",
                    "Lấy token mới, dán vào Fanpage → Nạp Page")
        return {"cause": "token" if scope != "page" else "page", "dead": True, "reason": r, "fix": f, "code": tag,
                "raw": msg[:300]}
    if code == 368 or kind == "spam":
        return {"cause": "page", "dead": True, "reason": "Page bị Facebook HẠN CHẾ / chặn tạm vì vi phạm chính sách",
                "fix": "Xem Chất lượng Page (Page Quality) trên Facebook, kháng nghị nếu có", "code": tag, "raw": msg[:300]}
    if kind == "blocked":
        return {"cause": "app", "dead": True, "reason": "Facebook đang CHẶN quyền gọi API (App / tài khoản)",
                "fix": "Xem developers.facebook.com → App → Alerts", "code": tag, "raw": msg[:300]}
    if kind == "permission" or code == 10 or (code and 200 <= code <= 299):
        return {"cause": "perm", "dead": False, "reason": "Thiếu quyền: " + msg[:160],
                "fix": "Tạo lại token và tick đủ quyền (xem hướng dẫn ở mục Fanpage)", "code": tag, "raw": msg[:300]}
    if code == 100 and ("does not exist" in low or "cannot be loaded" in low):
        return {"cause": "page" if scope == "page" else "perm", "dead": scope == "page",
                "reason": ("Page không còn tồn tại / không truy cập được bằng token này" if scope == "page"
                           else "Không đọc được (thiếu quyền / không tồn tại)"),
                "fix": "Kiểm tra Page còn tồn tại và tài khoản còn quyền quản trị", "code": tag, "raw": msg[:300]}
    return {"cause": "other", "dead": False, "reason": "Lỗi khác: " + msg[:160], "fix": "Bấm Kiểm tra lại; nếu vẫn lỗi xem chi tiết",
            "code": tag, "raw": msg[:300]}


# ---------------- 1 lượt kiểm tra ----------------
def progress():
    return dict(_prog)


def due(now=None):
    if db.get("diag_auto") != "1" or _prog["running"]:
        return False
    every = max(1, int(db.get("diag_every_h") or 2)) * 3600
    now = int(now or time.time())
    if not db.get("diag_last"):  # lần đầu: chạy sau khi mở app ~5 phút (không dồn cùng lúc khởi động)
        db.put("diag_last", now - every + 300)
        return False
    return now - int(db.get("diag_last")) >= every


def soon(minutes=10):
    """Có lỗi token khi đăng bài → hẹn 1 lượt chẩn đoán sau ~10 phút (không chạy dồn dập)."""
    if db.get("diag_auto") != "1":
        return
    every = max(1, int(db.get("diag_every_h") or 2)) * 3600
    want = int(time.time()) - every + minutes * 60
    if int(db.get("diag_last") or 0) > want:
        db.put("diag_last", want)


def _snapshot():
    s = {}
    for r in db.q("SELECT id, dg_status FROM accounts"):
        s[("tok", str(r["id"]))] = r["dg_status"]
    for r in db.q("SELECT id, dg_status FROM pages"):
        s[("page", r["id"])] = r["dg_status"]
    for r in db.q("SELECT id, status FROM dg_apps"):
        s[("app", r["id"])] = r["status"]
    for r in db.q("SELECT id, status FROM dg_bms"):
        s[("bm", r["id"])] = r["status"]
    return s


def _check_account(a, now):
    tok = a["token"]
    out = {"id": a["id"], "status": "ok", "reason": "", "code": "", "fix": "", "app_id": a.get("app_id") or "",
           "app_name": a.get("app_name") or "", "expires": 0, "pages": None, "cause": ""}
    if not tok:
        out.update(status="dead", cause="token", reason="Không đọc được token (dữ liệu chép từ máy khác?)",
                   fix="Nạp lại token")
        return out
    try:
        d = graph.call("GET", "debug_token", tok, {"input_token": tok}).get("data", {}) or {}
        if d.get("is_valid") is False:
            er = d.get("error") or {}
            raise graph.GraphError(f"[{er.get('code', 190)}] {er.get('message', 'Token không hợp lệ')}",
                                   er.get("code", 190), er.get("subcode"), "token")
        out["app_id"] = str(d.get("app_id") or out["app_id"] or "")
        out["app_name"] = d.get("application") or out["app_name"]
        exps = [t for t in (d.get("expires_at"), d.get("data_access_expires_at")) if t]
        out["expires"] = min(exps) if exps else 0
        scopes = set(d.get("scopes") or [])
        missing = [s for s in REQUIRED_SCOPES if scopes and s not in scopes]
        ids = [p["id"] for p in graph.paged("me/accounts", tok, {"fields": "id", "limit": 100})]
        out["pages"] = set(ids)
        notes = []
        if missing:
            out["status"] = "warn"
            notes.append("Thiếu quyền: " + ", ".join(missing))
            out["fix"] = "Tạo lại token và tick đủ quyền"
        if out["expires"] and out["expires"] - now < 3 * 86400:
            out["status"] = "warn"
            notes.append("Token sắp hết hạn " + time.strftime("%d/%m %H:%M", time.localtime(out["expires"])))
            out["fix"] = out["fix"] or "Lấy token mới trước khi hết hạn"
        out["reason"] = "; ".join(notes) or f"Sống – đang quản lý {len(ids)} Page"
    except graph.GraphError as e:
        x = explain(e, "token")
        out.update(status="dead" if x["dead"] else ("unknown" if x["cause"] == "net" else "warn"),
                   cause=x["cause"], reason=x["reason"], code=x["code"], fix=x["fix"])
    return out


def _check_page(pg):
    out = {"id": pg["id"], "status": "ok", "cause": "", "reason": "", "code": "", "fix": "", "biz_id": pg.get("biz_id") or "",
           "biz_name": pg.get("biz_name") or ""}
    if not pg.get("token"):
        out.update(status="dead", cause="page", reason="Không đọc được token Page (dữ liệu chép từ máy khác?)",
                   fix="Nạp lại token")
        return out
    try:
        try:
            j = graph.call("GET", pg["id"], pg["token"], {"fields": "id,name,is_published,business{id,name}"})
        except graph.GraphError as e:
            if getattr(e, "code", None) in (100, 10, 200) and "business" in str(e).lower():
                j = graph.call("GET", pg["id"], pg["token"], {"fields": "id,name,is_published"})
            else:
                raise
        b = j.get("business") or {}
        if b.get("id"):
            out["biz_id"], out["biz_name"] = str(b["id"]), b.get("name") or ""
        if j.get("is_published") is False:
            out.update(status="warn", cause="page", reason="Page đang ẨN (chưa xuất bản) – người xem không thấy bài",
                       fix="Bật lại 'Xuất bản Page' trong cài đặt Page")
    except graph.GraphError as e:
        x = explain(e, "page")
        out.update(status="dead" if x["dead"] else ("unknown" if x["cause"] == "net" else "warn"),
                   cause=x["cause"], reason=x["reason"], code=x["code"], fix=x["fix"])
    return out


def _check_bm(biz_id, tokens):
    out = {"id": biz_id, "status": "unknown", "reason": "Chưa có token sống để kiểm tra BM", "code": "", "name": ""}
    for tok in tokens[:3]:
        try:
            j = graph.call("GET", biz_id, tok, {"fields": "id,name,is_disabled_for_integrity_reasons"})
            out["name"] = j.get("name") or ""
            if j.get("is_disabled_for_integrity_reasons"):
                out.update(status="dead", reason="BM bị VÔ HIỆU HOÁ do vi phạm chính sách (integrity)")
            else:
                out.update(status="ok", reason="Sống")
            return out
        except graph.GraphError as e:
            x = explain(e, "bm")
            if x["cause"] == "bm":
                out.update(status="dead", reason=x["reason"], code=x["code"])
                return out
            if x["cause"] == "net":
                out.update(status="unknown", reason=x["reason"], code=x["code"])
                continue
            if getattr(e, "code", None) in (10, 100, 200) or (getattr(e, "code", 0) or 0) in range(200, 300):
                out.update(status="unknown", code=x["code"],
                           reason="Không đủ quyền xem trạng thái BM (token cần quyền business_management)")
                continue
            out.update(status="unknown", reason=x["reason"], code=x["code"])
    return out


def run(reason="bấm Kiểm tra ngay", notify=None):
    with _lock:
        if _prog["running"]:
            return None
        _prog.update(running=True, done=0, total=0, step="Đọc danh sách", started=int(time.time()))
    try:
        return _run(reason, notify)
    finally:
        _prog.update(running=False, finished=int(time.time()), step="")


def _run(reason, notify):
    now = int(time.time())
    prev = _snapshot()
    accounts.seed()
    accs = accounts.all_accounts(with_token=True)
    pages = db.pages()
    _prog.update(total=len(accs) + len(pages), step="Kiểm tra token tài khoản")
    # 1) token tài khoản
    with ThreadPoolExecutor(max_workers=4) as ex:
        ares = list(ex.map(lambda a: _check_account(a, now), accs))
    _prog["done"] = len(accs)
    acc_by = {}
    for a, r in zip(accs, ares):
        acc_by[a["id"]] = {**a, **{k: v for k, v in r.items() if k != "id"}}
        db.x("""UPDATE accounts SET app_id=?, app_name=?, dg_status=?, dg_reason=?, dg_code=?, dg_expires=?, dg_at=?
                WHERE id=?""", (r["app_id"], (r["app_name"] or "")[:120], r["status"], (r["reason"] or "")[:300],
                                r["code"], r["expires"], now, a["id"]))
    # 2) Page
    _prog["step"] = "Kiểm tra Page"

    def one(pg):
        r = _check_page(pg)
        _prog["done"] += 1
        return r
    with ThreadPoolExecutor(max_workers=6) as ex:
        pres = list(ex.map(one, pages))
    # 3) BM
    _prog["step"] = "Kiểm tra BM"
    by_biz = {}
    for pg, r in zip(pages, pres):
        if r["biz_id"]:
            by_biz.setdefault(r["biz_id"], {"name": r["biz_name"], "tokens": []})
            a = acc_by.get(pg.get("account_id") or 0)
            if a and a["status"] in ("ok", "warn") and a.get("token"):
                by_biz[r["biz_id"]]["tokens"].insert(0, a["token"])
            if r["status"] in ("ok", "warn") and pg.get("token"):
                by_biz[r["biz_id"]]["tokens"].append(pg["token"])
    bms = {}
    for bid, info in by_biz.items():
        b = _check_bm(bid, list(dict.fromkeys(info["tokens"])))
        b["name"] = b["name"] or info["name"]
        bms[bid] = b
    for bid, b in bms.items():
        db.x("""INSERT INTO dg_bms(id, name, status, reason, code, checked) VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, status=excluded.status, reason=excluded.reason,
                code=excluded.code, checked=excluded.checked""", (bid, b["name"][:120], b["status"], b["reason"][:300],
                                                                  b["code"], now))
    # 4) App: từ token tài khoản (App của token) + lỗi kiểu "App bị xoá"
    apps = {}
    for a in acc_by.values():
        aid = a.get("app_id") or ""
        if not aid and a.get("cause") != "app":
            continue
        aid = aid or "?"
        x = apps.setdefault(aid, {"name": a.get("app_name") or "", "alive": 0, "dead": 0, "reason": "", "code": ""})
        x["name"] = x["name"] or a.get("app_name") or ""
        if a.get("cause") == "app":
            x["dead"] += 1
            x["reason"], x["code"] = a["reason"], a.get("code", "")
        elif a["status"] in ("ok", "warn"):
            x["alive"] += 1
    for pg, r in zip(pages, pres):
        if r["cause"] == "app":
            aid = (acc_by.get(pg.get("account_id") or 0) or {}).get("app_id") or pg.get("app_id") or "?"
            x = apps.setdefault(aid, {"name": "", "alive": 0, "dead": 0, "reason": r["reason"], "code": r["code"]})
            x["dead"] += 1
            x["reason"] = x["reason"] or r["reason"]
    for aid, x in apps.items():
        st = "dead" if x["dead"] and not x["alive"] else ("warn" if x["dead"] else "ok")
        rs = x["reason"] if st != "ok" else "Sống"
        if aid == "?":
            x["name"] = x["name"] or "Không rõ App (token lỗi trước khi tool kịp biết App)"
        db.x("""INSERT INTO dg_apps(id, name, status, reason, code, checked) VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=CASE WHEN excluded.name!='' THEN excluded.name ELSE dg_apps.name END,
                status=excluded.status, reason=excluded.reason, code=excluded.code, checked=excluded.checked""",
             (aid, (x["name"] or "")[:120], st, rs[:300], x["code"], now))
    dead_apps = {aid for aid, x in apps.items() if x["dead"] and not x["alive"]}
    # 5) nguyên nhân gốc cho từng Page
    for pg, r in zip(pages, pres):
        a = acc_by.get(pg.get("account_id") or 0)
        app_id = (a or {}).get("app_id") or pg.get("app_id") or ""
        st, cause, rs, fix, code = r["status"], r["cause"], r["reason"], r["fix"], r["code"]
        if st in ("dead", "warn", "unknown"):
            if cause == "app" or (app_id and app_id in dead_apps and st == "dead"):
                cause, rs = "app", f"App {(apps.get(app_id) or {}).get('name') or app_id} die – {rs if cause == 'app' else 'App bị xoá / hạn chế'}"
                fix = "Tạo App mới, lấy token mới bằng App mới rồi nạp lại"
            elif a and a["status"] == "dead" and st == "dead":
                cause = "token"
                rs = f"Token tài khoản '{a.get('name') or 'Token'}' die: {a['reason']}"
                fix = a.get("fix") or "Lấy token mới cho tài khoản này rồi Nạp Page"
                code = a.get("code") or code
            elif cause != "bm" and r["biz_id"] and bms.get(r["biz_id"], {}).get("status") == "dead" and st == "dead":
                cause, rs = "bm", f"BM '{bms[r['biz_id']]['name'] or r['biz_id']}' die – {bms[r['biz_id']]['reason']}"
                fix = "Kháng nghị BM ở Business Support Home hoặc chuyển Page sang BM khác"
        elif a and a["status"] == "dead":
            st, cause = "warn", "token"
            rs = (f"Token tài khoản '{a.get('name') or 'Token'}' die ({a['reason']}) – Page tạm còn đăng được bằng token Page "
                  "cũ nhưng sẽ không nạp/làm mới được")
            fix = a.get("fix") or "Lấy token mới cho tài khoản này rồi Nạp Page"
            code = a.get("code") or ""
        elif r["biz_id"] and bms.get(r["biz_id"], {}).get("status") == "dead":
            st, cause = "warn", "bm"
            rs = f"BM chủ quản '{bms[r['biz_id']]['name'] or r['biz_id']}' bị vô hiệu hoá – Page vẫn đăng được nhưng dễ bị ảnh hưởng"
            fix = "Chuyển Page sang BM khác / kháng nghị BM"
        elif a and a["status"] in ("ok", "warn") and a.get("pages") is not None and pg["id"] not in a["pages"]:
            st, cause = "warn", "page"
            rs = f"Tài khoản '{a.get('name')}' KHÔNG CÒN trong danh sách quản trị Page này (token Page cũ vẫn chạy)"
            fix = "Kiểm tra quyền quản trị Page của tài khoản"
        db.x("""UPDATE pages SET app_id=?, biz_id=?, biz_name=?, dg_status=?, dg_cause=?, dg_reason=?, dg_code=?, dg_fix=?,
                dg_at=? WHERE id=?""", (app_id, r["biz_id"], (r["biz_name"] or "")[:120], st, cause, (rs or "")[:300], code,
                                        (fix or "")[:200] if st != "ok" else "", now, pg["id"]))
    db.put("diag_last", now)
    db.put("diag_done", now)
    # 6) báo những gì VỪA die
    cur = _snapshot()
    new_dead = [k for k, v in cur.items() if v == "dead" and prev.get(k) != "dead"]
    revived = [k for k, v in cur.items() if v in ("ok", "warn") and prev.get(k) == "dead"]
    summ = summary()
    log(f"🩺 Kiểm tra lỗi Fanpage ({reason}): {summ['apps_dead']} App die, {summ['tokens_dead']} token die, "
        f"{summ['bms_dead']} BM die, {summ['pages_dead']} Page lỗi / {summ['pages']} Page"
        + (f" – mới die: {len(new_dead)}" if new_dead else ""), "err" if new_dead else "info")
    if notify and (new_dead or revived):
        notify(_message(new_dead, revived))
    return summ


def _message(new_dead, revived):
    lines = ["🩺 BÁO LỖI FANPAGE"]
    names = {("tok", str(r["id"])): r for r in db.q("SELECT id, name, dg_reason FROM accounts")}
    pgs = {("page", r["id"]): r for r in db.q("SELECT id, name, dg_reason, dg_cause, account_id, app_id, biz_id FROM pages")}
    apps = {("app", r["id"]): r for r in db.q("SELECT * FROM dg_apps")}
    bms = {("bm", r["id"]): r for r in db.q("SELECT * FROM dg_bms")}
    for k in new_dead:
        if k[0] == "app":
            r = apps[k]
            n = sum(1 for p in pgs.values() if p["app_id"] == k[1])
            lines.append(f"🧩 App DIE: {r['name'] or k[1]} (ID {k[1]}) – {r['reason']} → {n} Page bị ảnh hưởng")
    for k in new_dead:
        if k[0] == "tok":
            r = names[k]
            n = sum(1 for p in pgs.values() if str(p["account_id"]) == k[1])
            lines.append(f"🔑 Token DIE: {r['name'] or 'Token #' + k[1]} – {r['dg_reason']} → {n} Page")
    for k in new_dead:
        if k[0] == "bm":
            r = bms[k]
            n = sum(1 for p in pgs.values() if p["biz_id"] == k[1])
            lines.append(f"🏢 BM DIE: {r['name'] or k[1]} (ID {k[1]}) – {r['reason']} → {n} Page")
    own = [pgs[k] for k in new_dead if k[0] == "page" and pgs.get(k) and pgs[k]["dg_cause"] == "page"]
    if own:
        lines.append(f"📄 {len(own)} Page lỗi riêng: " + ", ".join(f"{p['name']} ({p['dg_reason'][:60]})" for p in own[:8])
                     + (" …" if len(own) > 8 else ""))
    other = [k for k in new_dead if k[0] == "page" and pgs.get(k) and pgs[k]["dg_cause"] != "page"]
    if other:
        lines.append(f"↳ Tổng cộng {len(other) + len(own)} Page vừa chuyển sang lỗi.")
    if revived:
        lines.append(f"✅ Sống lại: {len(revived)} mục.")
    lines.append("Xem chi tiết: SuperPage → 🩺 Báo lỗi Fanpage.")
    return "\n".join(lines)


def summary():
    q = lambda sql: (db.q(sql, one=True) or {}).get("n") or 0  # noqa
    return {"apps": q("SELECT COUNT(*) n FROM dg_apps"), "apps_dead": q("SELECT COUNT(*) n FROM dg_apps WHERE status='dead'"),
            "tokens": q("SELECT COUNT(*) n FROM accounts"),
            "tokens_dead": q("SELECT COUNT(*) n FROM accounts WHERE dg_status='dead'"),
            "bms": q("SELECT COUNT(*) n FROM dg_bms"), "bms_dead": q("SELECT COUNT(*) n FROM dg_bms WHERE status='dead'"),
            "pages": q("SELECT COUNT(*) n FROM pages"),
            "pages_dead": q("SELECT COUNT(*) n FROM pages WHERE dg_status='dead'"),
            "pages_warn": q("SELECT COUNT(*) n FROM pages WHERE dg_status IN ('warn','unknown')"),
            "last": int(db.get("diag_done") or 0)}


def report():
    """Toàn bộ dữ liệu cho màn hình 🩺 Báo lỗi Fanpage."""
    pages = db.q("""SELECT g.id, g.name, g.grp, g.account_id, g.app_id, g.biz_id, g.biz_name, g.dg_status, g.dg_cause,
                    g.dg_reason, g.dg_code, g.dg_fix, g.dg_at, g.enabled, a.name acc_name FROM pages g
                    LEFT JOIN accounts a ON a.id=g.account_id ORDER BY g.name""")
    accs = []
    for a in accounts.all_accounts():
        a["n_pages"] = sum(1 for p in pages if p["account_id"] == a["id"])
        a["n_dead"] = sum(1 for p in pages if p["account_id"] == a["id"] and p["dg_status"] == "dead")
        accs.append({k: a.get(k) for k in ("id", "name", "uid", "token_mask", "app_id", "app_name", "dg_status",
                                            "dg_reason", "dg_code", "dg_expires", "dg_at", "n_pages", "n_dead")})
    apps = db.q("SELECT * FROM dg_apps ORDER BY CASE status WHEN 'dead' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, name")
    for x in apps:
        x["n_tokens"] = sum(1 for a in accs if (a["app_id"] or "?") == x["id"])
        x["n_pages"] = sum(1 for p in pages if (p["app_id"] or "") == x["id"])
    bms = db.q("SELECT * FROM dg_bms ORDER BY CASE status WHEN 'dead' THEN 0 WHEN 'unknown' THEN 1 ELSE 2 END, name")
    for x in bms:
        x["n_pages"] = sum(1 for p in pages if p["biz_id"] == x["id"])
    bad = [p for p in pages if p["dg_status"] in ("dead", "warn", "unknown")]
    return {"summary": summary(), "progress": progress(), "apps": apps, "accounts": accs, "bms": bms, "pages": bad,
            "checked_pages": sum(1 for p in pages if p["dg_at"]), "auto": db.get("diag_auto") == "1",
            "every_h": int(db.get("diag_every_h") or 2)}


def export_xlsx(path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    r = report()
    wb = Workbook()
    red = PatternFill("solid", fgColor="FFD9D9")
    sheets = [
        ("Ung dung (App)", ["App ID", "Tên App", "Trạng thái", "Lý do", "Mã lỗi", "Số token", "Số Page"],
         [[x["id"], x["name"], x["status"], x["reason"], x["code"], x["n_tokens"], x["n_pages"]] for x in r["apps"]]),
        ("Token tai khoan", ["Tài khoản", "UID", "Token", "App", "Trạng thái", "Lý do", "Mã lỗi", "Số Page", "Page lỗi"],
         [[a["name"], a["uid"], a["token_mask"], a["app_name"] or a["app_id"], a["dg_status"], a["dg_reason"], a["dg_code"],
           a["n_pages"], a["n_dead"]] for a in r["accounts"]]),
        ("BM", ["BM ID", "Tên BM", "Trạng thái", "Lý do", "Mã lỗi", "Số Page"],
         [[x["id"], x["name"], x["status"], x["reason"], x["code"], x["n_pages"]] for x in r["bms"]]),
        ("Page loi", ["Page", "Page ID", "Nhóm", "Token tài khoản", "BM", "Nguyên nhân", "Trạng thái", "Chi tiết", "Mã lỗi",
                     "Cách xử lý"],
         [[p["name"], p["id"], p["grp"], p["acc_name"], p["biz_name"] or p["biz_id"], CAUSE_VN.get(p["dg_cause"], p["dg_cause"]),
           p["dg_status"], p["dg_reason"], p["dg_code"], p["dg_fix"]] for p in r["pages"]]),
    ]
    first = True
    for title, head, rows in sheets:
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = title
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for row in rows:
            ws.append(row)
            if "dead" in row:
                for c in ws[ws.max_row]:
                    c.fill = red
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(60, max(10, max(len(str(c.value or "")) for c in col) + 2))
    wb.save(path)
    return path


CAUSE_VN = {"app": "🧩 App die", "token": "🔑 Token tài khoản die", "bm": "🏢 BM die", "page": "📄 Lỗi riêng của Page",
            "perm": "⚠️ Thiếu quyền", "net": "❓ Chưa xác định", "other": "❓ Lỗi khác", "": ""}

