import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon

plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diagrams", "luu_do_thuat_toan_tin_hoc.png")


def draw_oval(ax, cx, cy, w, h, text, fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=9.0):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle=f"round,pad=0,rounding_size={h / 2}",
        facecolor=fc, edgecolor=ec, linewidth=1.8, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5)


def draw_rect(ax, cx, cy, w, h, text, fc="#EFF6FF", ec="#1D4ED8", tc="#0F172A", fs=8.3):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle="round,pad=0,rounding_size=0.14",
        facecolor=fc, edgecolor=ec, linewidth=1.6, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.28)


def draw_io(ax, cx, cy, w, h, text, skew=0.38, fc="#F0FDFA", ec="#0F766E", tc="#134E4A", fs=8.3):
    pts = [
        (cx - w / 2 + skew, cy + h / 2),
        (cx + w / 2 + skew, cy + h / 2),
        (cx + w / 2 - skew, cy - h / 2),
        (cx - w / 2 - skew, cy - h / 2),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.6, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.25)


def draw_diamond(ax, cx, cy, w, h, text, fc="#FEF3C7", ec="#B45309", tc="#78350F", fs=8.1):
    pts = [
        (cx, cy + h / 2),
        (cx + w / 2, cy),
        (cx, cy - h / 2),
        (cx - w / 2, cy),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.6, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5, linespacing=1.2)


def draw_arrow(ax, x1, y1, x2, y2, label="", lx=None, ly=None, col="#334155", rad=0.0):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(
            arrowstyle="-|>", color=col, lw=1.45, mutation_scale=13,
            connectionstyle=f"arc3,rad={rad}" if rad else "arc3,rad=0"
        ),
        zorder=3
    )
    if label:
        tx = (x1 + x2) / 2 if lx is None else lx
        ty = (y1 + y2) / 2 if ly is None else ly
        ax.text(
            tx, ty, label, ha="center", va="center", fontsize=7.6, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.92), zorder=6
        )


def draw_poly_arrow(ax, pts, label="", lx=0, ly=0, col="#334155"):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if len(pts) > 2:
        ax.plot(xs[:-1], ys[:-1], color=col, lw=1.45, zorder=3)
    ax.annotate(
        "", xy=pts[-1], xytext=pts[-2],
        arrowprops=dict(arrowstyle="-|>", color=col, lw=1.45, mutation_scale=13),
        zorder=3
    )
    if label:
        ax.text(
            lx, ly, label, ha="center", va="center", fontsize=7.6, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.92), zorder=6
        )


def build_flowchart():
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    fig, ax = plt.subplots(figsize=(12.5, 16.5), dpi=300)
    ax.set_xlim(0, 14)
    ax.set_ylim(-0.6, 18.6)
    ax.axis("off")

    # Title
    ax.text(7.0, 18.20, "LƯU ĐỒ THUẬT TOÁN XỬ LÝ & PHÂN LOẠI SÁCH (CHUẨN TIN HỌC)",
            ha="center", va="center", fontsize=13.2, fontweight="bold", color="#0F172A")
    ax.text(7.0, 17.82, "Hệ thống BookSort AI • Firmware V2.7.0 (ESP32-S3 + RFID MFRC522) • AI Hybrid 2 tầng khóa JSON",
            ha="center", va="center", fontsize=9.0, color="#475569")

    # Main vertical spine x = 5.6
    X0 = 5.6

    # 1. Start & Init & Read
    draw_oval(ax, X0, 17.15, 2.5, 0.62, "BẮT ĐẦU")
    draw_rect(ax, X0, 16.05, 5.2, 0.78, "Khởi tạo ESP32-S3 (V2.7.0), Camera,\nEasyOCR, NVS Flash & SQLite WAL")
    draw_io(ax, X0, 14.82, 5.0, 0.74, "Đọc cảm biến S0 (GPIO 18)\n& đầu đọc thẻ RFID MFRC522 (SPI)")
    draw_diamond(ax, X0, 13.45, 3.6, 1.05, "Có sách tại S0?")

    # Loop back S0 == Sai
    draw_poly_arrow(ax, [(X0 - 1.8, 13.45), (1.45, 13.45), (1.45, 14.82), (X0 - 2.68, 14.82)],
                    label="Sai", lx=2.3, ly=13.65, col="#64748B")

    # 2. Capture & Tier 0 pHash
    draw_rect(ax, X0, 12.05, 4.9, 0.76, "Dừng ổn định (Stop & Go)\n& Chụp khung hình bìa sách")
    draw_rect(ax, X0, 10.90, 4.9, 0.70, "Tầng 0: Tính dấu vân tay ảnh pHash\n(< 10 ms)")
    draw_diamond(ax, X0, 9.60, 3.6, 1.05, "Khớp pHash lặp?")

    # 3. Tier 1 Local OCR (Right-center branch or down)
    draw_rect(ax, X0, 8.15, 5.1, 0.80, "Tầng 1 (Cục bộ): Khóa ROI 52%, tách nền\nCIE-Lab, EasyOCR + Fast-Rule")
    draw_diamond(ax, X0, 6.75, 3.8, 1.08, "Đủ tin cậy &\nkhông cờ nhiễu?")

    # 4. Tier 2 Cloud AI (Right branch x = 11.1)
    X2 = 11.1
    draw_diamond(ax, X2, 6.75, 3.5, 1.12, "Có mạng &\nkhông Offline 60s?")
    draw_rect(ax, X2, 5.15, 4.2, 0.84, "Tầng 2 (Cloud AI): OpenRouter / Gemini\n(khóa đầu ra JSON 14 trường cơ bản)")
    draw_rect(ax, X2, 8.35, 4.0, 0.76, "Tự ngắt Cloud 60s\n→ Dùng kết quả cục bộ Tầng 1", fc="#FFF7ED", ec="#C2410C", tc="#7C2D12")

    # 5. Validate Book & Mode 1/3/6 Rules
    draw_diamond(ax, X0, 5.15, 4.0, 1.12, "Sách hợp lệ &\nđúng Mode 1 / 3 / 6?")

    # Reject branch (Left x = 1.85)
    XL = 1.75
    draw_io(ax, XL, 5.15, 2.55, 0.86, "Xuất REJECT_REV /\nSTOP & Còi 2500Hz", skew=0.25, fc="#FEF2F2", ec="#DC2626", tc="#7F1D1D", fs=8.0)

    # 6. Save DB & Send UART
    draw_rect(ax, X0, 3.72, 5.2, 0.76, "Ghi bản quét + metadata_json vào SQLite WAL\n(Đồng bộ Web Thủ thư & Web Public)")
    draw_io(ax, X0, 2.62, 5.0, 0.72, "Gửi lệnh UART (1R / 2R / PASS)\n→ Nạp hàng đợi FIFO ESP32-S3")

    # 7. Bin routing decision
    draw_diamond(ax, X0, 1.42, 3.4, 0.96, "Mã ngăn?")
    draw_rect(ax, 2.0, 0.35, 3.1, 0.68, "Chờ S1 (GPIO 17) →\nServo 1 gạt Ngăn 1 (1R)", fc="#E0F2FE", ec="#0284C7", tc="#0C4A6E", fs=8.0)
    draw_rect(ax, 5.6, 0.35, 3.2, 0.68, "Qua S1, chờ S2 (GPIO 16)\n→ Servo 2 gạt Ngăn 2 (2R)", fc="#FEF3C7", ec="#D97706", tc="#78350F", fs=8.0)
    draw_rect(ax, 9.3, 0.35, 3.1, 0.68, "Đi thẳng cuối băng →\nNgăn 3 (PASS)", fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=8.0)

    # End oval at bottom right
    draw_oval(ax, 12.45, 0.35, 2.1, 0.60, "KẾT THÚC", fc="#FEE2E2", ec="#DC2626", tc="#7F1D1D", fs=8.6)

    # === ARROWS ===
    draw_arrow(ax, X0, 16.84, X0, 16.44)
    draw_arrow(ax, X0, 15.66, X0, 15.19)
    draw_arrow(ax, X0, 14.45, X0, 13.98)
    draw_arrow(ax, X0, 12.92, X0, 12.43, label="Đúng", lx=X0 + 0.45, ly=12.68, col="#15803D")
    draw_arrow(ax, X0, 11.67, X0, 11.25)
    draw_arrow(ax, X0, 10.55, X0, 10.12)

    # T0 Sai -> T1
    draw_arrow(ax, X0, 9.07, X0, 8.55, label="Sai", lx=X0 + 0.40, ly=8.82, col="#B45309")
    # T0 Đúng -> bypass to CHK_BOOK (left-inner rail x=2.65)
    draw_poly_arrow(ax, [(X0 - 1.8, 9.60), (2.7, 9.60), (2.7, 6.20), (X0 - 1.2, 5.50)],
                    label="Đúng", lx=3.3, ly=9.80, col="#15803D")

    # T1 -> CHK_T1
    draw_arrow(ax, X0, 7.75, X0, 7.29)
    # CHK_T1 Đúng -> CHK_BOOK
    draw_arrow(ax, X0, 6.21, X0, 5.71, label="Đúng", lx=X0 + 0.45, ly=5.96, col="#15803D")
    # CHK_T1 Sai -> CHK_NET
    draw_arrow(ax, X0 + 1.9, 6.75, X2 - 1.75, 6.75, label="Sai", lx=8.42, ly=6.95, col="#B45309")

    # CHK_NET Đúng -> T2
    draw_arrow(ax, X2, 6.19, X2, 5.57, label="Đúng", lx=X2 + 0.45, ly=5.88, col="#15803D")
    # CHK_NET Sai -> OFFLINE
    draw_arrow(ax, X2, 7.31, X2, 7.97, label="Sai", lx=X2 + 0.40, ly=7.64, col="#DC2626")

    # T2 -> CHK_BOOK
    draw_arrow(ax, X2 - 2.1, 5.15, X0 + 2.0, 5.15)
    # OFFLINE -> CHK_BOOK (route over top to x=8.2 then down to CHK_BOOK right-top)
    draw_poly_arrow(ax, [(X2 - 2.0, 8.35), (8.65, 8.35), (8.65, 5.45), (X0 + 1.35, 5.45)], col="#C2410C")

    # CHK_BOOK Sai -> REV, Đúng -> SAVE
    draw_arrow(ax, X0 - 2.0, 5.15, XL + 1.48, 5.15, label="Sai", lx=3.35, ly=5.35, col="#DC2626")
    draw_arrow(ax, X0, 4.59, X0, 4.10, label="Đúng", lx=X0 + 0.45, ly=4.35, col="#15803D")

    # REV -> loop back to WAIT
    draw_poly_arrow(ax, [(XL, 5.58), (XL, 14.82), (X0 - 2.68, 14.82)], col="#DC2626")

    # SAVE -> FIFO -> CHK_BIN
    draw_arrow(ax, X0, 3.34, X0, 2.98)
    draw_arrow(ax, X0, 2.26, X0, 1.90)

    # CHK_BIN -> 1R, 2R, PASS
    draw_poly_arrow(ax, [(X0 - 1.7, 1.42), (2.0, 1.42), (2.0, 0.69)], label="1R", lx=3.0, ly=1.60, col="#0284C7")
    draw_arrow(ax, X0, 0.94, 5.6, 0.69, label="2R", lx=5.88, ly=0.84, col="#D97706")
    draw_poly_arrow(ax, [(X0 + 1.7, 1.42), (9.3, 1.42), (9.3, 0.69)], label="PASS", lx=8.2, ly=1.60, col="#15803D")

    # Next cycle loop & Stop note
    draw_poly_arrow(ax, [(10.85, 0.35), (11.15, 0.35), (11.40, 0.35)], label="", col="#64748B")
    draw_arrow(ax, 10.85, 0.35, 11.40, 0.35, label="Dừng", lx=11.12, ly=0.55, col="#DC2626")
    ax.text(7.0, -0.32, "Chuẩn ký hiệu Tin học:  [Oval] Bắt đầu / Kết thúc   •   [Hình bình hành] Nhập / Xuất (I/O)   •   [Hình chữ nhật] Xử lý   •   [Hình thoi] Điều kiện rẽ nhánh",
            ha="center", va="center", fontsize=8.0, style="italic", color="#475569")

    plt.tight_layout(pad=0.25)
    plt.savefig(OUT_PATH, dpi=300, facecolor="white", bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    print("Saved:", OUT_PATH)


if __name__ == "__main__":
    build_flowchart()
