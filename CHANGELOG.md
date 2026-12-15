# Nhật ký thay đổi

## 3.2.0

**Mới: 🗑 Tự xoá video đã đăng xong** (bật/tắt ở Cài đặt, mặc định tắt)
- Video của bài đã đăng xong được xoá khỏi thư mục trên máy để giải phóng ổ cứng. Áp dụng cho Đăng bài, Chia video hàng loạt, Excel, Reels.
- An toàn: chỉ xoá video của bài đăng xong **sau khi bật**; 1 video dùng cho nhiều Page chỉ bị xoá khi **mọi** bài dùng nó đã đăng xong hoặc đã huỷ; còn bài chờ / đang đăng / tạm dừng / lỗi thì giữ video. Ảnh và link không bao giờ bị xoá.
- Chọn **Chuyển vào Thùng rác** (mặc định, khôi phục được) hoặc **Xoá vĩnh viễn**; tuỳ chọn xoá kèm file caption `.txt` cùng tên.
- Thẻ cài đặt hiện số video đã xoá, dung lượng đã giải phóng, video đang chờ các Page khác đăng xong và danh sách gần nhất. Mỗi lần xoá ghi vào Nhật ký.

## 3.1.0

**Bảng điều khiển Telegram mới**
- `/menu` (nút 🏠 Bảng điều khiển): bảng điều khiển bằng nút bấm. Bấm nút là màn hình đổi ngay trong tin nhắn đó, không gửi thêm tin rác.
- ⚡ Realtime trên điện thoại: lượt xem 5 phút / 60 phút / hôm nay, biểu đồ mini ▁▃▆█, top Page nổi bật, nút Đo ngay.
- 📈 Đo lường: số hôm nay và tuần này so với kỳ trước.
- 🗓 Lịch đăng: bài sắp đăng, bài lỗi, **Tạm dừng / Tiếp tục toàn bộ lịch đăng**, **Đăng lại bài lỗi 24h** (có xác nhận; Reels có thể đã lên Facebook thì tự bỏ qua).
- 📄 Page: xếp theo lượt xem 60 phút, lọc theo nhóm, xem chi tiết từng Page, bật/tắt Page; `/tim <tên>` để tìm Page.
- 🩺 Sức khoẻ (App / token / BM / Page die, nút Kiểm tra ngay), 🛡 Đăng an toàn (bật/tắt, đổi mức), 💬 Bình luận, ⚙️ Tác vụ nền (chia video, Hồ sơ Page, ảnh AI), ⬆️ Cập nhật (kiểm tra, tải, cài từ xa).
- Đăng bài / AI đăng: chọn đăng lên **tất cả** hoặc **một nhóm Page**, luôn phải bấm ✅ Xác nhận.
- 🔔 Thông báo mới: **Page đang bùng view** khi lượt xem 60 phút vượt ngưỡng (mỗi Page tối đa 1 lần / 6 giờ). Báo cáo hằng ngày có thêm số Realtime. Đổi giờ báo cáo bằng `/baocaogio 21:30`.
- Chỉ ID được phép mới bấm nút được, kể cả khi bot nằm trong nhóm chat.

**App máy tính**
- Bấm ô **Lịch đăng** trên thanh trên cùng để tạm dừng / tiếp tục toàn bộ lịch đăng. Khi tiếp tục, bài quá giờ được giãn đều lại, không đăng dồn.
- Mục Telegram có ô đặt ngưỡng báo bùng view; hướng dẫn sử dụng cập nhật theo bảng điều khiển mới.

## 3.0.1

**Sửa lỗi**
- Đo lường: số "hôm nay" (lượt xem, tương tác, follow ròng) bị thấp bất thường (VD ≈46 trong khi Realtime đo được hàng chục nghìn) khi chưa có mốc số liệu từng bài của hôm qua – thường gặp ngày đầu tiên sau khi cài mới / xoá dữ liệu. Giờ Đo lường dùng luôn số Realtime 5 phút đã đo trong ngày, lấy số lớn hơn giữa các cách tính; số chính thức của Facebook vẫn thay thế khi đã chốt.

## 3.0.0 – SuperPage Pro

Nâng cấp từ SuperPage 2.3.0 (dùng chung dữ liệu, key bản quyền cũ vẫn dùng được).

**Mới**
- Giao diện mới: thanh menu theo nhóm có biểu tượng, thanh trạng thái trên cùng (lịch đăng, đăng an toàn, realtime, cập nhật), logo SuperPage Pro.
- **Quản lý & xoá dữ liệu**: xoá sạch App / token / Page khỏi dữ liệu app (lịch & lịch sử đăng, Reels, số liệu, realtime, hồ sơ, ảnh AI, luật bình luận), ghi đè + thu gọn file dữ liệu, tuỳ chọn xoá bản sao lưu.
- **Hồ sơ Page hàng loạt**: ảnh đại diện, ảnh bìa (cắt chuẩn 720×720 / 1640×624, đổi ẩn), tiểu sử, mô tả; nguồn ảnh: ảnh của tôi / lô ảnh AI / AI tạo riêng; chữ có biến + spin hoặc AI viết; xem trước; xác minh sau khi đổi; dừng / tiếp tục / làm lại mục lỗi.
- **AI tạo ảnh hàng loạt** theo từ khoá (Gemini / Imagen), mỗi Page 1–4 biến thể, đúng tỉ lệ Facebook, duyệt & tạo lại từng ảnh, áp dụng 1 chạm.
- **Realtime 5 phút**: lượt xem, tương tác, follow theo khung 5 phút, so sánh 60 phút, Page nổi bật.
- **Đăng an toàn**: bộ lọc chống spam trước mỗi bài (giờ nghỉ, khoảng cách, giới hạn/ngày, làm nóng, nghỉ sau lỗi 368, giãn cách theo tài khoản, ngẫu nhiên hoá) – 3 mức Cẩn thận / Cân bằng / Nhanh.
- **Tự động cập nhật** qua GitHub Releases, bắt buộc kiểm tra SHA-256, cài im lặng rồi mở lại.
- **Hướng dẫn sử dụng** đầy đủ ngay trong app (và HUONG_DAN.txt kèm bộ cài).
- Bộ cài `SuperPagePro_Setup_x.y.z.exe` (không cần Admin).

**Thay đổi**
- Xoá token giờ xoá sạch cả bài / lịch sử của các Page thuộc token (trước đây chỉ huỷ bài chưa đăng).
- Gọi Gemini tự thử lại khi gặp 429/5xx theo thời gian Google yêu cầu.
