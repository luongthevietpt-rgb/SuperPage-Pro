"""Quét các file SẼ được đưa lên GitHub, chặn nếu có dữ liệu cá nhân / bí mật.

    python scripts/check_no_personal_data.py            # quét các file git đang theo dõi (git ls-files)
    python scripts/check_no_personal_data.py --all      # quét mọi file trong thư mục (trừ .venv, build…)

Báo lỗi (thoát mã 1) khi thấy:
  • file dữ liệu: *.db, license.key, nhật ký, sao lưu, data/, .env, khoá bí mật, file .exe
  • token Facebook (EAA…), token bot Telegram, key Google (AIza…), key OpenAI (sk-…), khoá riêng (PRIVATE KEY)
  • đường dẫn máy (C:\\Users\\<tên>, thư mục chứa code), tên máy tính, địa chỉ email thật (trừ noreply GitHub)
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", ".venv", "venv", "build", "dist", "release", "__pycache__", ".pytest_cache", "data", ".claude"}
BAD_FILES = re.compile(r"(\.db$|\.db-wal$|\.db-shm$|\.sqlite|license\.key$|\.sp_state$|nhat_ky|console\.txt$|"
                       r"(^|/)backups?/|(^|/)data/|\.env$|\.pem$|private_key|\.exe$|(^|/)Ban_gui_khach/)", re.I)
SECRETS = {
    "token Facebook": re.compile(r"EAA[A-Za-z0-9]{40,}"),
    "token bot Telegram": re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
    "key Google/Gemini": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "key OpenAI": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"),
    "khoá riêng": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMAIL_OK = re.compile(r"(@users\.noreply\.github\.com|@anthropic\.com|@example\.(com|org)|@test\.|@localhost)$", re.I)
TEXT_EXT = {".py", ".html", ".js", ".css", ".md", ".txt", ".bat", ".nsi", ".ini", ".json", ".yml", ".yaml", ".svg",
            ".toml", ".cfg", ".gitignore", ""}


def markers():
    m = set()
    for p in (ROOT, os.path.expanduser("~")):
        if p and len(p) > 6:
            m |= {p, p.replace("\\", "/")}
    for k in ("USERNAME", "USER"):
        u = os.environ.get(k)
        if u and len(u) >= 3:
            m |= {f"Users\\{u}", f"Users/{u}", f"home/{u}"}
    pc = os.environ.get("COMPUTERNAME")
    if pc and len(pc) >= 4:
        m.add(pc)
    return {x.lower() for x in m}


def files(all_files):
    if not all_files:
        try:
            out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                 capture_output=True, check=True).stdout
            return [f for f in out.decode("utf-8").split("\0") if f]
        except (OSError, subprocess.CalledProcessError):
            pass
    res = []
    for d, ds, fs in os.walk(ROOT):
        ds[:] = [x for x in ds if x not in SKIP_DIRS]
        for f in fs:
            res.append(os.path.relpath(os.path.join(d, f), ROOT).replace("\\", "/"))
    return res


def main():
    probs, mk = [], markers()
    fl = files("--all" in sys.argv)
    for rel in fl:
        if BAD_FILES.search(rel):
            probs.append(f"{rel}: file dữ liệu/nhị phân không được đưa lên")
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext not in TEXT_EXT and not rel.endswith(".gitignore"):
            continue
        try:
            t = open(os.path.join(ROOT, rel), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for name, rx in SECRETS.items():
            if any("fake" not in m.group(0).lower() for m in rx.finditer(t)):  # giá trị giả trong test ghi rõ FAKE
                probs.append(f"{rel}: có {name}")
        low = t.lower()
        for m in mk:
            if m in low:
                probs.append(f"{rel}: có đường dẫn / tên máy cá nhân ({m[:24]}…)")
        for m in EMAIL.finditer(t):
            e = m.group(0)
            if t[max(0, m.start() - 12):m.start()].rfind(":") >= 0 and "//" in t[max(0, m.start() - 40):m.start()] \
                    or ":" in e.split("@")[0] or EMAIL_OK.search(e):
                continue  # user:pass@proxy trong URL, không phải email
            probs.append(f"{rel}: có địa chỉ email {e[:3]}***")
    if probs:
        print("✖ PHÁT HIỆN DỮ LIỆU CÁ NHÂN – KHÔNG ĐƯỢC ĐẨY LÊN GITHUB:")
        for p in sorted(set(probs)):
            print("  -", p)
        return 1
    print(f"✔ Đã quét {len(fl)} file: không có dữ liệu cá nhân / bí mật.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
