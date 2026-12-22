> **[LƯU TRỮ]** Tài liệu này là bản tóm tắt lịch sử, số liệu có thể đã lỗi thời. Xem [README.md](../../README.md) để có thông tin hiện hành.

# TỔNG QUAN DỰ ÁN: BOOKSORT AI
**Hệ thống Băng tải Phân loại Sách Tự động & Chuyển đổi số Thư viện**

> Tài liệu này tổng hợp kiến trúc, mã nguồn, phần cứng, cơ sở dữ liệu, quy trình đóng gói, bảo mật và kết quả kiểm thử hiện có của dự án `BookSort AI` tại thư mục làm việc `%USERPROFILE%\Downloads\OCR`, đối chiếu trực tiếp từ mã nguồn, cấu hình và kết quả chạy thực tế.

---

## 1. Tổng quan dự án

**BookSort AI** là hệ thống tích hợp phần cứng băng tải 2-Servo điều khiển bằng **ESP32-S3**, thị giác máy tính kết hợp **AI Hybrid** (cục bộ + Cloud Vision), cơ sở dữ liệu thư viện cục bộ (**SQLite WAL + FTS5**), công cụ số hóa thư viện chuẩn **SLiMS** và cổng tra cứu trực tuyến qua **Firebase Hosting**.

### Các trụ cột chính của hệ thống
| Thành phần | Tệp nguồn chính | Vai trò |
| :--- | :--- | :--- |
| **Điểm khởi chạy hợp nhất** | `booksort_launcher.py`, `booksort/runtime/process_manager.py` | Khởi chạy Web Server (`127.0.0.1:8080`) ở tiến trình `spawn` riêng (`DashboardProcessManager`) để giải phóng GIL, kèm `phone_cam_server` và giao diện Desktop. |
| **Giao diện & Điều phối Desktop** | `ui_modern.py` + `booksort/` (`ui`, `hardware`, `vision`, `data`) | Giao diện `CustomTkinter` đã tách 4 Mixin (`SerialHardwareMixin`, `CameraPreviewMixin`, `ClassificationPipelineMixin`, `ScanLoggingMixin`), tách mixin, `ui_modern.py` hiện ~5583 dòng. |
| **Lõi thị giác & AI cục bộ** | `app_gui_ocr.py`, `booksort/core/telemetry.py` | Xử lý ROI chống chói/ngược sáng, nắn nghiêng (`deskew`), `VisualCoverBank` (ORB + RANSAC), EasyOCR / RapidOCR, sửa dấu tiếng Việt, `fast_rule_2servo`, `LearnStore`, TF-IDF ML, Ollama Local LLM và Telemetry phân tầng AI. |
| **AI Cloud Vision** | `gemini_vision.py`, `booksort/vision/cloud_client.py`, `booksort/core/circuit_breaker.py` | Giao tiếp OpenRouter API (`typesafe/jev-1.14` (chính) / `google/gemini-decision-1` (baseline/fallback), `google/gemma-4-26b-a4b-it`, `google/gemini-3.1-flash-lite`) và Google Gemini API; xoay vòng key, dự phòng chéo, `CloudCircuitBreaker`, `CloudVisionClient` và pre-warm TLS. |
| **Phần cứng & Firmware** | `esp32_firmware/esp32_firmware.ino`, `esp32_firmware/hw_pins.h` | Firmware V2.8.0 cho ESP32-S3 (tách chân GPIO/LEDC sang `hw_pins.h`): điều khiển 2 servo gạt, động cơ BTS7960, còi báo, 3 cảm biến IR, hàng đợi FIFO qua trạm và lưu cấu hình Flash NVS. |
| **Cơ sở dữ liệu & Web Server** | `library_db.py`, `dashboard_server.py`, `booksort/web/` | SQLite WAL Schema v6 (8 bảng gồm `sync_state` + FTS5 + Telemetry `T0/T1/T2`) và Flask Web Server tách Blueprint (`/api/health`, `/api/telemetry`, `/api/export/*`) phục vụ `/public`, `/admin`, `/judge`, `/live`. |
| **Số hóa & Chuẩn thư viện** | `library_digitization.py`, `slims_exporter.py`, `library_standards.py`, `book_lookup.py` | Nhập kho theo hóa đơn PDF, cấp ĐKCB, quét ISBN-13 / CIP, biên mục BBK / AACR2 / ISBD / MARC21 / LCC, xuất Excel/CSV SLiMS và in tem gáy Code128-B PDF A4. |
| **Đồng bộ Cloud & Camera phụ** | `firebase_sync.py`, `drive_cache_sync.py`, `phone_cam_server.py` | Đồng bộ danh mục công khai (đã che PII) lên Firebase, đẩy ảnh/nhãn nền lên Google Drive khi nhàn rỗi và stream camera điện thoại qua Wi-Fi/USB (0% GPU). |

---

## 2. Kiến trúc & Luồng hoạt động

```mermaid
flowchart TD
    S1["Cảm biến Trạm 1 (GPIO 18)"] -->|"Kích hoạt chụp"| CAM["Camera USB / Phone Cam (phone_cam_server.py)"]
    S1 -->|"Stop and Go (CONV_PAUSE + 140ms)"| CAM
    CAM --> ROI["Cắt vùng ROI và kiểm tra chất lượng (app_gui_ocr.py / book_condition_compare.py)"]
    ROI --> T0["Tầng 0: Visual pHash Session Cache (< 10ms)"]
    T0 -->|"Khớp lặp phiên"| DECIDE["Quyết định phân loại (1R / 2R / PASS / REJECT)"]
    T0 -->|"Chưa khớp"| T1["Tầng 1 Cục bộ: VisualCoverBank + EasyOCR/RapidOCR + Fast-Rule/LearnStore/TF-IDF"]
    T1 -->|"Đủ tin cậy (Offline/Hybrid)"| DECIDE
    T1 -->|"Cần Cloud hoặc chế độ Cloud"| T2["Tầng 2 Cloud Vision: OpenRouter (Decision-1 / Gemma 4 26B A4B) hoặc Gemini"]
    T2 --> DECIDE
    DECIDE -->|"Serial UART"| ESP["ESP32-S3 FIFO (station1Queue -> station2Queue)"]
    ESP -->|"GPIO 17 / GPIO 16"| SERVO["Servo 1 (GPIO 11) / Servo 2 (GPIO 9) / Băng tải BTS7960"]
    DECIDE --> DB["SQLite WAL (booksort_library.db)"]
    DB --> WEB["Flask Web Dashboard (127.0.0.1:8080)"]
    DB --> FB["Firebase Sync (firebase_sync.py -> Public Catalog)"]
    ROI -->|"Khi băng tải rảnh"| DRV["Google Drive Cache Sync (drive_cache_sync.py)"]
```

### Điểm nổi bật trong luồng nhận diện & chống nhiễu (`ui_modern.py`, `app_gui_ocr.py`, `gemini_vision.py`, `booksort/`)
1. **Stop & Go ổn định khung hình**: Khi bật `stop_to_capture` (`config.json`: `true`, `stop_settle_ms: 140`), hệ thống gửi lệnh `CONV_PAUSE` để tạm dừng băng tải khi sách vào Trạm 1 nhằm tránh nhòe chuyển động, sau đó tiếp tục chạy và gửi bù `PENDING` nếu cần tương thích với firmware chưa cập nhật `CONV_PAUSE`.
2. **ROI bám cạnh sách & chống chói ngược sáng**: Tự động tìm biên sách (`_find_book_edge_rect` với ngưỡng ghép cạnh đứng 8%), tự khử điểm chói cửa sổ (`glare_frac >= 0.05`) bằng Otsu khử chói + mask độ bão hòa màu HSV + phạt vùng trắng trống ruột (`glare_weight = 0.05`), bám mượt IoU trên khung hình live (`_update_preview`), đồng thời lọc chữ nhiễu nền/áp phích qua `_sort_ocr_reading_order` và `clean_local_display_title`.
3. **Pre-warm kết nối Cloud (giảm cold-start)**: `prewarm_openrouter_connection` làm ấm trước kết nối TLS tới cả `OPENROUTER_DECISIONS_URL` và `OPENROUTER_API_URL` cho `typesafe/jev-1.14` (chính) / `google/gemini-decision-1` (baseline/fallback) và `google/gemma-4-26b-a4b-it`.
4. **Kiểm tra chất lượng ảnh & so sánh hư hại (`book_condition_compare.py`)**: Tính pHash 64-bit phân biệt trùng bản sách vs khác ấn bản, phát hiện đọng sương/mờ (Laplacian + RMS + Dark Channel), khử sương nhẹ bằng CLAHE trong không gian LAB và hỗ trợ đối chiếu hư hại trước–sau bằng ORB + RANSAC.
5. **Telemetry phân tầng AI & Circuit Breaker (`booksort/core/telemetry.py`, `circuit_breaker.py`)**: Ghi nhận trực tiếp `tier_hit` (`T0_PHASH`, `T1_LOCAL`, `T2_CLOUD`, `RULE`), độ trễ `t0_ms`/`t1_ms`/`t2_ms` vào bảng `scans` và phục vụ thống kê (`avg`, `p50`, `p95`, tốc độ cuốn/phút) qua `GET /api/telemetry`.

---

## 3. Các chế độ phân loại & Nghiệp vụ Thư viện (SLiMS)

### 3.1. Chế độ phân loại (`MODES` trong `app_gui_ocr.py`, cấu hình thực tế `config.json`)
Hiện tại giao diện sử dụng **3 chế độ chính** (các chế độ cũ như `mode2`, `mode4`, `mode5` vẫn được giữ ở tầng tương thích ngược):
- **`mode1` — Phân loại theo khối lớp THPT**: `1R` = Lớp 10, `2R` = Lớp 11, `PASS` = Lớp 12; sách ngoài khối 10–12 đảo chiều loại bỏ (`REJECT`).
- **`mode3` — Phân loại tùy chỉnh AI (`custom_rules`)**: Hỗ trợ phân loại theo thể loại, NXB/NSX, nội dung, khoảng giá bìa và tra cứu metadata qua `book_lookup.py` (Google Books API + Cục Xuất bản PPDVN `ppdvn.gov.vn` + cache offline `book_metadata_cache.json`). Mặc định định tuyến Cloud sang **`google/gemma-4-26b-a4b-it`** (`DEFAULT_MODE3_OPENROUTER_MODEL`) để trích xuất được nhiều thông tin sách hơn.
- **`mode6` — Chia sách theo định mức lớp/ngăn**: Tự động phân bổ vào 3 ngăn (`1R` -> `10/1`, `2R` -> `10/2`, `PASS` -> `10/3`); khi đủ định mức sẽ chuyển sang `REJECT`, đồng thời luôn kiểm tra lại định mức lớp còn lại ngay cả khi khớp pHash cache (`_refine_mode6_cloud_result`).

### 3.2. Số hóa thư viện & Xuất dữ liệu SLiMS
- **Quản lý nhập kho & ĐKCB (`library_digitization.py`, `slims_exporter.py`)**:
  - Đọc và đối soát hóa đơn PDF với số lượng sách quét thực tế, cấp phát mã Đăng ký cá biệt (ĐKCB) liên tục (ví dụ dữ liệu mẫu trong `slims_exporter.py`: Hóa đơn GTGT số `DEMO0001`, ngày `24/10/2026`, 52 đầu sách / 1.153 bản `GK00001..GK01153`, tổng giá trị `17.403.000 đ`).
  - Quét mã vạch `ISBN-13` / ĐKCB (`cv2.barcode`), trích xuất trang lưu chiểu CIP và metadata SLiMS qua `extract_slims_metadata_with_openrouter` (model cấu hình hiện tại trong `config.json`: `slims_openrouter_model = "google/gemini-3.1-flash-lite"`).
  - Hỗ trợ chế độ Bàn quét thủ thư (không cần băng tải), Mượn/Trả 1 chạm và phân loại kệ DDC cho OPAC.
- **Chuẩn nghiệp vụ & Xuất ấn phẩm (`library_standards.py`, `slims_exporter.py`)**:
  - Hỗ trợ bảng phân loại **BBK rút gọn 19 dãy**, chuẩn mô tả **AACR2 / ISBD**, trao đổi dữ liệu **MARC21 (`.mrk`)**, **LCC**, thống kê Sổ Đăng ký Tổng quát (ĐKTQ).
  - Xuất Excel `.xlsx` (2 sheet `Bien_Muc_SLiMS` & `Danh_Sach_DKCB`), CSV UTF-8-BOM và sinh mã vạch **Code128-B** (ISO/IEC 15417) xuất **PDF A4** in tem nhãn gáy + mã vạch ĐKCB qua PyMuPDF.

---

## 4. Phần cứng & Firmware ESP32-S3

### 4.1. Sơ đồ chân GPIO (`esp32_firmware/hw_pins.h` & `esp32_firmware/esp32_firmware.ino` — Firmware V2.8.0)
| Linh kiện | Chân GPIO | Ghi chú kỹ thuật trong mã nguồn |
| :--- | :---: | :--- |
| **Servo 1 (Ngăn 1 — `1R`)** | `GPIO 11` | PWM LEDC 50Hz, 14-bit (`544–2400 µs`). |
| **Servo 2 (Ngăn 2 — `2R`)** | `GPIO 9` | PWM LEDC 50Hz, 14-bit (`544–2400 µs`). |
| **Còi báo (Buzzer)** | `GPIO 14` | Phát tín hiệu cảnh báo (`Tone 2500Hz`). |
| **Driver động cơ BTS7960** | `GPIO 3` (`LPWM`), `GPIO 8` (`RPWM`) | Điều khiển chiều nghịch/dừng và chiều thuận/chạy tới. |
| **Cảm biến 1 (Trạm 1 Quét sách)** | `GPIO 18` | IR Sensor kích hoạt lượt quét mới. |
| **Cảm biến 2 (Trước Ngăn 1 — `1R`)** | `GPIO 17` | IR Sensor kích hoạt gạt Servo 1 / chuyển tiếp FIFO. |
| **Cảm biến 3 (Trước Ngăn 2 — `2R`)** | `GPIO 16` | IR Sensor kích hoạt gạt Servo 2 / đi thẳng `PASS`. |

### 4.2. Cơ chế điều khiển & Công cụ phần cứng
- **Hàng đợi FIFO bảo toàn thứ tự (`station1Queue -> station2Queue`)**: Mọi sách (`1R`, `2R`, `PASS`) đều qua lần lượt từng trạm để tránh sách đi thẳng cướp lệnh của sách kế tiếp.
- **Chống nhiễu & Bảo vệ**: Lọc xung `25ms`, bắt sườn lên, khóa mù sau gạt (`300ms`) / đi thẳng (`550ms`) / đảo lùi (`2500ms`), cảnh báo kẹt khi cảm biến bị che `> 6500ms`.
- **Lưu Flash NVS (`Preferences`)**: Lưu góc đóng/mở Servo, tốc độ băng tải, cực tính cảm biến, độ trễ `s1DelayMs`/`s2DelayMs`, thời gian đảo lùi `rejectRevMs` để mất điện không mất hiệu chuẩn.
- **Lệnh Serial quan trọng**: `PENDING`, `CANCEL`, `CONV_ON`, `CONV_OFF`, `CONV_PAUSE` (dừng chụp Stop & Go không xóa `aiPendingCount`), `CONV_REV`, `REJECT_REV`, `REJECT_MS:`, `SPEED:`.
- **Cân chỉnh & Thiết kế CAD có sẵn**:
  - `servo_calibrator.py`: Giao diện chỉnh góc 0°–180° theo thời gian thực và ghi trực tiếp vào `config.json` + ESP32 (`SET_LIMITS`).
  - Thư mục CAD đi kèm trong repo: `cad_enclosure_7x9_bts7960`, `cad_lr24f_f450_mount`, `cad_omron_e3z_ls61_mount` (và bản vẽ khung `khung_ban_ve_A4_ngang_TCVN.dxf` / `.svg`).
  - **Thông số vật lý tổng thể băng tải (dài/rộng/cao thực tế) & bảng chi phí linh kiện**: `[CẦN BỔ SUNG]` (chưa có bảng kê chi phí hay kích thước khung hoàn chỉnh trong mã nguồn).

---

## 5. Cấu trúc mã nguồn, Khởi chạy & Đóng gói

### 5.1. Danh mục tệp & thư mục chính
- **Kiến trúc module lõi (`booksort/`)**: `core/` (`io_utils.py`, `config.py`, `circuit_breaker.py`, `telemetry.py`), `hardware/` (`esp32_protocol.py`, `serial_mixin.py`, `camera_mixin.py`), `vision/` (`classification_mixin.py`, `cloud_client.py`), `data/` (`scan_log_mixin.py`), `runtime/` (`process_manager.py`), `ui/` (`theme.py`), `web/` (`telemetry_bp.py`, `export_bp.py`). Tài liệu kiến trúc chi tiết tại `docs/ARCHITECTURE.md`.
- **Ứng dụng Desktop & AI**: `booksort_launcher.py`, `ui_modern.py`, `app_gui_ocr.py`, `gemini_vision.py`, `book_lookup.py`, `book_condition_compare.py`, `camera_utils.py`, `phone_cam_server.py`, `servo_calibrator.py`, `debug_logger.py`.
- **CSDL, Web & Đồng bộ**: `library_db.py`, `dashboard_server.py`, `firebase_sync.py`, `drive_cache_sync.py`, `google_apps_script_drive_upload.gs`, `firestore.rules`, `firebase.json`, `web_templates/` (`index.html`, `public.html`, `judge.html`).
- **Số hóa & Chuẩn thư viện**: `library_digitization.py`, `slims_exporter.py`, `library_standards.py`.
- **Script khởi chạy nhanh (`.bat`)**:
  - `run_app.bat`: Khởi chạy trọn bộ (`booksort_launcher.py`).
  - `run_dashboard.bat`: Chạy Web Server cục bộ (mặc định an toàn `--host 127.0.0.1 --port 8080`, có chú thích dùng `BOOKSORT_ADMIN_PIN` nếu mở rộng LAN).
  - `run_phone_cam.bat`: Khởi chạy `phone_cam_server.py`.
  - `UNDO_RESTORE.bat` / `undo_restore.py`: Hoàn tác từ bản sao lưu.
- **Đóng gói (`build_app.py`, `BookSortAI.spec`)**:
  - Đóng gói PyInstaller chế độ `--onedir --windowed --name BookSortAI` (kèm `--collect-submodules booksort`), tự động tạo shortcut Desktop và kiểm tra `importlib.util` để nhúng đủ `rapidocr_onnxruntime`, `pygrabber`, `comtypes`, `comtypes.stream` khi có mặt trong môi trường.

---

## 6. Cơ sở dữ liệu, Bảo mật & Đồng bộ Cloud

### 6.1. Cơ sở dữ liệu cục bộ (`booksort_library.db`)
- Vận hành ở chế độ **SQLite WAL Schema v6** (`Foreign Keys ON`, `busy_timeout 5s`), cho phép `ui_modern.py` và tiến trình `dashboard_server.py` đọc/ghi đồng thời.
- Gồm **8 bảng** (`schema_migrations`, `books`, `scans`, `inventory`, `loans`, `learned_patterns`, `system_events`, `sync_state`) kèm tìm kiếm toàn văn **FTS5**, đồng bộ incremental theo `mtime/size` và tự động cắt gọn `system_events` về tối đa `1.000` bản ghi mới nhất.
- Trạng thái kiểm tra trực tiếp trên bản sao DB hiện tại: `PRAGMA integrity_check` trả về `ok`, ghi nhận `743` bản ghi `scans` (độ trễ trung bình `2.073,6ms`, p95 `6.425ms`), `2` bản ghi `books` và `41` bản ghi `learned_patterns`.

### 6.2. Bảo mật & Quyền truy cập
- **Tách & bảo vệ khóa bí mật**: `gemini_api_key`, `openrouter_api_key`, `google_books_api_key` được lưu trong `secrets.local.json` (đã loại trừ trong `.gitignore` cùng `config.json`, `*.db`, `scans/`, `backups/`, `dist/`, `build/`), kèm bản sao lưu tại `backups/secrets.local.json.bak`. Hàm `save_app_config(..., allow_clear_secrets=False)` ngăn chặn ghi đè rỗng làm mất key cũ.
- **Bảo vệ Web Admin (`dashboard_server.py`)**: Hỗ trợ khóa truy cập `/admin` bằng biến môi trường `BOOKSORT_ADMIN_PIN` / `admin_pin` (header `X-Admin-Pin` hoặc cookie `booksort_pin`, giới hạn 8 lần nhập sai / 60 giây), bật nén GZip và header `X-Content-Type-Options: nosniff`.
- **Cloud Firestore (`firestore.rules`) & Firebase Hosting (`firebase.json`)**:
  - Chỉ cho phép đọc công khai (read-only) đối với `public_catalog/{docId}` và `library_meta/{docId}`; từ chối toàn bộ quyền đọc/ghi từ client lên `books`, `scans`, `loans`, `learned_patterns`, `system_events`.
  - `firebase_sync.py` che thông tin cá nhân (PII) người mượn trước khi đẩy snapshot lên Firebase Hosting (`ocr-book-15529` và `sachai`).
- **Google Drive nền (`drive_cache_sync.py`)**: Chỉ tải ảnh và nhãn JSON lên Drive qua Apps Script khi băng tải nhàn rỗi (`idle_delay_sec = 10s`), tạm nhường băng thông ngay khi có lượt quét mới.

---

## 7. Kiểm thử, Tình trạng hiện tại & Minh bạch AI

### 7.1. Kết quả kiểm thử tự động mới nhất
- Thư mục `tests/` gồm **19 tệp kiểm thử (208 test)**: `test_algorithm_core.py`, `test_architecture_p0.py`, `test_architecture_p1.py`, `test_architecture_p2.py`, `test_book_lookup.py`, `test_conveyor_eval.py`, `test_ct2006_edition_guard.py`, `test_drive_cache_sync.py`, `test_dual_stream_slims.py`, `test_gemini_vision.py`, `test_library_db_web.py`, `test_library_digitization.py`, `test_library_standards.py`, `test_lookup_slims_optimization.py`, `test_phone_cam.py`, `test_real_world_fixes.py`, `test_security_hardening.py`, `test_slims_exporter.py`, `test_web_ui_mode.py`.
- Kết quả chạy local gần nhất (`python -m unittest discover -s tests -p "test_*.py"`): **208/208 test pass**; các phần phụ thuộc tùy chọn (`matplotlib`, `torch`, `easyocr`) được import lười nên bộ test lõi vẫn chạy được trên máy chưa cài đủ; CI vẫn cài đầy đủ `requirements.txt` để kiểm tra cả phần đồ thị và huấn luyện.

### 7.2. Tình trạng bản đóng gói & Lưu ý vận hành (Prototype)
- Hệ thống hiện ở trạng thái **nguyên mẫu (prototype) hoàn chỉnh phần mềm và firmware**; cần lưu ý 2 điểm đồng bộ thực tế:
  1. Tệp đóng gói `dist/BookSortAI/BookSortAI.exe` đã được đóng gói đồng bộ mới nhất lúc `2026-12-08 13:11:08` (`52.854.365 bytes`), bao gồm toàn bộ package `booksort/`, bảo vệ API key (`allow_clear_secrets=False`) và thuật toán ROI chống chói/ngược sáng.
  2. Mạch ESP32-S3 cần biên dịch và nạp lại `esp32_firmware/esp32_firmware.ino` (cùng `hw_pins.h`) qua Arduino IDE để nhận lệnh `CONV_PAUSE` trực tiếp (dù phần mềm đã có cơ chế gửi bù `PENDING` để tương thích ngược).
- **Giới hạn các phép đo tham khảo cũ**: Trong `TOM_TAT_DU_AN.md` có ghi nhận các phép đo EasyOCR fine-tuned trước đây (ví dụ 98/100 ảnh SGK Hành trang số, 77/88 ảnh OpenLibrary, 49/64 ảnh chụp `firebase_hosting/scans/` đọc được >= 4 ký tự, 15/34 ảnh Văn học VN Google Books). Các phép đo này thuộc đợt đánh giá trước trên tập ảnh tĩnh/chụp rời, không đại diện cho độ chính xác phân loại toàn trình trên băng tải thật ở mọi điều kiện ánh sáng và góc nghiêng.
- **Đánh giá hiệu năng trên băng tải thật với bản sửa mới nhất**: `[CẦN BỔ SUNG]` (chưa có log benchmark mới sau các bản sửa ROI, Gemma 4 và `CONV_PAUSE`).

### 7.3. Minh bạch sử dụng AI
- **Trong sản phẩm**: Sử dụng EasyOCR (CRAFT + CRNN), RapidOCR (`rapidocr_onnxruntime`), ORB + RANSAC (`VisualCoverBank`), TF-IDF ML, tùy chọn Ollama Local LLM, và Cloud Vision API thông qua OpenRouter (`typesafe/jev-1.14` (chính) / `google/gemini-decision-1` (baseline/fallback), `google/gemma-4-26b-a4b-it`, `google/gemini-3.1-flash-lite`) hoặc Google Gemini API.
- **Trong quá trình phát triển**: Sử dụng trợ lý AI hỗ trợ lập trình, rà soát lỗi, viết kiểm thử tự động (`unittest`) và tổng hợp tài liệu kỹ thuật.
