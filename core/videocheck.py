"""Kiểm tra video TRƯỚC khi đưa vào hàng đợi – đọc trực tiếp cấu trúc file MP4/MOV (ISO BMFF), không cần ffmpeg.

Đọc được: container, codec hình/tiếng, độ phân giải (đã tính xoay), tỉ lệ khung, thời lượng, fps (cố định/thay đổi),
tần số lấy mẫu + số kênh âm thanh, dung lượng, bitrate, vị trí moov (faststart), edit list.
KHÔNG đọc được (cần giải mã hình): GOP đóng, quét xen kẽ, lấy mẫu màu 4:2:0 → chỉ nhắc trong hướng dẫn.

Thông số theo tài liệu Meta (11/2026):
  • Facebook Reels: MP4, H.264/H.265 (VP9/AV1 được), 9:16, tối thiểu 540x960 (nên 1080x1920), 24–60 fps,
    3–90 giây, AAC 48 kHz stereo.
  • Instagram Reels: MOV/MP4, H.264/HEVC, AAC ≤48 kHz mono/stereo, 23–60 fps, rộng ≤1920, 3 giây–15 phút,
    ≤300 MB, ≤25 Mbps, moov ở đầu file, không edit list. Story: 3–60 giây, ≤100 MB.
"""
import os
import struct

ERROR, WARN, OK = "error", "warn", "ok"

VIDEO_CODECS = {"avc1": "H.264", "avc3": "H.264", "hvc1": "H.265", "hev1": "H.265", "vp09": "VP9", "av01": "AV1",
                "mp4v": "MPEG-4 Part 2", "jpeg": "MJPEG", "apcn": "ProRes", "apch": "ProRes", "apcs": "ProRes",
                "apco": "ProRes", "ap4h": "ProRes"}
AUDIO_CODECS = {"mp4a": "AAC", "ac-3": "AC-3", "ec-3": "E-AC-3", "Opus": "Opus", "lpcm": "PCM", "sowt": "PCM",
                "twos": "PCM", ".mp3": "MP3", "alac": "ALAC"}

# Bộ thông số cho từng (nền tảng, loại bài). None = không giới hạn.
PROFILES = {
    "fb_reel": dict(name="Facebook Reels", codecs={"H.264", "H.265", "VP9", "AV1"}, min_dur=3, max_dur=90,
                    min_w=540, min_h=960, rec_w=1080, rec_h=1920, fps=(24, 60), aspect="9:16", max_mb=None,
                    audio_rate=48000, max_width=None, max_mbps=None, faststart=False),
    "fb_story": dict(name="Facebook Story", codecs={"H.264", "H.265", "VP9", "AV1"}, min_dur=3, max_dur=60,
                     min_w=540, min_h=960, rec_w=1080, rec_h=1920, fps=(24, 60), aspect="9:16", max_mb=None,
                     audio_rate=48000, max_width=None, max_mbps=None, faststart=False),
    "fb_video": dict(name="Facebook Video", codecs={"H.264", "H.265", "VP9", "AV1", "MPEG-4 Part 2"}, min_dur=1,
                     max_dur=240 * 60, min_w=None, min_h=None, rec_w=None, rec_h=None, fps=(None, 60), aspect=None,
                     max_mb=1024, audio_rate=None, max_width=None, max_mbps=None, faststart=False),
    "ig_reel": dict(name="Instagram Reels", codecs={"H.264", "H.265"}, min_dur=3, max_dur=15 * 60,
                    min_w=None, min_h=None, rec_w=1080, rec_h=1920, fps=(23, 60), aspect="9:16", max_mb=300,
                    audio_rate=48000, max_width=1920, max_mbps=25, faststart=True),
    "ig_story": dict(name="Instagram Story", codecs={"H.264", "H.265"}, min_dur=3, max_dur=60,
                     min_w=None, min_h=None, rec_w=1080, rec_h=1920, fps=(23, 60), aspect="9:16", max_mb=100,
                     audio_rate=48000, max_width=1920, max_mbps=25, faststart=True),
    "ig_carousel": dict(name="Instagram (album)", codecs={"H.264", "H.265"}, min_dur=3, max_dur=60,
                        min_w=None, min_h=None, rec_w=None, rec_h=None, fps=(23, 60), aspect=None, max_mb=100,
                        audio_rate=48000, max_width=1920, max_mbps=25, faststart=True),
}
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".flv", ".wmv", ".3gp")


def is_video(path):
    return os.path.splitext((path or "").split("?")[0])[1].lower() in VIDEO_EXT


# ---------------- đọc cấu trúc MP4/MOV ----------------
class _Buf:
    def __init__(self, b):
        self.b, self.i = b, 0

    def u(self, fmt):
        n = struct.calcsize(fmt)
        v = struct.unpack_from(">" + fmt, self.b, self.i)
        self.i += n
        return v if len(v) > 1 else v[0]

    def skip(self, n):
        self.i += n


def _boxes(b, start=0, end=None):
    """Duyệt các box trong bytes b[start:end] → (type, payload_start, payload_end)."""
    i, end = start, len(b) if end is None else end
    while i + 8 <= end:
        size, typ = struct.unpack_from(">I4s", b, i)
        hdr = 8
        if size == 1:
            if i + 16 > end:
                break
            size = struct.unpack_from(">Q", b, i + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            break
        yield typ.decode("latin-1"), i + hdr, i + size
        i += size


def _top_level(f, fsize):
    """Danh sách box cấp ngoài cùng (đọc header, không đọc dữ liệu) → [(type, offset, size)]."""
    out, pos = [], 0
    while pos + 8 <= fsize and len(out) < 1000:
        f.seek(pos)
        h = f.read(16)
        if len(h) < 8:
            break
        size, typ = struct.unpack(">I4s", h[:8])
        if size == 1 and len(h) >= 16:
            size = struct.unpack(">Q", h[8:16])[0]
        elif size == 0:
            size = fsize - pos
        if size < 8:
            break
        out.append((typ.decode("latin-1"), pos, size))
        pos += size
    return out


def _esds_oti(b, i, end):
    """Đọc objectTypeIndication trong esds (0x40 = AAC, 0x69/0x6B = MP3)."""
    try:
        def desc_len(j):
            n = 0
            for _ in range(4):
                c = b[j]
                j += 1
                n = (n << 7) | (c & 0x7F)
                if not c & 0x80:
                    break
            return n, j
        if b[i] != 0x03:
            return None
        _, j = desc_len(i + 1)
        flags = b[j + 2]
        j += 3
        if flags & 0x80:
            j += 2
        if flags & 0x40:
            j += 1 + b[j]
        if flags & 0x20:
            j += 2
        if b[j] != 0x04:
            return None
        _, j = desc_len(j + 1)
        return b[j] if j < end else None
    except IndexError:
        return None


def _parse_trak(b, s, e):
    t = {"handler": "", "codec_tag": "", "width": 0, "height": 0, "rotation": 0, "timescale": 0, "duration": 0,
         "samples": 0, "stts_entries": 0, "deltas": set(), "channels": 0, "sample_rate": 0, "edit_entries": 0,
         "edit_media_time": 0}

    def walk(s, e):
        for typ, ps, pe in _boxes(b, s, e):
            if typ in ("mdia", "minf", "stbl", "edts"):
                walk(ps, pe)
            elif typ == "tkhd":
                ver = b[ps]
                # version/flags + creation + modification + track_ID + reserved + duration
                off = ps + (4 + 8 + 8 + 4 + 4 + 8 if ver == 1 else 4 + 4 + 4 + 4 + 4 + 4)
                off += 8 + 2 + 2 + 2 + 2  # reserved, layer, alt_group, volume, reserved
                m = struct.unpack_from(">9i", b, off)
                w, h = struct.unpack_from(">II", b, off + 36)
                t["width"], t["height"] = w >> 16, h >> 16
                a, bb = m[0], m[1]
                if a == 0 and bb > 0:
                    t["rotation"] = 90
                elif a == 0 and bb < 0:
                    t["rotation"] = 270
                elif a < 0:
                    t["rotation"] = 180
            elif typ == "mdhd":
                ver = b[ps]
                if ver == 1:
                    t["timescale"], t["duration"] = struct.unpack_from(">IQ", b, ps + 4 + 16)
                else:
                    t["timescale"], t["duration"] = struct.unpack_from(">II", b, ps + 4 + 8)
            elif typ == "hdlr" and not t["handler"]:  # MOV có thêm hdlr 'alis'/'url ' trong minf → lấy cái đầu
                t["handler"] = b[ps + 8:ps + 12].decode("latin-1")
            elif typ == "stsd":
                n = struct.unpack_from(">I", b, ps + 4)[0]
                if n:
                    es = ps + 8
                    t["codec_tag"] = b[es + 4:es + 8].decode("latin-1")
                    body = es + 8 + 6 + 2  # reserved(6) + data_reference_index(2)
                    if t["handler"] == "soun" or t["codec_tag"] in AUDIO_CODECS:
                        ver = struct.unpack_from(">H", b, body)[0]
                        t["channels"] = struct.unpack_from(">H", b, body + 8)[0]
                        t["sample_rate"] = struct.unpack_from(">I", b, body + 16)[0] >> 16
                        if t["codec_tag"] == "mp4a":  # mp4a có thể chứa MP3 → xem objectTypeIndication trong esds
                            k = b.find(b"esds", es, pe)
                            oti = _esds_oti(b, k + 8, pe) if k > 0 else None
                            if oti in (0x69, 0x6B):
                                t["codec_tag"] = ".mp3"
                        if ver == 2:  # QuickTime v2: tần số lưu dạng float64
                            try:
                                t["sample_rate"] = int(struct.unpack_from(">d", b, body + 24)[0])
                                t["channels"] = struct.unpack_from(">I", b, body + 32)[0]
                            except struct.error:
                                pass
            elif typ == "stts":
                n = struct.unpack_from(">I", b, ps + 4)[0]
                t["stts_entries"] = n
                for k in range(min(n, 100000)):
                    c, d = struct.unpack_from(">II", b, ps + 8 + 8 * k)
                    t["samples"] += c
                    if c > 1 or k < n - 1:  # mẫu cuối cùng hay lệch – không tính là fps thay đổi
                        t["deltas"].add(d)
            elif typ == "elst":
                ver = b[ps]
                n = struct.unpack_from(">I", b, ps + 4)[0]
                t["edit_entries"] = n
                if n:
                    t["edit_media_time"] = struct.unpack_from(">q" if ver == 1 else ">i", b, ps + 8 + (8 if ver == 1 else 4))[0]
    walk(s, e)
    return t


def probe(path):
    """Đọc thông tin video. Lỗi đọc → {'error': ...}."""
    info = {"path": path, "name": os.path.basename(path.split("?")[0]), "ext": os.path.splitext(path.split("?")[0])[1].lower()}
    if path.startswith("http"):
        info["error"] = "Video từ link – không kiểm tra trước được"
        info["remote"] = True
        return info
    try:
        fsize = os.path.getsize(path)
    except OSError:
        info["error"] = "Không tìm thấy file"
        return info
    info["size"] = fsize
    try:
        with open(path, "rb") as f:
            boxes = _top_level(f, fsize)
            types = [x[0] for x in boxes]
            if "moov" not in types:
                info["container"] = {".mkv": "MKV", ".webm": "WebM", ".avi": "AVI", ".flv": "FLV",
                                     ".wmv": "WMV"}.get(info["ext"], "không phải MP4/MOV")
                info["error"] = f"File {info['container']} – không phải MP4/MOV"
                return info
            ftyp = next((x for x in boxes if x[0] == "ftyp"), None)
            brand = ""
            if ftyp:
                f.seek(ftyp[1] + 8)
                brand = f.read(4).decode("latin-1", "replace")
            info["container"] = "MOV" if brand.strip() == "qt" or info["ext"] == ".mov" else "MP4"
            mo = next(x for x in boxes if x[0] == "moov")
            md = next((x for x in boxes if x[0] == "mdat"), None)
            info["faststart"] = md is None or mo[1] < md[1]
            if mo[2] > 64 * 1024 * 1024:
                info["error"] = "Phần thông tin (moov) quá lớn, không đọc được"
                return info
            f.seek(mo[1])
            b = f.read(mo[2])
    except OSError as e:
        info["error"] = f"Không đọc được file: {e}"
        return info
    try:
        mvhd_dur = 0.0
        traks = []
        for typ, ps, pe in _boxes(b, 8):
            if typ == "mvhd":
                ver = b[ps]
                ts, du = (struct.unpack_from(">IQ", b, ps + 4 + 16) if ver == 1
                          else struct.unpack_from(">II", b, ps + 4 + 8))
                mvhd_dur = du / ts if ts else 0
            elif typ == "trak":
                traks.append(_parse_trak(b, ps, pe))
    except (struct.error, IndexError) as e:
        info["error"] = f"Cấu trúc file lỗi/không chuẩn ({e})"
        return info
    v = next((t for t in traks if t["handler"] == "vide"), None)
    a = next((t for t in traks if t["handler"] == "soun"), None)
    if not v:
        info["error"] = "File không có hình (không tìm thấy luồng video)"
        return info
    vdur = v["duration"] / v["timescale"] if v["timescale"] else 0
    dur = mvhd_dur or vdur
    w, h = v["width"], v["height"]
    if v["rotation"] in (90, 270):
        w, h = h, w
    fps = v["samples"] / vdur if vdur else 0
    info.update(
        duration=round(dur, 2), width=w, height=h, rotation=v["rotation"],
        vcodec=VIDEO_CODECS.get(v["codec_tag"], v["codec_tag"] or "?"), vcodec_tag=v["codec_tag"],
        fps=round(fps, 2), vfr=len(v["deltas"]) > 1,
        has_audio=bool(a), acodec=(AUDIO_CODECS.get(a["codec_tag"], a["codec_tag"]) if a else ""),
        sample_rate=(a["sample_rate"] if a else 0), channels=(a["channels"] if a else 0),
        mbps=round(fsize * 8 / dur / 1e6, 2) if dur else 0,
        edit_list=any(t["edit_entries"] > 1 for t in traks),  # 1 mục (bù trễ đầu) là bình thường
    )
    return info


# ---------------- đối chiếu với thông số Meta ----------------
def _ratio_label(w, h):
    if not w or not h:
        return "?"
    r = w / h
    for lab, val in (("9:16", 9 / 16), ("4:5", 4 / 5), ("1:1", 1), ("4:3", 4 / 3), ("16:9", 16 / 9), ("3:4", 3 / 4)):
        if abs(r - val) < 0.02:
            return lab
    return f"{w}:{h}" if r >= 1 else f"1:{h / w:.2f}"


def summary(info):
    if info.get("error"):
        return info["error"]
    parts = [f"{info['width']}x{info['height']}", _ratio_label(info["width"], info["height"]),
             f"{info['duration']:.1f}s", f"{info['fps']:g} fps{' (thay đổi)' if info['vfr'] else ''}", info["vcodec"],
             (f"{info['acodec']} {info['sample_rate'] // 1000 if info['sample_rate'] else '?'}kHz "
              f"{'stereo' if info['channels'] == 2 else 'mono' if info['channels'] == 1 else str(info['channels']) + ' kênh'}")
             if info["has_audio"] else "không có tiếng", f"{info['size'] / 1048576:.1f} MB"]
    return " · ".join(parts)


def evaluate(info, profile_key):
    """→ [(level, message)]. ERROR = Meta gần như chắc chắn từ chối; WARN = nên sửa / có thể bị giảm chất lượng."""
    P = PROFILES[profile_key]
    out = []
    if info.get("remote"):
        return [(WARN, "Video từ link – tool không kiểm tra trước được, Facebook sẽ tự kiểm tra khi đăng")]
    if info.get("error"):
        lvl = ERROR
        if info.get("container") == "WebM" and profile_key.startswith("fb"):
            lvl = WARN
        return [(lvl, info["error"] + ". Hãy xuất lại video dạng MP4 (H.264 + AAC).")]
    if info["vcodec"] not in P["codecs"]:
        out.append((ERROR, f"Mã hoá hình {info['vcodec']} không được hỗ trợ – cần {'/'.join(sorted(P['codecs']))} (nên H.264)"))
    elif info["vcodec"] != "H.264" and profile_key.startswith("fb"):
        out.append((WARN, f"Mã hoá {info['vcodec']} được hỗ trợ nhưng H.264 an toàn nhất"))
    if profile_key == "fb_reel" and info["container"] != "MP4":
        out.append((WARN, f"File {info['container']} – Facebook khuyên dùng MP4"))
    d = info["duration"]
    if P["min_dur"] and d < P["min_dur"]:
        out.append((ERROR, f"Video {d:.1f} giây – {P['name']} cần tối thiểu {P['min_dur']} giây"))
    if P["max_dur"] and d > P["max_dur"] + 0.5:
        mx = P["max_dur"]
        out.append((ERROR, f"Video {d:.0f} giây – {P['name']} tối đa {mx // 60} phút" if mx >= 120
                    else f"Video {d:.1f} giây – {P['name']} tối đa {mx} giây"))
    w, h = info["width"], info["height"]
    if P["min_w"] and (min(w, h) < P["min_w"] or max(w, h) < P["min_h"]):
        out.append((ERROR, f"Độ phân giải {w}x{h} thấp hơn mức tối thiểu {P['min_w']}x{P['min_h']}"))
    elif P["rec_w"] and min(w, h) < P["rec_w"] and P["aspect"]:  # cạnh ngắn < 1080
        out.append((WARN, f"Độ phân giải {w}x{h} – nên {P['rec_w']}x{P['rec_h']} để hình nét"))
    if P["max_width"] and w > P["max_width"]:
        out.append((ERROR, f"Chiều rộng {w}px vượt mức tối đa {P['max_width']}px của Instagram"))
    if P["aspect"] == "9:16" and w and h:
        r = w / h
        if abs(r - 9 / 16) > 0.02:
            lvl = WARN
            hint = "video ngang sẽ bị thu nhỏ/viền đen" if r > 1 else "khung sẽ bị cắt hoặc có viền"
            out.append((lvl, f"Tỉ lệ {_ratio_label(w, h)} – {P['name']} cần dọc 9:16 ({hint})"))
    lo, hi = P["fps"]
    if info["fps"] and ((lo and info["fps"] < lo - 0.5) or (hi and info["fps"] > hi + 0.5)):
        msg = f"{info['fps']:g} fps – cần {lo}–{hi} fps" if lo else f"{info['fps']:g} fps – tối đa {hi} fps"
        if info["vfr"]:
            msg = f"fps trung bình {info['fps']:g} (fps thay đổi) – cần {lo}–{hi} fps cố định"
        out.append((WARN if info["vfr"] else ERROR, msg))
    if info["vfr"] and profile_key != "fb_video":
        out.append((WARN, "Tốc độ khung hình thay đổi (VFR, thường do quay điện thoại) – Meta yêu cầu fps cố định, "
                          "nên xuất lại với fps cố định"))
    size_mb = info["size"] / 1048576
    if P["max_mb"] and size_mb > P["max_mb"]:
        out.append((ERROR, f"Dung lượng {size_mb:.0f} MB vượt mức tối đa {P['max_mb']} MB"))
    if P["max_mbps"] and info["mbps"] > P["max_mbps"]:
        out.append((ERROR, f"Bitrate {info['mbps']:.1f} Mbps vượt mức tối đa {P['max_mbps']} Mbps"))
    if not info["has_audio"]:
        out.append((WARN, "Video không có tiếng – Reels không tiếng thường ít người xem; có thể thêm nhạc trước khi đăng"))
    else:
        if info["acodec"] != "AAC":
            out.append((ERROR if profile_key.startswith("ig") else WARN,
                        f"Âm thanh {info['acodec']} – Meta yêu cầu AAC"))
        if P["audio_rate"] and info["sample_rate"] and info["sample_rate"] > P["audio_rate"]:
            out.append((ERROR if profile_key.startswith("ig") else WARN,
                        f"Âm thanh {info['sample_rate'] // 1000} kHz – tối đa 48 kHz"))
        elif profile_key.startswith("fb_reel") and info["sample_rate"] and info["sample_rate"] != 48000:
            out.append((WARN, f"Âm thanh {info['sample_rate'] / 1000:g} kHz – Facebook khuyên 48 kHz"))
        if info["channels"] > 2:
            out.append((ERROR if profile_key.startswith("ig") else WARN, f"Âm thanh {info['channels']} kênh – chỉ hỗ trợ mono/stereo"))
    if P["faststart"] and not info["faststart"]:
        out.append((WARN, "Phần thông tin video (moov) nằm cuối file – Instagram yêu cầu ở đầu file (xuất lại với tuỳ chọn 'Fast start' / 'Web optimized')"))
    if P["faststart"] and info["edit_list"]:
        out.append((WARN, "File có edit list (thường do cắt bằng app) – Instagram có thể từ chối, nên xuất lại"))
    return out


def profile_for(platform, kind, n_files=1):
    if platform == "fb":
        return {"reel": "fb_reel", "story": "fb_story", "video": "fb_video"}.get(kind)
    if platform == "ig":
        if kind == "story":
            return "ig_story"
        if kind in ("reel", "video"):
            return "ig_reel"
        return "ig_carousel" if n_files > 1 else "ig_reel"
    return None


_cache = {}


def probe_cached(path):
    try:
        key = (path, os.path.getsize(path), os.path.getmtime(path))
    except OSError:
        key = (path, 0, 0)
    if key not in _cache:
        if len(_cache) > 5000:
            _cache.clear()
        _cache[key] = probe(path)
    return _cache[key]


def check(files, platforms, kind):
    """Kiểm tra mọi video trong bài cho từng nền tảng. → [{path, name, summary, info, issues:[{platform, level, msg}], level}]"""
    out = []
    files = [f for f in files if f]
    for path in files:
        if not is_video(path):
            continue
        info = probe_cached(path)
        issues = []
        for plat in platforms:
            pk = profile_for(plat, kind, len(files))
            if not pk:
                continue
            for lvl, msg in evaluate(info, pk):
                issues.append({"platform": PROFILES[pk]["name"], "level": lvl, "msg": msg})
        level = ERROR if any(i["level"] == ERROR for i in issues) else WARN if issues else OK
        out.append({"path": path, "name": info.get("name"), "summary": summary(info), "level": level, "issues": issues,
                    "info": {k: v for k, v in info.items() if k != "path"}})
    return out


def warnings_for(files, platforms, kind):
    """Dạng câu cảnh báo cho bước xác nhận khi xếp lịch."""
    res = []
    for r in check(files, platforms, kind):
        for i in r["issues"]:
            tag = "❌ SẼ BỊ TỪ CHỐI" if i["level"] == ERROR else "⚠️"
            res.append(f"🎬 VIDEO '{r['name']}' ({i['platform']}): {tag} {i['msg']}")
    return res
