"""SuperPage – CHIA VIDEO HÀNG LOẠT cho dàn Page, đăng theo lịch DO TOOL TỰ ĐĂNG (không dùng hẹn giờ của Facebook).

Ví dụ: 1000 video + 100 Page → mỗi Page đúng 10 video, mỗi video chỉ đăng 1 lần.

Nguyên tắc để lịch CHÍNH XÁC và AN TOÀN:
  1. Chia đều: video thứ i → Page (i mod N). Số video mỗi Page chênh nhau tối đa 1.
  2. Trong 1 Page: 2 bài liên tiếp cách nhau ĐÚNG khoảng cách đã đặt (+ ngẫu nhiên 0..X phút nếu bật).
  3. Giữa các Page: "rải đều" – Page j lệch j × (khoảng cách / N) → lúc nào cũng chỉ có 1 video đang tải lên,
     tốc độ đăng toàn dàn đều đặn, không dồn cục (Facebook ít nghi spam, mạng không bị nghẽn).
  4. Khung giờ đăng + giới hạn số video/Page/ngày: bài rơi ra ngoài khung tự chuyển sang khung kế tiếp.
  5. Khi chạy thật, trước khi đăng mỗi bài tool KIỂM TRA LẠI (gate):
       - Page đó đang có bài khác đang tải lên → chờ (không bao giờ đăng 2 video cùng lúc trên 1 Page).
       - Chưa đủ khoảng cách so với bài THỰC TẾ gần nhất của Page (theo giờ bắt đầu thật, không theo lịch)
         → dời bài này và đẩy các bài sau của Page cho đủ khoảng cách.
       - Ngoài khung giờ / đã đủ số bài trong ngày → dời sang khung kế tiếp.
  6. Tắt máy / mất mạng / Facebook chặn tạm: bài quá giờ KHÔNG đăng dồn. Mỗi Page được xếp lại lịch còn lại
     từ thời điểm hiện tại, vẫn giữ đúng khoảng cách và vẫn rải đều giữa các Page.
"""
import json
import os
import random
import re
import time
from datetime import datetime, timedelta

from . import caption as cap, db, proxy, videocheck
from .log import log

VIDEO_EXT = tuple(videocheck.VIDEO_EXT)
OVERDUE = 300
MAX_SCAN = 20000
REEL_DAY_LIMIT = 30        # Meta: 30 Reels qua API / Page / 24 giờ
IG_DAY_LIMIT = 50          # Instagram: 50 bài qua API / tài khoản / 24 giờ
KINDS = ("reel", "video")


# ---------------- tiện ích thời gian (giờ máy tính) ----------------
def day0(t):
    d = datetime.fromtimestamp(t)
    return int(datetime(d.year, d.month, d.day).timestamp())


def next_day0(t):
    d = datetime.fromtimestamp(day0(t)) + timedelta(days=1, hours=2)
    return int(datetime(d.year, d.month, d.day).timestamp())


def _hm(s):
    s = (s or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{1,2})[:hH](\d{2})?$", s)
    if not m:
        raise ValueError(f"Giờ '{s}' không hợp lệ (dạng đúng 06:00)")
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 24 or mi > 59 or (h == 24 and mi):
        raise ValueError(f"Giờ '{s}' không hợp lệ")
    return h * 60 + mi


class Clock:
    """Khung giờ đăng + giới hạn bài/ngày. fit(t) → thời điểm hợp lệ gần nhất ≥ t.
    Khung có thể qua nửa đêm (VD 18:00 → 02:00). Từ = Đến → đăng cả ngày."""

    def __init__(self, w_from="", w_to="", per_day=0):
        a, b = _hm(w_from), _hm(w_to)
        self.win = (a, b % 1440 if b == 1440 and a else b) if a is not None and b is not None and a != b else None
        self.per_day = max(0, int(per_day or 0))

    @property
    def length(self):
        if not self.win:
            return 86400
        a, b = self.win
        return ((b - a) if b > a else (1440 - a + b)) * 60

    def inside(self, t):
        if not self.win:
            return True
        a, b = self.win
        m = (t - day0(t)) // 60
        return a <= m <= b if b > a else (m >= a or m <= b)

    def open_at(self, d0):
        return d0 + (self.win[0] * 60 if self.win else 0)

    def fit(self, t, off=0, counts=None):
        t = int(t)
        off = int(off) % max(60, self.length)
        for _ in range(5000):
            d0 = day0(t)
            if not self.inside(t):
                m = (t - d0) // 60
                t = (self.open_at(d0) if m < self.win[0] else self.open_at(next_day0(t))) + off
                continue
            if self.per_day and counts is not None and counts.get(d0, 0) >= self.per_day:
                t = self.open_at(next_day0(t)) + off
                continue
            return t
        raise ValueError("Không xếp được lịch với khung giờ / giới hạn hiện tại")


# ---------------- quét thư mục video ----------------
def _natkey(s):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]


def norm_folder(folder):
    f = (folder or "").strip().strip('"').strip("'")
    if not f:
        raise ValueError("Chưa nhập thư mục video")
    f = os.path.abspath(os.path.expanduser(f))
    if not os.path.isdir(f):
        raise ValueError(f"Không tìm thấy thư mục: {f}")
    return f


def _sidecar(path):
    """Caption riêng cho từng video: file .txt cùng tên (VD video01.mp4 + video01.txt)."""
    for p in (os.path.splitext(path)[0] + ".txt", path + ".txt"):
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8-sig", errors="replace") as f:
                    return f.read().strip()[:2200]
            except OSError:
                return ""
    return ""


def scan(folder, recursive=True):
    """→ (thư mục chuẩn, [{path, name, size, caption}]) sắp xếp tự nhiên theo tên (video2 trước video10)."""
    root = norm_folder(folder)
    data = os.path.realpath(db.DATA)
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if not d.startswith(".") and os.path.realpath(os.path.join(dp, d)) != data)
        for fn in fns:
            if fn.startswith(".") or not fn.lower().endswith(VIDEO_EXT):
                continue
            p = os.path.join(dp, fn)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            if size <= 0:
                continue
            out.append({"path": p, "name": os.path.relpath(p, root), "size": size, "caption": _sidecar(p)})
            if len(out) > MAX_SCAN:
                raise ValueError(f"Thư mục có hơn {MAX_SCAN} video – hãy chia nhỏ")
        if not recursive:
            break
    out.sort(key=lambda v: _natkey(v["name"]))
    return root, out


# ---------------- tuỳ chọn ----------------
def options(d):
    """Đọc + kiểm tra tuỳ chọn từ giao diện. Lỗi nhập liệu → ValueError (thông báo tiếng Việt)."""
    def num(k, default, lo, hi, cast=float):
        v = d.get(k, default)
        try:
            v = cast(v if str(v).strip() != "" else default)
        except (TypeError, ValueError):
            raise ValueError(f"Giá trị '{k}' không hợp lệ")
        return max(lo, min(hi, v))

    plats = [p for p in (d.get("platforms") or ["fb"]) if p in ("fb", "ig")] or ["fb"]
    kind = d.get("kind") if d.get("kind") in KINDS else "reel"
    gap_min = num("gap_min", 120, 1, 7 * 1440)
    o = {
        "platforms": plats, "kind": kind,
        "start": int(d.get("start") or (time.time() + 120)),
        "gap_min": gap_min,
        "jitter_min": num("jitter_min", 0, 0, max(0, gap_min)),
        "stagger": "manual" if d.get("stagger") == "manual" else "auto",
        "stagger_sec": num("stagger_sec", 60, 0, 86400, int),
        "win_from": (d.get("win_from") or "").strip(), "win_to": (d.get("win_to") or "").strip(),
        "per_day": num("per_day", 0, 0, 500, int),
        "append": bool(d.get("append", True)),
        "shuffle": bool(d.get("shuffle")),
        "skip_bad": bool(d.get("skip_bad", True)),
        "recursive": bool(d.get("recursive", True)),
        "caption": d.get("caption") if d.get("caption") is not None else "{caption}",
        "use_sidecar": bool(d.get("use_sidecar", False)),
        "suffix": bool(d.get("suffix", True)),
        "suffix_pool": str(d.get("suffix_pool") or cap.DEFAULT_POOL),
        "suffix_max": num("suffix_max", 2, 1, 4, int),
        "first_comments": [c for c in str(d.get("first_comments") or "").splitlines() if c.strip()],
        "seed": int(d.get("seed") or random.randint(1, 2 ** 31)),
    }
    Clock(o["win_from"], o["win_to"], o["per_day"])  # kiểm tra định dạng giờ
    if o["start"] < time.time() - 3600:
        raise ValueError("Thời gian bắt đầu đã qua – chọn lại")
    o["start"] = max(o["start"], int(time.time()) + 60)
    return o


def render_caption(tpl, video, page, k, use_sidecar=False):
    """1 caption chung cho mọi video. Biến: {caption} (file .txt cùng tên), {ten_video}, {page}, {stt}.
    use_sidecar: video nào có file .txt riêng thì dùng caption riêng đó thay cho caption chung."""
    stem = os.path.splitext(os.path.basename(video["name"]))[0]
    s = tpl if (tpl or "").strip() else "{caption}"
    if use_sidecar and video.get("caption") and "{caption}" not in s:
        s = "{caption}"
    s = (s.replace("{caption}", video.get("caption") or "").replace("{ten_video}", stem)
         .replace("{page}", page.get("name") or "").replace("{stt}", str(k + 1)))
    return s.strip()


# ---------------- lập kế hoạch ----------------
def _existing(page_ids, plats, since):
    """Bài đã có của các Page: thời điểm muộn nhất (để nối tiếp) và số bài theo ngày (cho giới hạn/ngày)."""
    last, counts = {}, {}
    if not page_ids:
        return last, counts
    qs = ",".join("?" * len(page_ids))
    rows = db.q(f"""SELECT page_id, platform, status, run_at, started_at, done_at FROM posts
                    WHERE page_id IN ({qs}) AND status NOT IN ('failed','cancelled')""", tuple(page_ids))
    for r in rows:
        if r["platform"] not in plats:
            continue
        key = (r["page_id"], r["platform"])
        t = r["started_at"] or (r["done_at"] if r["status"] == "done" else r["run_at"]) or 0
        if r["status"] in ("scheduled", "paused", "running", "checking") or r["started_at"]:
            last[key] = max(last.get(key, 0), t)
        if t >= since - 86400:
            c = counts.setdefault(key, {})
            c[day0(t)] = c.get(day0(t), 0) + 1
    return last, counts


def _cap(sfx, text, page_id):
    return sfx.make(text, page_id) if sfx else text


def build(videos, pages, o):
    """Pure: → (plan, info). plan = [{page_id, page_name, platform, kind, video, run_at, k, caption}]"""
    rnd = random.Random(o["seed"])
    vids = list(videos)
    if o["shuffle"]:
        rnd.shuffle(vids)
    n = len(pages)
    gap = int(o["gap_min"] * 60)
    jit = int(o["jitter_min"] * 60)
    clock = Clock(o["win_from"], o["win_to"], o["per_day"])
    stagger = gap / n if (o["stagger"] == "auto" and n) else o["stagger_sec"]
    last, counts = _existing([p["id"] for p in pages], o["platforms"], o["start"]) if o["append"] or o["per_day"] else ({}, {})
    plan, no_ig = [], []
    sfx = cap.Suffixer(cap.parse_pool(o.get("suffix_pool")), o["seed"] + 1, 1, o.get("suffix_max", 2)) if o.get("suffix") else None
    for j, pg in enumerate(pages):
        mine = vids[j::n] if n else []
        if not mine:
            continue
        off = int(j * stagger)
        for pi, plat in enumerate(o["platforms"]):
            if plat == "ig" and not pg.get("ig_id"):
                no_ig.append(pg.get("name") or pg["id"])
                continue
            shift = pi * min(300, gap // 2)  # FB và IG của cùng Page lệch nhau vài phút
            cnt = dict(counts.get((pg["id"], plat), {}))
            t = o["start"] + off + shift
            if o["append"] and last.get((pg["id"], plat)):
                t = max(t, last[(pg["id"], plat)] + gap)
            for k, v in enumerate(mine):
                t = clock.fit(t, off + shift, cnt if clock.per_day else None)
                plan.append({"page_id": pg["id"], "page_name": pg.get("name") or pg["id"], "platform": plat,
                             "kind": o["kind"], "video": v, "run_at": t, "k": k,
                             "caption": _cap(sfx, render_caption(o["caption"], v, pg, k, o.get("use_sidecar")), pg["id"])})
                d = day0(t)
                cnt[d] = cnt.get(d, 0) + 1
                t += gap + (rnd.randint(0, jit) if jit else 0)
    plan.sort(key=lambda x: (x["run_at"], x["page_name"]))
    return plan, {"no_ig": no_ig, "stagger": stagger}


def summarize(plan, pages, videos, o, extra=None):
    extra = extra or {}
    per = {}
    for p in plan:
        s = per.setdefault((p["page_id"], p["platform"]), {"page_id": p["page_id"], "name": p["page_name"],
                                                           "platform": p["platform"], "n": 0, "first": p["run_at"],
                                                           "last": p["run_at"], "max_day": 0, "_d": {}})
        s["n"] += 1
        s["first"], s["last"] = min(s["first"], p["run_at"]), max(s["last"], p["run_at"])
        d = day0(p["run_at"])
        s["_d"][d] = s["_d"].get(d, 0) + 1
        s["max_day"] = max(s["max_day"], s["_d"][d])
    rows = sorted(per.values(), key=lambda s: (s["first"], s["name"]))
    for s in rows:
        s.pop("_d")
    days, hours = {}, {}
    for p in plan:
        days[day0(p["run_at"])] = days.get(day0(p["run_at"]), 0) + 1
        h = p["run_at"] // 3600
        hours[h] = hours.get(h, 0) + 1
    sizes = [p["video"]["size"] for p in plan]
    avg = sum(sizes) / len(sizes) if sizes else 0
    peak_h = max(hours.values()) if hours else 0
    mbps = avg * peak_h * 8 / 3600 / 1e6
    counts = [s["n"] for s in rows if s["platform"] == o["platforms"][0]]
    warns = []
    gap = o["gap_min"]
    max_day = max((s["max_day"] for s in rows), default=0)
    if o["kind"] == "reel" and "fb" in o["platforms"] and max_day > REEL_DAY_LIMIT - 5:
        warns.append(f"Có Page phải đăng tới {max_day} Reels/ngày – Meta chỉ cho {REEL_DAY_LIMIT} Reels/Page/24 giờ qua API. "
                     "Tăng khoảng cách hoặc đặt giới hạn bài/ngày.")
    if "ig" in o["platforms"] and max_day > IG_DAY_LIMIT - 5:
        warns.append(f"Instagram giới hạn {IG_DAY_LIMIT} bài/24 giờ – có tài khoản phải đăng {max_day} bài/ngày.")
    if gap < 30:
        warns.append(f"Khoảng cách giữa 2 video trên 1 Page chỉ {gap:g} phút – nên ≥ 60 phút (2–4 giờ càng an toàn).")
    if max_day > 12:
        warns.append(f"Đăng dày: tối đa {max_day} video/Page/ngày. Khuyến nghị 4–8 video/Page/ngày cho Page mới/yếu.")
    if mbps > 20:
        warns.append(f"Giờ cao điểm cần tải lên ~{mbps:.0f} Mbps ({peak_h} video/giờ × {avg / 1048576:.0f} MB) – "
                     "mạng yếu sẽ làm bài bị trễ. Tăng khoảng cách hoặc giảm dung lượng video.")
    if extra.get("no_ig"):
        warns.append(f"{len(set(extra['no_ig']))} Page chưa liên kết Instagram → bỏ qua phần Instagram của các Page đó.")
    bad_pages = [p["name"] for p in pages if p.get("status") == "token_error"]
    if bad_pages:
        warns.append(f"{len(bad_pages)} Page đang lỗi token (bài sẽ chờ tới khi nạp lại): " + ", ".join(bad_pages[:5]))
    if len(videos) < len(pages):
        warns.append(f"Chỉ có {len(videos)} video cho {len(pages)} Page → {len(pages) - len(videos)} Page không có video.")
    if counts and max(counts) - min(counts) > 1:
        warns.append("Số video mỗi Page không đều (do một số Page bị bỏ qua).")
    first = min((p["run_at"] for p in plan), default=0)
    last = max((p["run_at"] for p in plan), default=0)
    return {"n_posts": len(plan), "n_videos": len(videos), "n_pages": len(pages), "rows": rows,
            "first": first, "last": last, "n_days": len(days), "max_per_day_all": max(days.values()) if days else 0,
            "peak_per_hour": peak_h, "mbps": round(mbps, 1), "avg_mb": round(avg / 1048576, 1),
            "per_page_min": min(counts) if counts else 0, "per_page_max": max(counts) if counts else 0,
            "stagger_sec": int(extra.get("stagger") or 0), "warnings": warns,
            "sample": [{"at": p["run_at"], "page": p["page_name"], "platform": p["platform"], "video": p["video"]["name"],
                        "caption": p["caption"][:120]} for p in plan[:60]]}


def prepare(d):
    """Dùng chung cho Xem trước và Tạo: quét thư mục → kiểm tra video → chia → xếp lịch."""
    o = options(d)
    folder, videos = scan(d.get("folder"), o["recursive"])
    if not videos:
        raise ValueError("Thư mục không có video (.mp4, .mov…)")
    pids = list(dict.fromkeys(d.get("page_ids") or []))
    pmap = {p["id"]: p for p in db.pages()}
    pages = [pmap[i] for i in pids if i in pmap]
    if not pages:
        raise ValueError("Chưa chọn Page nào")
    vc = {"ok": 0, "warn": 0, "error": 0, "errors": []}
    bad = set()
    for r in videocheck.check([v["path"] for v in videos], o["platforms"], o["kind"]):
        vc[r["level"]] += 1
        if r["level"] == "error":
            bad.add(r["path"])
            vc["errors"].append({"name": os.path.relpath(r["path"], folder),
                                 "msg": "; ".join(i["msg"] for i in r["issues"] if i["level"] == "error")[:200]})
    use = [v for v in videos if not (o["skip_bad"] and v["path"] in bad)]
    if not use:
        raise ValueError("Tất cả video đều lỗi định dạng – hãy xuất lại video hoặc tắt 'Bỏ qua video lỗi'")
    plan, extra = build(use, pages, o)
    info = summarize(plan, pages, use, o, extra)
    if bad and not o["skip_bad"]:
        info["warnings"].insert(0, f"{len(bad)} video lỗi định dạng vẫn được xếp lịch – Meta sẽ từ chối các video này. "
                                   "Nên bật 'Bỏ qua video lỗi' hoặc xuất lại video (MP4 H.264, 1080p).")
    info.update(folder=folder, total_videos=len(videos), skipped_bad=len(videos) - len(use),
                total_mb=round(sum(v["size"] for v in videos) / 1048576, 1),
                sidecars=sum(1 for v in videos if v["caption"]), videocheck=vc | {"errors": vc["errors"][:30]},
                seed=o["seed"], options={k: v for k, v in o.items() if k != "first_comments"})
    return o, plan, info, pages


def create(d, name=""):
    o, plan, info, pages = prepare(d)
    if not plan:
        raise ValueError("Không có bài nào để xếp lịch")
    now = int(time.time())
    settings = {k: o[k] for k in ("gap_min", "jitter_min", "stagger", "stagger_sec", "win_from", "win_to", "per_day",
                                  "append", "shuffle", "skip_bad", "caption", "seed", "start", "use_sidecar",
                                  "suffix", "suffix_max")}
    if o["suffix"]:
        db.put("suffix_pool", o["suffix_pool"])  # nhớ bộ hậu tố cho lần sau
    settings["stagger_eff"] = info["stagger_sec"]
    pids = [p["id"] for p in pages]  # đúng thứ tự đã dùng để rải lệch giờ giữa các Page
    nm = (name or "").strip() or f"{os.path.basename(info['folder']) or 'Video'} → {info['n_pages']} Page"
    for k in ("platforms", "kind", "recursive", "suffix_pool", "first_comments"):
        settings[k] = o[k]
    bid = db.x("""INSERT INTO bulk_jobs(name, created, folder, page_ids, platforms, kind, settings, n_videos, n_posts,
                  status, updated, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
               (nm[:120], now, info["folder"], json.dumps(pids), json.dumps(o["platforms"]), o["kind"],
                json.dumps(settings, ensure_ascii=False), len({p["video"]["path"] for p in plan}), len(plan), "active", now,
                str(d.get("note") or "").strip()[:500]))
    rows = []
    for p in plan:
        payload = {"text": p["caption"], "files": [p["video"]["path"]], "video_name": os.path.basename(p["video"]["name"]),
                   "first_comments": o["first_comments"], "bulk": bid}
        rows.append((p["page_id"], p["platform"], p["kind"], payload, p["run_at"], bid))
    try:
        db.add_posts_many(rows, source="chia-video")
    except Exception:
        db.x("DELETE FROM bulk_jobs WHERE id=?", (bid,))
        raise
    _conf.pop(bid, None)
    log(f"📦 Chiến dịch #{bid} '{nm}': {info['n_videos']} video → {info['n_pages']} Page = {len(plan)} bài, "
        f"{datetime.fromtimestamp(info['first']):%d/%m %H:%M} → {datetime.fromtimestamp(info['last']):%d/%m %H:%M}")
    return bid, info


# ---------------- chạy thật: kiểm soát từng bài trước khi đăng ----------------
_conf = {}


class Conf:
    def __init__(self, row):
        s = json.loads(row["settings"] or "{}")
        self.id, self.name, self.status = row["id"], row["name"], row["status"]
        self.gap = int(float(s.get("gap_min", 120)) * 60)
        self.jit = int(float(s.get("jitter_min", 0)) * 60)
        self.clock = Clock(s.get("win_from", ""), s.get("win_to", ""), s.get("per_day", 0))
        pids = json.loads(row["page_ids"] or "[]")
        st = float(s.get("stagger_eff") or 0)
        self.off = {pid: int(j * st) for j, pid in enumerate(pids)}
        self.plats = json.loads(row["platforms"] or '["fb"]')
        self.rnd = random.Random(int(s.get("seed") or 1) + 7)

    def offset(self, pid, plat):
        pi = self.plats.index(plat) if plat in self.plats else 0
        return self.off.get(pid, 0) + pi * min(300, self.gap // 2)


def conf(bid):
    c = _conf.get(bid)
    if c is None:
        row = db.q("SELECT * FROM bulk_jobs WHERE id=?", (bid,), one=True)
        if not row:
            return None
        c = _conf[bid] = Conf(row)
    return c


def _day_counts(pid, plat, exclude=()):
    ex = set(exclude)
    out = {}
    for r in db.q("""SELECT id, status, run_at, started_at, done_at FROM posts WHERE page_id=? AND platform=?
                     AND status NOT IN ('failed','cancelled')""", (pid, plat)):
        if r["id"] in ex:
            continue
        t = r["started_at"] or (r["done_at"] if r["status"] == "done" else r["run_at"]) or 0
        out[day0(t)] = out.get(day0(t), 0) + 1
    return out


def last_start(pid, plat, exclude_id=0):
    r = db.q("SELECT MAX(started_at) m FROM posts WHERE page_id=? AND platform=? AND id!=?", (pid, plat, exclude_id), one=True)
    return int((r or {}).get("m") or 0)


def _replan(c, pid, plat, rows, t0):
    """Xếp lại các bài còn lại của 1 Page (theo thứ tự) từ t0, giữ khoảng cách + khung giờ + giới hạn/ngày.
    Không bao giờ kéo bài lên SỚM hơn giờ đã hẹn."""
    if not rows:
        return 0
    cnt = _day_counts(pid, plat, [r["id"] for r in rows]) if c.clock.per_day else None
    off = c.offset(pid, plat)
    t, moved = int(t0), 0
    for r in rows:
        t = c.clock.fit(max(t, r["run_at"]), off, cnt)
        if t != r["run_at"]:
            db.x("UPDATE posts SET run_at=? WHERE id=? AND status IN ('scheduled','paused')", (t, r["id"]))
            moved += 1
        if cnt is not None:
            cnt[day0(t)] = cnt.get(day0(t), 0) + 1
        t += c.gap + (c.rnd.randint(0, c.jit) if c.jit else 0)
    return moved


def _tail(bid, pid, plat, status="scheduled"):
    return db.q("""SELECT id, run_at FROM posts WHERE bulk_id=? AND page_id=? AND platform=? AND status=?
                   ORDER BY run_at, id""", (bid, pid, plat, status))


def gate(row, now=None):
    """Gọi ngay trước khi đăng 1 bài của chiến dịch. True = đăng ngay. False = chưa (đã tự dời lịch nếu cần)."""
    now = int(now or time.time())
    bid = row.get("bulk_id") or 0
    if not bid:
        return True
    c = conf(bid)
    if not c:
        return True
    if c.status != "active":
        db.x("UPDATE posts SET status='paused' WHERE id=? AND status='scheduled'", (row["id"],))
        return False
    pid, plat = row["page_id"], row["platform"]
    if db.q("SELECT 1 FROM posts WHERE page_id=? AND platform=? AND status='running' AND id!=? LIMIT 1",
            (pid, plat, row["id"]), one=True):
        return False  # Page đang tải lên video khác → chờ lượt sau
    want = max(now, last_start(pid, plat, row["id"]) + c.gap)
    cnt = _day_counts(pid, plat, [row["id"]]) if c.clock.per_day else None
    t = c.clock.fit(want, c.offset(pid, plat), cnt)
    if t <= now + 5:
        return True
    # dời bài này tới t, rồi đẩy các bài sau của cùng Page (nếu cần) để vẫn đủ khoảng cách
    rows = [{"id": row["id"], "run_at": int(row["run_at"])}] + [
        r for r in _tail(bid, pid, plat) if r["id"] != row["id"] and r["run_at"] >= row["run_at"]]
    _replan(c, pid, plat, rows, t)
    return False


def _pairs(bid, where="", args=()):
    return db.q(f"SELECT DISTINCT page_id, platform FROM posts WHERE bulk_id=? {where}", (bid,) + tuple(args))


def _replan_from_now(c, pairs, status="scheduled", now=None):
    now = int(now or time.time())
    moved = 0
    for pr in pairs:
        pid, plat = pr["page_id"], pr["platform"]
        rows = _tail(c.id, pid, plat, status)
        t0 = max(now + 60 + (c.offset(pid, plat) % max(60, c.gap)), last_start(pid, plat) + c.gap)
        moved += _replan(c, pid, plat, rows, t0)
    return moved


def catch_up(now=None):
    """Bài của chiến dịch bị quá giờ (tắt máy, máy ngủ, Facebook chặn tạm…) → xếp lại lịch còn lại của
    đúng các Page bị trễ, từ bây giờ, giữ khoảng cách. KHÔNG đăng dồn."""
    now = int(now or time.time())
    total = 0
    for b in db.q("SELECT id FROM bulk_jobs WHERE status='active'"):
        c = conf(b["id"])
        if not c:
            continue
        # bỏ qua Page đang lỗi token / bị tạm chặn: các Page đó được xếp lại khi hoạt động trở lại
        late = db.q("""SELECT DISTINCT p.page_id, p.platform FROM posts p LEFT JOIN pages g ON g.id=p.page_id
                       WHERE p.bulk_id=? AND p.status='scheduled' AND p.run_at<?
                         AND COALESCE(g.status,'ok')!='token_error' AND COALESCE(g.paused_until,0)<=? AND """ + proxy.BAD_PROXY_SQL,
                    (c.id, now - OVERDUE, now))
        if late:
            n = _replan_from_now(c, late, now=now)
            total += n
            log(f"⏱ Chiến dịch '{c.name}': {len(late)} Page bị trễ lịch → xếp lại {n} bài từ bây giờ, giữ khoảng cách "
                f"{c.gap // 60} phút, không đăng dồn")
    return total


# ---------------- thao tác ----------------
def action(bid, act, extra=None):
    extra = extra or {}
    row = db.q("SELECT * FROM bulk_jobs WHERE id=?", (bid,), one=True)
    if not row:
        raise ValueError("Không thấy chiến dịch")
    now = int(time.time())
    _conf.pop(bid, None)
    if act == "rename":
        nm = str(extra.get("name") or "").strip()
        if not nm:
            raise ValueError("Tên chiến dịch không được để trống")
        db.x("UPDATE bulk_jobs SET name=?, note=?, updated=? WHERE id=?",
             (nm[:120], str(extra.get("note") or "").strip()[:500], now, bid))
        log(f"✏️ Đổi tên chiến dịch '{row['name']}' → '{nm[:120]}'")
    elif act == "pause":
        n = db.x("UPDATE bulk_jobs SET status='paused', updated=? WHERE id=?", (now, bid))
        db.x("UPDATE posts SET status='paused' WHERE bulk_id=? AND status='scheduled'", (bid,))
        log(f"⏸ Tạm dừng chiến dịch '{row['name']}'")
    elif act in ("resume", "replan"):
        if row["status"] == "cancelled":
            raise ValueError("Chiến dịch đã huỷ")
        db.x("UPDATE bulk_jobs SET status='active', updated=? WHERE id=?", (now, bid))
        _conf.pop(bid, None)
        c = conf(bid)
        pairs = _pairs(bid, "AND status IN ('paused','scheduled')")
        db.x("UPDATE posts SET status='scheduled' WHERE bulk_id=? AND status='paused'", (bid,))
        n = _replan_from_now(c, pairs, now=now)
        log(f"▶ {'Tiếp tục' if act == 'resume' else 'Xếp lại lịch'} chiến dịch '{row['name']}' – dời {n} bài để giữ khoảng cách")
    elif act == "cancel":
        db.x("UPDATE bulk_jobs SET status='cancelled', updated=? WHERE id=?", (now, bid))
        db.x("UPDATE posts SET status='cancelled' WHERE bulk_id=? AND status IN ('scheduled','paused')", (bid,))
        log(f"✖ Huỷ chiến dịch '{row['name']}' (bài đã đăng giữ nguyên)")
    elif act == "delete":
        if db.q("SELECT 1 FROM posts WHERE bulk_id=? AND status IN ('running','checking')", (bid,), one=True):
            raise ValueError("Chiến dịch còn bài đang đăng / chờ Facebook xác nhận – chờ xong rồi xoá")
        db.x("DELETE FROM posts WHERE bulk_id=? AND status IN ('scheduled','paused','cancelled')", (bid,))
        db.x("DELETE FROM bulk_jobs WHERE id=?", (bid,))
        log(f"🗑 Xoá chiến dịch '{row['name']}' (lịch sử bài đã đăng vẫn giữ ở Lịch đăng)")
    else:
        raise ValueError("Thao tác không hợp lệ")
    _conf.pop(bid, None)
    return True


def finish_check():
    """Chiến dịch đã hết bài chờ → đánh dấu hoàn tất. Trả về [(tên, đã đăng, lỗi)] để báo Telegram."""
    out = []
    for b in db.q("SELECT id, name FROM bulk_jobs WHERE status='active'"):
        left = db.q("""SELECT COUNT(*) n FROM posts WHERE bulk_id=? AND status IN ('scheduled','paused','running','checking','unknown')""",
                    (b["id"],), one=True)["n"]
        if left:
            continue
        cnt = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts WHERE bulk_id=? GROUP BY status", (b["id"],))}
        db.x("UPDATE bulk_jobs SET status='done', updated=? WHERE id=?", (int(time.time()), b["id"]))
        _conf.pop(b["id"], None)
        out.append((b["name"], cnt.get("done", 0), cnt.get("failed", 0)))
        log(f"🏁 Chiến dịch '{b['name']}' hoàn tất: ✅ {cnt.get('done', 0)} đã đăng, ❌ {cnt.get('failed', 0)} lỗi")
    return out


def reuse(bid):
    """Cài đặt của 1 chiến dịch cũ → điền lại form để đặt chiến dịch mới y hệt (đổi thư mục / Page tuỳ ý)."""
    b = db.q("SELECT * FROM bulk_jobs WHERE id=?", (bid,), one=True)
    if not b:
        raise ValueError("Không thấy chiến dịch")
    s = json.loads(b["settings"] or "{}")
    have = {p["id"] for p in db.pages()}
    return {"name": b["name"], "note": b.get("note") or "", "folder": b["folder"] if s.get("source") != "excel" else "",
            "page_ids": [i for i in json.loads(b["page_ids"] or "[]") if i in have],
            "platforms": json.loads(b["platforms"] or '["fb"]'), "kind": b["kind"], "settings": s}


def listing(q=""):
    out = []
    now = int(time.time())
    from . import recaption  # import muộn: recaption → engine → bulk
    q = (q or "").strip().lower()
    for b in db.q("SELECT * FROM bulk_jobs ORDER BY id DESC LIMIT 300"):
        if q and q not in (b["name"] or "").lower() and q not in (b.get("note") or "").lower():
            continue
        if len(out) >= 100:
            break
        cnt = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM posts WHERE bulk_id=? GROUP BY status", (b["id"],))}
        nx = db.q("SELECT MIN(run_at) t FROM posts WHERE bulk_id=? AND status='scheduled'", (b["id"],), one=True)["t"]
        end = db.q("SELECT MAX(run_at) t FROM posts WHERE bulk_id=? AND status IN ('scheduled','paused')", (b["id"],), one=True)["t"]
        lastd = db.q("SELECT MAX(done_at) t FROM posts WHERE bulk_id=? AND status='done'", (b["id"],), one=True)["t"]
        # độ chính xác: bài đã đăng bắt đầu trễ bao nhiêu so với lịch (trung bình, phút)
        lat = db.q("""SELECT AVG(started_at-run_at) a FROM posts WHERE bulk_id=? AND started_at>0 AND status='done'""",
                   (b["id"],), one=True)["a"]
        s = json.loads(b["settings"] or "{}")
        le = recaption.latest(b["id"])
        out.append({"id": b["id"], "name": b["name"], "note": b.get("note") or "", "caption": (s.get("caption") or "")[:300],
                    "source": s.get("source") or "folder", "last_edit": le, "status": b["status"], "created": b["created"], "folder": b["folder"],
                    "kind": b["kind"], "platforms": json.loads(b["platforms"] or "[]"),
                    "n_pages": len(json.loads(b["page_ids"] or "[]")), "n_videos": b["n_videos"], "n_posts": b["n_posts"],
                    "counts": cnt, "next": nx, "end": end, "last_done": lastd, "now": now,
                    "gap_min": s.get("gap_min"), "jitter_min": s.get("jitter_min"), "per_day": s.get("per_day"),
                    "window": f"{s.get('win_from')}–{s.get('win_to')}" if s.get("win_from") and s.get("win_to") else "",
                    "late_avg_sec": int(lat or 0)})
    return out
