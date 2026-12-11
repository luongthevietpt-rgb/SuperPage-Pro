<p align="center"><img src="static/logo-pro-full.png" alt="SuperPage Pro" width="460"></p>

<p align="center"><b>Quản trị dàn Fanpage Facebook & Instagram qua API chính thức của Meta</b><br>
Đăng bài hàng loạt · Hồ sơ Page · AI tạo ảnh · Realtime 5 phút · Đăng an toàn chống spam · Tự động cập nhật</p>

---

## Tải về & cài đặt

1. Vào mục **[Releases](../../releases/latest)** → tải `SuperPagePro_Setup_x.y.z.exe`.
2. Bấm đúp → **Tiếp** → **Cài đặt**. Không cần quyền Admin. Windows báo *"Windows protected your PC"* → **More info** → **Run anyway**.
3. Mở **SuperPage Pro** trên Desktop → kích hoạt bản quyền → làm theo mục **Hướng dẫn sử dụng** trong app.

Các bản sau tự cập nhật trong app (kiểm tra SHA-256 trước khi cài). Dữ liệu nằm riêng ở `%LOCALAPPDATA%\SuperPage\data`, cài đè / gỡ cài đặt không mất dữ liệu.

## Tính năng

| Nhóm | Tính năng |
|---|---|
| **Đăng bài** | Chữ, ảnh, album, video, Reels, Story lên nhiều Page + Instagram · Chia video hàng loạt (N video ÷ M Page) · Đăng bằng Excel · Hậu tố & spin chống trùng · AI viết bài · Reels có xác nhận, không đăng trùng |
| **Đăng an toàn** | Giờ nghỉ, khoảng cách tối thiểu trên 1 Page, giới hạn bài/video/link mỗi ngày, làm nóng Page mới, nghỉ sau lỗi spam 368, giãn cách các Page cùng tài khoản, ngẫu nhiên hoá – bài vi phạm được **dời**, không bị huỷ |
| **Hồ sơ Page** | Đổi ảnh đại diện, ảnh bìa (cắt đúng chuẩn, đổi ẩn không tạo bài), tiểu sử, mô tả hàng loạt · biến & spin hoặc AI viết riêng · xem trước · **đọc lại để xác minh** |
| **AI tạo ảnh** | Gemini / Imagen tạo ảnh riêng cho từng Page theo từ khoá, đúng tỉ lệ Facebook · duyệt, tạo lại từng ảnh · áp dụng làm ảnh đại diện / bìa 1 chạm |
| **Realtime 5 phút** | Lượt xem, tương tác, follow theo khung 5 phút · so sánh 60 phút · Page nổi bật · 1 lệnh đọc / Page |
| **Đo lường & chẩn đoán** | Insights theo ngày/tuần/tháng · Báo lỗi App/token/BM/Page die · Telegram |
| **Quản lý dữ liệu** | Xoá **sạch** App, token, Page khỏi dữ liệu app (kể cả lịch sử, số liệu, ảnh AI), ghi đè & thu gọn file dữ liệu, tuỳ chọn xoá bản sao lưu |
| **Hạ tầng** | Proxy theo Page / theo token · token mã hoá DPAPI · chỉ 1 phiên bản chạy (chống đăng trùng) · tự sao lưu hằng ngày |

## Chạy từ mã nguồn (nhà phát triển)

```powershell
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

Kiểm thử: `.venv\Scripts\pip install pytest` rồi `.venv\Scripts\python -m pytest -q`.

Đóng gói: bấm đúp `Tao_file_EXE.bat` → `release\SuperPagePro_Setup_x.y.z.exe` + `release\SHA256SUMS.txt` (tự cài NSIS nếu thiếu).

## Phát hành bản cập nhật

1. Tăng `VERSION` trong `core/version.py`, ghi thay đổi vào `CHANGELOG.md`.
2. Chạy `scripts\check_no_personal_data.py` → phải báo ✔.
3. `Tao_file_EXE.bat` → tạo Release tag `vX.Y.Z`, đính kèm **cả 2 file** `SuperPagePro_Setup_X.Y.Z.exe` và `SHA256SUMS.txt`.
   App của người dùng tự phát hiện bản mới trong vòng 6 giờ; thiếu `SHA256SUMS.txt` app sẽ từ chối tải.

## Quyền riêng tư

Mọi dữ liệu (token, Page, lịch, key) chỉ nằm trên máy người dùng. Kho mã này không chứa dữ liệu cá nhân nào – `.gitignore` chặn thư mục `data/`, file `.db`, key bản quyền, nhật ký; `scripts/check_no_personal_data.py` quét token / key / đường dẫn máy / email trước mỗi lần đẩy.
