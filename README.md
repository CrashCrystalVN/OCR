# BookSort AI — Hệ thống băng tải phân loại sách & chuyển đổi số thư viện

Hệ thống tích hợp phần cứng băng tải + servo (ESP32-S3), thị giác máy tính + AI Hybrid (EasyOCR/RapidOCR + OpenRouter/Gemini Vision), cơ sở dữ liệu thư viện cục bộ (SQLite WAL + FTS5 + trigger đồng bộ), web dashboard Flask và đồng bộ cổng tra cứu công khai Firebase Hosting.

> **Nguồn sự thật duy nhất:** Tài liệu này là bản chuẩn hiện hành. Các bản tóm tắt cũ sẽ được lưu trữ tại `docs/archive/` (Đợt 2). Xem thêm [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) và [LICENSES.md](LICENSES.md).

## 1. Cấu trúc thư mục chính

| Tệp / Thư mục | Vai trò (số dòng hiện tại) |
| :--- | :--- |
| `booksort_launcher.py` | Điểm khởi chạy hợp nhất; bật Web Server nội bộ khi đặt `BOOKSORT_AUTO_START_WEB=1` (mặc định chỉ Desktop). |
| `ui_modern.py` (`6.406` dòng), `app_gui_ocr.py` (`4.414` dòng) | Giao diện CustomTkinter, camera, Serial, pipeline ROI/deskew/OCR & phân loại *(đang lên kế hoạch tách sang `src/booksort/` ở Đợt 4)*. |
| `booksort/` | Package tách module: `hardware/`, `vision/` (gồm `slims_fast_extract.py`, `cover_index.py`), `data/`, `core/`, `web/`, `runtime/`, `ui/`. |
| `gemini_vision.py` (`3.817` dòng) | OpenRouter/Gemini Vision, Hedged Racing, xoay API key, fallback model, circuit breaker, tách secret khỏi `config.json`. |
| `library_db.py` (`4.011` dòng) | SQLite WAL schema v6 (8 bảng + `rfid_tags` + FTS5), trigger FTS tự động, escape `LIKE`, giới hạn riêng cho `STATION_STATS`. |
| `dashboard_server.py` (`3.426` dòng, 78 route) | Flask Web Server `/public`, `/admin`, `/judge`, `/live`, `/statistics`; cookie phiên `HttpOnly; SameSite=Strict`, rate-limit PIN (`429` sau 8 lần sai/60s), cache có giới hạn bộ nhớ. |
| `book_lookup.py` (`3.327` dòng), `library_digitization.py` (`2.225` dòng), `library_standards.py`, `slims_exporter.py` | Tra cứu biên mục đa nguồn (có single-flight Tiki), đối soát hóa đơn DEMO/PDF, chuẩn hóa DDC/AACR2/MARC21, xuất SLiMS. |
| `firebase_sync.py` | Đẩy snapshot catalog (che PII ở bản hosting công khai) và mirror Firestore nội bộ. |
| `phone_cam_server.py` | Stream camera điện thoại qua Wi-Fi/USB (HTTPS + token). |
| `esp32_firmware/` | Firmware ESP32-S3 **V2.8.0**: FIFO 2 trạm, debounce cảm biến, checksum Serial `*XX`, watchdog mất host 5s, nút E-stop cứng GPIO13, tự dừng băng tải khi kẹt. |
| `web_templates/` | Giao diện web `public.html`, `judge.html`, `index.html`, `index_classic.html`. |
| `tests/` | Bộ kiểm thử **48 file (`539 passed, 58 subtests passed`)** chạy qua `pytest` kèm cô lập `tests/conftest.py` (chặn ghi file thật & chặn HTTP live). |
| `scripts/verify_assets.py`, `scripts/check_lint_ratchet.py` | Kiểm tra SHA-256 model/asset theo `assets_checksums.sha256` và khóa ratchet Ruff `BLE001/S110`. |

## 2. Cấu hình & tách biệt Secrets

- Sao chép [config.example.json](config.example.json) → `config.json` (chỉ chứa cấu hình công khai không nhạy cảm: cổng COM, tốc độ băng tải, góc servo, tên model AI, `prewarm_cloud_on_startup: false`).
- Sao chép [secrets.example.json](secrets.example.json) → `secrets.local.json` (đã nằm trong `.gitignore`) để đặt `gemini_api_key`, `openrouter_api_key`, `google_books_api_key`, `serper_api_key`, `admin_pin`, `drive_webhook_token`.
- Hỗ trợ ghi đè bằng biến môi trường (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `BOOKSORT_ADMIN_PIN`, ...); biến môi trường không được ghi xuống đĩa.

## 3. Cách khởi chạy

- **Chạy trọn bộ từ mã nguồn:** `python booksort_launcher.py` hoặc `run_app.bat`.
- **Chỉ Web Database Server:** `python dashboard_server.py --host 127.0.0.1 --port 8080`.
  - **Bắt buộc PIN khi mở LAN:** đặt biến môi trường `BOOKSORT_ADMIN_PIN` (hoặc `admin_pin` trong `secrets.local.json`) trước khi dùng `--host 0.0.0.0`; server từ chối khởi động nếu thiếu PIN. Khi chưa có PIN, server chỉ cho phép loopback `127.0.0.1`/`::1`.
  - Đăng nhập `/admin` bằng PIN → cookie phiên `HttpOnly; SameSite=Strict` (kèm `Secure` khi HTTPS); request ghi dữ liệu phải có `X-Requested-With: BookSortAI` và Origin hợp lệ.
- **Phone Cam:** `run_phone_cam.bat`, mở `https://<IP_LAN>:8443/`, chọn `Phone Cam: http://127.0.0.1:8444/video`.
- **Build EXE:** `python build_app.py` (không commit sẵn thư mục `dist/`).
- **Cloud công khai:** `https://ocr-book-15529.web.app` (`/public`, `/admin`).

## 4. Riêng tư & Chi phí Cloud OCR

- **Dữ liệu gửi ra ngoài:** Khi dùng chế độ `hybrid`, `gemini`, `openrouter` hoặc số hóa SLiMS có bật web enrich, **ảnh bìa sách đã cắt ROI** và chuỗi văn bản OCR/tên sách sẽ được gửi tới Google Gemini API, OpenRouter API và/hoặc các dịch vụ tra cứu (Tiki, Google Books, OpenLibrary, Serper.dev nếu có key). **Không** gửi dữ liệu học sinh/người mượn hay mã thẻ RFID lên các API nhận diện sách.
- **Chế độ ngoại tuyến:** Chọn engine offline (`EasyOCR` / `RapidOCR`) và tắt `web_lookup` để không gửi ảnh bìa ra ngoài.
- **Request làm ấm (`prewarm`) khi khởi động:**
  - `prewarm_gemini_connection()` chỉ gửi `HEAD https://generativelanguage.googleapis.com/` (mở sẵn TLS, **0 token**).
  - `prewarm_openrouter_connection()` gửi `HEAD` tới danh sách model (miễn phí); **chỉ gửi `POST` tốn phí nhỏ** khi bạn chủ động đặt `"prewarm_cloud_on_startup": true` trong `config.json` (mặc định `false`).
  - Đặt `BOOKSORT_DISABLE_PREWARM=1` để tắt hoàn toàn mọi request làm ấm khi khởi động.

## 5. Kiểm thử, Lint & CI

```powershell
pip install -r requirements-dev.txt
python -m pytest tests/ -q --tb=short
python -m ruff check . --select F,E9,E722 --ignore F401
python scripts/check_lint_ratchet.py --baseline .ruff-ble-s110-baseline.json
python scripts/verify_assets.py
```

- **CI bắt buộc pass ([.github/workflows/ci.yml](.github/workflows/ci.yml)):**
  - `lint`: Ruff nghiêm (`F,E9,E722`) + **ratchet `BLE001/S110`** (chặn vượt baseline `593 / 63 / 656` tại `.ruff-ble-s110-baseline.json`).
  - `security`: `pip-audit -r requirements.txt --strict --desc`.
  - `test`: `pytest tests/` (kích hoạt cô lập `tests/conftest.py`, bao gồm toàn bộ 76 hàm test thuần pytest vốn bị `unittest discover` bỏ qua trước đây) + `verify_assets.py`.
  - `firmware`: compile ESP32-S3 với phiên bản khóa cố định `esp32:esp32@3.3.13`.
- **Dữ liệu benchmark/asset:** ảnh bìa không commit thô vào Git; dùng manifest + SHA-256.
- **Model:** dùng Git LFS cho `*.pth`, `*.pt`, `*.onnx`; chạy `git lfs install` trước khi clone/commit.

## 6. Ghi chú an toàn & firmware

- Serial PC ↔ ESP32: mọi lệnh đóng gói `CMD*XX` (XOR 8-bit); firmware in `ERR:BAD_CHECKSUM` và bỏ qua lệnh sai checksum.
- Firmware tự dừng băng tải + khóa an toàn khi: kẹt cảm biến (`JAM_TR1/1R/2R`), mất heartbeat host > 5 giây (`HOST_LINK_TIMEOUT`), nhấn nút E-stop cứng GPIO13 (`ESTOP_BUTTON`). Chỉ lệnh `RESET` (hoặc `ESTOP`) sau khi nhả nút mới mở khóa.
- Host gửi heartbeat `PING` mỗi 1 giây khi kết nối Serial.
- RFID MFRC522 mặc định tắt (`ENABLE_RFID_MFRC522 0` trong `hw_pins.h`); bật macro + đấu dây 3.3V nếu dùng.
- Ảnh scan nội bộ `/scans/*` yêu cầu PIN quản trị (trừ ảnh bìa của danh mục công khai); endpoint `/api/public/cover-lookup` chỉ đọc, không ghi DB.

## 7. Cloud AI / Decisions API (Jev 1.14 & Decision-1)

- **Tương thích báo cáo đã nộp:** `google/gemini-decision-1` vẫn được giữ trong danh sách model, tài liệu và làm **fallback**; endpoint chuẩn là `https://openrouter.ai/api/v1/decisions`.
- **Runtime ưu tiên Jev 1.14:** mặc định Decisions API dùng `typesafe/jev-1.14`. Đặt `BOOKSORT_DECISION_MODEL` để đổi model chính hoặc `BOOKSORT_STRICT_DECISION_MODEL=1` để tái lập báo cáo cũ với `google/gemini-decision-1`.
- **Phạm vi:** Mode 3 luôn dùng Gemma 4; SLiMS digitization dùng `gemini-flash-lite-latest` (Gemini primary + OpenRouter hedged fallback), Decisions API chỉ verify lớp song song khi bật.

## 8. Giấy phép

Mã nguồn theo giấy phép **MIT** — xem [LICENSE](LICENSE). Xem chi tiết giấy phép model AI, dữ liệu và dịch vụ bên ngoài tại [LICENSES.md](LICENSES.md).
