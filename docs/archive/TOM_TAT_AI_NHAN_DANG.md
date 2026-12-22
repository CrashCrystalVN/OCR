> **[LƯU TRỮ]** Tài liệu này là bản tóm tắt lịch sử, số liệu có thể đã lỗi thời. Xem [README.md](../../README.md) để có thông tin hiện hành.

# TÓM TẮT PHẦN AI NHẬN DẠNG & PHÂN LOẠI SÁCH (BOOKSORT AI)

Tài liệu tóm tắt ngắn gọn luồng nhận dạng và phân loại sách từ ảnh camera trên băng tải, đối chiếu trực tiếp từ mã nguồn dự án (`app_gui_ocr.py`, `ui_modern.py`, `gemini_vision.py`, `book_lookup.py`).

---

## 1. Tổng quan chế độ vận hành (`ui_modern.py`, `app_gui_ocr.py`)

Hệ thống hỗ trợ **3 chế độ động cơ AI** và **4 chế độ phân loại**, đều xuất ra 3 mã điều khiển băng tải chuẩn: `1R` (Ngăn 1), `2R` (Ngăn 2), `PASS` (đi thẳng Ngăn 3).

| Động cơ AI (`ai_engine`) | Luồng xử lý chính | Mục đích |
|---|---|---|
| **Siêu Tốc (Offline)** | EasyOCR + Luật nhanh / Bộ nhớ / ML cục bộ | Chạy hoàn toàn offline, không phụ thuộc mạng |
| **Hybrid (Mặc định)** | EasyOCR + cục bộ trước; tự gọi Gemini Vision cứu hộ khi rỗng/yếu/chưa khớp | Cân bằng tốc độ cục bộ và độ phủ ca khó |
| **Chỉ Gemini Vision** | Gọi Gemini Vision trực tiếp; tự rơi về EasyOCR cục bộ khi mất mạng/lỗi | Phân loại trực quan theo ảnh bìa & ngữ nghĩa |

- **4 chế độ phân loại (`MODES`):** `mode1` (Lớp 10 / 11 / 12 & Khác), `mode2` (Tự nhiên / Xã hội / Khác), `mode3` (Tùy chỉnh theo tiêu chí người dùng), `mode4` (Kiểm kê số lượng từng môn & lớp).

---

## 2. Kiến trúc luồng nhận dạng 3 tầng

### Tầng 1 — Phát hiện khung bìa (ROI), nắn nghiêng & tăng nét (`app_gui_ocr.py`)
1. **Tách vùng sách không phụ thuộc màu (`find_book_roi`, `_find_book_roi_core`, `locate_book`):**
   - Thu ảnh tối đa cạnh ngang `640px`, chuyển xám, làm mượt `GaussianBlur(5×5)`, tách ngưỡng `Otsu` kết hợp biên `Canny(35, 110)`, lọc hình thái học `MORPH_OPEN(7×7)` + `MORPH_CLOSE(15×15)`.
   - Giữ khối ứng viên có diện tích `15%–88%` khung hình, độ đặc `solidity >= 0.50`, tỷ lệ cạnh `<= 2.4`; không lọc theo màu xanh để bắt được cả sách bìa xanh lá trên băng tải xanh lá.
   - Khi cắt ảnh từ ROI (`locate_book` / `_extract_roi_crop`), nới biên `+12%` chiều ngang và `+18%` chiều dọc để giữ trọn tên tác giả, nhà xuất bản ở mép bìa.
2. **Nắn thẳng góc nghiêng (`estimate_skew_angle`, `rotate_bound_bgr`):** Phát hiện góc nghiêng bìa từ `5°` đến `38°` bằng `Canny + HoughLinesP` và xoay bù mà không cắt mất góc chữ.
3. **Tăng cường độ nét (`enhance_for_ocr`):** Áp dụng cân bằng cục bộ `CLAHE` trên kênh `L` hệ màu `LAB` (`clipLimit=2.2`, lưới `8×8`) kết hợp Unsharp Mask (`1.25 / -0.25`).

### Tầng 2 — Đọc chữ cục bộ EasyOCR & hậu xử lý tiếng Việt (`app_gui_ocr.py`, `ui_modern.py`)
- **Đọc chữ tối ưu tốc độ (`ocr_book_crop`):** Dùng `easyocr.Reader(["vi", "en"])` (tự nhận GPU CUDA hoặc CPU), thu ảnh ROI về cạnh dài tối đa `768px`, tham số `canvas_size=768`, `batch_size=8`, `mag_ratio=1.0`.
- **Xoay thông minh & ngân sách thời gian:** Ghi nhớ góc đọc thành công gần nhất (`preferred_ocr_angle` trong `config.json`), chỉ xoay thử thêm `0°/90°/180°/270°` khi lượt đầu chưa đạt và còn trong ngân sách (`1.1s` ở Hybrid, `2.0s` ở Offline); tự quét lại toàn khung (`used_full_fallback`) nếu ROI cắt hụt tiêu đề.
- **Sắp xếp & lọc nhiễu:** `_sort_ocr_reading_order` gom dòng trên→dưới, trái→phải; `_extract_ocr_layout` tách vùng `header`/`title`/`footer`; `is_meaningful_ocr_text` loại bỏ ký tự rác rời rạc `< 3` chữ cái để tránh tự tin ảo.
- **Sửa lỗi OCR tiếng Việt (`fix_ocr_typos`):** Xóa ký tự nhiễu (`@`, `#`, `~`, `^`, `|`), khôi phục dấu cho cụm từ SGK/NXB hay mất dấu (`ngu van` → `ngữ văn`, `nha xuat ban` → `nhà xuất bản`...) và chuẩn hóa lỗi đọc nhầm môn/lớp (như `lchsử 77` → `lịch sử 11`, `70/71/72/77` → `10/11/12` khi câu có từ khóa SGK qua `_has_subject_cue`).

### Tầng 3 — Phân tầng ra quyết định (`ui_modern.py`, `app_gui_ocr.py`, `book_lookup.py`, `gemini_vision.py`)

| Thứ tự | Tầng quyết định | Cơ chế hoạt động | Nguồn mã |
|---|---|---|---|
| 1 | **Bộ nhớ tự học** (`LearnStore`) | Khớp chính xác chuỗi chuẩn hóa hoặc tương đồng `SequenceMatcher >= 0.88` (bắt buộc trùng chữ số) từ `learned_books.json` | `app_gui_ocr.py` |
| 2 | **Luật giá & Luật nhanh** (`fast_rule_2servo`) | Mode 3 ưu tiên luật giá bìa; đối chiếu từ khóa môn/lớp (`10/11/12`), khối Tự nhiên–Xã hội hoặc từ khóa + đồng nghĩa (`SEMANTIC_SYNONYMS`) | `app_gui_ocr.py`, `book_lookup.py` |
| 3 | **Tra cứu thư mục** (Mode 3) | Hỏi Google Books API và đối chiếu Cục Xuất bản, In và Phát hành (PPDVN) giải mã NXB từ mã ĐKXB; cache cục bộ `book_metadata_cache.json` | `book_lookup.py` |
| 4 | **Học máy cục bộ** (`MLClassifier`) | `TfidfVectorizer` (`char_wb`, n-gram `2–4`) + `LogisticRegression` (`C=12.0`, `class_weight="balanced"`); học từ `>= 8` mẫu (`>= 2` lớp), nhận khi xác suất `>= 0.65` | `app_gui_ocr.py` |
| 5 | **Cứu hộ Gemini Vision** (Hybrid / Gemini) | Nén ảnh ROI JPEG tối đa `576px` (`quality=76`), gọi `gemini-flash-lite-latest` (`temperature=0.0`, `maxOutputTokens=256`, `thinkingLevel=MINIMAL`), ép trả JSON có `ngan` (`1R`/`2R`/`PASS`) | `gemini_vision.py`, `ui_modern.py` |

---

## 3. Cơ chế ổn định thời gian thực (`ui_modern.py`, `gemini_vision.py`)

- **Chặn trễ dây chuyền & timeout giới hạn:** Nhánh cứu hộ `Hybrid` khóa timeout tối đa `5.0s`, nhánh `Chỉ Gemini` khóa tối đa `4.5s`; `_classify_with_fallback_impl` quản lý một `deadline` chung và tự đổi sang model dự phòng khác họ (`gemini-3.1-flash-lite`) khi gặp HTTP `429`/`503` hoặc timeout mà không cộng dồn thời gian chờ.
- **Tự ngắt mạch (Circuit Breaker):** Trong `_record_gemini_outcome`, nếu Gemini lỗi `2` lần liên tiếp, hệ thống tự chuyển sang chạy Offline EasyOCR trong `60s` để băng tải không bị khựng.
- **An toàn phân loại:** Bộ nhớ đệm hình ảnh `pHash Cache` (`enable_phash_cache`) mặc định **tắt** trong `ui_modern.py` để tránh nhận nhầm giữa các sách giáo khoa cùng bộ có màu bìa gần giống nhau.

---

## 4. Kiểm chứng, giới hạn & minh bạch AI

- **Kiểm chứng mã nguồn:** Bộ kiểm thử đơn vị (`python -m unittest discover -s tests -v`) đạt **41/41 test (`5.030s`)** xác minh logic ROI, nắn nghiêng, lọc nhiễu, `fix_ocr_typos`, Hybrid fallback, Circuit Breaker và giới hạn timeout.
- **Giới hạn phép đo:** Đây là hệ thống **nguyên mẫu (prototype)**. Số liệu độ chính xác (Accuracy/F1) trên tập dữ liệu lớn sách tiếng Việt có gán nhãn chuẩn đo liên tục trên băng tải thật hiện là **[CẦN BỔ SUNG]**.
- **Minh bạch sử dụng AI:**
  - *Trong sản phẩm:* Sử dụng thư viện **EasyOCR**, bộ phân loại **scikit-learn (TF-IDF + Logistic Regression)** và **Google Gemini Vision API**.
  - *Trong soạn thảo tài liệu:* Bản tóm tắt này được tổng hợp với sự hỗ trợ của AI dựa trực tiếp trên mã nguồn và kết quả kiểm thử hiện có trong dự án.
