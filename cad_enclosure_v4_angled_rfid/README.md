# Vỏ Hộp Kín V4.1 — Mặt Quẹt RFID Nghiêng 35° Thấp Gọn & Khoang BTS7960 + Jumper

Phiên bản **V4.1 Low-Profile Angled-RFID Console** giữ nguyên hoàn toàn **thân đế V4 (`Enclosure_V4_Base`)**, tinh gọn riêng **nắp trên** để giảm chiều cao tổng thể từ `60.0 mm` xuống còn **`52.5 mm`** (giảm `7.5 mm` chiều cao, tiết kiệm ~13% nhựa cho nắp).

---

## 1. Các điểm đã sửa & nâng cấp

1. **Mặt quẹt RFID MFRC522 nghiêng 35° hướng về người dùng (`-Y`)**:
   - Bo **MFRC522 (`59.8 × 39.5 mm`)** đặt nằm ngang trên mặt vát **35°** thoải vừa tầm tay quẹt thẻ (thay vì nằm phẳng song song thanh nhôm 2020), có khung khắc chìm `0.3 mm` định vị vị trí quẹt thẻ.
2. **Hết cấn thạch anh (HC-49S 27.12 MHz) trên MFRC522**:
   - Hai rãnh trượt chữ C bên trong nắp có gờ đỡ nâng mặt bo MFRC522 lùi vào **`4.2 mm`** so với cửa sổ nắp (cửa sổ vát mỏng **`1.2 mm`**, tổng khoảng cách thẻ–PCB là `5.4 mm`), tránh hoàn toàn cục thạch anh `3.5–4.0 mm`.
   - Thanh chốt **`RFID_Retainer_Clip`** bắt **2 ốc M2.5** ở mép dưới với 2 tai chặn hai bên (tránh hoàn toàn ESP32-S3 ở giữa), kèm rãnh thoát dây 8-pin (`24 mm`) bên phải.
3. **Vừa khít chiều cao cho tản nhiệt nhôm BTS7960 + chân jumper đứng**:
   - **Thân đáy (`26.0 mm` — giữ nguyên)**: Khoang thoáng `16.0 mm` dưới mạch BTS7960 (`BTS_PCB_Z0 = 18.0 mm`) cho khối tản nhiệt nhôm `32 × 32 × 15 mm`.
   - **Nắp trên thấp gọn (`Z = 26.0 .. 52.5 mm`, lòng trong `50.5 mm`)**: Vừa khít chiều cao cho cụm **header 8-pin đứng + đầu cái DuPont + dây uốn (`Z = 46.0 mm`)** của BTS7960 với **`4.5 mm`** khoảng hở an toàn phía trên.
4. **In 3D lật úp (Zero Support)**:
   - Đỉnh nắp phẳng tại **`Z = 52.5 mm`** — lật úp mặt trên xuống bàn in (`Z_bed = 0`), giữ nguyên lớp `0.20 mm` (hoặc `0.16 mm` cho mặt vát `35°` mượt hơn).

---

## 2. Kích thước tổng thể & Danh sách file

- **Kích thước thân hộp lắp ráp**: `147.6 × 74.8 × 52.5 mm` (tổng dài gồm 2 tai bắt T-nut 2020: `164.6 mm`).
- **Khay in gom sẵn (khuyên dùng)**: [Enclosure_V4_Print_Plate.3mf](Enclosure_V4_Print_Plate.3mf) *(Bàn in `173.9 × 172.0 mm`, vừa mọi máy `180 × 180 mm` / `220 × 220 mm`, nắp đã lật úp sẵn)*
- **File lẻ từng chi tiết (STL & 3MF)**:
  - [Enclosure_V4_Base.stl](Enclosure_V4_Base.stl) / [Enclosure_V4_Base.3mf](Enclosure_V4_Base.3mf) (`57.3 g` @100%) — Thân hộp đáy *(giữ nguyên)*
  - [Enclosure_V4_Lid_Console.stl](Enclosure_V4_Lid_Console.stl) / [Enclosure_V4_Lid_Console.3mf](Enclosure_V4_Lid_Console.3mf) (`46.9 g` @100%) — Nắp nghiêng 35° thấp gọn *(in úp mặt trên xuống bàn)*
  - [RFID_Retainer_Clip.stl](RFID_Retainer_Clip.stl) / [RFID_Retainer_Clip.3mf](RFID_Retainer_Clip.3mf) (`0.7 g` @100%) — Thanh chốt giữ bo MFRC522
- **Script nguồn & Ảnh kiểm tra**:
  - [generate_v4_enclosure.py](generate_v4_enclosure.py) — Script tạo STL/3MF & kiểm tra va chạm (`Total collision volume: 0.000000 mm^3`)
  - [preview_v4_enclosure.png](preview_v4_enclosure.png) — Ảnh kiểm tra 4 góc (tổng thể, mặt cắt ngang thạch anh & jumper BTS7960, lòng đáy, hướng đặt in nắp)

---

## 3. Thông số in 3D & Lắp ráp nhanh

- **Vật liệu**: **PETG** hoặc **PLA+** | **Supports**: **OFF** | **Layer height**: `0.20 mm` | **Walls**: `3–4` | **Infill**: `20–25%` Gyroid.
- **Lắp ráp**:
  1. Gắn **BTS7960** (4 ốc M3) và **Perfboard 70×90** (2 ốc M3 bên phải + 2 chốt trái) vào thân đáy; cắm sẵn dây jumper BTS7960 và dây SPI cho RFID.
  2. Trượt bo **MFRC522** (mặt ăng-ten hướng ra ngoài cửa sổ nắp) vào rãnh 45° của nắp, đặt `RFID_Retainer_Clip` vào 2 trụ M2.5 bên dưới và siết **2× ốc M2.5 × 6 mm**.
  3. Cắm dây SPI vào MFRC522 qua khe phải `24 mm`, đậy nắp lên thân đáy và siết **4× ốc M3 × 8–10 mm** ở 4 góc ngoài.
