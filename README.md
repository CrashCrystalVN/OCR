# BookSort AI — Hệ thống băng tải phân loại sách & chuyển đổi số thư viện

Hệ thống tích hợp phần cứng băng tải + servo (ESP32-S3), thị giác máy tính + AI Hybrid (EasyOCR/RapidOCR + OpenRouter/Gemini Vision), cơ sở dữ liệu thư viện cục bộ (SQLite WAL + FTS5 + trigger đồng bộ), web dashboard Flask và đồng bộ cổng tra cứu công khai Firebase Hosting.

## 1. Cấu trúc thư mục chính

| Tệp / Thư mục | Vai trò |
| :--- | :--- |
| `booksort_launcher.py` | Điểm khởi chạy hợp nhất; bật Web Server nội bộ khi đặt `BOOKSORT_AUTO_START_WEB=1` (mặc định chỉ Desktop). |
| `ui_modern.py`, `app_gui_ocr.py` | Giao diện CustomTkinter, camera, Serial, pipeline ROI/deskew/OCR & phân loại. |
| `booksort/` | Package tách module: hardware, vision/cloud, data, core (`io_utils` khóa ghi JSON liên tiến trình), web, runtime. |
| `gemini_vision.py` | OpenRouter/Gemini Vision, xoay API key, fallback model, circuit breaker, tách secret khỏi `config.json`. |
| `library_db.py` | SQLite WAL schema v6 (8 bảng + `rfid_tags` + FTS5), trigger FTS tự động, chống trùng ISBN, khóa ghi. |
| `dashboard_server.py` | Flask Web Server `/public`, `/admin`, `/judge`, `/live`; bảo vệ PIN bằng session cookie HttpOnly + CSP + kiểm tra Origin/CSRF. |
| `book_lookup.py`, `library_digitization.py`, `library_standards.py`, `slims_exporter.py` | Tra cứu biên mục, đối soát hóa đơn DEMO/PDF, chuẩn hóa DDC/AACR2/MARC21, xuất SLiMS. |
| `firebase_sync.py` | Đẩy snapshot catalog (che PII ở bản hosting công khai) và mirror Firestore nội bộ. |
| `phone_cam_server.py` | Stream camera điện thoại qua Wi-Fi/USB (HTTPS + token). |
| `esp32_firmware/` | Firmware ESP32-S3 **V2.8.0**: FIFO 2 trạm, debounce cảm biến, checksum Serial `*XX`, watchdog mất host 5s, nút E-stop cứng GPIO13, tự dừng băng tải khi kẹt. |
| `web_templates/` | Giao diện web `public.html`, `judge.html`, `index.html`, `index_classic.html`. |
| `tests/` | Bộ kiểm thử `unittest`/`pytest` (497 test, gồm bảo mật web, FTS trigger, Drive sync, thống kê trạm, protocol/firmware an toàn). |
| `scripts/verify_assets.py` | Kiểm tra SHA-256 model/asset theo `assets_checksums.sha256` (asset lớn dùng Git LFS). |

## 2. Cách khởi chạy

- **Chạy trọn bộ từ mã nguồn:** `python booksort_launcher.py` hoặc `run_app.bat`.
- **Chỉ Web Database Server:** `python dashboard_server.py --host 127.0.0.1 --port 8080`.
  - **Bắt buộc PIN khi mở LAN:** đặt biến môi trường `BOOKSORT_ADMIN_PIN` (hoặc `admin_pin` trong `secrets.local.json`) trước khi dùng `--host 0.0.0.0`; server sẽ từ chối khởi động nếu thiếu PIN. Khi chưa có PIN, server chỉ cho phép truy cập loopback `127.0.0.1`/`::1`.
  - Đăng nhập `/admin` bằng PIN → server cấp cookie phiên `HttpOnly; SameSite=Strict` (không lưu PIN thô trong cookie client); request ghi dữ liệu phải có `X-Requested-With: BookSortAI` và Origin hợp lệ.
- **Phone Cam:** `run_phone_cam.bat`, mở `https://<IP_LAN>:8443/`, chọn `Phone Cam: http://127.0.0.1:8444/video`.
- **Build EXE:** `python build_app.py` (không commit sẵn thư mục `dist/`).
- **Cloud công khai:** `https://ocr-book-15529.web.app` (`/public`, `/admin`).

## 3. Kiểm thử, benchmark & đóng gói

```powershell
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python scripts/verify_assets.py
```

- **Dependencies đã khóa phiên bản cố định** trong `requirements.txt` / `requirements-dev.txt`; cài PyTorch GPU theo hướng dẫn CUDA nếu cần (thay thế pin CPU).
- **CI bắt buộc pass:** Ruff lỗi nghiêm trọng (`F,E9,E722`), test `unittest` (không `continue-on-error`) và compile firmware ESP32-S3 bằng `arduino-cli`; thống kê `BLE/S110` được báo cáo nhưng chưa chặn để tránh vỡ baseline cũ.
- **Dữ liệu benchmark/asset:** ảnh không commit thô vào Git; tải từ gói ngoài (hoặc LFS) rồi đối chiếu SHA-256 bằng `checksums`. `benchmark_dataset/manifest.json` và `seed_covers/manifest.json` mô tả danh sách ảnh cần có.
- **Model:** dùng Git LFS cho `*.pth`, `*.pt`, `*.onnx`; chạy `git lfs install` trước khi clone/commit.

## 4. Ghi chú an toàn & firmware

- Serial PC ↔ ESP32: mọi lệnh được đóng gói `CMD*XX` (XOR 8-bit); firmware in `ERR:BAD_CHECKSUM` và bỏ qua lệnh sai checksum.
- Firmware tự dừng băng tải + khóa an toàn khi: kẹt cảm biến (`JAM_TR1/1R/2R`), mất heartbeat host > 5 giây (`HOST_LINK_TIMEOUT`), nhấn nút E-stop cứng GPIO13 (`ESTOP_BUTTON`). Chỉ lệnh `RESET` (hoặc `ESTOP`) sau khi nhả nút mới mở khóa.
- Host gửi heartbeat `PING` mỗi 1 giây khi kết nối Serial.
- RFID MFRC522 mặc định tắt (`ENABLE_RFID_MFRC522 0` trong `hw_pins.h`); bật macro + đấu dây 3.3V nếu dùng.
- Ảnh scan nội bộ `/scans/*` yêu cầu PIN quản trị (trừ ảnh bìa của danh mục công khai); endpoint `/api/public/cover-lookup` chỉ đọc, không ghi DB.

## 5. Giấy phép

MIT — xem [LICENSE](LICENSE).

## 6. Cloud AI / Decisions API (Jev 1.14 & Decision-1)

- **Tương thích báo cáo đã nộp:** `google/gemini-decision-1` vẫn được giữ trong danh sách model, tài liệu và làm **fallback**; endpoint chuẩn là `https://openrouter.ai/api/v1/decisions`.
- **Runtime ưu tiên Jev 1.14:** mặc định Decisions API dùng `typesafe/jev-1.14` (cùng schema `noul/choice/score`, rẻ hơn Decision-1 ~58%, có thêm `box`/endpoint ZDR). Nếu cấu hình cũ chọn `google/gemini-decision-1`, runtime tự động chạy Jev 1.14 trước rồi mới fallback Decision-1 rồi Qwen 4.
- **Ghi đè linh hoạt:** đặt `BOOKSORT_DECISION_MODEL` để đổi model Decisions chính; đặt `BOOKSORT_STRICT_DECISION_MODEL=1` để tái lập đúng báo cáo cũ với `google/gemini-decision-1` (không override).
- **Phạm vi:** Mode 3 vẫn luôn dùng Gemma 4; SLiMS digitization vẫn dùng `gemini-3.1-flash-lite`, Decisions API (Jev/Decision-1) chỉ verify lớp song song.
- **Tắt prewarm:** đặt `BOOKSORT_DISABLE_PREWARM=1` nếu không muốn gửi request làm ấm khi khởi động.

## 7. Tối ưu tra thông tin & SLiMS
- `BookMetadataCache` hỗ trợ cả payload `list` (kết quả tìm kiếm nhiều snippet) và negative cache, giúp `vietnam_book_search` thực sự cache được kết quả (kể cả rỗng 300s).
- Tiki product detail được cache bền vững 7 ngày + single-flight theo product_id, tránh gọi trùng giữa `lookup_slims_web_match` và `vietnam_book_search`.
- `lookup_official_vn_price` chỉ gọi sàn Sapo khớp NXB đã biết (ví dụ NXB Giáo dục → Tiki), giảm request thừa.
- `extract_slims_metadata` có ngân sách timeout tổng thể (deadline), không còn trường hợp fallback nhiều provider vượt quá timeout yêu cầu.
- Cache dHash ảnh bìa SLiMS được lưu bền vững ra `slims_cover_cache.json` (debounce + ghi atomic), sống sót qua lần khởi động lại.
- Cache raw Tiki API search dùng chung giữa `lookup_slims_web_match` và `lookup_official_vn_price`; cache snippet Tiki/Google cho `vietnam_book_search`.
- `extract_slims_metadata` pre-encode JPEG 1 lần cho toàn bộ provider + retry (tránh encode lặp); `enrich_slims_with_web_search` cache key v2 phân biệt ấn bản; `_match_signature` có LRU cache cho đối soát hóa đơn.
- Endpoint `/api/digitize/scan_image` nạp `config` + cache tra cứu một lần cho cả request, giảm đọc đĩa lặp lại.
