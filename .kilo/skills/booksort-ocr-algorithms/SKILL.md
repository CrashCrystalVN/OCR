---
name: booksort-ocr-algorithms
description: "Sửa và kiểm thử thuật toán nhận dạng sách của BookSort AI (Mode 1-6, fuse OCR và visual cover, grade/subject, Decision model). Dùng khi thay đổi app_gui_ocr.py, gemini_vision.py, library_standards.py hoặc test_algorithm_core.py."
---

# BookSort OCR Algorithms

## Ngữ cảnh dự án

- Repo: `C:\Users\vuasu\Documents\OCR`
- PowerShell: đặt `$env:PYTHONPATH="C:\Users\vuasu\Documents\OCR"` trước khi chạy unittest.
- Không commit/push và không sửa `inventory.json`, `book_metadata_cache.json`, `slims_cover_cache.json` trừ khi yêu cầu trực tiếp.

## Quy tắc thuật toán cần bảo toàn

- `slims_exporter.match_scanned_book_to_invoice`: giữ guard đối xứng CT2006/CT2018; query CT2018 không được khớp CT2006 và ngược lại.
- `app_gui_ocr.fast_rule` Mode 1: kiểm tra Atlat/truyện/sách ngoài lớp 10-12 trước khi áp dụng tổ hợp môn + lớp.
- `fuse_ocr_and_visual_cover`: kiểm tra xung đột lớp cho mọi lớp 1-12; visual không được ghi đè khi OCR đã có lớp chắc chắn và trả `REJECT`.
- Mode 3 `_extract_req_grades`: bỏ qua số 10/11/12 dùng cho số lượng/đơn vị/ngày (`bộ 10 cuốn`, `trang 10`, `10 tuổi`).
- Mode 6 `normalize_class_quota_rules`: giữ các key `done` của môn tùy chỉnh khi map về môn chuẩn.
- Decision model:
  - `DECISION_MIN_CONFIDENCE = 0.55`; dưới ngưỡng thì route fallback.
  - Key bắt buộc: Mode 1/4/6 cần `grade`; Mode 2/5/6 cần `subject`; Mode 3 cần `route`.
  - Mode 6 confidence dùng `min(conf_gr, conf_sb)`.
  - Mode 3 dùng `DEFAULT_MODE3_OPENROUTER_MODEL` (Gemma 4) khi cấu hình Decision model.
  - `BOOKSORT_DISABLE_PREWARM=1` tắt prewarm.
  - Endpoint OpenRouter: `https://openrouter.ai/api/v1/decisions`.
  - Model mặc định Jev 1.14, fallback Decision-1 rồi `qwen/qwen4-35b-a3b`; `BOOKSORT_STRICT_DECISION_MODEL=1` giữ Decision-1.
- `extract_slims_metadata`: encode JPEG một lần và truyền `pre_encoded_jpeg`; luôn tôn trọng deadline tổng.

## Kiểm thử

```powershell
$d="C:\Users\vuasu\Documents\OCR"; $env:PYTHONPATH=$d
python -m unittest tests.test_algorithm_core tests.test_gemini_vision tests.test_ct2006_edition_guard tests.test_library_standards
python -m ruff check "$d" --select F,E9,E722 --ignore F401 --output-format concise
```

- Thêm regression test vào `tests/test_algorithm_core.py` hoặc `tests/test_gemini_vision.py` cho mỗi thay đổi hành vi.
- `tests/test_real_world_fixes.py` có 1 case cần `torch`; nếu máy không có `torch`, ghi rõ là lỗi môi trường thay vì bỏ qua.
