# Kiến trúc hệ thống BookSort AI (`v0.2.0` — `src/booksort/`)

## 1. Bố cục gói `src/booksort/`

```text
src/booksort/
├── __init__.py
├── core/
│   ├── paths.py                 # project_root / resolve_data_dir / resolve_bundle_dir / templates_dir
│   ├── config.py                # AppConfig dataclass & collect_app_config
│   ├── io_utils.py              # atomic_write_json (khóa liên tiến trình, retry Windows)
│   ├── circuit_breaker.py       # CloudCircuitBreaker (CLOSED -> OPEN -> HALF_OPEN)
│   ├── telemetry.py             # Phân tích tầng AI (T0_PHASH, T1_LOCAL, T2_CLOUD, RULE), avg/p50/p95
│   ├── shelf_locator.py         # Định vị kệ sách
│   └── debug_logger.py          # Ghi log lỗi có xoay vòng
├── library/
│   ├── db.py                    # SQLite WAL Schema v6 + FTS5 + composition LibraryDB (810 dòng)
│   ├── db_common.py             # Hằng số & helper dùng chung (160 dòng)
│   ├── repos/                   # 5 repo: dkcb_repo, catalog_repo, scans_repo, loans_rfid_repo, sync_export_repo
│   ├── standards.py             # DDC, BBK, AACR2, chuẩn hóa tên tác giả Việt Nam
│   ├── digitization.py          # Biên mục SLiMS 37 trường & đối soát hóa đơn
│   ├── slims_exporter.py        # Xuất SLiMS CSV/XLSX/MARC21
│   ├── condition_compare.py     # Đối chứng hư hại mượn-trả (ORB + kiểm định homography)
│   └── dkcb_utils.py            # Chuẩn hóa ĐKCB & ISBN
├── ocr/
│   ├── core.py                  # Facade OCR, chuẩn hóa văn bản, Fast-Rule & re-export (2.236 dòng)
│   ├── mode_rules.py            # Cấu hình Mode 1..6, môn học & định mức CSV (583 dòng)
│   ├── learn_store.py           # Bộ nhớ tự học LearnStore, từ đồng nghĩa, MLClassifier (412 dòng)
│   ├── cover_bank.py            # VisualCoverBank & CoverCNNClassifier (516 dòng)
│   ├── roi_deskew.py            # Xử lý ảnh thuần OpenCV: ROI, scan zone, skew, orientation (773 dòng)
│   └── inventory.py             # InventoryManager đồng bộ inventory.json (138 dòng)
├── vision/
│   ├── gemini_vision.py         # Config/secrets, prewarm, ROI, Gemini Vision & SLiMS extract (1.734 dòng)
│   ├── openrouter_client.py     # OpenRouter Vision, Decisions API & cooldown fallback (1.013 dòng)
│   ├── slims_web_enrich.py      # Làm giàu dữ liệu SLiMS grounded web search (1.057 dòng)
│   ├── gemini_models.py         # Liệt kê & kiểm tra model Gemini khả dụng (213 dòng)
│   ├── cloud_client.py          # CloudVisionClient + CircuitBreaker
│   ├── slims_fast_extract.py    # Trích xuất tất định 0 gọi LLM từ snippet đã lọc
│   ├── cover_index.py           # LocalCoverIndex CPU-only (dHash + ORB RANSAC)
│   ├── local_models.py          # Trọng số cục bộ EasyOCR & smoke check
│   ├── slims_bg_worker.py       # Pool biên mục SLiMS chạy nền (parallel_web_enrich)
│   └── classification_mixin.py  # Pipeline Trigger -> pHash -> Local -> Cloud
├── data/
│   ├── book_lookup.py           # Tra cứu Tiki/PPDVN/GoogleBooks/OpenLibrary (single-flight Tiki)
│   ├── scan_log_mixin.py        # Ghi CSV + SQLite WAL + ảnh
│   ├── firebase_sync.py         # Đẩy snapshot catalog (che PII) & mirror Firestore
│   ├── drive_cache_sync.py      # Đồng bộ Google Drive
│   ├── station_events.py        # Event bus telemetry trạm
│   ├── station_stats.py         # Thống kê KPI trạm
│   └── station_exports.py       # Xuất CSV/XLSX/PDF trạm
├── hardware/
│   ├── esp32_protocol.py        # Protocol Serial XOR *XX & parser phản hồi
│   ├── serial_mixin.py          # Kết nối COM, TX queue, heartbeat
│   ├── camera_mixin.py          # USB Cam + Phone Cam relay
│   ├── camera_utils.py          # Liệt kê camera Windows
│   ├── phone_cam_server.py      # HTTPS/HTTP Phone Cam server
│   ├── servo_calibrator.py      # Công cụ cân chỉnh servo
│   └── route_tracker.py         # Theo dõi lệnh đang xử lý
├── web/
│   ├── server_app.py            # App factory, middleware bảo mật/CSP/gzip, payload builders (1.497 dòng)
│   ├── context.py               # WebAppContext tường minh (DB, PIN/session rate-limit, bounded cache)
│   ├── server.py                # Waitress WSGI mặc định (fallback Werkzeug khi BOOKSORT_USE_WERKZEUG=1)
│   ├── cli.py                   # Entrypoint `booksort-web`
│   ├── telemetry_bp.py          # /api/health, /api/telemetry, /api/shelf_locate, /api/slims_bg_status
│   ├── export_bp.py             # /api/export/{books,scans,inventory,loans,slims}.csv & *.xlsx
│   └── blueprints/              # 9 blueprint theo miền: auth, pages, rfid, catalog, scans, inventory, loans, admin, slims
├── ui/
│   ├── desktop_app.py           # Shell chính ModernBookSortApp (2.039 dòng, giảm từ 6.406 dòng)
│   ├── app_state.py             # AppState dataclass (hợp đồng state tường minh)
│   ├── log_formatter.py         # Định dạng nhật ký tiếng Việt cho AI & ESP32 (363 dòng)
│   ├── launcher.py              # Entrypoint `booksort-desktop` (--demo, --check-ocr)
│   ├── widgets.py               # Widget adapter dùng chung
│   ├── theme.py                 # Bảng màu Obsidian Rounded & hằng số kích thước
│   ├── station_monitor.py       # Giám sát trạng thái trạm
│   ├── statistics_window.py     # Cửa sổ thống kê
│   ├── panels/                  # operate_panel, hardware_panel, ai_panel, inventory_panel, slims_panel
│   └── controllers/             # slims_ctrl, log_ctrl, mode_rules_ctrl, station_view_ctrl, cloud_settings_ctrl
└── runtime/
    ├── process_manager.py       # DashboardProcessManager (tiến trình con Waitress)
    └── undo_restore.py          # Khôi phục bản gốc
```

## 2. Kết quả giảm kích thước monolith

| Module cũ | Trước | Sau | Đã tách thành |
| :--- | ---: | ---: | :--- |
| `dashboard_server.py` | `3.426` dòng | `1.497` dòng | `context.py` + `server.py` + **11 Blueprint** (`89` route bảo toàn 100%) |
| `ui_modern.py` | `6.406` dòng | `2.039` dòng | `app_state.py` + `widgets.py` + `log_formatter.py` + **5 panel** + **5 controller** |
| `app_gui_ocr.py` | `4.414` dòng | `2.236` dòng | `roi_deskew.py` + `inventory.py` + `mode_rules.py` + `learn_store.py` + `cover_bank.py` |
| `library_db.py` | `4.012` dòng | `810` dòng | `db_common.py` + **5 repo** trong `library/repos/` |
| `gemini_vision.py` | `3.817` dòng | `1.734` dòng | `openrouter_client.py` + `slims_web_enrich.py` + `gemini_models.py` |

## 3. Luồng AI phân tầng & Telemetry

- **Tầng 0 (`T0_PHASH`)**: Khớp nhanh pHash phiên (< 10ms).
- **Tầng 1 (`T1_LOCAL`)**: VisualCoverBank + EasyOCR/RapidOCR + Fast-Rule/LearnStore/TF-IDF.
- **Tầng 2 (`T2_CLOUD`)**: `CloudVisionClient` + Hedged Racing (Gemini primary + OpenRouter fallback sau `2.2s`) + `slims_fast_extract.py` (trích xuất tất định tránh gọi LLM thứ 2).
- **Lưu trữ & Giám sát**: SQLite WAL Schema v6, `WebAppContext` bounded caches, `STATION_STATS` giữ tách biệt (cap an toàn `50.000` bản ghi).

## 4. Cổng chất lượng & Bảo mật hiện hành

- **Kiểm thử (`pytest`)**: `660 passed, 0 failed, 0 warnings, 58 subtests` (có `conftest.py` isolation guard cho `cwd`, `BOOKSORT_DATA_DIR`, và `server_app.TEMPLATES_DIR`).
- **Độ phủ (`coverage`)**: **`80.05%`** tổng thể (ngưỡng CI: **`79%`**).
- **Lint (`ruff`)**: `F,E9,E722 = 0`, `BLE001 = 0`, `S110 = 0`, `Bugbear B = 0` trên toàn bộ `src/booksort/`.
- **Bảo mật (`CodeQL`)**: **`0 open alerts`** (đã xử lý toàn bộ 22 cảnh báo ReDoS, URL substring sanitization, và log injection).
- **Phụ thuộc PDF**: `pypdf==7.4.2` (cùng `pymupdf` cho xuất/đọc PDF, không còn cảnh báo `fitz` deprecated).
