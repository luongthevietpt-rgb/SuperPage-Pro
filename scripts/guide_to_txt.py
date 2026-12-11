"""Sinh HUONG_DAN.txt (đi kèm bộ cài) từ templates/guide.html – 1 nguồn hướng dẫn duy nhất, không lệch nhau.

    python scripts/guide_to_txt.py <file_ra.txt>
"""
import os
import re
import sys
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core.version import APP_NAME, VERSION  # noqa: E402


class G(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip, self.lists, self.cells = [], 0, [], None

    def handle_starttag(self, t, a):
        a = dict(a)
        if t == "div" and a.get("class") == "toc" or self.skip:
            self.skip += t == "div"
            return
        if t == "h2":
            self.out.append("\n\n" + "=" * 70 + "\n")
        elif t == "h3":
            self.out.append("\n\n")
        elif t in ("ol", "ul"):
            self.lists.append([t, 0])
        elif t == "li":
            ind = "   " * (len(self.lists) - 1)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append(f"\n{ind}{self.lists[-1][1]}. ")
            else:
                self.out.append(f"\n{ind}- ")
        elif t in ("p",):
            self.out.append("\n")
        elif t == "div" and a.get("class") in ("note", "warn", "tip"):
            self.out.append("\n\n" + {"note": "[GHI CHÚ] ", "warn": "[LƯU Ý] ", "tip": "[MẸO] "}[a["class"]])
        elif t == "tr":
            self.cells = []
        elif t in ("td", "th"):
            if self.cells is not None:
                self.cells.append("")
        elif t == "br":
            self.out.append("\n")

    def handle_endtag(self, t):
        if self.skip:
            self.skip -= t == "div"
            return
        if t in ("ol", "ul") and self.lists:
            self.lists.pop()
            if not self.lists:
                self.out.append("\n")
        elif t == "h2":
            self.out.append("\n" + "=" * 70)
        elif t == "tr" and self.cells is not None:
            self.out.append("\n   • " + "  |  ".join(re.sub(r"\s+", " ", c).strip() for c in self.cells))
            self.cells = None
        elif t == "table":
            self.out.append("\n")
        elif t == "p":
            self.out.append("\n")

    def handle_data(self, d):
        if self.skip:
            return
        d = re.sub(r"\s+", " ", d)
        if self.cells is not None and self.cells:
            self.cells[-1] += d
        else:
            self.out.append(d)


def convert(src):
    p = G()
    p.feed(src)
    t = "".join(p.out)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "HUONG_DAN.txt")
    src = open(os.path.join(ROOT, "templates", "guide.html"), encoding="utf-8").read()
    head = f"{APP_NAME.upper()} {VERSION} – HƯỚNG DẪN SỬ DỤNG\n(Bản đầy đủ có trong app: menu Hệ thống → Hướng dẫn sử dụng)\n"
    with open(out, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(head + "\n" + convert(src) + "\n")
    print(out)


if __name__ == "__main__":
    main()
