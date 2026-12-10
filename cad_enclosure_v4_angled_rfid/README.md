# Vỏ Hộp Kín V5 — Nắp Vòm Đồng Nhất Bo Tròn Toàn Bộ Cạnh & Khay RFID Rời (0% Support)

Phiên bản **V5 (Unified Smooth-Filleted 2-Part Lid)** khắc phục triệt để lỗ hở tam giác tại vách giữa, gân tai ốc thò ra ngoài và các cạnh sắc trên nắp, đồng thời giữ nguyên hoàn toàn **thân đế V4 (`Enclosure_V4_Base`)** (và vẫn lắp vừa cả đế **V3**).

---

## 1. Các lỗi đã xử lý triệt để

1. **Xóa sổ hoàn toàn lỗ hở tam giác tại `X = 92.2 mm`**:
   - Chuyển toàn bộ nắp sang **1 biên dạng vát 45° đồng nhất** xuyên suốt chiều ngang `147.6 mm` (từ `Z = 26..33 mm` thẳng đứng rồi vát `45°` lên đỉnh `Z = 62.5 mm`), không còn bậc giật cấp giữa khoang Control và khoang BTS7960.
2. **Bo tròn & vát cạnh toàn bộ ngoại thất**:
   - Bo tròn 4 góc đứng `R3.0 mm` khớp thân đế.
   - Bo cung tròn `R2.0 mm` tại mép gấp mặt trước, `R2.5 mm` tại sống đỉnh `45°`, vát chamfer `45°` (`2.0 mm`) quanh viền trần trên, và bo `R1.5 mm` góc mũi ăng-ten.
3. **4 tai ốc góc mọc mượt từ vách đứng `Z = 26..33 mm` (0% Tree Support)**:
   - Tất cả 4 gân vát `45°` của tai ốc góc nằm trọn bên trong vùng thành thẳng đứng `Z <= 32.0 mm` (dưới mép gấp), hoàn toàn không lơ lửng, không chọc xuyên qua mặt nghiêng.
4. **Tách đúng 2 part hợp lý (0% Support)**:
   - **[Lid_V5_Hood.stl](Lid_V5_Hood.stl)** (`53.8 g` @100%): Nắp liền khối bo vát cạnh (`Z = 26..62.5 mm`, lòng trong `60.5 mm` rất thoáng cho cụm jumper đứng BTS7960 `46 mm`), mặt trong vát mỏng `1.2 mm` tại vùng RFID và có sẵn 2 ray 45° mọc từ trần ra.
   - **[RFID_Tray.stl](RFID_Tray.stl)** (`3.4 g` @100%): Khay giữ bo **MFRC522** in phẳng trên bàn `Z = 0`, nâng bo lùi **`4.0 mm`** (tránh hoàn toàn thạch anh `3.8 mm`), có khe hở cho header 8-pin SPI, bắt lên 2 ray trong nắp bằng **2× ốc M2.5**.

---

## 2. Danh sách file sẵn sàng in 3D

- **Khay in gom sẵn 2 mảnh nắp (khuyên dùng, Supports: OFF)**: [Enclosure_V5_Lid_Print_Plate.3mf](Enclosure_V5_Lid_Print_Plate.3mf) *(Bàn in `153.2 × 133.7 mm`, vừa mọi máy in)*
- **File lẻ (STL & 3MF)**:
  - [Lid_V5_Hood.stl](Lid_V5_Hood.stl) / [Lid_V5_Hood.3mf](Lid_V5_Hood.3mf) — Nắp liền khối bo tròn *(in úp mặt đỉnh phẳng xuống bàn)*
  - [RFID_Tray.stl](RFID_Tray.stl) / [RFID_Tray.3mf](RFID_Tray.3mf) — Khay gắn MFRC522 bên trong *(in nằm phẳng)*
  - [Enclosure_V4_Base.stl](Enclosure_V4_Base.stl) / [Enclosure_V4_Base.3mf](Enclosure_V4_Base.3mf) — Thân đế dưới V4 *(giữ nguyên)*
- **Ảnh kiểm tra**: [preview_v4_enclosure.png](preview_v4_enclosure.png) & [audit_closeup_v5.png](audit_closeup_v5.png)
- **Script nguồn**: [generate_v4_enclosure.py](generate_v4_enclosure.py)

---

## 3. Thông số in & Lắp ráp nhanh

- **Slicer**: **Supports: OFF** | **Layer height**: `0.20 mm` | **Walls**: `3–4` | **Infill**: `20–25%` Gyroid | **Vật liệu**: PETG / PLA+.
- **Lắp ráp**:
  1. Đặt bo **MFRC522** vào `RFID_Tray`, cắm sẵn dây SPI, đặt `RFID_Tray` lên 2 ray 45° bên trong `Lid_V5_Hood` và siết **2× ốc M2.5 × 6 mm**.
  2. Đậy `Lid_V5_Hood` lên thân đế (`Enclosure_V4_Base` hoặc đế V3) và siết **4× ốc M3 × 8–10 mm** ở 4 góc ngoài.
