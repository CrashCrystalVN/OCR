---
name: booksort-test-release
description: "Chạy kiểm thử, lint, kiểm tra asset và chuẩn bị thay đổi BookSort AI trước khi stage/commit. Dùng trước khi bàn giao hoặc khi cần xác minh toàn bộ dự án."
---

# BookSort Test and Release

## Ngữ cảnh dự án

- Repo: `C:\Users\vuasu\Documents\OCR`
- Base commit gần nhất: `7888186`; các thay đổi hiện được stage/uncommit/unpushed theo yêu cầu người dùng.
- Tổng số test hiện tại khoảng 193 (`tests/test_*.py`).
- Không commit/push trừ khi người dùng yêu cầu rõ ràng.

## Quy trình kiểm tra chuẩn

```powershell
$d="C:\Users\vuasu\Documents\OCR"; $env:PYTHONPATH=$d

# Nhóm test nhanh liên quan thay đổi
python -m unittest tests.test_lookup_slims_optimization tests.test_library_db_web tests.test_security_hardening tests.test_book_lookup tests.test_library_standards tests.test_library_digitization tests.test_gemini_vision tests.test_ct2006_edition_guard

# Toàn bộ test (trừ module cần torch nếu máy thiếu torch)
python -m unittest discover -s "$d\tests" -p "test_*.py"

# Lint
python -m ruff check "$d" --select F,E9,E722 --ignore F401 --output-format concise

# Biên dịch các file Python đã sửa
python -m py_compile "$d\book_lookup.py" "$d\dashboard_server.py" "$d\gemini_vision.py" "$d\library_digitization.py" "$d\slims_exporter.py" "$d\app_gui_ocr.py" "$d\library_db.py" "$d\firebase_sync.py"

# Kiểm tra asset/CI nếu có thay đổi asset
python "$d\scripts\verify_assets.py"
```

## Lưu ý môi trường và git

- `tests/test_real_world_fixes.py` có 1 test cần `torch` (import trong `training_easyocr/train_5h_master.py`); môi trường local thiếu `torch` thì đó là lỗi môi trường, CI có cài `torch`.
- Local thiếu `arduino-cli`/ESP32 core; firmware được compile trong CI.
- Sau khi test, khôi phục file do test làm bẩn nếu có: `inventory.json`, `book_metadata_cache.json`, `slims_cover_cache.json`, các file cache tạm.
- `.github/workflows/ci.yml` phải giữ UTF-8 không BOM, `lfs: true`, bước `verify_assets.py` và firmware compile workflow.
- Khi thay đổi số test hoặc hành vi lớn, cập nhật số liệu trong `README.md`, `TOM_TAT_ESP32.md`, `TONG_QUAN_DU_AN_BOOKSORT_AI.md` nếu tài liệu đang ghi con số đó (hiện tại 208).
- Kiểm tra `git status --short` và `git diff --stat` trước khi stage/commit; không đưa secret hoặc file dữ liệu cá nhân vào commit.
