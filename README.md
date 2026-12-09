# BookSort AI — Hệ thống Băng tải Phân loại Sách & Chuyển đổi số Thư viện

Hệ thống tích hợp phần cứng băng tải 2 Servo (**ESP32-S3**), thị giác máy tính + AI Hybrid (**EasyOCR GPU + Gemini Vision**), cơ sở dữ liệu thư viện cục bộ (**SQLite WAL + FTS5**) và đồng bộ cổng tra cứu trực tuyến (**Firebase Hosting**).

## 1. Cấu trúc thư mục chính

| Tệp / Thư mục | Vai trò |
| :--- | :--- |
| `booksort_launcher.py` | Điểm khởi chạy hợp nhất (bật đồng thời Web Server cổng `8080` và Desktop App). |
| `ui_modern.py` | Giao diện điều khiển Desktop (`CustomTkinter`), pHash Session Cache, luồng camera & Serial ESP32. |
| `app_gui_ocr.py` | Lõi xử lý ROI, nắn thẳng góc nghiêng (`deskew`), EasyOCR CUDA, sửa dấu tiếng Việt & Fast-Rule. |
| `gemini_vision.py` | Giao tiếp Google Gemini Vision API, xoay vòng nhiều API key (`429`), fallback đa model & pre-warm TLS. |
| `library_db.py` | CSDL SQLite WAL Schema v3 (7 bảng + FTS5 + chống trùng ấn bản 3 tầng + dọn log định kỳ). |
| `dashboard_server.py` | Flask Web Server phục vụ `/public` (bạn đọc) & `/admin` (thủ thư), nén GZip & cache ảnh tĩnh. |
| `book_lookup.py` | Tra cứu biên mục song song Google Books + Cục Xuất Bản PPDVN + Gemini Vision. |
| `book_condition_compare.py` | Phát hiện đọng sương/mờ, khử mờ CLAHE & so sánh hư hại sách trước–sau bằng ORB + RANSAC. |
| `firebase_sync.py` | Đóng gói snapshot (đã che PII người mượn) & đồng bộ lên Firebase Hosting / Cloud Firestore. |
| `phone_cam_server.py` | Stream camera điện thoại qua Wi-Fi/USB tới PC (0% GPU, thay thế Camo Studio). |
| `debug_logger.py` | Hệ thống mã lỗi chuẩn `ERR_HW_*` / `ERR_AI_*` lưu vào `debug_errors.log` và `system_events`. |
| `esp32_firmware/` | Firmware V2.1 cho ESP32-S3 (FIFO không chặn, khóa chống lặp servo `600ms`, cảnh báo kẹt & ESTOP). |
| `web_templates/` | Giao diện Web `public.html` (học sinh/bạn đọc) và `index.html` (thủ thư/dev). |
| `tests/` | Bộ kiểm thử tự động (`unittest`). |

## 2. Cách khởi chạy

- **Cách 1 (Khuyên dùng):** Mở shortcut **BookSort AI** trên Desktop hoặc chạy [dist/BookSortAI/BookSortAI.exe](dist/BookSortAI/BookSortAI.exe).
- **Cách 2 (Mở trực tiếp từ mã nguồn Python):**
  - Chạy trọn bộ (Desktop + Web): nhấp `run_app.bat` hoặc `python booksort_launcher.py`
  - Dùng điện thoại làm camera thay Camo Studio (0% GPU): chạy `run_phone_cam.bat`, mở link `https://<IP_LAN>:8443/` trên điện thoại rồi bấm nút Tải lại ở mục Camera trong BookSort AI để chọn `Phone Cam: http://127.0.0.1:8444/video`
  - Chỉ chạy Web Database Server: nhấp `run_dashboard.bat` hoặc `python dashboard_server.py --host 0.0.0.0 --port 8080`
- **Địa chỉ Web cục bộ (LAN):**
  - Cổng Bạn đọc / Học sinh: `http://127.0.0.1:8080/public`
  - Cổng Thủ thư / Quản trị: `http://127.0.0.1:8080/admin`
- **Cổng Web Cloud công khai:** `https://ocr-book-15529.web.app` (`/public` và `/admin`)

## 3. Kiểm thử & Đóng gói

- Chạy toàn bộ unit tests: `python -m unittest discover -s tests -v`
- Chạy benchmark 150 ảnh sách đa dạng: `python benchmark_diverse_150.py`
- Đồng bộ dữ liệu lên Firebase: `python firebase_sync.py`
- Đóng gói lại `BookSortAI.exe`: `python build_app.py`
- Hoàn tác về bản snapshot trước đợt tối ưu: nhấp đúp `UNDO_RESTORE.bat` (hoặc chạy `python undo_restore.py`)
