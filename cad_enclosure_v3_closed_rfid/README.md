# Vỏ Hộp Kín Tối Ưu Không Gian V3 + Tích Hợp RFID MFRC522 (ESP32-S3 + BTS7960)

Phiên bản **V3 Compact Closed** nâng cấp từ bản V2 Lite (`cad_enclosure_7x9_bts7960`), chuyển sang **vỏ kín đồng nhất chiều cao**, thu gọn kích thước tổng thể và tích hợp sẵn khay gắn module **RFID MFRC522 (RC522)** áp sát mặt trong nắp trên để quẹt thẻ trực tiếp lên mặt nắp.

---

## 1. So sánh kích thước V3 vs V2 Lite

| Thông số | V2 Lite (Bán hở) | V3 Closed + RFID (Vỏ kín) | Ghi chú |
| :--- | :--- | :--- | :--- |
| **Kích thước thân hộp** | `150.2 × 74.8 mm` | **`147.6 × 74.8 mm`** | Gọn hơn `2.6 mm` chiều ngang |
| **Tổng chiều dài (gồm tai 2020)** | `172.6 mm` | **`164.6 mm`** | Thu gọn tai bắt T-nut M4/M5 |
| **Chiều cao lắp ráp** | Bậc thang `27.8 / 37.0 mm` | **Phẳng đồng nhất `35.0 mm`** | Thấp hơn đỉnh BTS7960 cũ `2.0 mm` |
| **Số mảnh in 3D** | 3 mảnh (Đế + 2 nắp rời) | **3 mảnh (Đế + 1 nắp liền + thanh kẹp RFID)** | 100% không cần support |
| **Khối lượng nhựa ước tính** | — | **`~92.6 g` (@100% infill)** | Đế `64.7 g` + Nắp `26.7 g` + Thanh kẹp `1.2 g` |

---

## 2. Điểm tối ưu kỹ thuật trên V3

1. **Vỏ kín, cổng kết nối có cầu nối trên (Zero Support)**:
   - Thành hộp dày `2.0 mm`, bo góc `R3.0 mm`, có **4 trụ ốc M3 nằm ở 4 góc ngoài** (không chiếm diện tích khoang mạch).
   - Các lỗ **Jack DC 5.5 mm**, **Domino 4P Perfboard**, **Dual USB-C**, và **Khe ra dây Cảm biến / Servo** đều là cửa sổ kín viền trên, in 3D bắc cầu trực tiếp không cần support.
   - Riêng **Domino 4P BTS7960** dùng khe chữ U mở đỉnh để đưa dây công suất vào dễ dàng, khi đậy nắp sẽ kín hoàn toàn.
   - Mũi bảo vệ ăng-ten ESP32-S3 (`-Y`) giữ vách mỏng `1.6 mm` tránh suy hao sóng Wi-Fi/BLE.
2. **Tản nhiệt kín đáo cho BTS7960**:
   - Đáy dưới tản nhiệt có 5 khe thoát gió hẹp `2.2 mm` (nằm ngoài dải băng keo 2020 `Y = 25..45 mm`).
   - Thành hông `+X` và thành sau `+Y` khoang BTS7960 có các khe dọc `2.2 mm` vừa đủ đối lưu nhiệt mà vẫn giữ dáng hộp kín, chống bụi/vật lạ rơi vào.
3. **Khay gắn RFID MFRC522 (`39.5 × 59.8 mm`) áp sát mặt trong nắp**:
   - Đặt ở khoang trái phía trên **XL4015 & ESP32-S3**, cách xa tản nhiệt BTS7960 (`~58 mm`) và tránh hoàn toàn cụm chân cắm DuPont bên phải.
   - Trần nắp tại vùng quét thẻ được vát mỏng còn **`1.2 mm`** (`Z = 33.8 .. 35.0 mm`) giúp tăng độ nhạy đọc thẻ 13.56 MHz; mặt trên khắc chìm `0.3 mm` khung định vị vị trí quẹt thẻ.
   - Có rãnh thoát đầu cắm 8-pin hướng `+Y` và thanh kẹp **RFID_Clamp_Bar** bắt bằng **2 ốc M2.5** giữ chặt bo MFRC522.
   - Đảm bảo **khe hở không khí `>= 4.2 mm`** phía trên XL4015 và ESP32-S3 (đã kiểm tra va chạm 3D: **`0.000000 mm³`**).

---

## 3. Danh sách file & Thông số in 3D

- **Khay in gom sẵn (khuyên dùng)**: [Enclosure_V3_Print_Plate.3mf](Enclosure_V3_Print_Plate.3mf) *(Kích thước bàn in `212.4 × 172.0 mm`, vừa bàn `220 × 220 mm`, nắp đã lật úp sẵn tại `Z = 0`)*
- **File lẻ từng chi tiết**:
  - [Enclosure_V3_Base.stl](Enclosure_V3_Base.stl) / [Enclosure_V3_Base.3mf](Enclosure_V3_Base.3mf) — Thân hộp đáy
  - [Enclosure_V3_Lid_RFID.stl](Enclosure_V3_Lid_RFID.stl) / [Enclosure_V3_Lid_RFID.3mf](Enclosure_V3_Lid_RFID.3mf) — Nắp liền tích hợp khay MFRC522 *(đặt úp mặt trên xuống bàn in)*
  - [RFID_Clamp_Bar.stl](RFID_Clamp_Bar.stl) / [RFID_Clamp_Bar.3mf](RFID_Clamp_Bar.3mf) — Thanh kẹp cố định bo MFRC522
- **Script nguồn & Ảnh kiểm tra**:
  - [generate_v3_enclosure.py](generate_v3_enclosure.py) — Script Python tạo STL/3MF & kiểm tra va chạm
  - [preview_v3_enclosure.png](preview_v3_enclosure.png) — Ảnh kiểm tra 4 góc

**Thông số in 3D khuyến nghị**:
- **Vật liệu**: **PETG** hoặc **PLA+** (ưu tiên PETG nếu robot chạy lâu gần BTS7960).
- **Supports**: **OFF (Không cần support 100%)**.
- **Layer height**: `0.20 mm` | **Wall loops (Perimeters)**: `3–4` | **Infill**: `20–25%` Gyroid.

---

## 4. Thứ tự lắp ráp & Gợi ý đấu nối MFRC522

1. **Đặt mạch vào đế**: Lắp **BTS7960** lên 4 trụ góc (siết ốc M3), lắp **Perfboard 70×90** (2 ốc M3 bên phải + 2 chốt định vị bên trái).
2. **Gắn MFRC522 lên nắp**: Đặt bo **MFRC522** úp mặt ăng-ten vào hốc nắp trên (đầu 8-pin hướng về khe `+Y`), đặt `RFID_Clamp_Bar` đè lên lưng bo và siết nhẹ **2× ốc M2.5 × 6–8 mm**.
3. **Cắm dây & Đóng nắp**: Cắm dây SPI từ MFRC522 xuống ESP32-S3, đậy nắp phẳng lên thân hộp và siết **4× ốc M3 × 8–10 mm** ở 4 góc ngoài.

### Gợi ý đấu nối SPI cho MFRC522 trên ESP32-S3
*(Kiểm tra lại các chân trống trên firmware hiện tại trước khi hàn/cắm)*:
- `3.3V` → `3.3V` (tuyệt đối không cấp `5V` cho MFRC522)
- `GND` → `GND`
- `SCK`, `MOSI`, `MISO`, `SDA (SS)`, `RST` → Nối vào các chân GPIO trống trên ESP32-S3 (dùng header 90° hướng `+Y` để gập dây gọn trong khoang `4.2 mm`).
