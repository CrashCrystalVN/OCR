> **[LƯU TRỮ]** Tài liệu này là bản tóm tắt lịch sử, số liệu có thể đã lỗi thời. Xem [README.md](../../README.md) để có thông tin hiện hành.

# TÓM TẮT DỰ ÁN: HỆ THỐNG PHÂN LOẠI SÁCH TỰ ĐỘNG (BookSortAI)

## 1. Kiến trúc tổng thể & Thành phần chính
- **Giao diện & Điều phối chính**: `ui_modern.py` (CustomTkinter, hàng đợi FIFO theo cảm biến, quản lý camera, 6 chế độ phân loại, đồng bộ web).
- **Lõi xử lý thị giác & phân loại cục bộ**: `app_gui_ocr.py` (EasyOCR GPU/CPU, `VisualCoverBank` dùng ORB+RANSAC, `LearnStore`, bộ phân loại TF-IDF, `fast_rule_2servo`, Ollama Local LLM).
- **Nhận diện Cloud Vision**: `gemini_vision.py` (Google Gemini API & OpenRouter API, tự động dự phòng chéo giữa 2 provider, tối ưu JSON đầu ra).
- **Phần cứng băng tải (ESP32-S3)**: `esp32_firmware/esp32_firmware.ino` (2 servo gạt `GPIO 11/9`, còi `GPIO 14`, driver động cơ BTS7960 `GPIO 3/8`, 3 cảm biến `GPIO 18/17/16`, lọc nhiễu 25ms, cấu hình độ trễ `s1DelayMs`/`s2DelayMs` lưu NVS).
- **Web Dashboard & Thư viện**: `dashboard_server.py`, `library_db.py` (SQLite WAL), `firebase_sync.py`, `web_templates/index.html`, `web_templates/judge.html`.
- **Đóng gói**: `build_app.py` -> `dist/BookSortAI/BookSortAI.exe`.

---

## 2. Sáu chế độ phân loại (`MODES` trong `app_gui_ocr.py`)
- **Mode 1**: Phân loại theo khối lớp THPT (`1R` = Lớp 10, `2R` = Lớp 11, `PASS` = Lớp 12, ngoài 10–12 đi lùi `REJECT`).
- **Mode 2**: Phân loại theo khối môn học (`1R` = Tự nhiên, `2R` = Xã hội, `PASS` = Khác & Truyện).
- **Mode 3**: Phân loại tùy chỉnh theo luật người dùng (`custom_rules`, hỗ trợ tra cứu giá bìa và `book_lookup.py` qua Google Books / PPDVN).
- **Mode 4**: Quản lý kho & định mức (`InventoryManager` + SQLite).
- **Mode 5**: Phân loại theo môn học (`subject_rules`, 13 môn).
- **Mode 6**: Tự động phân chia sách vào 3 lớp / 3 ngăn theo định mức (`1R -> 10/1`, `2R -> 10/2`, `PASS -> 10/3`, đủ định mức đi lùi `REJECT`).

---

## 3. Luồng nhận diện AI (`_process_book` & `_classify` trong `ui_modern.py`)
1. **Tầng 0 — Visual pHash Session Cache**: Khớp nhanh `< 10 ms` cho sách lặp lại trong phiên (riêng Mode 6 luôn kiểm tra lại định mức lớp còn lại qua `_refine_mode6_cloud_result()`).
2. **Chế độ `Hybrid` (khuyến nghị)**:
   - **Tầng 1 (Cục bộ `0đ`)**: `VisualCoverBank` + **EasyOCR** (nạp weight fine-tuned `training_easyocr/latin_g2_finetuned.pth`) + `fast_rule_2servo` / `LearnStore` / TF-IDF ML.
   - **Tầng 2 (Cloud Rescue)**: Tự động gọi Cloud Vision khi EasyOCR đọc rỗng, chữ không có nghĩa, hoặc độ tin cậy `< 0.45`.
3. **Chế độ `Cloud Vision` (`gemini` / `openrouter`)**: Gọi trực tiếp `google/gemma-4-26b-a4b-it` (mặc định trong `config.json`) hoặc `qwen/qwen3.8-flash`, có Circuit Breaker tự chuyển về EasyOCR cục bộ khi mất mạng/lỗi liên tiếp.
4. **Chế độ `Fast` (100% Offline)**: Chỉ chạy cục bộ trên máy.

---

## 4. Kết quả kiểm thử đã chạy (theo dữ liệu đo thực tế)
- **Kiểm thử phần mềm**: `python -m unittest discover -s tests -v` -> **`152/152` tests pass**.
- **So sánh Cloud Vision qua OpenRouter** (trên 6 ảnh chụp thật từ `firebase_hosting/scans/`):
  - `google/gemma-4-26b-a4b-it`: `6/6` thành công, độ trễ TB `1473 ms`, ít ảo giác khi ảnh thiếu chữ.
  - `qwen/qwen3.8-flash`: `6/6` thành công, độ trễ TB `1779 ms`, đọc tốt nhất ở ảnh mờ/cắt mép.
  - `deepseek/deepseek-v4.1-flash`: `6/6` thành công, độ trễ TB `1053 ms`, nhưng dễ ảo giác khi ảnh thiếu tiêu đề.
- **Fine-tune & Đánh giá EasyOCR cục bộ** (`NVIDIA GeForce GTX 1650 Max-Q 4GB VRAM`, `training_easyocr/latin_g2_finetuned.pth`):
  - **Hành trang số** (100 SGK Việt Nam CT 2018 không lặp, stream RAM): **`98.0%` (`98/100`)** đọc đúng tên sách.
  - **OpenLibrary** (88 cuốn 4 nhóm có nhãn Gemma 4): **`87.5%` (`77/88`)**.
  - **Ảnh chụp thật băng tải** (`firebase_hosting/scans/`, 64 ảnh): **`76.6%` (`49/64`)** đọc được chữ có nghĩa (`>= 4` ký tự).
  - **HuggingFace `rabiul43/Book_Covers`** (200 cuốn stream RAM): **`97.5%` (`195/200`)** đọc được chữ có nghĩa (`>= 4` ký tự).
  - **Giới hạn phép đo**: Bộ 100 SGK từ Hành trang số là ảnh bìa chuẩn chính diện; trên băng tải thật có góc nghiêng, lóa đèn hoặc che khuất cần kết hợp chế độ `Hybrid` với Cloud Vision. Ảnh Văn học VN trên Google Books (`zoom=0`) có nhiều font nghệ thuật nên EasyOCR đơn lẻ đạt `44.1%` (`15/34`).

---

## 5. Minh bạch sử dụng AI
- **Trong sản phẩm**: Sử dụng EasyOCR (CRAFT + CRNN), TF-IDF ML, ORB+RANSAC, tùy chọn Ollama Local LLM (`qwen2.5:0.5b`), và Cloud Vision API (Google Gemini / OpenRouter).
- **Trong phát triển**: Sử dụng trợ lý AI hỗ trợ lập trình, kiểm thử, tinh chỉnh mô hình và tổng hợp tài liệu.
