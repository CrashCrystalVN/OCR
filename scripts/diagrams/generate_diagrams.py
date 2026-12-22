#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generate_diagrams.py - Tạo sơ đồ khối hệ thống và sơ đồ nối dây + bố trí băng tải (300 DPI)
để chèn trực tiếp vào Báo cáo kết quả KHKT và Poster điện tử.

Mọi thông số GPIO và kích thước đều khớp 100% với `esp32_firmware/esp32_firmware.ino`
và số đo thực tế nhóm đã cung cấp. Không chèn tên trường, tên học sinh, URL hay mã QR.
"""

import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Rectangle

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_DIR = os.path.join(BASE_DIR, "diagrams")
os.makedirs(OUT_DIR, exist_ok=True)

plt.rcParams["font.family"] = "sans-serif"
plt.rcParams["font.sans-serif"] = ["Segoe UI", "Arial", "DejaVu Sans"]


def _box(ax, x, y, w, h, title, body="", fc="#F8FAFC", ec="#334155", title_color="#0F172A", lw=1.6, fs_title=9.5, fs_body=8.0):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.02,rounding_size=0.12",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=3
    )
    ax.add_patch(patch)
    if body:
        ax.text(x + w / 2, y + h * 0.68, title, ha="center", va="center",
                fontsize=fs_title, fontweight="bold", color=title_color, zorder=4)
        ax.text(x + w / 2, y + h * 0.30, body, ha="center", va="center",
                fontsize=fs_body, color="#334155", linespacing=1.25, zorder=4)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center",
                fontsize=fs_title, fontweight="bold", color=title_color, zorder=4)


def _arrow(ax, x1, y1, x2, y2, label="", color="#334155", rad=0.0, lx_off=0.0, ly_off=0.16, lw=1.5):
    arr = FancyArrowPatch(
        (x1, y1), (x2, y2),
        arrowstyle="-|>,head_length=6,head_width=3.8",
        connectionstyle=f"arc3,rad={rad}",
        color=color, linewidth=lw, zorder=5
    )
    ax.add_patch(arr)
    if label:
        mx, my = (x1 + x2) / 2 + lx_off, (y1 + y2) / 2 + ly_off
        ax.text(mx, my, label, ha="center", va="center", fontsize=7.6,
                fontweight="bold", color=color,
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.9), zorder=6)


def draw_block_diagram():
    fig, ax = plt.subplots(figsize=(13.5, 7.2), dpi=300)
    ax.set_xlim(0, 14)
    ax.set_ylim(0, 7.6)
    ax.axis("off")

    ax.text(7.0, 7.28, "SƠ ĐỒ KHỐI TỔNG THỂ HỆ THỐNG PHÂN LOẠI SÁCH AI",
            ha="center", va="center", fontsize=13.5, fontweight="bold", color="#0F172A")
    ax.text(7.0, 6.96, "Kiến trúc điều khiển nhúng ESP32-S3 (FIFO) kết hợp AI Hybrid 2 tầng & Quản trị Thư viện số",
            ha="center", va="center", fontsize=9.2, color="#475569")

    # Vùng nền 3 lớp
    ax.add_patch(FancyBboxPatch((0.25, 0.55), 3.7, 6.05, boxstyle="round,pad=0.04,rounding_size=0.18",
                                fc="#F0F9FF", ec="#7DD3FC", lw=1.2, ls="--", zorder=1))
    ax.text(2.1, 6.40, "1. LỚP CẢM BIẾN & THU NHẬN", ha="center", fontsize=8.8, fontweight="bold", color="#0369A1")

    ax.add_patch(FancyBboxPatch((4.25, 0.55), 5.3, 6.05, boxstyle="round,pad=0.04,rounding_size=0.18",
                                fc="#EEF2FF", ec="#A5B4FC", lw=1.2, ls="--", zorder=1))
    ax.text(6.9, 6.40, "2. LỚP XỬ LÝ AI & ĐIỀU KHIỂN", ha="center", fontsize=8.8, fontweight="bold", color="#3730A3")

    ax.add_patch(FancyBboxPatch((9.85, 0.55), 3.9, 6.05, boxstyle="round,pad=0.04,rounding_size=0.18",
                                fc="#ECFDF5", ec="#6EE7B7", lw=1.2, ls="--", zorder=1))
    ax.text(11.8, 6.40, "3. LỚP CHẤP HÀNH & SỐ HÓA", ha="center", fontsize=8.8, fontweight="bold", color="#047857")

    # Cột 1: Cảm biến & Camera
    _box(ax, 0.5, 4.75, 3.2, 1.3, "Camera (Redmi Note 13 Pro 5G)",
         "Camo Studio qua Wi-Fi\n1080p Full HD • 30 fps", fc="#FFFFFF", ec="#0284C7", title_color="#0369A1")
    _box(ax, 0.5, 2.85, 3.2, 1.4, "3 Cảm biến IR E18-D80NK (PNP)",
         "S0 (Trạm quét) • S1 (Ngăn 1) • S2 (Ngăn 2)\nHạ áp 5V → 3,3V (10 kΩ / 20 kΩ)", fc="#FFFFFF", ec="#0284C7", title_color="#0369A1")
    _box(ax, 0.5, 0.90, 3.2, 1.45, "Khối Nguồn 12V / 5V",
         "Adapter 12V 10A → BTS7960 (12V)\nXL4015 hạ áp 5V → ESP32, Servo, IR", fc="#FFFBEB", ec="#D97706", title_color="#B45309")

    # Cột 2: Phần mềm AI & ESP32-S3
    _box(ax, 4.55, 4.45, 4.7, 1.6, "Phần mềm Máy tính (ui_modern.py)",
         "Tầng 1: EasyOCR cục bộ (đa góc, lọc ERR_OCR_NOISE, fallback)\nTầng 2: Gemini Vision Cloud (cứu ca khó; Auto-Offline 60s)\nMode 3 trọng tâm + Google Books API & PPDVN",
         fc="#FFFFFF", ec="#4F46E5", title_color="#312E81", fs_body=7.7)
    _box(ax, 4.55, 2.35, 4.7, 1.55, "Vi điều khiển ESP32-S3 N16R8 (Firmware V2.1)",
         "2 Hàng đợi FIFO độc lập (1R, 2R) • Pause-aware Timeout\nDebounce cảm biến 20 ms • Phát hiện kẹt > 4 s\nLưu cấu hình NVS Flash • Dừng khẩn cấp ESTOP",
         fc="#FFFFFF", ec="#4F46E5", title_color="#312E81", fs_body=7.7)
    _box(ax, 4.55, 0.85, 4.7, 1.05, "Cơ sở dữ liệu cục bộ",
         "scan_log.csv • inventory.json • learned_books.json\nbook_metadata_cache.json • debug_errors.log",
         fc="#F8FAFC", ec="#64748B", title_color="#1E293B", fs_body=7.6)

    # Cột 3: Cơ cấu chấp hành & Dashboard
    _box(ax, 10.1, 4.70, 3.4, 1.35, "Dashboard Thư viện số",
         "Web trực tiếp (cổng 8080)\nKPI, biểu đồ, giám sát FIFO, xuất CSV",
         fc="#FFFFFF", ec="#059669", title_color="#065F46")
    _box(ax, 10.1, 2.85, 3.4, 1.35, "2 Servo TD-8120MG (20 kg)",
         "Servo 1 (GPIO 11) → Ngăn 1R\nServo 2 (GPIO 9) → Ngăn 2R\nSách còn lại đi thẳng (PASS)",
         fc="#FFFFFF", ec="#059669", title_color="#065F46", fs_body=7.8)
    _box(ax, 10.1, 0.90, 3.4, 1.45, "Băng tải mô phỏng (98,5×20 cm)",
         "Driver BTS7960 (GPIO 3, 8)\nĐộng cơ GB37 200 rpm • Lô Ø30 mm\nCòi báo Buzzer (GPIO 14)",
         fc="#FFFFFF", ec="#059669", title_color="#065F46", fs_body=7.8)

    # Mũi tên luồng tín hiệu
    _arrow(ax, 3.7, 5.40, 4.55, 5.40, "Khung hình", "#0284C7", ly_off=0.22)
    _arrow(ax, 3.7, 3.45, 4.55, 3.25, "Tín hiệu 3,3V", "#0284C7", ly_off=0.22)
    _arrow(ax, 3.7, 1.60, 4.55, 2.65, "5V", "#D97706", ly_off=0.18)
    # Serial 2 chiều giữa ESP32 và PC
    _arrow(ax, 6.2, 3.90, 6.2, 4.45, "UART 'S' / WARN", "#4F46E5", lx_off=-0.85, ly_off=0.0)
    _arrow(ax, 7.6, 4.45, 7.6, 3.90, "1R / 2R / PASS", "#4F46E5", lx_off=0.85, ly_off=0.0)
    # PC -> DB & Dashboard
    _arrow(ax, 9.25, 5.35, 10.1, 5.35, "Ghi log", "#059669", ly_off=0.20)
    _arrow(ax, 4.95, 4.45, 4.95, 1.90, "", "#64748B", rad=0.25)
    # ESP32 -> Servo & BTS7960
    _arrow(ax, 9.25, 3.30, 10.1, 3.50, "PWM 50Hz", "#059669", ly_off=0.20)
    _arrow(ax, 9.25, 2.75, 10.1, 1.75, "PWM + Còi", "#059669", ly_off=0.20)

    ax.text(7.0, 0.22, "Hình 1. Sơ đồ khối tổng thể hệ thống (Hình do nhóm học sinh tự thực hiện bằng phần mềm Python/Matplotlib).",
            ha="center", va="center", fontsize=8.5, style="italic", color="#475569")

    out = os.path.join(OUT_DIR, "so_do_khoi_he_thong.png")
    plt.tight_layout(pad=0.3)
    plt.savefig(out, dpi=300, facecolor="white")
    plt.close(fig)
    return out


def draw_wiring_and_layout():
    fig = plt.figure(figsize=(13.5, 8.6), dpi=300)
    gs = fig.add_gridspec(2, 1, height_ratios=[1.22, 1.0], hspace=0.22)

    # ===== PHẦN A: SƠ ĐỒ NỐI DÂY GPIO ESP32-S3 =====
    ax1 = fig.add_subplot(gs[0])
    ax1.set_xlim(0, 14)
    ax1.set_ylim(0, 5.2)
    ax1.axis("off")

    ax1.text(7.0, 4.95, "SƠ ĐỒ NỐI DÂY ESP32-S3 & BỐ TRÍ KÍCH THƯỚC BĂNG TẢI MÔ PHỎNG (98.5 × 20.0 cm)",
             ha="center", va="center", fontsize=12.5, fontweight="bold", color="#0F172A")
    ax1.text(7.0, 4.63, "A. Sơ đồ kết nối chân GPIO & RFID MFRC522 (khớp esp32_firmware.ino V2.7.0)",
             ha="center", va="center", fontsize=9.5, fontweight="bold", color="#1E3A8A")

    # Khối bên trái: 3 Cảm biến OMRON E3Z-LS61, Adapter 12V + 2x XL4015
    _box(ax1, 0.25, 3.15, 3.25, 1.18, "3 Cảm biến OMRON E3Z-LS61",
         "S0 (GPIO 18) | S1 (GPIO 17) | S2 (GPIO 16)\nNguồn 12V • NPN Open-Collector (3.3V)", fc="#E0F2FE", ec="#0284C7", title_color="#075985")
    _box(ax1, 0.25, 1.72, 3.25, 1.15, "Adapter 12V 10A",
         "12V trực tiếp → BTS7960 & 3 Cảm biến\n12V vào → 2× Mạch hạ áp XL4015", fc="#FEF3C7", ec="#D97706", title_color="#92400E")
    _box(ax1, 0.25, 0.30, 3.25, 1.12, "2× XL4015 (5V & 5–6V)",
         "XL4015 #1 (5V) → ESP32 & Buzzer (3.3V RFID)\nXL4015 #2 (5–6V) + Tụ lọc → 2 Servo", fc="#FEF3C7", ec="#D97706", title_color="#92400E")

    # Khối trung tâm ESP32-S3 (mở rộng bề ngang 4.8 để chia 2 cột trái/phải tuyệt đối không chồng chữ)
    _box(ax1, 4.45, 0.45, 4.90, 3.85, "", fc="#EEF2FF", ec="#4338CA", lw=2.0)
    ax1.text(6.90, 4.02, "ESP32-S3 N16R8", ha="center", va="center", fontsize=11.0, fontweight="bold", color="#1E1B4B", zorder=5)
    ax1.text(6.90, 3.70, "(USB Serial 115200 ↔ Laptop)", ha="center", va="center", fontsize=8.0, color="#4338CA", zorder=5)
    ax1.plot([6.85, 6.85], [0.65, 3.45], color="#C7D2FE", lw=1.0, ls="--", zorder=4)

    left_pins = [
        (3.25, "GPIO 18 ← IR S0 (Camera)"),
        (2.75, "GPIO 17 ← IR S1 (1R)"),
        (2.25, "GPIO 16 ← IR S2 (2R)"),
        (1.65, "GPIO 10,12,13,15,4 ↔ RFID RC522"),
        (1.05, "5V / GND ← XL4015"),
    ]
    right_pins = [
        (3.20, "GPIO 11 → Servo 1 (1R)"),
        (2.65, "GPIO 9  → Servo 2 (2R)"),
        (2.05, "GPIO 3  → BTS7960 LPWM"),
        (1.50, "GPIO 8  → BTS7960 RPWM"),
        (0.92, "GPIO 14 → Còi Buzzer"),
    ]
    for py, txt in left_pins:
        ax1.text(4.62, py, txt, ha="left", va="center", fontsize=7.6, color="#0F172A", family="Consolas", zorder=5)
    for py, txt in right_pins:
        ax1.text(9.18, py, txt, ha="right", va="center", fontsize=7.6, color="#0F172A", family="Consolas", zorder=5)

    # Khối chấp hành bên phải
    _box(ax1, 10.30, 3.00, 3.45, 1.30, "2 Servo TD-8120MG (20 kg)",
         "PWM 50 Hz (14-bit LEDC)\nNguồn 5V từ XL4015 • Góc nghỉ lưu NVS", fc="#ECFDF5", ec="#059669", title_color="#065F46")
    _box(ax1, 10.30, 1.50, 3.45, 1.25, "Driver BTS7960 → Động cơ GB37",
         "Nguồn lực 12V từ Adapter • R_EN, L_EN → 3,3V\nGB37 200 rpm 555 • Lô kéo Ø30 mm", fc="#ECFDF5", ec="#059669", title_color="#065F46")
    _box(ax1, 10.30, 0.35, 3.45, 0.90, "Còi báo Buzzer (2500 Hz)",
         "Cảnh báo quét, gạt, quá hạn FIFO, kẹt", fc="#FFF1F2", ec="#E11D48", title_color="#9F1239")

    # Đường nối trái -> ESP32
    _arrow(ax1, 3.50, 3.60, 4.45, 2.75, "3,3V", "#0284C7", ly_off=0.22)
    _arrow(ax1, 1.88, 1.72, 1.88, 1.42, "12V", "#D97706", lx_off=0.35, ly_off=0.0)
    _arrow(ax1, 3.50, 0.88, 4.45, 1.10, "5V", "#D97706", ly_off=0.22)
    # Đường nối ESP32 -> Phải
    _arrow(ax1, 9.35, 3.15, 10.30, 3.60, "GPIO 11, 9", "#059669", ly_off=0.22)
    _arrow(ax1, 9.35, 1.85, 10.30, 2.10, "GPIO 3, 8", "#059669", ly_off=0.22)
    _arrow(ax1, 9.35, 0.92, 10.30, 0.80, "GPIO 14", "#E11D48", ly_off=0.22)

    # ===== PHẦN B: HÌNH CHIẾU BẰNG KÍCH THƯỚC BĂNG TẢI =====
    ax2 = fig.add_subplot(gs[1])
    ax2.set_xlim(-5, 108)
    ax2.set_ylim(-14, 34)
    ax2.axis("off")

    ax2.text(51.5, 31.8, "B. Bố trí hình học băng tải mô phỏng (Hình chiếu bằng — đơn vị: cm)",
             ha="center", va="center", fontsize=9.5, fontweight="bold", color="#1E3A8A")

    # Thân băng tải: dài 98.5 cm, rộng 20 cm (x: 0..98.5, y: 4..24)
    ax2.add_patch(Rectangle((0, 4), 98.5, 20, facecolor="#1E293B", edgecolor="#0F172A", lw=2.0, zorder=2))
    # 2 lô kéo Ø30 mm (3 cm) ở 2 đầu
    ax2.add_patch(Rectangle((-2.2, 3.5), 2.2, 21, facecolor="#94A3B8", edgecolor="#334155", lw=1.2, zorder=3))
    ax2.add_patch(Rectangle((98.5, 3.5), 2.2, 21, facecolor="#94A3B8", edgecolor="#334155", lw=1.2, zorder=3))

    # Mũi tên chiều chạy sách
    _arrow(ax2, 4, 14, 15, 14, "", "#38BDF8", lw=2.4)
    ax2.text(9.5, 17.5, "Chiều chạy", ha="center", va="center", fontsize=8.0, fontweight="bold", color="#7DD3FC", zorder=5)

    # Các vị trí S0 = 20.0, S1 = 42.0 (+22.0), S2 = 75.5 (+33.5), Cuối = 98.5 (+23.0)
    pts = [
        (20.0, "S0 (Camera + IR)\nGPIO 18", "#38BDF8"),
        (42.0, "S1 (Tâm Servo 1)\n1R • GPIO 11", "#F59E0B"),
        (75.5, "S2 (Tâm Servo 2)\n2R • GPIO 9", "#10B981"),
    ]
    for px, lbl, col in pts:
        ax2.plot([px, px], [2.5, 25.5], color=col, ls="--", lw=1.5, zorder=4)
        ax2.scatter([px], [24.0], color=col, s=55, zorder=6, edgecolors="white", linewidths=1.0)
        ax2.text(px, 27.6, lbl, ha="center", va="center", fontsize=7.8, fontweight="bold", color="#0F172A")

    # Vẽ cánh tay gạt 26 cm (minh họa góc mở gạt sách về ngăn phía dưới)
    ax2.plot([42.0, 58.0], [24.0, 5.5], color="#F59E0B", lw=3.2, zorder=5)
    ax2.plot([75.5, 91.5], [24.0, 5.5], color="#10B981", lw=3.2, zorder=5)
    ax2.text(60.0, 17.8, "Tay gạt 26 cm\n(28 cm tới trục)", ha="center", va="center",
             fontsize=7.3, color="#FEF3C7", fontweight="bold", zorder=6)

    # Nhãn 3 ngăn phân loại
    _box(ax2, 36.0, -5.8, 24.5, 6.2, "Ngăn 1 (1R)", fc="#E0F2FE", ec="#0284C7", title_color="#0369A1", fs_title=8.2)
    _box(ax2, 69.5, -5.8, 24.5, 6.2, "Ngăn 2 (2R)", fc="#FEF3C7", ec="#D97706", title_color="#92400E", fs_title=8.2)
    _box(ax2, 99.8, 8.5, 8.0, 11.0, "Ngăn 3\n(PASS)", fc="#ECFDF5", ec="#059669", title_color="#065F46", fs_title=7.8)

    # Đường gióng kích thước phía dưới (y = -9.5)
    segs = [(0, 20.0, "20.0 cm"), (20.0, 42.0, "22.0 cm"), (42.0, 75.5, "33.5 cm (S0→S2: 55.5 cm)"), (75.5, 98.5, "23.0 cm")]
    for x1, x2, txt in segs:
        ax2.annotate("", xy=(x2, -9.0), xytext=(x1, -9.0),
                     arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.2))
        ax2.text((x1 + x2) / 2, -11.4, txt, ha="center", va="center", fontsize=7.8, fontweight="bold", color="#0F172A")

    # Chú thích chiều rộng 20 cm bên trái
    ax2.annotate("", xy=(-3.8, 24), xytext=(-3.8, 4),
                 arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.2))
    ax2.text(-4.5, 14, "20 cm", ha="right", va="center", fontsize=7.8, fontweight="bold", color="#0F172A", rotation=90)

    out = os.path.join(OUT_DIR, "so_do_noi_day_va_bo_tri.png")
    plt.savefig(out, dpi=300, facecolor="white", bbox_inches="tight", pad_inches=0.25)
    plt.close(fig)
    return out


if __name__ == "__main__":
    p1 = draw_block_diagram()
    p2 = draw_wiring_and_layout()
    print("Da tao:", p1)
    print("Da tao:", p2)
