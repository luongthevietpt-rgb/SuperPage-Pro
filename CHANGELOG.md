# Nhật ký thay đổi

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
