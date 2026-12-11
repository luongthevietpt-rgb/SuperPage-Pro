"""Vẽ logo SuperPage Pro: icon (SVG/PNG/ICO) + logo đầy đủ (SVG/PNG). Chạy: python scripts/make_logo.py

Hình: ô vuông bo góc màu cam chuyển sắc → 2 tấm "trang" (Page) xếp chồng → tia sét (Super) trên trang trước
→ nhãn PRO tối ở góc. Cùng 1 hình học cho bản SVG (giao diện) và PNG/ICO (Windows, bộ cài).
"""
import math
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "static")
C1, C2 = (255, 166, 77), (255, 61, 23)          # cam sáng → cam đỏ
DARK = (20, 16, 12)
BOLT = [(284, 168), (206, 290), (252, 290), (234, 380), (314, 250), (268, 250), (290, 168)]
FONT_CANDIDATES = [r"C:\Windows\Fonts\seguibl.ttf", r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"]


def font(size):
    for f in FONT_CANDIDATES:
        if os.path.isfile(f):
            return ImageFont.truetype(f, size)
    return ImageFont.load_default()


def rot(pts, deg, cx=256, cy=256):
    a = math.radians(deg)
    return [(cx + (x - cx) * math.cos(a) - (y - cy) * math.sin(a), cy + (x - cx) * math.sin(a) + (y - cy) * math.cos(a))
            for x, y in pts]


def rrect_pts(x, y, w, h, r, n=10):
    pts = []
    for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
        for i in range(n + 1):
            a = math.radians(a0 + 90 * i / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def gradient(size, c1, c2):
    g = Image.new("RGB", (size, size))
    px = g.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * size - 2)
            px[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
    return g


def icon(size=512, pro=True):
    S = 4
    W = 512 * S
    sc = lambda pts: [(x * S, y * S) for x, y in pts]  # noqa: E731
    base = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, W - 1), radius=116 * S, fill=255)
    grad = gradient(256, C1, C2).resize((W, W), Image.BICUBIC).convert("RGBA")
    base.paste(grad, (0, 0), mask)
    empty = Image.new("RGBA", (W, W), (0, 0, 0, 0))

    def layer(draw_fn):
        ly = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        draw_fn(ImageDraw.Draw(ly))
        return ly
    # ánh sáng mềm phía trên
    hl = layer(lambda d: d.ellipse((-120 * S, -330 * S, 632 * S, 210 * S), fill=(255, 255, 255, 34)))
    base = Image.alpha_composite(base, Image.composite(hl, empty, mask))
    # trang sau (nghiêng, trắng mờ) + trang trước
    base = Image.alpha_composite(base, layer(lambda d: d.polygon(sc(rot(rrect_pts(150, 120, 220, 272, 30), -11)),
                                                                fill=(255, 255, 255, 105))))
    base = Image.alpha_composite(base, layer(lambda d: d.polygon(sc(rrect_pts(146, 132, 220, 272, 32)),
                                                                fill=(255, 255, 255, 255))))

    def lines(d):
        for y, w in ((178, 70), (204, 46)):
            d.rounded_rectangle((176 * S, y * S, (176 + w) * S, (y + 12) * S), radius=6 * S, fill=(255, 140, 60, 72))
    base = Image.alpha_composite(base, layer(lines))
    # tia sét
    bolt = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    bm = Image.new("L", (W, W), 0)
    ImageDraw.Draw(bm).polygon(sc(BOLT), fill=255)
    bolt.paste(gradient(256, (255, 140, 40), (240, 50, 15)).resize((W, W)).convert("RGBA"), (0, 0), bm)
    base = Image.alpha_composite(base, bolt)
    d = ImageDraw.Draw(base)
    if pro:
        d.rounded_rectangle((292 * S, 368 * S, 478 * S, 458 * S), radius=26 * S, fill=DARK + (255,),
                            outline=(255, 255, 255, 230), width=7 * S)
        f = font(58 * S)
        tw = d.textlength("PRO", font=f)
        d.text((385 * S - tw / 2, 413 * S), "PRO", font=f, fill=(255, 255, 255, 255), anchor="lm")
    return base.resize((size, size), Image.LANCZOS)


SVG_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
 <defs>
  <linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FFA64D"/><stop offset="1" stop-color="#FF3D17"/></linearGradient>
  <linearGradient id="b" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FF8C28"/><stop offset="1" stop-color="#F0320F"/></linearGradient>
  <clipPath id="c"><rect width="512" height="512" rx="116"/></clipPath>
 </defs>
 <rect width="512" height="512" rx="116" fill="url(#g)"/>
 <ellipse cx="256" cy="-60" rx="376" ry="270" fill="#fff" opacity=".13" clip-path="url(#c)"/>
 <rect x="150" y="120" width="220" height="272" rx="30" fill="#fff" opacity=".41" transform="rotate(-11 256 256)"/>
 <rect x="146" y="132" width="220" height="272" rx="32" fill="#fff"/>
 <rect x="176" y="178" width="70" height="12" rx="6" fill="#FF8C3C" opacity=".28"/>
 <rect x="176" y="204" width="46" height="12" rx="6" fill="#FF8C3C" opacity=".28"/>
 <polygon points="%s" fill="url(#b)"/>
 %s
</svg>
"""
PRO_SVG = ('<rect x="292" y="368" width="186" height="90" rx="26" fill="#14100C" stroke="#fff" stroke-opacity=".9" '
           'stroke-width="7"/><text x="385" y="415" text-anchor="middle" dominant-baseline="middle" '
           'font-family="Segoe UI Black,Segoe UI,Arial Black,Arial,sans-serif" font-weight="900" font-size="58" '
           'fill="#fff">PRO</text>')


def svg_icon(pro=True):
    return SVG_ICON % (" ".join(f"{x},{y}" for x, y in BOLT), PRO_SVG if pro else "")


def svg_full():
    inner = svg_icon(True).split("\n", 1)[1].rsplit("</svg>", 1)[0]
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1700 512" width="1700" height="512">\n'
            '<g>' + inner + '</g>\n'
            '<text x="580" y="300" font-family="Segoe UI Variable Display,Segoe UI,Arial,sans-serif" font-weight="800" '
            'font-size="190" fill="#FFFFFF" letter-spacing="-4">Super<tspan fill="#FF7A1A">Page</tspan></text>\n'
            '<text x="588" y="398" font-family="Segoe UI,Arial,sans-serif" font-weight="700" font-size="54" '
            'fill="#9AA1B2" letter-spacing="14">PRO · FANPAGE SUITE</text>\n</svg>\n')


def png_full(path):
    H = 512
    img = Image.new("RGBA", (1700, H), (0, 0, 0, 0))
    img.alpha_composite(icon(512, True), (0, 0))
    d = ImageDraw.Draw(img)
    f1, f2 = font(190), font(54)
    d.text((580, 300), "Super", font=f1, fill=(255, 255, 255, 255), anchor="ls")
    d.text((580 + d.textlength("Super", font=f1), 300), "Page", font=f1, fill=(255, 122, 26, 255), anchor="ls")
    x = 588
    for ch in "PRO · FANPAGE SUITE":
        d.text((x, 398), ch, font=f2, fill=(154, 161, 178, 255), anchor="ls")
        x += d.textlength(ch, font=f2) + 14
    img.save(path)


def main():
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "logo-pro.svg"), "w", encoding="utf-8") as f:
        f.write(svg_icon(True))
    with open(os.path.join(OUT, "logo-pro-full.svg"), "w", encoding="utf-8") as f:
        f.write(svg_full())
    big = icon(512, True)
    big.save(os.path.join(OUT, "icon-512.png"))
    icon(256, True).save(os.path.join(OUT, "icon-256.png"))
    # ICO: bản nhỏ (≤48px) bỏ nhãn PRO cho rõ nét
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = {s: icon(s, s >= 64) for s in sizes}
    frames[256].save(os.path.join(OUT, "icon.ico"), format="ICO", sizes=[(s, s) for s in sizes],
                     append_images=[frames[s] for s in sizes if s != 256])
    png_full(os.path.join(OUT, "logo-pro-full.png"))
    print("Đã tạo logo trong", OUT)


if __name__ == "__main__":
    main()
