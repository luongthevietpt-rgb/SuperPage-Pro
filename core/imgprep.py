"""Chuẩn hoá ảnh trước khi đưa lên Facebook (Pillow) – để ảnh hiển thị ĐÚNG, không bị Facebook tự cắt xấu.

Kích thước theo khuyến nghị của Meta (Trung tâm trợ giúp Trang, 2025–2026):
  • Ảnh đại diện: hiển thị hình tròn, tối thiểu 180×180 → xuất 720×720 vuông, chủ thể ở giữa.
  • Ảnh bìa: hiển thị 820×312 trên máy tính, 640×360 trên điện thoại → xuất 1640×624 (tỉ lệ ~2.63:1).
    Vùng an toàn (thấy được trên cả 2 kiểu màn hình) là phần giữa ~1640×464 → nên để chủ thể ở giữa.
  • Ảnh bài đăng: 1080×1080 (vuông) hoặc 1080×1350 (dọc 4:5).
Xuất JPEG chất lượng 92, hệ màu sRGB, bỏ dữ liệu EXIF (vị trí GPS, máy chụp…) – không lộ thông tin cá nhân.
"""
import os
import time
import uuid

from . import db

SPECS = {
    "avatar": (720, 720, "Ảnh đại diện", (180, 180)),
    "cover": (1640, 624, "Ảnh bìa", (400, 150)),
    "post": (1080, 1080, "Ảnh bài đăng vuông", (600, 600)),
    "post45": (1080, 1350, "Ảnh bài đăng dọc 4:5", (600, 750)),
}
OUT_DIR = os.path.join(db.DATA, "prepared")


class ImageError(ValueError):
    pass


def _pil():
    try:
        from PIL import Image, ImageOps
        return Image, ImageOps
    except ImportError as e:  # noqa
        raise ImageError("Thiếu thư viện Pillow – cài lại SuperPage Pro") from e


def info(path):
    Image, _ = _pil()
    try:
        with Image.open(path) as im:
            return {"w": im.width, "h": im.height, "format": im.format, "mb": round(os.path.getsize(path) / 1048576, 2)}
    except Exception as e:  # noqa
        raise ImageError(f"Không đọc được ảnh: {os.path.basename(path)} ({e})")


def check(path, kind):
    """Cảnh báo trước khi đăng: ảnh quá nhỏ, quá lệch tỉ lệ (sẽ bị cắt nhiều)."""
    w, h, name, (mw, mh) = SPECS[kind]
    i = info(path)
    warns = []
    if i["w"] < mw or i["h"] < mh:
        warns.append(f"{name} nhỏ ({i['w']}×{i['h']}) – tối thiểu {mw}×{mh}, sẽ bị mờ")
    r, want = i["w"] / max(1, i["h"]), w / h
    if abs(r - want) / want > 0.35:
        warns.append(f"Tỉ lệ ảnh {i['w']}×{i['h']} lệch nhiều so với {w}×{h} – tool sẽ cắt phần giữa")
    return i, warns


def prepare(path, kind, focus_y=0.5):
    """Cắt đúng tỉ lệ (giữ phần giữa, focus_y = vị trí theo chiều dọc 0..1), đổi kích thước, xuất JPEG sạch EXIF."""
    if kind not in SPECS:
        raise ImageError(f"Loại ảnh không hợp lệ: {kind}")
    Image, ImageOps = _pil()
    w, h = SPECS[kind][:2]
    os.makedirs(OUT_DIR, exist_ok=True)
    try:
        with Image.open(path) as im0:
            im = ImageOps.exif_transpose(im0)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
            im = ImageOps.fit(im, (w, h), method=Image.LANCZOS, centering=(0.5, max(0.0, min(1.0, focus_y))))
            out = os.path.join(OUT_DIR, f"{kind}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.jpg")
            im.save(out, "JPEG", quality=92, optimize=True, progressive=True)
    except ImageError:
        raise
    except Exception as e:  # noqa
        raise ImageError(f"Không xử lý được ảnh {os.path.basename(path)}: {e}")
    return out


def cleanup(days=14):
    """Xoá ảnh đã chuẩn hoá cũ (ảnh gốc của bạn không bị đụng tới)."""
    if not os.path.isdir(OUT_DIR):
        return 0
    lim, n = time.time() - days * 86400, 0
    for f in os.listdir(OUT_DIR):
        p = os.path.join(OUT_DIR, f)
        try:
            if os.path.getmtime(p) < lim:
                os.remove(p)
                n += 1
        except OSError:
            pass
    return n
