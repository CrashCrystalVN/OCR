# BookSort AI — Hệ thống băng tải phân loại sách & chuyển đổi số thư viện

Hệ thống tích hợp phần cứng băng tải + servo (ESP32-S3), thị giác máy tính + AI Hybrid (EasyOCR/RapidOCR + OpenRouter/Gemini Vision), cơ sở dữ liệu thư viện cục bộ (SQLite WAL + FTS5 + trigger đồng bộ), web dashboard Flask (chạy **Waitress**) và đồng bộ cổng tra cứu công khai Firebase Hosting.

> **Nguồn sự thật duy nhất:** Tài liệu này là bản chuẩn hiện hành (`v0.2.0`). Các bản tóm tắt lịch sử được lưu trữ tại [docs/archive/](docs/archive/). Xem thêm [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [benchmarks/schema.md](benchmarks/schema.md) và [LICENSES.md](LICENSES.md).

## 1. Cấu trúc mã nguồn (`src/booksort/`)

| Đường dẫn | Vai trò |
| :--- | :--- |
| `booksort_launcher.py`, `run_*.bat`, `build_app.py` | Entrypoints mỏng ở thư mục gốc (`pip install -e .` cung cấp thêm `booksort-desktop`, `booksort-web`, `booksort-phone-cam`). |
| `src/booksort/core/` | `paths.py`, `config.py`, `io_utils.py`, `circuit_breaker.py`, `telemetry.py`, `shelf_locator.py`, `debug_logger.py`. |
| `src/booksort/library/` | `db.py` (`799` dòng) + `db_common.py` + `repos/` (5 repo: `dkcb`, `catalog`, `scans`, `loans_rfid`, `sync_export`), `standards.py`, `digitization.py`, `slims_exporter.py`, `condition_compare.py`, `dkcb_utils.py`. |
| `src/booksort/ocr/` | `core.py` (`2.235` dòng), `mode_rules.py`, `learn_store.py`, `cover_bank.py`, `roi_deskew.py` (`756` dòng), `inventory.py` (`138` dòng) — hoàn toàn headless. |
| `src/booksort/vision/` | `gemini_vision.py` (`1.732` dòng), `openrouter_client.py`, `slims_web_enrich.py`, `gemini_models.py`, `cloud_client.py`, `slims_fast_extract.py`, `cover_index.py`, `local_models.py`, `slims_bg_worker.py`, `classification_mixin.py`. |
| `src/booksort/data/` | `book_lookup.py`, `scan_log_mixin.py`, `firebase_sync.py`, `drive_cache_sync.py`, `station_events.py`, `station_stats.py`, `station_exports.py`. |
| `src/booksort/hardware/` | `esp32_protocol.py`, `serial_mixin.py`, `camera_mixin.py`, `camera_utils.py`, `phone_cam_server.py`, `servo_calibrator.py`, `route_tracker.py`. |
| `src/booksort/web/` | `server_app.py` (`1.492` dòng), `context.py` (`WebAppContext`), `server.py` (Waitress WSGI), `cli.py` + **11 Blueprint theo miền** (`blueprints/*`, `telemetry_bp.py`, `export_bp.py`, tổng `89` route). |
| `src/booksort/ui/` | `desktop_app.py` (`2.024` dòng), `app_state.py` (`AppState`), `log_formatter.py`, `launcher.py`, `widgets.py`, `theme.py`, `station_monitor.py`, `statistics_window.py`, `panels/` (5 panel), `controllers/` (`slims_ctrl`, `log_ctrl`, `mode_rules_ctrl`, `station_view_ctrl`, `cloud_settings_ctrl`). |
| `src/booksort/runtime/` | `process_manager.py`, `undo_restore.py`. |
| `esp32_firmware/` | Firmware ESP32-S3 **V2.8.0** (FIFO 2 trạm, debounce, checksum `*XX`, watchdog 5s, E-stop GPIO13). |
| `benchmarks/` | `runner.py` (schema v1.0 tách `exact_match` vs `ocr_readability`), `synthetic_gen.py` (16 ảnh bìa không bản quyền), `verify_dataset.py` (SHA-256), `manifest.json`, `legacy/`. |
| `tests/` | **58 file test (`651 passed, 0 warnings, 58 subtests passed`, coverage `78.51%`, sàn CI `77%`)** chạy qua `pytest` kèm cô lập `tests/conftest.py` (autouse leak guard) và kiểm chứng 89/89 route Flask (`test_web_route_parity.py`). |

## 2. Cấu hình, Secrets & Dữ liệu runtime

- Sao chép [config.example.json](config.example.json) → `config.json` (chỉ cấu hình công khai).
- Sao chép [secrets.example.json](secrets.example.json) → `secrets.local.json` (đã nằm trong `.gitignore`) cho API key, `admin_pin`, `drive_webhook_token`.
- Các file runtime (`inventory.json`, `learned_books.json`, `book_metadata_cache.json`, `firebase_hosting/catalog_snapshot.json`, `firebase_hosting_judge/judge_snapshot.json`) **không còn được track trong Git**; xem file mẫu tại `examples/`.
- Trước khi `firebase deploy`, chạy đồng bộ trong app/`firebase_sync.py` để tái tạo 2 file snapshot Hosting.

## 3. Cài đặt & Khởi chạy

```powershell
# Cài đặt tái lập có kiểm tra hash
pip install --require-hashes -r requirements.lock
pip install -e . --no-build-isolation --no-deps

# Khởi chạy Desktop / Web (Waitress) / Phone Cam
python booksort_launcher.py          # hoặc booksort-desktop / run_app.bat
python -m booksort.web.cli --host 127.0.0.1 --port 8080   # hoặc booksort-web / run_dashboard.bat
python -m booksort.hardware.phone_cam_server              # hoặc booksort-phone-cam / run_phone_cam.bat
```

Xem chi tiết triển khai LAN an toàn với **Waitress + reverse proxy TLS (Caddyfile mẫu)** tại [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) và [deploy/Caddyfile.example](deploy/Caddyfile.example).

## 4. Riêng tư & Chi phí Cloud OCR

- Khi dùng chế độ `hybrid`, `gemini`, `openrouter` hoặc SLiMS có bật web enrich, **ảnh bìa sách đã cắt ROI** và chuỗi văn bản OCR/tên sách được gửi tới Google Gemini API, OpenRouter API và/hoặc dịch vụ tra cứu (Tiki, Google Books, OpenLibrary, Serper.dev nếu có key). **Không** gửi thông tin người mượn/học sinh hay mã thẻ RFID.
- **Request làm ấm (`prewarm`) khi khởi động:**
  - `prewarm_gemini_connection()` chỉ gửi `HEAD https://generativelanguage.googleapis.com/` (0 token).
  - `prewarm_openrouter_connection()` gửi `HEAD` miễn phí; **chỉ gửi `POST` tốn phí nhỏ** khi `"prewarm_cloud_on_startup": true` trong `config.json` (mặc định `false`).
  - Đặt `BOOKSORT_DISABLE_PREWARM=1` để tắt hoàn toàn.

## 5. Kiểm thử, Lint, Bảo mật & Benchmark

```powershell
pip install -r requirements-dev.txt
python -m pytest tests/ -q --tb=short
python -m ruff check . --select F,E9,E722 --ignore F401
python scripts/check_lint_ratchet.py --baseline .ruff-ble-s110-baseline.json
python scripts/verify_assets.py
python benchmarks/runner.py --dataset synthetic --offline --out benchmarks/results/synthetic_smoke.json
python benchmarks/verify_dataset.py
```

- **CI ([.github/workflows/ci.yml](.github/workflows/ci.yml), [.github/workflows/codeql.yml](.github/workflows/codeql.yml)):** mọi GitHub Action khóa theo commit SHA (`node24`), gồm `lint` (Ruff nghiêm + `src/booksort --select B` = **0** + ratchet `BLE001=0 / S110=0 / total=0`), `security` (`pip-audit --strict`), `test` (`pytest tests/ --cov=booksort --cov-fail-under=77` + `verify_assets.py`), `firmware` (khóa `esp32:esp32@3.3.13`), và **CodeQL** (`security-extended` cho Python — **0 cảnh báo mở**).
- **Tách dependency:** `requirements.txt` (runtime), `requirements.lock` (khóa SHA-256 bằng `uv pip compile --generate-hashes`), `requirements-dev.txt` (lint/test/audit/pyinstaller), `requirements-train.txt` (`matplotlib` cho vẽ sơ đồ & huấn luyện).
- **Lỗ hổng đã nâng cấp:** từ **212 advisory** trên bộ pin cũ xuống **0 lỗi có bản vá** (duy nhất `CVE-2026-137940` ở `pillow==13.0.0` chưa có fix upstream, chỉ ảnh hưởng `PIL.ImageMath` không được dùng trong repo — đã ghi hạn xem lại `2027-01-31` trong CI).

## 6. Giấy phép

Mã nguồn theo giấy phép **MIT** — xem [LICENSE](LICENSE). Xem giấy phép model AI, dataset và dịch vụ bên ngoài tại [LICENSES.md](LICENSES.md).
