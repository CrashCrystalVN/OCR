# NHẬT KÝ NGHIÊN CỨU – KHUNG ĐỂ NHÓM TỰ GHI (không có nội dung điền sẵn)

> Nhật ký phải do học sinh tự ghi, **trung thực, đúng ngày thực tế** (Quy chế Điều 14, Phụ lục 6). Không ghi lùi ngày thành ngày khác; việc ghi bổ sung phải ghi rõ "ghi bổ sung ngày …". Phần nội dung dưới đây chỉ là gợi ý cấu trúc.

| Ngày | Người thực hiện | Việc đã làm | Dữ liệu / kết quả thu được | Vấn đề gặp & cách xử lý | Minh chứng (tên file/ảnh) | Công cụ số / AI đã dùng (để khai báo Phụ lục 7) |
|---|---|---|---|---|---|---|
| 30/09/2026 | | Bắt đầu dự án (xác nhận ngày) | | | | |
| | | | | | | |

## Gợi ý mục cần ghi lại (chỉ ghi nếu thật sự đã làm — ngày do nhóm xác nhận)
1. Lắp băng tải, đo kích thước (20/20/50,5/28 cm; tay gạt 26 cm; bề rộng 20 cm).
2. Nạp firmware ESP32-S3 và hiệu chỉnh góc servo, cực tính cảm biến.
3. Thử camera (Camo Studio qua Wi-Fi 1080p 30 fps), OCR, Gemini.
4. Chạy thực nghiệm 100 ảnh chụp thật; các lỗi phát hiện và cách sửa (ROI bắt nhầm, nhiễu 1 ký tự).
5. Đo vận tốc băng tải, đo dòng servo, thử nguồn.
6. Thực nghiệm băng tải thật với sách.

## File trong dự án có thể làm minh chứng (dấu thời gian lấy từ chính file)
`real_books_100_datasheet.csv`, `benchmark_datasheet_before.csv`, `benchmark_datasheet_after.csv`, `debug_errors.log`, `scan_log.csv`, thư mục `tests/`.

## Khai báo AI (Phụ lục 7)
Dự án có dùng: Gemini Vision API (là thành phần của sản phẩm) và công cụ AI hỗ trợ lập trình/phân tích. `[Nhóm cần khai báo đúng mức độ sử dụng theo biểu mẫu của Sở]`
