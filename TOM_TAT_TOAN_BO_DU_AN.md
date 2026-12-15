# TÓM TẮT TOÀN BỘ DỰ ÁN BOOKSORT AI

> **Hệ thống Băng tải Phân loại Sách AI, Số hóa Biên mục SLiMS & Quản lý Mượn – Trả Thư viện Thông minh**
> Thư mục gốc: `C:\Users\huy83\Downloads\OCR`

---

## 1. Tổng quan kiến trúc hệ thống

BookSort AI kết hợp **phần cứng băng tải ESP32-S3 + RFID MFRC522**, **nhận diện thị giác/OCR phân tầng (Local + Cloud AI)**, **số hóa biên mục chuẩn thư viện Việt Nam / SLiMS**, và **Web Dashboard + App Desktop** dùng chung cơ sở dữ liệu **SQLite WAL**.

### Luồng xử lý chính
1. **Điểm khởi chạy (`booksort_launcher.py`)**: Thiết lập `BOOKSORT_DATA_DIR`, bật `faulthandler` ghi `booksort_crash.log`, khởi tạo SQLite WAL (`library_db.py`), mở Phone Cam Server nội bộ (`phone_cam_server.py`) và giao diện Desktop (`ui_modern.py`). Web local cổng `8080` chỉ bật theo yêu cầu trong app (hoặc khi đặt `BOOKSORT_AUTO_START_WEB=1`).
2. **Thu nhận ảnh & cảm biến (`booksort/hardware/`, `esp32_firmware/`)**:
   - ESP32-S3 đọc 3 cảm biến (đầu vào, vị trí quét camera, đầu ra) và đầu đọc thẻ **RFID MFRC522**, điều khiển động cơ băng tải (BTS7960) và 2 servo gạt ngăn (`1R`, `2R`, `PASS`, `REJECT`).
   - Camera (`camera_utils.py`, `phone_cam_server.py`) chụp vùng ROI bìa sách hoặc trang CIP khi sách đi qua điểm quét.
3. **Nhận diện & Phân loại 3 chế độ (`app_gui_ocr.py`, `booksort/vision/`, `gemini_vision.py`)**:
   - **Tầng cục bộ (Offline / 0 đồng)**: Tự học từ lịch sử (`learned_books.json`), RapidOCR / EasyOCR fine-tune, MobileNetV3 cover matcher (`seed_covers/`), Fast-Rule từ khóa (`core`).
   - **Tầng Cloud AI & Tra cứu (`gemini_vision.py`, `book_lookup.py`)**: Chỉ gọi khi ca khó hoặc cần làm giàu hồ sơ biên mục; tra cứu ISBN / PPDVN / Google Books / OpenLibrary / Tiki và web search; không dùng danh mục điền giả.
   - **3 Chế độ phân loại**:
     - `Mode 1`: Khối lớp (`Lớp 10`, `Lớp 11`, `Lớp 12`, `Khác`).
     - `Mode 2`: Nhóm môn (`Tự nhiên`, `Xã hội`, `Khác`).
     - `Mode 3`: Quy tắc tự nhiên tùy biến (tác giả, giá tiền, NXB, thể loại, đi lùi `REJECT` với vật lạ).
4. **Số hóa thư viện & Xuất SLiMS (`library_digitization.py`, `library_standards.py`, `slims_exporter.py`)**:
   - Phân tích trang CIP/ISBN-13, tra cứu & đối soát theo hóa đơn/chứng từ thực tế do người dùng nạp qua `InvoiceBatchManager` (khởi tạo rỗng, không tự nạp hóa đơn mẫu).
   - Chuẩn hóa **DDC**, **19 Dãy BBK**, **LCC**, **Cutter**, **37 trường biên mục SLiMS** & **MARC21**, cấp dải mã **ĐKCB**, xuất CSV/XLSX và PDF nhãn gáy mã vạch **Code128B**.
5. **Mượn – Trả Sách với Thẻ Học Sinh RFID & Đối chứng ảnh CV (`library_db.py`, `book_condition_compare.py`, `dashboard_server.py`)**:
   - **Chỉ dùng thẻ RFID cho học sinh**: Lần đầu chạm thẻ mới hiển thị form đăng ký 1 lần ngay tại quầy Web (hoặc tự lưu khi tạo phiếu mượn); từ lần sau chạm thẻ sẽ hiện ngay hồ sơ học sinh, số sách đang mượn, đếm ngược ngày đến hạn / quá hạn và thanh **Cho mượn nhanh** chỉ cần chọn sách.
   - **Đối chứng hư hại bìa sách bằng CV (`book_condition_compare.py`)**: Chụp/lưu ảnh bìa lúc cho mượn làm mốc và so sánh trực tiếp với ảnh lúc trả (kèm cảnh báo mờ/đọng sương và khoanh vùng hư hại).

---

## 2. Danh mục file theo phân hệ (kèm đường dẫn đầy đủ)

### A. Khởi chạy, Giao diện Desktop & Đóng gói
| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| Launcher hợp nhất | `C:\Users\huy83\Downloads\OCR\booksort_launcher.py` | Khởi chạy app Desktop, thiết lập môi trường & `faulthandler` |
| Giao diện Desktop chính | `C:\Users\huy83\Downloads\OCR\ui_modern.py` | Giao diện CustomTkinter điều khiển băng tải, camera, SLiMS, RFID |
| Engine OCR & Phân loại lõi | `C:\Users\huy83\Downloads\OCR\app_gui_ocr.py` | Quản lý mô hình OCR, pipeline nhận diện, cấu hình chế độ |
| Cấu hình & Giao diện phụ | `C:\Users\huy83\Downloads\OCR\booksort\core\config.py` | Đọc/lưu cấu hình chế độ, ngăn, quy tắc |
| Theme UI Desktop | `C:\Users\huy83\Downloads\OCR\booksort\ui\theme.py` | Bảng màu và kiểu dáng giao diện Desktop |
| Phục hồi thao tác | `C:\Users\huy83\Downloads\OCR\undo_restore.py` | Hoàn tác/khôi phục thao tác |
| Ghi log lỗi | `C:\Users\huy83\Downloads\OCR\debug_logger.py` | Ghi nhận lỗi và nhật ký sự kiện ra `debug_errors.log` |
| Đóng gói `.exe` | `C:\Users\huy83\Downloads\OCR\build_app.py` | Đóng gói `dist\BookSortAI\BookSortAI.exe` bằng PyInstaller |
| Tạo icon app | `C:\Users\huy83\Downloads\OCR\generate_app_icon.py` | Sinh `booksort_app.ico` |

### B. Phần cứng ESP32-S3, RFID MFRC522 & Camera
| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| Firmware ESP32-S3 | `C:\Users\huy83\Downloads\OCR\esp32_firmware\esp32_firmware.ino` | Điều khiển băng tải BTS7960, 2 servo, 3 cảm biến, RFID MFRC522 |
| Khai báo chân phần cứng | `C:\Users\huy83\Downloads\OCR\esp32_firmware\hw_pins.h` | Ánh xạ chân GPIO ESP32-S3 cho servo, động cơ, cảm biến, SPI RFID |
| Giao thức Serial ESP32 | `C:\Users\huy83\Downloads\OCR\booksort\hardware\esp32_protocol.py` | Phân tích gói tin `STATUS`, `SCAN`, `RFID_SCAN`, lệnh điều khiển |
| Mixin Serial | `C:\Users\huy83\Downloads\OCR\booksort\hardware\serial_mixin.py` | Kết nối cổng COM, đọc/ghi an toàn Win32, xử lý tín hiệu RFID |
| Mixin Camera | `C:\Users\huy83\Downloads\OCR\booksort\hardware\camera_mixin.py` | Vòng lặp khung hình camera, trigger chụp khi sách tới điểm quét |
| Tiện ích Camera | `C:\Users\huy83\Downloads\OCR\camera_utils.py` | Mở nguồn webcam/DroidCam/URL, chọn backend |
| Phone Cam Server | `C:\Users\huy83\Downloads\OCR\phone_cam_server.py` | Nhận luồng camera từ điện thoại qua mạng nội bộ |
| Hiệu chỉnh Servo | `C:\Users\huy83\Downloads\OCR\servo_calibrator.py` | Công cụ cân chỉnh góc gạt servo 1 và servo 2 |

### C. AI Nhận diện, Phân tầng & Tra cứu Sách
| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| Pipeline phân loại | `C:\Users\huy83\Downloads\OCR\booksort\vision\classification_mixin.py` | Điều phối phân loại T0/T1/T2, Mode 1/2/3, đọc gáy/bìa |
| Cloud Vision Client | `C:\Users\huy83\Downloads\OCR\booksort\vision\cloud_client.py` | Giao tiếp API AI Vision từ pipeline |
| Gemini / OpenRouter Vision | `C:\Users\huy83\Downloads\OCR\gemini_vision.py` | Prompt nhận diện bìa, phân biệt CT2006/CT2018, đọc trang CIP |
| Tra cứu thư mục sách | `C:\Users\huy83\Downloads\OCR\book_lookup.py` | Tra cứu ISBN, PPDVN, Google Books, OpenLibrary, Tiki, web search |
| Circuit Breaker | `C:\Users\huy83\Downloads\OCR\booksort\core\circuit_breaker.py` | Ngắt mạch bảo vệ khi API ngoài lỗi/quá tải |
| Định vị kệ sách | `C:\Users\huy83\Downloads\OCR\booksort\core\shelf_locator.py` | Ánh xạ sách sang vị trí kệ/ngăn |
| Telemetry AI | `C:\Users\huy83\Downloads\OCR\booksort\core\telemetry.py` | Thống kê độ trễ và tầng AI xử lý (`t0_ms`, `t1_ms`, `t2_ms`) |
| I/O tiện ích | `C:\Users\huy83\Downloads\OCR\booksort\core\io_utils.py` | Đọc/ghi JSON nguyên tử |

### D. Cơ sở dữ liệu, Số hóa SLiMS & Đối chứng Hư hại
| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| SQLite WAL Database | `C:\Users\huy83\Downloads\OCR\library_db.py` | Bảng `books`, `scans`, `inventory`, `loans`, `rfid_tags`, `learned_patterns`, `system_events`, dashboard mượn trả |
| Số hóa & Đối soát SLiMS | `C:\Users\huy83\Downloads\OCR\library_digitization.py` | `InvoiceBatchManager`, phân tích CIP, cấp ĐKCB, sinh PDF nhãn gáy |
| Chuẩn thư viện Việt Nam | `C:\Users\huy83\Downloads\OCR\library_standards.py` | Quy tắc DDC, 19 Dãy BBK, LCC, mã hóa Cutter Việt Nam |
| Xuất SLiMS & MARC21 | `C:\Users\huy83\Downloads\OCR\slims_exporter.py` | Xuất 37 trường SLiMS (CSV/XLSX), ĐKCB, đối chiếu hóa đơn đã nạp |
| Worker nền SLiMS | `C:\Users\huy83\Downloads\OCR\booksort\vision\slims_bg_worker.py` | Biên mục SLiMS bất đồng bộ không chặn giao diện |
| Đối chứng hư hại CV | `C:\Users\huy83\Downloads\OCR\book_condition_compare.py` | So sánh ảnh bìa lúc mượn vs lúc trả, phát hiện mờ/sương, khoanh vùng lỗi |
| Mixin Scan Log | `C:\Users\huy83\Downloads\OCR\booksort\data\scan_log_mixin.py` | Ghi nhận lượt quét và kích hoạt mở Web khi người dùng yêu cầu |
| Đồng bộ Drive Cache | `C:\Users\huy83\Downloads\OCR\drive_cache_sync.py` | Đồng bộ cache/ảnh quét với Google Drive |

### E. Web Server, Giao diện Web & Firebase
| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| Web Server Flask | `C:\Users\huy83\Downloads\OCR\dashboard_server.py` | REST API (`/api/books`, `/api/scans`, `/api/loans`, `/api/loans/dashboard`, `/api/rfid/*`, `/api/digitize/*`, `/api/health`) |
| Blueprint Xuất file | `C:\Users\huy83\Downloads\OCR\booksort\web\export_bp.py` | Export CSV/XLSX sách, lượt quét, kiểm kê, mượn–trả, SLiMS |
| Blueprint Telemetry | `C:\Users\huy83\Downloads\OCR\booksort\web\telemetry_bp.py` | API chỉ số vận hành & benchmark thực nghiệm |
| Quản lý tiến trình Web | `C:\Users\huy83\Downloads\OCR\booksort\runtime\process_manager.py` | Chạy Web Server trong tiến trình con riêng biệt |
| Web Admin (Refined) | `C:\Users\huy83\Downloads\OCR\web_templates\index.html` | Giao diện Quản trị, Kiểm kê, Quầy RFID & Dashboard Mượn–Trả Học sinh |
| Web Admin (Classic) | `C:\Users\huy83\Downloads\OCR\web_templates\index_classic.html` | Bản Classic đồng bộ đầy đủ tính năng Mượn–Trả & RFID |
| Cổng bạn đọc Public | `C:\Users\huy83\Downloads\OCR\web_templates\public.html` | Cổng OPAC tra cứu sách công khai cho học sinh/bạn đọc |
| Màn hình Giám khảo | `C:\Users\huy83\Downloads\OCR\web_templates\judge.html` | Giao diện trình chiếu chỉ đọc cho Ban Giám Khảo |
| Đồng bộ Firebase | `C:\Users\huy83\Downloads\OCR\firebase_sync.py` | Đẩy dữ liệu công khai & trạng thái lên Firebase Hosting/Firestore |
| Web Public (Firebase) | `C:\Users\huy83\Downloads\OCR\firebase_hosting\index.html` | Giao diện triển khai trên Firebase Hosting |
| Web Judge (Firebase) | `C:\Users\huy83\Downloads\OCR\firebase_hosting_judge\index.html` | Bản giám khảo triển khai trên Firebase |

### F. Kiểm thử, Benchmark & Tài liệu kỹ thuật / Cơ khí
- **Kiểm thử tự động (`tests/`)**:
  - `C:\Users\huy83\Downloads\OCR\tests\test_architecture_p0.py`, `test_architecture_p1.py`, `test_architecture_p2.py`
  - `C:\Users\huy83\Downloads\OCR\tests\test_library_db_web.py`
  - `C:\Users\huy83\Downloads\OCR\tests\test_library_digitization.py`, `test_library_standards.py`, `test_slims_exporter.py`, `test_dual_stream_slims.py`, `test_ct2006_edition_guard.py`
  - `C:\Users\huy83\Downloads\OCR\tests\test_book_lookup.py`, `test_gemini_vision.py`, `test_real_world_fixes.py`
  - `C:\Users\huy83\Downloads\OCR\tests\test_phone_cam.py`, `test_drive_cache_sync.py`, `test_conveyor_eval.py`, `test_web_ui_mode.py`
- **Benchmark & Thực nghiệm**:
  - `C:\Users\huy83\Downloads\OCR\benchmark_diverse_150.py` / `benchmark_diverse_150_results.csv`
  - `C:\Users\huy83\Downloads\OCR\benchmark_slims_scaling.py` / `benchmark_scaling_50.csv`, `benchmark_scaling_100.csv`, `benchmark_scaling_150.csv`
  - `C:\Users\huy83\Downloads\OCR\benchmark_slims_20_random.py`, `benchmark_slims_full_20.py`, `benchmark_slims_vn_20.py`
  - `C:\Users\huy83\Downloads\OCR\evaluate_conveyor_experiment.py`
  - `C:\Users\huy83\Downloads\OCR\So_Lieu_Test_BookSortAI_Gon.xlsx`, `So_Lieu_Test_BookSortAI.xlsx`
- **Huấn luyện OCR & Cover CNN**: `C:\Users\huy83\Downloads\OCR\training_easyocr\` (các script distill & train `train_5h_master.py`, `distill_gemma4_easyocr.py`, `train_cover_cnn.py`, v.v.)
- **Thiết kế 3D CAD & Mô phỏng**:
  - `C:\Users\huy83\Downloads\OCR\cad_book_diverter_td8120\`
  - `C:\Users\huy83\Downloads\OCR\cad_enclosure_7x9_bts7960\`
  - `C:\Users\huy83\Downloads\OCR\cad_enclosure_v3_closed_rfid\`
  - `C:\Users\huy83\Downloads\OCR\cad_enclosure_v4_angled_rfid\`
  - `C:\Users\huy83\Downloads\OCR\cad_lr24f_f450_mount\`
  - `C:\Users\huy83\Downloads\OCR\cad_omron_e3z_ls61_mount\`
  - `C:\Users\huy83\Downloads\OCR\diagrams\mo_phong_3d_he_thong.html`, `generate_3d_simulation.py`, `generate_diagrams.py`
- **Tài liệu & Báo cáo**: `C:\Users\huy83\Downloads\OCR\docs\ARCHITECTURE.md`, `README.md`, `NHAT_KY_NGHIEN_CUU_KHUNG.md`, `BAO_CAO_KET_QUA_DU_AN_HOAN_CHINH.docx`, `PHU_LUC_4_BAO_CAO_TOM_TAT_HOAN_CHINH.docx`
