"""SuperPage – ĐĂNG HÀNG LOẠT BẰNG FILE EXCEL.

Mỗi dòng = 1 video cho 1 Page:  Page | Video | Caption | Thời gian đăng | Loại | Nền tảng | Bình luận đầu | Tiêu đề
• Page: tên Page hoặc Page ID (file mẫu có sẵn danh sách Page để chọn).
• Video: đường dẫn đầy đủ (D:\\Video\\a.mp4) hoặc chỉ tên file nếu đã chọn "Thư mục video gốc".
• Caption trống → dùng caption mặc định. Có thể thêm hậu tố chống trùng cuối mỗi dòng.
• Thời gian trống → tool tự xếp theo khoảng cách/khung giờ đã đặt (nối tiếp các bài trước của Page đó).
Tạo xong là 1 chiến dịch giống "Chia video hàng loạt": tool tự đăng, giữ khoảng cách tối thiểu giữa 2 video/Page,
không đăng dồn khi tắt máy, theo dõi được ở cùng 1 danh sách chiến dịch.
"""
import csv
import json
import os
import random
import re
import time
import unicodedata
from datetime import datetime, timedelta

from . import bulk, caption as cap, db, videocheck
from .log import log

COLS = [  # (khoá, tiêu đề trong file mẫu, các tên cột được chấp nhận – đã bỏ dấu)
    ("page", "Tên Page", ("page", "fanpage", "trang", "ten_page", "page_id", "id_page", "ten_trang", "ten_fanpage")),
    ("caption", "Nội dung đăng", ("caption", "noi_dung", "noi_dung_dang", "noi_dung_bai", "mo_ta", "tieu_de_bai", "text",
                                  "content", "bai_viet")),
    ("video", "Tên video", ("video", "ten_video", "file", "ten_file", "file_video", "duong_dan", "duong_dan_video", "path",
                            "link_video", "video_name")),
    ("time", "Thời gian đăng", ("thoi_gian", "thoi_gian_dang", "gio_dang", "ngay_gio", "time", "lich", "hen_gio")),
    ("kind", "Loại", ("loai", "kieu", "loai_bai", "kind", "type")),
    ("platform", "Nền tảng", ("nen_tang", "platform", "mang_xa_hoi", "kenh")),
    ("comment", "Bình luận đầu", ("binh_luan", "binh_luan_dau", "comment", "first_comment")),
    ("title", "Tiêu đề", ("tieu_de", "title")),
]
TIME_FMTS = ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %Hh%M", "%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M",
             "%Y-%m-%d %H:%M:%S", "%H:%M %d/%m/%Y", "%d/%m/%y %H:%M", "%Y/%m/%d %H:%M")
MAX_ROWS = 20000


def norm(s):
    s = unicodedata.normalize("NFD", str(s or "")).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


ALIAS = {a: k for k, _, al in COLS for a in al}


# ---------------- file mẫu ----------------
def template(path, page_ids=None, per_page=1):
    """File mẫu 3 cột: Tên Page | Nội dung đăng | Tên video – theo ĐÚNG các Page đã chọn.
    Giờ đăng KHÔNG ghi trong file: tool tự xếp từ lúc bấm 'Bắt đầu' theo khoảng cách đã chọn (VD 2 tiếng/video/Page)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = "Lich dang"
    head_fill, head_font = PatternFill("solid", fgColor="FF7A00"), Font(bold=True, color="111111")
    ws.append(["Tên Page", "Nội dung đăng", "Tên video"])
    for c in ws[1]:
        c.fill, c.font, c.alignment = head_fill, head_font, Alignment(vertical="center")
    for col, w in zip("ABC", (36, 80, 44)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    allp = db.pages()
    if page_ids:
        pmap = {p["id"]: p for p in allp}
        pages = [pmap[i] for i in dict.fromkeys(page_ids) if i in pmap]
    else:
        pages = allp
    if not pages:
        raise ValueError("Chọn ít nhất 1 Page")
    names = {}
    for p in allp:
        names[norm(p["name"])] = names.get(norm(p["name"]), 0) + 1
    per_page = max(0, min(int(per_page or 0), 200))
    r = 2
    for k in range(per_page):           # Page 1, Page 2, … rồi lặp lại → dễ điền video theo lượt
        for p in pages:
            ws.cell(r, 1, p["name"] if names.get(norm(p["name"])) == 1 else str(p["id"]))
            r += 1
    for rr in range(2, max(2001, r + 1)):
        ws.cell(rr, 2).alignment = Alignment(wrap_text=True, vertical="top")
    pl = wb.create_sheet("Danh sach Page")
    pl.append(["Tên Page", "Page ID", "Nhóm", "Instagram"])
    for c in pl[1]:
        c.fill, c.font = head_fill, head_font
    for p in pages:
        pl.append([p["name"], str(p["id"]), p.get("grp") or "", ("@" + p["ig_username"]) if p.get("ig_username") else ""])
    for col, w in zip("ABCD", (40, 22, 18, 22)):
        pl.column_dimensions[col].width = w
    n = max(2, len(pages) + 1)
    dv_page = DataValidation(type="list", formula1=f"='Danh sach Page'!$A$2:$A${n}", allow_blank=True)
    dv_page.showErrorMessage = False
    ws.add_data_validation(dv_page)
    dv_page.add("A2:A20000")
    hd = wb.create_sheet("Huong dan")
    hd.column_dimensions["A"].width = 120
    ex1 = pages[0]["name"]
    for line in [
        "CÁCH DÙNG FILE MẪU SUPERPAGE",
        "Mỗi dòng ở sheet 'Lich dang' = 1 video đăng lên 1 Page. Chỉ cần 3 cột:",
        "  • Tên Page: chọn trong danh sách thả xuống (đã điền sẵn).",
        "  • Nội dung đăng: caption của video. Xuống dòng trong ô: Alt + Enter. Để trống = dùng caption mặc định trong tool.",
        "  • Tên video: tên file, VD clip01.mp4 hoặc clip01 (không cần đuôi). Tool tìm video trong 'Thư mục chứa video'",
        "    bạn chọn trong tool (tìm cả thư mục con). Cũng có thể ghi đường dẫn đầy đủ D:\\Video\\clip01.mp4.",
        "Dòng chưa điền Tên video sẽ được bỏ qua.",
        "",
        "KHÔNG cần ghi giờ đăng: trong tool chọn giờ bắt đầu (hoặc 'Ngay khi bấm Bắt đầu') và khoảng cách,",
        "VD bắt đầu 8:00, mỗi Page 1 video / 2 tiếng → mỗi Page đăng lúc 8:00, 10:00, 12:00… theo đúng thứ tự dòng trong file.",
        "",
        "VÍ DỤ:",
        f"{ex1} | Nồi chiên không dầu siêu tiện #giadung | clip01.mp4",
        f"{ex1} | Máy xay sinh tố mini – freeship | clip02",
    ]:
        hd.append([line])
    hd["A1"].font = Font(bold=True, size=14, color="FF7A00")
    wb.save(path)
    return path, len(pages), max(0, r - 2)


# ---------------- đọc file ----------------
def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return v if isinstance(v, datetime) else str(v).strip()


def read(path):
    """→ [(số dòng trong file, {khoá: giá trị})]"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".csv", ".txt"):
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            raw = [[_cell(c) for c in r] for r in csv.reader(f, dialect)]
    elif ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception as e:  # noqa
            raise ValueError(f"Không mở được file Excel ({e}). Hãy lưu lại dạng .xlsx")
        names = {norm(n): n for n in wb.sheetnames}
        ws = wb[names.get("lich_dang") or wb.sheetnames[0]]
        raw = []
        for r in ws.iter_rows(values_only=True):
            raw.append([_cell(c) for c in r])
            if len(raw) > MAX_ROWS + 10:
                break
        wb.close()
    elif ext == ".xls":
        raise ValueError("File .xls (Excel 97-2003) không hỗ trợ – mở bằng Excel rồi Lưu thành .xlsx")
    else:
        raise ValueError("Chỉ nhận file .xlsx hoặc .csv")
    hi, cols = None, {}
    for i, r in enumerate(raw[:10]):
        m = {}
        for j, c in enumerate(r):
            k = ALIAS.get(norm(c)) if not isinstance(c, datetime) else None
            if k and k not in m:
                m[k] = j
        if "video" in m and "page" in m:
            hi, cols = i, m
            break
    if hi is None:
        raise ValueError("Không tìm thấy dòng tiêu đề có cột 'Page' và 'Video' – hãy dùng file mẫu của SuperPage")
    out = []
    for i, r in enumerate(raw[hi + 1:], start=hi + 2):
        row = {k: (r[j] if j < len(r) else "") for k, j in cols.items()}
        if not any(str(v).strip() for v in row.values() if not isinstance(v, datetime)) and \
                not any(isinstance(v, datetime) for v in row.values()):
            continue
        out.append((i, row))
    if len(out) > MAX_ROWS:
        raise ValueError(f"File quá {MAX_ROWS} dòng – hãy chia nhỏ")
    return out


def parse_time(v):
    if v in ("", None):
        return None
    if isinstance(v, datetime):
        if v.hour == 0 and v.minute == 0 and v.second == 0:
            raise ValueError("chỉ có ngày, thiếu giờ đăng")
        return int(v.timestamp())
    if isinstance(v, (int, float)) or re.match(r"^\d{5}(\.\d+)?$", str(v)):
        d = datetime(1899, 12, 30) + timedelta(days=float(v))  # số ngày kiểu Excel
        return int(d.timestamp())
    s = re.sub(r"\s+", " ", str(v).strip())
    for f in TIME_FMTS:
        try:
            return int(datetime.strptime(s, f).timestamp())
        except ValueError:
            continue
    raise ValueError(f"thời gian '{s}' không đúng dạng dd/mm/yyyy hh:mm")


def parse_kind(v, default):
    n = norm(v)
    if not n:
        return default
    if n.startswith("reel"):
        return "reel"
    if n.startswith("video"):
        return "video"
    raise ValueError(f"loại '{v}' không hợp lệ (Reels / Video)")


def parse_platform(v, default):
    n = norm(v)
    if not n:
        return list(default)
    fb = "facebook" in n or n in ("fb", "fb_ig") or n.startswith("fb") or "ca_hai" in n or "both" in n
    ig = "instagram" in n or "ig" in n.split("_") or "ca_hai" in n or "both" in n
    out = (["fb"] if fb else []) + (["ig"] if ig else [])
    if not out:
        raise ValueError(f"nền tảng '{v}' không hợp lệ (Facebook / Instagram / Facebook + Instagram)")
    return out


# ---------------- kiểm tra + lập lịch ----------------
def options(d):
    d = dict(d)
    if d.get("start_mode") == "now":          # bắt đầu ngay lúc bấm nút
        d["start"] = int(time.time()) + 30
    o = bulk.options({**d, "folder": None})
    o["spread"] = "same" if d.get("spread") == "same" else "even"
    o["base"] = (d.get("base_folder") or "").strip().strip('"')
    o["skip_invalid"] = bool(d.get("skip_invalid", True))
    return o


def v_ok(v):
    return bool(str(v or "").strip())


def video_index(base):
    """Mọi video trong thư mục (cả thư mục con): tên file & tên không đuôi (chữ thường) → [đường dẫn]."""
    idx = {}
    if not base:
        return idx
    n = 0
    for dp, dns, fns in os.walk(base):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.lower().endswith(bulk.VIDEO_EXT):
                p = os.path.join(dp, fn)
                for k in {fn.lower(), os.path.splitext(fn)[0].lower()}:
                    idx.setdefault(k, []).append(p)
                n += 1
        if n > 100000:
            break
    return idx


def _resolve_video(v, base, idx=None):
    v = str(v or "").strip().strip('"')
    if not v:
        raise ValueError("thiếu tên video")
    if v.lower().startswith(("http://", "https://")):
        return v
    p = os.path.expanduser(v)
    if os.path.isabs(p):
        if not os.path.isfile(p):
            raise ValueError(f"không thấy file video: {p}")
    else:
        if not base:
            raise ValueError("chưa chọn 'Thư mục chứa video' trong tool (cột Tên video chỉ ghi tên file)")
        p = os.path.abspath(os.path.join(base, p))
        if not os.path.isfile(p):
            hits = (idx or {}).get(os.path.basename(v).lower()) or []
            if len(hits) > 1:
                raise ValueError(f"có {len(hits)} video tên '{v}' trong thư mục – ghi rõ tên có đuôi hoặc đường dẫn")
            if not hits:
                raise ValueError(f"không thấy video '{v}' trong thư mục {base}")
            p = hits[0]
    if not p.lower().endswith(bulk.VIDEO_EXT):
        raise ValueError(f"không phải file video: {os.path.basename(p)}")
    return p


def prepare(path, d):
    o = options(d)
    if o["base"] and not os.path.isdir(o["base"]):
        raise ValueError(f"Không thấy thư mục video gốc: {o['base']}")
    rows = read(path)
    if not rows:
        raise ValueError("File không có dòng dữ liệu nào")
    vidx = video_index(o["base"])
    allp = db.pages()
    only = set(d.get("page_ids") or [])  # đã chọn Page trong tool → chỉ nhận dòng của các Page đó
    by_id = {str(p["id"]): p for p in allp}
    by_name = {}
    for p in allp:
        by_name.setdefault(norm(p["name"]), []).append(p)
    now = int(time.time())
    items, bad, blank = [], [], 0
    for ln, r in rows:
        if not v_ok(r.get("video")) and not any(v_ok(r.get(k)) for k in ("caption", "time", "comment", "title")):
            blank += 1  # dòng tạo sẵn trong file mẫu nhưng chưa điền video → bỏ qua, không tính là lỗi
            continue
        try:
            key = str(r.get("page") or "").strip()
            if not key:
                raise ValueError("thiếu Page")
            pg = by_id.get(key) or by_id.get(key.split(".")[0])
            if not pg:
                cand = by_name.get(norm(key)) or []
                if len(cand) > 1:
                    raise ValueError(f"có {len(cand)} Page cùng tên '{key}' – dùng Page ID")
                pg = cand[0] if cand else None
            if not pg:
                raise ValueError(f"không tìm thấy Page '{key}' trong tool (nạp Page trước hoặc dùng Page ID)")
            if only and pg["id"] not in only:
                raise ValueError(f"Page '{pg['name']}' không nằm trong các Page đã chọn ở bước 1")
            if not v_ok(r.get("video")):
                raise ValueError("chưa điền video")
            plats = parse_platform(r.get("platform"), o["platforms"])
            if "ig" in plats and not pg.get("ig_id"):
                if plats == ["ig"]:
                    raise ValueError("Page này chưa liên kết Instagram")
                plats = ["fb"]
            kind = parse_kind(r.get("kind"), o["kind"])
            if "ig" in plats and kind == "video":
                kind = "reel"
            t = parse_time(r.get("time"))
            items.append({"row": ln, "page": pg, "video": _resolve_video(r.get("video"), o["base"], vidx), "kind": kind,
                          "platforms": plats, "time": t, "caption": str(r.get("caption") or "").replace("\r\n", "\n"),
                          "comment": str(r.get("comment") or ""), "title": str(r.get("title") or "")})
        except ValueError as e:
            bad.append({"row": ln, "page": str(r.get("page") or ""), "video": str(r.get("video") or ""), "error": str(e)})
    if not items and not bad:
        raise ValueError("File chưa điền video nào (mới có tên Page) – điền cột Video rồi Lưu file và chọn lại")
    # kiểm tra định dạng video (đọc nhanh phần đầu file, không giải mã hình)
    local = sorted({it["video"] for it in items if not it["video"].startswith("http")})
    vlevel = {}
    if local:
        for res in videocheck.check(local, o["platforms"], o["kind"]):
            vlevel[res["path"]] = (res["level"], "; ".join(i["msg"] for i in res["issues"] if i["level"] == "error"))
    if o["skip_bad"]:
        keep = []
        for it in items:
            lv, msg = vlevel.get(it["video"], ("ok", ""))
            if lv == "error":
                bad.append({"row": it["row"], "page": it["page"]["name"], "video": it["video"],
                            "error": f"video sẽ bị Meta từ chối: {msg[:160]}"})
            else:
                keep.append(it)
        items = keep
    bad.sort(key=lambda b: b["row"])
    plan, warns = _schedule(items, o, now)
    pages = list({it["page"]["id"]: it["page"] for it in items}.values())
    info = bulk.summarize(plan, pages, [p["video"] for p in plan], {**o, "platforms": o["platforms"]}) if plan else {
        "n_posts": 0, "rows": [], "warnings": [], "first": 0, "last": 0, "n_days": 0, "sample": []}
    info["warnings"] = warns + [w for w in info["warnings"] if "video cho" not in w]
    info.update(total_rows=len(rows) - blank, blank_rows=blank, ok_rows=len(items), bad_rows=bad[:500], n_bad=len(bad), seed=o["seed"],
                file=os.path.basename(path), stagger_sec=info.get("stagger_sec", 0))
    if bad and not o["skip_invalid"]:
        info["blocked"] = True
    return o, plan, info, pages


def _schedule(items, o, now):
    rnd = random.Random(o["seed"])
    gap, jit = int(o["gap_min"] * 60), int(o["jitter_min"] * 60)
    clock = bulk.Clock(o["win_from"], o["win_to"], o["per_day"])
    order = list(dict.fromkeys(it["page"]["id"] for it in items))
    stagger = gap / len(order) if order and o.get("spread") != "same" else 0
    off = {pid: int(j * stagger) for j, pid in enumerate(order)}
    plats_all = sorted({p for it in items for p in it["platforms"]})
    last, counts = bulk._existing(order, plats_all, o["start"]) if (o["append"] or o["per_day"]) else ({}, {})
    if not o["append"]:
        last = {}
    sfx = cap.Suffixer(cap.parse_pool(o.get("suffix_pool")), o["seed"] + 1, 1, o.get("suffix_max", 2)) if o.get("suffix") else None
    plan, warns, k = [], [], {}
    late, close, dup = 0, 0, set()
    seen = set()
    for it in items:
        pg = it["page"]
        for pi, plat in enumerate(it["platforms"]):
            key = (pg["id"], plat)
            cnt = counts.setdefault(key, {})
            shift = pi * min(300, gap // 2)
            if it["time"]:
                t = it["time"]
                if t < now - 300:
                    late += 1
                    t = now + 60
                if key in last and t - last[key] < gap:
                    close += 1
            else:
                t = o["start"] + off[pg["id"]] + shift
                if key in last:
                    t = max(t, last[key] + gap + (rnd.randint(0, jit) if jit else 0))
                t = clock.fit(t, off[pg["id"]] + shift, cnt if clock.per_day else None)
            last[key] = max(last.get(key, 0), t)
            d = bulk.day0(t)
            cnt[d] = cnt.get(d, 0) + 1
            if (pg["id"], plat, it["video"]) in seen:
                dup.add(os.path.basename(it["video"]))
            seen.add((pg["id"], plat, it["video"]))
            k[key] = k.get(key, 0) + 1
            text = bulk.render_caption(it["caption"] or o["caption"], {"name": os.path.basename(it["video"]), "caption": ""},
                                       pg, k[key] - 1)
            plan.append({"page_id": pg["id"], "page_name": pg["name"], "platform": plat, "kind": it["kind"],
                         "video": {"path": it["video"], "name": os.path.basename(it["video"]),
                                   "size": os.path.getsize(it["video"]) if os.path.isfile(it["video"]) else 0},
                         "run_at": int(t), "k": k[key] - 1, "row": it["row"],
                         "caption": sfx.make(text, pg["id"]) if sfx else text,
                         "comment": it["comment"], "title": it["title"]})
    plan.sort(key=lambda x: (x["run_at"], x["page_name"]))
    if late:
        warns.append(f"{late} dòng có thời gian đã qua → sẽ đăng sớm nhất có thể (vẫn giữ khoảng cách tối thiểu).")
    if close:
        warns.append(f"{close} dòng hẹn giờ cách bài trước của cùng Page dưới {o['gap_min']:g} phút → khi chạy tool sẽ tự dời "
                     "cho đủ khoảng cách tối thiểu (giảm 'Khoảng cách tối thiểu' nếu muốn đúng giờ trong file).")
    if dup:
        warns.append(f"{len(dup)} video được đăng 2 lần lên cùng 1 Page (VD: {', '.join(sorted(dup)[:3])}) – "
                     "Reels trùng sẽ bị tool chặn khi đăng.")
    return plan, warns


def create(path, d, name=""):
    o, plan, info, pages = prepare(path, d)
    if info.get("blocked"):
        raise ValueError(f"File có {info['n_bad']} dòng lỗi – sửa file hoặc tick 'Bỏ qua dòng lỗi'")
    if not plan:
        raise ValueError("Không có dòng hợp lệ nào để xếp lịch")
    now = int(time.time())
    order = list(dict.fromkeys(p["page_id"] for p in sorted(plan, key=lambda x: x["row"])))
    settings = {k: o[k] for k in ("gap_min", "jitter_min", "win_from", "win_to", "per_day", "append", "caption", "seed",
                                  "start", "suffix", "suffix_max")}
    settings["stagger_eff"] = 0 if o.get("spread") == "same" else int(o["gap_min"] * 60) / max(1, len(order))
    settings["source"] = "excel"
    if o["suffix"]:
        db.put("suffix_pool", o["suffix_pool"])
    kinds = [p["kind"] for p in plan]
    nm = (name or "").strip() or f"Excel: {info['file']}"
    bid = db.x("""INSERT INTO bulk_jobs(name, created, folder, page_ids, platforms, kind, settings, n_videos, n_posts,
                  status, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
               (nm[:120], now, info["file"], json.dumps(order), json.dumps(sorted({p["platform"] for p in plan})),
                max(set(kinds), key=kinds.count), json.dumps(settings, ensure_ascii=False),
                len({p["video"]["path"] for p in plan}), len(plan), "active", now))
    rows = []
    for p in plan:
        fc = [c for c in (p["comment"].splitlines() if p["comment"] else o["first_comments"]) if c.strip()]
        payload = {"text": p["caption"], "files": [p["video"]["path"]], "video_name": p["video"]["name"],
                   "first_comments": fc, "bulk": bid, "excel_row": p["row"]}
        if p["title"]:
            payload["title"] = p["title"]
        rows.append((p["page_id"], p["platform"], p["kind"], payload, p["run_at"], bid))
    try:
        db.add_posts_many(rows, source="excel")
    except Exception:
        db.x("DELETE FROM bulk_jobs WHERE id=?", (bid,))
        raise
    log(f"📑 Chiến dịch Excel #{bid} '{nm}': {len(plan)} bài cho {len(order)} Page "
        f"({datetime.fromtimestamp(info['first']):%d/%m %H:%M} → {datetime.fromtimestamp(info['last']):%d/%m %H:%M})"
        + (f", bỏ {info['n_bad']} dòng lỗi" if info["n_bad"] else ""))
    return bid, info
