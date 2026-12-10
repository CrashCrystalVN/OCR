# Tóm tắt mã nguồn ESP32-S3 (BookSort AI)

Tài liệu này tổng hợp vị trí các file mã nguồn liên quan đến **ESP32-S3** và tóm tắt chức năng dựa trực tiếp trên mã nguồn hiện có trong workspace `c:\Users\huy83\Downloads\OCR`.

---

## 1. Đường dẫn các file liên quan

| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| Firmware chính (ESP32-S3) | `c:\Users\huy83\Downloads\OCR\esp32_firmware\esp32_firmware.ino` | Firmware điều khiển băng tải, 3 cảm biến IR, 2 Servo, còi báo, NVS Flash và giao tiếp Serial (1425 dòng) |
| Khai báo chân & PWM | `c:\Users\huy83\Downloads\OCR\esp32_firmware\hw_pins.h` | Định nghĩa GPIO pins và thông số LEDC PWM (28 dòng) |
| Giao thức Serial phía PC | `c:\Users\huy83\Downloads\OCR\booksort\hardware\esp32_protocol.py` | Phân tích dòng trạng thái, sự kiện và phân loại lệnh quan trọng giữa PC và ESP32-S3 (71 dòng) |
| Công cụ hiệu chỉnh Servo | `c:\Users\huy83\Downloads\OCR\servo_calibrator.py` | Giao diện Tkinter hiệu chỉnh góc nghỉ/góc gạt Servo 1 & 2, đồng bộ `config.json` và gửi `SET_LIMITS` (755 dòng) |
| Log Serial | `c:\Users\huy83\Downloads\OCR\esp_serial.log` | File ghi log giao tiếp Serial |
| Bản sao lưu cũ | `c:\Users\huy83\Downloads\OCR\backups\snapshot_pre_opt_20261124\esp32_firmware\esp32_firmware.ino` | Snapshot firmware ngày 2026-11-24 |
| Bản sao lưu tool Servo | `c:\Users\huy83\Downloads\OCR\backups\snapshot_pre_opt_20261124\servo_calibrator.py` | Snapshot tool hiệu chỉnh Servo ngày 2026-11-24 |

---

## 2. Sơ đồ chân phần cứng (`esp32_firmware/hw_pins.h`)

- **Servo 1 (Ngăn 1 - `1R`):** `GPIO 11` (`PIN_SERVO1`)
- **Servo 2 (Ngăn 2 - `2R`):** `GPIO 9` (`PIN_SERVO2`)
- **Còi báo (Buzzer):** `GPIO 14` (`PIN_BUZZER`)
- **Driver động cơ BTS7960:**
  - `LPWM`: `GPIO 3` (`PIN_BTS_LPWM`, chiều nghịch / dừng)
  - `RPWM`: `GPIO 8` (`PIN_BTS_RPWM`, chiều thuận / chạy tới)
- **3 Cảm biến IR / Omron E3Z-LS61 (`INPUT_PULLUP`):**
  - Trạm 1 (sách đến camera): `GPIO 18` (`PIN_SENSOR_TR1`)
  - Ngăn 1 (trước tay gạt 1): `GPIO 17` (`PIN_SENSOR_1R`)
  - Ngăn 2 (trước tay gạt 2): `GPIO 16` (`PIN_SENSOR_2R`)
- **Đầu đọc RFID MFRC522 (SPI, nguồn `3.3V`):**
  - `SS (SDA)`: `GPIO 10` (`PIN_RFID_SS`)
  - `SCK`: `GPIO 12` (`PIN_RFID_SCK`)
  - `MOSI`: `GPIO 13` (`PIN_RFID_MOSI`)
  - `MISO`: `GPIO 15` (`PIN_RFID_MISO`)
  - `RST`: `GPIO 4` (`PIN_RFID_RST`)
- **Thông số PWM LEDC cho Servo (ESP32 Core 3.x):** tần số `50 Hz` (`SERVO_FREQ`), độ phân giải `14-bit` (`0 - 16383`, `SERVO_RES`), độ rộng xung `544 us` (`0°`) đến `2400 us` (`180°`).

---

## 3. Kiến trúc & tính năng chính của Firmware (`esp32_firmware/esp32_firmware.ino`)

- **Phiên bản in ra khi khởi động (`setup()`):** `ESP32-S3 BOOK SORTING V2.7.0 READY (OCR-II + MFRC522-RFID + OMRON-E3Z + AI-PENDING-FIFO + NVS)`, tốc độ Serial `115200` baud.
- **Lọc nhiễu cảm biến & RFID:** Debounce có thể cấu hình (`5..200 ms`, mặc định `25 ms`; preset Omron E3Z-LS61 `15 ms` + Active LOW), bắt sườn lên (Rising Edge), khóa mù sau gạt/qua trạm, và đọc thẻ RFID MFRC522 không chặn (`60 ms/lần`, chống lặp UID theo `rfidCooldownMs`).
- **Hàng đợi FIFO qua từng trạm (`station1Queue` -> `station2Queue`):** Bảo toàn thứ tự vật lý của từng cuốn sách (`1R`, `2R`, `PASS`) khi đi từ Trạm 1 (`GPIO 18`) qua Cảm biến 1 (`GPIO 17`) đến Cảm biến 2 (`GPIO 16`).
- **Lưu cấu hình bền vững (Preferences NVS Flash):** Lưu góc đóng/mở mặc định của Servo 1 (`25°` / `125°`) và Servo 2 (`20°` / `85°`), cực tính cảm biến, tốc độ băng tải mặc định (`68`), thời gian giữ tay gạt, độ trễ trạm để không mất cấu hình khi mất điện.
- **Điều khiển non-blocking trong `loop()`:** Cập nhật đồng thời còi (`updateBuzzer()`), servo (`updateServos()`), deadtime động cơ (`updateConveyorDeadtime()`), đảo chiều trả sách lỗi (`startRejectReverse()`) và xử lý lệnh Serial từ PC (`handleCommand()`).

---

## 4. Giao thức Serial PC ↔ ESP32-S3 (`booksort/hardware/esp32_protocol.py`)

- **Baud rate:** `115200`
- **Nhóm lệnh quan trọng (`SERIAL_CRITICAL_CMDS` / `_CRITICAL_PREFIXES`):**
  - Phân loại & điều khiển thủ công: `1R`, `2R`, `PASS`, `M1R`, `M2R`, `MPASS`, `CANCEL`, `PENDING`, `CLEAR_QUEUE`
  - Băng tải & an toàn: `CONV_ON`, `CONV_OFF`, `CONV_PAUSE`, `REJECT_REV`, `REJECT_REV:...`, `ESTOP`, `RESET`
  - Cấu hình tham số: `SET_LIMITS:...`, `SET_DELAYS:...`, `S1_DELAY:...`, `S2_DELAY:...`, `SPEED:...`, `SWEEP_HOLD:...`, `REJECT_MS:...`, `DEBOUNCE:...`, `SENSOR_DEBOUNCE:...`, `SENSOR_PRESET:OMRON`, `SENSOR_PRESET:IR`, `RFID:ON`, `RFID:OFF`, `RFID_COOLDOWN:...`, `RFID_REINIT`, `RFID_TEST`
- **Sự kiện ESP32 gửi về PC (`classify_esp_line_event`):**
  - Kích hoạt trạm 1: `S`, `TRIG`, `TRIGGER`
  - Quẹt thẻ RFID: `RFID:<UID>`, `RFID_STATUS:...`
  - Gạt & qua trạm: `SWEEP_1R` / `SWEEP:1R`, `SWEEP_2R` / `SWEEP:2R`, `PASS_S1:2R`, `PASS_S1:PASS`, `DONE_1R`, `DONE_2R`, `DONE_PASS`
  - Trả sách (`REJECT`): `REJECT_START`, `DONE_REJECT`, `REJECT_STOP_HOLD:...`
  - Trạng thái & cảnh báo: `SENSORS:...` (trạng thái 3 cảm biến, cực tính, trạng thái băng tải, tốc độ...), `STATE:...`, `WARN:...`, `UNKNOWN_CMD:...`
