---
name: booksort-security-ops
description: "Review và gia cố bảo mật cho dashboard, API, Firebase, phone camera và dữ liệu người dùng của BookSort AI. Dùng khi sửa dashboard_server.py, firebase_sync.py, library_db.py, phone_cam_server.py hoặc xử lý secret/PII/SSRF/CSRF."
---

# BookSort Security Ops

## Ngữ cảnh dự án

- Repo: `C:\Users\vuasu\Documents\OCR`
- File trọng yếu: `dashboard_server.py`, `firebase_sync.py`, `library_db.py`, `phone_cam_server.py`, `booksort/runtime/process_manager.py`, `web_templates/`.
- Test bảo mật: `tests/test_security_hardening.py`, `tests/test_library_db_web.py`, `tests/test_phone_cam.py`, `tests/test_architecture_p0.py` (và các test liên quan khác).

## Guardrails bảo mật đã có

- PIN dashboard:
  - Xác thực tập trung qua `_verify_pin_value`, `_pin_locked`, `_scan_auth_result`.
  - Rate limit: 8 lần sai/60 giây -> HTTP 429.
  - `/scans` phải xác thực trước khi trả 404.
  - `/api/judge/live` chỉ công khai dữ liệu cho phép (bìa sách + tối đa 150 ảnh scan mới nhất), có cache 60s và `_COVER_REBUILD_LOCK`.
  - Giữ test whitelist Judge; không mở rộng dữ liệu công khai khi chưa có yêu cầu.
- CSRF:
  - `web_templates/_csrf_fetch.html` được include trong `index.html`, `index_classic.html`, `public.html`, `judge.html`.
  - `firebase_sync._inline_template_includes()` phải xử lý include khi export tĩnh.
- SSRF/tải ảnh:
  - Dùng `_safe_cover_url` / `_is_safe_external_url`; chặn localhost, IP nội bộ/private/link-local và scheme lạ; giới hạn thumbnail 2.5 MB.
- PII:
  - `firebase_sync._mask_loan_pii` che `borrower_rfid_uid`, `notes`, đường dẫn ảnh; xóa notes/images khi đồng bộ theo policy.
- Khởi chạy:
  - `booksort/runtime/process_manager.py` phải giữ guard LAN/no-PIN ở cả launcher `start()` và `_run_dashboard_worker()`.
- Database:
  - `library_db.py` dùng trigger SQL thuần cho FTS, không dùng UDF; sửa lỗi stale `NEW.normalized_title`.

## Rủi ro còn tồn cần nhớ

- Phone-camera token vẫn nằm trong URL; ADB download chưa kiểm tra checksum.
- Firestore sync vẫn gửi REST tuần tự từng document, chưa dùng `batchWrite`.
- Dữ liệu lịch sử nhạy cảm (docx/dữ liệu trường học) còn trong git history; muốn xóa cần `git filter-repo` hoặc BFG + force-push (chỉ làm khi được yêu cầu).
- Không commit `.env`, token, PIN, file log hoặc dữ liệu cá nhân thật; chỉ đọc `.env.example` khi cần tham chiếu.

## Kiểm thử

```powershell
$d="C:\Users\vuasu\Documents\OCR"; $env:PYTHONPATH=$d
python -m unittest tests.test_security_hardening tests.test_library_db_web tests.test_phone_cam tests.test_drive_cache_sync
python -m ruff check "$d" --select F,E9,E722 --ignore F401 --output-format concise
```

- Mỗi thay đổi bảo mật cần thêm test hồi quy trong file test tương ứng.
- Không tự commit/push nếu người dùng chưa yêu cầu.
