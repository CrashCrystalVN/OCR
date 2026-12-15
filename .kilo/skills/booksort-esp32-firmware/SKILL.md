---
name: booksort-esp32-firmware
description: "Sửa firmware ESP32, conveyor, servo, safety stop và giao thức serial cho BookSort AI. Dùng khi làm việc với esp32_firmware/esp32_firmware.ino, servo_calibrator.py, firmware test hoặc build firmware."
---

# BookSort ESP32 Firmware

## Ngữ cảnh dự án

- Repo: `C:\Users\vuasu\Documents\OCR`
- Firmware chính: `esp32_firmware/esp32_firmware.ino`
- Client Python: `servo_calibrator.py` (và các module liên quan conveyor/serial).
- Build/CI: `.github/workflows/ci.yml` có firmware compile workflow bằng `arduino-cli`.
- Máy local hiện không có `arduino-cli`/ESP32 core; không coi lỗi thiếu công cụ là lỗi code.

## Quy tắc an toàn cần giữ

- `safetyStopLatched`:
  - Lệnh `RESET` mới được mở khóa `safetyStopLatched`.
  - Lệnh `ESTOP` phải gọi `triggerSafetyStop("ESTOP_CMD")`.
- Heartbeat:
  - `servo_calibrator.py` có `_heartbeat_thread` gửi `PING` mỗi 1 giây, có checksum.
  - Firmware phải kiểm tra checksum và duy trì phản hồi heartbeat; không bỏ qua kiểm tra an toàn.
- Khi sửa lệnh serial: cập nhật đồng bộ cả firmware và client Python, kiểm tra checksum, timeout và trạng thái latch.
- Không thay đổi ngưỡng an toàn, chiều quay servo hoặc logic dừng khẩn cấp nếu chưa có yêu cầu rõ ràng.

## Kiểm tra

```powershell
$d="C:\Users\vuasu\Documents\OCR"; $env:PYTHONPATH=$d
python -m unittest tests.test_dual_stream_slims tests.test_conveyor_eval tests.test_real_world_fixes
python -m py_compile "$d\servo_calibrator.py"
python -m ruff check "$d" --select F,E9,E722 --ignore F401 --output-format concise
```

- Nếu có `arduino-cli`, build sketch `esp32_firmware/esp32_firmware.ino` cho board ESP32 đang dùng; nếu không, ghi rõ chưa compile local và dựa vào CI.
- Không commit/push khi chưa được yêu cầu.
