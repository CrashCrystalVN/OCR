> **[LƯU TRỮ]** Tài liệu này là bản tóm tắt lịch sử, số liệu có thể đã lỗi thời. Xem [README.md](../../README.md) để có thông tin hiện hành.

# TÓM TẮT DỰ ÁN & VẤN ĐỀ HIỆN TẠI — BookSortAI

## 1. Tổng quan dự án
- **Giao diện & điều phối (`ui_modern.py`)**: CustomTkinter, hàng đợi FIFO theo cảm biến, quản lý camera, 6 chế độ phân loại, đồng bộ web.
- **Lõi OCR cục bộ & phân loại (`app_gui_ocr.py`)**: EasyOCR (`latin_g2_finetuned.pth`), `VisualCoverBank` (ORB+RANSAC), `LearnStore`, TF-IDF ML, `fast_rule_2servo`, tùy chọn Ollama Local LLM.
- **Cloud Vision (`gemini_vision.py`)**: Google Gemini API & OpenRouter API (`google/gemma-4-26b-a4b-it`, `qwen/qwen3.8-flash`), dự phòng chéo & Circuit Breaker.
- **Phần cứng (`esp32_firmware/esp32_firmware.ino`)**: ESP32-S3 điều khiển 2 servo gạt (`GPIO 11/9`), còi (`GPIO 14`), driver động cơ BTS7960 (`GPIO 3/8`), 3 cảm biến (`GPIO 18/17/16`).
- **Web Dashboard & CSDL**: `dashboard_server.py`, `library_db.py` (SQLite WAL), `firebase_sync.py`.
- **Kiểm thử phần mềm**: `python -m unittest discover -s tests -v` -> **`152/152` tests pass**.

---

## 2. Kết quả đo thực tế & Vấn đề hiện tại

### 2.1. Hiệu năng OCR cục bộ trên ảnh chụp thật (`firebase_hosting/scans/`, 64 ảnh)
- **EasyOCR (`latin_g2_finetuned.pth`, GPU CUDA GTX 1650, `quantize=False`)**:
  - Gọi trực tiếp `reader.readtext` (1 góc `0°`): **`49/64` (`76.6%`)** đọc được chữ `>= 4` ký tự trong `34.38s` (~`0.54s/ảnh`, đã gồm thời gian nạp model).
  - Qua pipeline `extract_tight_book_crop` + `ocr_book_crop` (đa góc): **`44/64` (`68.8%`)** trong `73.66s` (`1.15s/ảnh`). Nguyên nhân thấp hơn: `ocr_book_crop` lọc bỏ các từ có độ tin cậy thấp (`OCR_MIN_WORD_CONF`) để tránh rác, và `extract_tight_book_crop` có thể cắt sát mép trên ảnh đã crop sẵn.
- **PaddleOCR (`PP-OCRv6_medium`, CPU `enable_mkldnn=False`)**:
  - Đọc được chữ `>= 4` ký tự: **`55/64` (`85.9%`)** — cao hơn EasyOCR nhưng mất `936.92s` (**`14.64s/ảnh`**) do chạy CPU và phải tắt `mkldnn` vì lỗi tương thích `paddlepaddle-3.3.1` trên Windows. Không kịp tốc độ băng tải nếu chưa có `paddlepaddle-gpu` hoặc ONNX Runtime GPU.
- **Đánh giá dữ liệu lớn (`training_easyocr/eval_large_scale.py`, 452 ảnh, `212s`)**:
  - Hành trang số (100 SGK VN): **`98/100` (`98.0%`)**
  - OpenLibrary (4 nhóm): **`75/88` (`85.2%`)**
  - Ảnh băng tải thật (`scans/`): **`50/64` (`78.1%`)**
  - HuggingFace `Book_Covers`: **`195/200` (`97.5%`)**
  - Tổng cộng: **`418/452` (`92.5%`)**.

### 2.2. Vấn đề cốt lõi cần giải quyết
1. **Chênh lệch giữa ảnh bìa chuẩn (`98.0%`) và ảnh băng tải thật (`68.8%–78.1%`)**: Do lóa đèn trên bìa bóng, góc xoay 90°/180°/270°, rung mờ chuyển động và một số ảnh chỉ chụp một phần mép sách.
2. **Độ trễ trên băng tải**: Khi `ocr_book_crop` phải xoay thử nhiều góc (`0°/90°/180°/270°`), thời gian tăng lên `~1.15s–1.8s/ảnh`; nếu cố định `preferred_ocr_angle` đúng hướng băng tải và dùng `VisualCoverBank` + `pHash cache`, tốc độ giảm xuống dưới `0.5s/ảnh`.
3. **Giới hạn phép đo**: Bộ 100 SGK Hành trang số là ảnh bìa phẳng chính diện; phép đo trên `scans/` và `Book_Covers` chỉ đo khả năng đọc được chữ (`>= 4` ký tự), không phải độ chính xác phân loại có nhãn đúng.

---

## 3. Các tối ưu đã áp dụng & File đã xuất
- **Sửa lỗi nạp model trên CPU**: Thêm `quantize=False` vào `easyocr.Reader` trong `ui_modern.py` (tránh lỗi `KeyError` ở lớp RNN quantized khi không có GPU).
- **Ưu tiên Local AI**: Cập nhật `ai_engine` trong `config.json` sang `"hybrid"` (Local AI xử lý trước, Cloud Vision chỉ cứu ca lóa/mờ nặng).
- **Xuất mô hình OCR**: `exported_ocr_model/latin_g2_finetuned_ts.pt` (TorchScript ~15.45 MB), `latin_g2_finetuned.pth`, `charset.txt`.
- **Gom code review**: `BookSortAI_review_code.zip` (~216 KB, kèm `review_export/benchmark_easyocr.py` và `review_export/benchmark_paddleocr.py`).

---

## 4. Minh bạch sử dụng AI
- **Trong sản phẩm**: EasyOCR (CRAFT + CRNN), TF-IDF ML, ORB+RANSAC, tùy chọn Ollama Local LLM, và Cloud Vision API (Google Gemini / OpenRouter).
- **Trong phát triển**: Sử dụng trợ lý AI hỗ trợ lập trình, kiểm thử, tinh chỉnh mô hình và tổng hợp tài liệu.
