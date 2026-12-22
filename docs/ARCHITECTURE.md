# Kiến trúc hệ thống BookSort AI (Sau tái cấu trúc module hóa)

## 1. Cấu trúc package `booksort/`

```text
booksort/
├── __init__.py
├── core/
│   ├── io_utils.py              # atomic_write_json (tạo thư mục an toàn, retry Windows, không sót .tmp)
│   ├── config.py                # AppConfig dataclass & collect_app_config (tách state khỏi Tkinter)
│   ├── circuit_breaker.py       # CloudCircuitBreaker (CLOSED -> OPEN -> HALF_OPEN)
│   └── telemetry.py             # Phân tích tầng AI (T0_PHASH, T1_LOCAL, T2_CLOUD, RULE), avg/p50/p95
├── hardware/
│   ├── esp32_protocol.py        # SERIAL_CRITICAL_CMDS, parse_esp_status_line, classify_esp_line_event
│   ├── serial_mixin.py          # SerialHardwareMixin (kết nối COM, TX queue, parser phản hồi ESP32)
│   └── camera_mixin.py          # CameraPreviewMixin (USB Cam + Phone Cam relay, preview ROI)
├── vision/
│   ├── classification_mixin.py  # ClassificationPipelineMixin (Trigger, pHash, Local OCR/Rules, Cloud AI)
│   └── cloud_client.py          # CloudVisionClient hướng đối tượng tích hợp CloudCircuitBreaker
├── data/
│   └── scan_log_mixin.py        # ScanLoggingMixin (CSV + SQLite WAL + ảnh, kiểm kê, thống kê KPI)
├── runtime/
│   └── process_manager.py       # DashboardProcessManager tách Web Server sang tiến trình riêng
├── ui/
│   └── theme.py                 # Bảng màu Obsidian Rounded & hằng số hiển thị dùng chung
└── web/
    ├── telemetry_bp.py          # Flask Blueprint cho /api/health và /api/telemetry
    └── export_bp.py             # Flask Blueprint cho /api/export/*.csv và /api/export/slims*.xlsx
```

* `ui_modern.py` hiện có **6.406 dòng** (sau khi bổ sung tính năng SLiMS/RFID/thống kê sau lần tách 4 Mixin từ 7.861 dòng xuống ~5.583 dòng trước đây), kết hợp 4 Mixin (`SerialHardwareMixin`, `CameraPreviewMixin`, `ClassificationPipelineMixin`, `ScanLoggingMixin`).
* `dashboard_server.py` hiện có **3.426 dòng** (78 route Flask); sẽ được tách thành các Blueprint theo miền dùng `WebAppContext` trong đợt tái cấu trúc `src/booksort/`.
* Không còn định nghĩa trùng `_SERIAL_CRITICAL_CMDS` hay hằng số màu rải rác; toàn bộ dùng chung từ `booksort.hardware.esp32_protocol` và `booksort.ui.theme`.

## 2. Luồng AI phân tầng & Telemetry

- **Tầng 0 (`T0_PHASH`)**: Khớp nhanh pHash phiên (< 10ms).
- **Tầng 1 (`T1_LOCAL`)**: VisualCoverBank + EasyOCR/RapidOCR + Fast-Rule/LearnStore/TF-IDF (gồm cả trạng thái `"Không có chữ"`).
- **Tầng 2 (`T2_CLOUD`)**: `CloudVisionClient` gọi OpenRouter/Gemini có `CloudCircuitBreaker` (ngắt mạch sau 2 lỗi liên tiếp trong 60s để không khựng băng tải).
- **Lưu trữ & Giám sát**: `library_db.py` (SQLite WAL Schema v6) ghi nhận `tier_hit`, `t0_ms`, `t1_ms`, `t2_ms` vào bảng `scans`, tổng hợp qua `get_telemetry_summary()` và phục vụ trực tiếp tại `GET /api/telemetry`.

## 3. Đa tiến trình & SQLite WAL Single Source of Truth

- `booksort_launcher.py` khởi chạy `dashboard_server.py` qua `DashboardProcessManager` (tiến trình con `spawn`), giải phóng GIL cho luồng Camera + ESP32 trong `ui_modern.py`. Có thể bật lại chế độ chạy chung tiến trình bằng `BOOKSORT_DASHBOARD_INPROCESS=1`.
- `ensure_dashboard_running()` trong `dashboard_server.py` kiểm tra `_is_port_open()` trước khi `make_server()` để chống bind trùng cổng 8080 trên Windows.
- `library_db.py` sử dụng bảng `sync_state` (`mtime`, `size`) để `sync_legacy_files()` chỉ đọc lại các tệp JSON/CSV/log khi thực sự thay đổi, đồng thời tự động cắt gọn `system_events` về tối đa 1.000 bản ghi mới nhất.

## 4. Firmware ESP32-S3

- `esp32_firmware/hw_pins.h`: Khai báo tập trung chân GPIO (Servo, BTS7960, 3 cảm biến IR), thông số LEDC và `angleToDuty()`.
- `esp32_firmware/esp32_firmware.ino`: Giữ logic FIFO, Debounce, NVS và lệnh Serial (`CONV_PAUSE`, `PENDING`, `REJECT_REV`, ...).
