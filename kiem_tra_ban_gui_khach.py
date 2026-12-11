"""Kiểm tra bản gửi khách KHÔNG chứa dữ liệu cá nhân của người bán.

Chạy tự động trong Tao_file_EXE.bat sau khi đóng gói:  python kiem_tra_ban_gui_khach.py Ban_gui_khach\\SuperPage.exe

Đọc toàn bộ nội dung bên trong file exe (kể cả mã Python đã đóng gói) và báo lỗi nếu thấy:
  • file dữ liệu: *.db, license.key, .sp_state, nhật ký, sao lưu, cấu hình bot bán hàng, khoá bí mật…
  • đường dẫn máy của bạn (C:\\Users\\<tên bạn>, thư mục chứa code), tên máy tính
  • token Facebook (EAA…), token Telegram bot, key Gemini/OpenAI
"""
import marshal
import os
import re
import sys

BAD_NAMES = re.compile(r"(\.db$|\.db-wal$|\.db-shm$|license\.key|\.sp_state|nhat_ky|console\.txt|backups?[/\\]|"
                       r"keys_log|private_key|bot_config|\.env$|^data[/\\]|^tests?[/\\])", re.I)
SECRETS = [re.compile(rb"EAA[A-Za-z0-9]{40,}"), re.compile(rb"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
           re.compile(rb"AIza[0-9A-Za-z_-]{35}"), re.compile(rb"\bsk-[A-Za-z0-9]{32,}")]


def markers():
    m = set()
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (here, os.path.expanduser("~")):
        if p and len(p) > 6:
            m.add(p)
            m.add(p.replace("\\", "/"))
    for k in ("USERNAME", "USER"):
        u = os.environ.get(k)
        if u and len(u) >= 3:
            m.update({f"Users\\{u}", f"Users/{u}", f"home/{u}"})
    pc = os.environ.get("COMPUTERNAME")
    if pc and len(pc) >= 4:
        m.add(pc)
    out = []
    for s in m:
        out += [s.encode("utf-8"), s.encode("utf-16-le")]
        if s.lower() != s:
            out.append(s.lower().encode("utf-8"))
    return out


def _code_blob(obj):
    try:
        return marshal.dumps(obj)
    except Exception:  # noqa
        return repr(obj).encode("utf-8", "replace")


def check(exe):
    from PyInstaller.archive.readers import CArchiveReader
    probs, mk = [], markers()
    arch = CArchiveReader(exe)
    items = []
    for name, entry in arch.toc.items():
        typecode = entry[-1]
        if typecode == "z":  # PYZ: mã Python đã đóng gói
            pyz = arch.open_embedded_archive(name)
            for mod in pyz.toc:
                try:
                    items.append((f"{name}/{mod}", _code_blob(pyz.extract(mod)), True))
                except Exception as e:  # noqa
                    probs.append(f"Không đọc được {mod}: {e}")
            continue
        items.append((name, None, False))
    for name, blob, is_code in items:
        if not is_code and BAD_NAMES.search(name.replace("\\", "/")):
            probs.append(f"File dữ liệu bị đóng gói kèm: {name}")
        if blob is None:
            try:
                blob = arch.extract(name)
            except Exception:  # noqa
                continue
        for m in mk:
            if m in blob:
                probs.append(f"{name}: chứa thông tin máy của bạn ({m.decode('utf-8', 'replace')[:60]!r})")
                break
        if name.lower().endswith((".pem", ".crt", ".cer")):
            continue  # chứng chỉ gốc (base64) – không phải dữ liệu của bạn
        for rx in SECRETS:
            if rx.search(blob):
                probs.append(f"{name}: có chuỗi giống token/key bí mật")
                break
    return len(items), probs


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else os.path.join("Ban_gui_khach", "SuperPage.exe")
    n, probs = check(exe)
    if probs:
        print(f"[X] BAN GUI KHACH CO DU LIEU CA NHAN ({len(probs)} van de) - KHONG gui file nay:")
        for p in probs[:40]:
            print("    -", p)
        return 1
    print(f"[OK] Da kiem tra {n} thanh phan trong {os.path.basename(exe)}: KHONG co du lieu ca nhan "
          "(khong Page, token, key ban quyen, nhat ky, duong dan may ban).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
