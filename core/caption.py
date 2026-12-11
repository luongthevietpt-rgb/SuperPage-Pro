"""Caption chung cho nhiều video + hậu tố chống trùng.

Dùng 1 caption cho toàn bộ video, tool tự gắn thêm "hậu tố" (emoji/ký tự) vào CUỐI MỖI DÒNG có chữ,
chọn ngẫu nhiên cho từng bài → không có 2 bài nào giống hệt nhau (Facebook ít coi là nội dung trùng/spam).

  Caption gốc:          Bài 1:                      Bài 2:
  Nồi chiên siêu tiện   Nồi chiên siêu tiện ✨       Nồi chiên siêu tiện 🔥👍
  Link ở bio nhé        Link ở bio nhé 💯🎯          Link ở bio nhé 🌟
"""
import random
import re

DEFAULT_POOL = "✨ 🔥 💯 👉 🎯 ⭐ 💥 🌟 👍 😍 🙌 🌈 🍀 💎 ✅ 📌 🎉 💫 🤩 👌 ❤️ 🧡 💛 🥰 😎 🚀 ⚡ 🌸 🎁 🛒"


def parse_pool(s):
    """'✨ 🔥, 💯' hoặc mỗi dòng 1 hậu tố → danh sách (bỏ trùng, giữ thứ tự)."""
    items = [x for x in re.split(r"[\s,]+", s or "") if x]
    return list(dict.fromkeys(items)) or DEFAULT_POOL.split()


def _brace_depth_ends(text):
    """Độ sâu ngoặc spin {..|..} ở cuối mỗi dòng → không chèn hậu tố vào giữa 1 nhóm spin nhiều dòng."""
    depth, ends = 0, []
    for line in text.split("\n"):
        for ch in line:
            if ch == "{":
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
        ends.append(depth)
    return ends


def add_suffix(text, rnd, pool, min_n=1, max_n=2):
    """Gắn hậu tố ngẫu nhiên vào cuối mỗi dòng có chữ. Trả về caption mới."""
    if not text or not pool:
        return text
    lines = text.split("\n")
    ends = _brace_depth_ends(text)
    out = []
    for line, depth in zip(lines, ends):
        if line.strip() and depth == 0:
            k = rnd.randint(min_n, max(min_n, max_n))
            suf = "".join(rnd.choice(pool) for _ in range(k))
            line = line.rstrip() + " " + suf
        out.append(line)
    return "\n".join(out)


class Suffixer:
    """Sinh caption có hậu tố, tránh lặp lại: không 2 bài nào trên CÙNG 1 Page giống hệt nhau
    (và cố gắng không trùng trên toàn chiến dịch)."""

    def __init__(self, pool, seed=None, min_n=1, max_n=2):
        self.pool = pool
        self.rnd = random.Random(seed)
        self.min_n, self.max_n = min_n, max_n
        self.used, self.used_page = set(), set()

    def make(self, text, page_id=""):
        if not text.strip() or not self.pool:
            return text
        best = None
        for i in range(40):
            mx = self.max_n + (1 if i >= 20 else 0)  # khó tìm bản mới → cho thêm 1 ký tự
            c = add_suffix(text, self.rnd, self.pool, self.min_n, mx)
            if (page_id, c) in self.used_page:
                continue
            best = c
            if c not in self.used:
                break
        best = best or add_suffix(text, self.rnd, self.pool, self.min_n, self.max_n + 2)
        self.used.add(best)
        self.used_page.add((page_id, best))
        return best
