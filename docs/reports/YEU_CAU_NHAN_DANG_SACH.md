# ĐẶC TẢ YÊU CẦU PHẦN NHẬN DẠNG SÁCH — BookSortAI

## 1. Mục tiêu & Phạm vi
- **Mục tiêu**: Nhận dạng tên sách, môn học, khối lớp (hoặc giá bìa / thể loại) từ ảnh chụp bìa sách trên băng tải theo thời gian thực, trả về quyết định phân loại cho phần cứng ESP32-S3 (`1R`, `2R`, `PASS`, `REJECT`).
- **Ưu tiên vận hành**: Xử lý **cục bộ (Local AI)** làm tầng chính để đạt độ trễ thấp và chi phí `0đ`, tự động kết hợp **Cloud Vision** (chế độ `Hybrid`) khi ảnh bị lóa đèn, mờ, nghiêng hoặc thiếu chữ.

---

## 2. Yêu cầu Phi chức năng (Hiệu năng & Phần cứng)
- **Môi trường chạy**:
  - Hỗ trợ **GPU CUDA** (đã kiểm thử trên `NVIDIA GeForce GTX 1650 Max-Q 4GB VRAM`) và **CPU-only** (bắt buộc truyền `quantize=False` khi khởi tạo `easyocr.Reader` để nạp được `latin_g2_finetuned.pth` mà không lỗi `KeyError`).
- **Ngân sách thời gian (Latency Budget)**:
  - **Tầng 0 (pHash Session Cache)**: `< 10 ms`.
  - **Tầng 1 (Local OCR `single_pass_only=True` / đúng `preferred_ocr_angle`)**: mục tiêu `< 0.5s/ảnh` (đo thực tế trên 64 ảnh `scans/` với GPU CUDA đạt ~`0.54s/ảnh`).
  - **Tầng 1 đa góc (`ocr_book_crop`)**: tối đa `max_sec = 2.4s` (thử xoay `0° / 90° / 180° / 270°` khi lượt đầu chưa đọc được chữ có nghĩa).
  - **Tầng 2 (Cloud Vision qua OpenRouter)**: độ trễ trung bình đo được `~1.05s – 1.78s/ảnh` tùy model (`gemma-4-26b-a4b-it`: `1473 ms`, `qwen3.8-flash`: `1779 ms`).

---

## 3. Kiến trúc Luồng Nhận dạng 3 Tầng (`_process_book` & `_classify` trong `ui_modern.py`)

### 3.1. Tầng 0 — Visual pHash Session Cache
- Khớp nhanh `< 10 ms` cho các cuốn sách lặp lại trong cùng phiên làm việc.
- **Ngoại lệ Mode 6**: Luôn kiểm tra lại định mức lớp còn lại qua `_refine_mode6_cloud_result()` trước khi xuất lệnh gạt.

### 3.2. Tầng 1 — Nhận dạng Cục bộ (`0đ`, `app_gui_ocr.py`)
1. **Cắt vùng bìa sách & Tiền xử lý**:
   - `VisualCoverBank.extract_tight_book_crop` tách gọn vùng bìa sách khỏi nền băng tải.
   - `_CLAHE_ENHANCE` (`cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))`) tăng tương phản cục bộ khi ảnh tối/chói.
   - Cơ chế `used_full_fallback`: tự động thử lại toàn khung hình nếu ảnh crop bị cắt sát mép chữ.
2. **Khớp đặc trưng hình ảnh (`VisualCoverBank`)**:
   - Dùng **ORB + RANSAC** đối chiếu trực tiếp với các mẫu bìa đã nạp/học, giúp nhận diện được SGK chuẩn ngay cả khi chữ bị lóa đèn hoặc mờ.
3. **OCR cục bộ (`EasyOCR` fine-tuned)**:
   - Nạp weight `training_easyocr/latin_g2_finetuned.pth` (đã fine-tune cho tiếng Việt & SGK Việt Nam).
   - Tham số tối ưu: `batch_size=8`, `mag_ratio=1.0`, `canvas_size=768`, `preferred_ocr_angle` (ghi nhớ góc đặt sách theo phiên).
   - Hậu xử lý: `_sort_ocr_reading_order` (lọc từ nhiễu dưới `OCR_MIN_WORD_CONF`), `fix_ocr_typos` sửa lỗi chính tả dấu tiếng Việt.
4. **Phân loại cục bộ**:
   - Kết hợp `fast_rule_2servo` (luật từ khóa nhanh), `LearnStore` (sách đã học), và bộ phân loại **TF-IDF ML** (tùy chọn bổ sung **Ollama Local LLM**).

### 3.3. Tầng 2 — Cloud Vision Rescue (`gemini_vision.py`)
- **Điều kiện kích hoạt (chế độ `Hybrid`)**: EasyOCR đọc rỗng, chữ không có nghĩa (`< 3` ký tự chữ cái và không khớp luật), hoặc độ tin cậy `< 0.45`.
- **Model & Dự phòng**: Hỗ trợ Google Gemini API và OpenRouter (`google/gemma-4-26b-a4b-it` mặc định trong `config.json`, `qwen/qwen3.8-flash`), tự động dự phòng chéo giữa 2 provider.
- **Circuit Breaker**: Tự động chuyển về Local OCR nếu mất mạng hoặc API lỗi liên tiếp.

---

## 4. Yêu cầu Đầu ra theo 6 Chế độ Phân loại (`MODES` trong `app_gui_ocr.py`)
Mỗi lần nhận dạng phải trả về đúng nhãn điều khiển (`1R`, `2R`, `PASS`, `REJECT`) kèm tên sách/môn/lớp:
- **Mode 1 (Khối lớp THPT)**: `1R` = Lớp 10, `2R` = Lớp 11, `PASS` = Lớp 12, ngoài 10–12 = `REJECT` (đi lùi).
- **Mode 2 (Khối môn học)**: `1R` = Tự nhiên, `2R` = Xã hội, `PASS` = Khác & Truyện.
- **Mode 3 (Tùy chỉnh)**: Theo luật người dùng (`custom_rules`), hỗ trợ tra cứu giá bìa và thông tin qua `book_lookup.py` (Google Books / PPDVN).
- **Mode 4 (Kho & Định mức)**: Theo `InventoryManager` + SQLite.
- **Mode 5 (Theo môn học)**: Phân loại 13 môn (`subject_rules`).
- **Mode 6 (Chia 3 ngăn theo định mức)**: `1R -> 10/1`, `2R -> 10/2`, `PASS -> 10/3`, đủ định mức -> `REJECT`.

---

## 5. Ngưỡng Đánh giá & Giới hạn đã Kiểm chứng
- **Ảnh bìa SGK chuẩn (Hành trang số, 100 cuốn)**: EasyOCR fine-tuned đạt **`98.0%` (`98/100`)**.
- **Ảnh chụp thật băng tải (`firebase_hosting/scans/`, 64 ảnh)**:
  - EasyOCR 1 góc (`0°`): **`76.6%` (`49/64`)** (`~0.54s/ảnh` trên GPU).
  - EasyOCR đa góc (`ocr_book_crop`): **`68.8%` (`44/64`)** (`1.15s/ảnh`) do lọc từ tin cậy thấp.
  - PaddleOCR (`PP-OCRv6_medium`, CPU `enable_mkldnn=False`): **`85.9%` (`55/64`)** nhưng mất `14.64s/ảnh` (không đạt tốc độ băng tải nếu chưa có GPU Paddle).
- **Giới hạn phép đo**: Các phép đo trên `scans/` và `Book_Covers` chỉ đo khả năng đọc được chữ có nghĩa (`>= 4` ký tự), không phải độ chính xác phân loại có nhãn đúng.

---

## 6. Minh bạch sử dụng AI
- **Trong sản phẩm**: EasyOCR (CRAFT + CRNN), ORB+RANSAC, TF-IDF ML, tùy chọn Ollama Local LLM, và Cloud Vision API (Google Gemini / OpenRouter).
- **Trong phát triển**: Sử dụng trợ lý AI hỗ trợ lập trình, kiểm thử, tinh chỉnh mô hình và tổng hợp tài liệu.
