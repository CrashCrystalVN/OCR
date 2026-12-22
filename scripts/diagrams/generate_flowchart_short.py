import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon

plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diagrams", "luu_do_thuat_toan_rut_gon.png")


def draw_oval(ax, cx, cy, w, h, text, fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=9.5):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle=f"round,pad=0,rounding_size={h / 2}",
        facecolor=fc, edgecolor=ec, linewidth=1.8, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5)


def draw_rect(ax, cx, cy, w, h, text, fc="#EFF6FF", ec="#1D4ED8", tc="#0F172A", fs=9.0):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle="round,pad=0,rounding_size=0.14",
        facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.28)


def draw_io(ax, cx, cy, w, h, text, skew=0.35, fc="#F0FDFA", ec="#0F766E", tc="#134E4A", fs=8.8):
    pts = [
        (cx - w / 2 + skew, cy + h / 2),
        (cx + w / 2 + skew, cy + h / 2),
        (cx + w / 2 - skew, cy - h / 2),
        (cx - w / 2 - skew, cy - h / 2),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.25)


def draw_diamond(ax, cx, cy, w, h, text, fc="#FEF3C7", ec="#B45309", tc="#78350F", fs=8.8):
    pts = [
        (cx, cy + h / 2),
        (cx + w / 2, cy),
        (cx, cy - h / 2),
        (cx - w / 2, cy),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5, linespacing=1.2)


def draw_arrow(ax, x1, y1, x2, y2, label="", lx=None, ly=None, col="#334155"):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(arrowstyle="-|>", color=col, lw=1.6, mutation_scale=14),
        zorder=3
    )
    if label:
        tx = (x1 + x2) / 2 if lx is None else lx
        ty = (y1 + y2) / 2 if ly is None else ly
        ax.text(
            tx, ty, label, ha="center", va="center", fontsize=8.2, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.92), zorder=6
        )


def draw_poly_arrow(ax, pts, label="", lx=0, ly=0, col="#334155"):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if len(pts) > 2:
        ax.plot(xs[:-1], ys[:-1], color=col, lw=1.6, zorder=3)
    ax.annotate(
        "", xy=pts[-1], xytext=pts[-2],
        arrowprops=dict(arrowstyle="-|>", color=col, lw=1.6, mutation_scale=14),
        zorder=3
    )
    if label:
        ax.text(
            lx, ly, label, ha="center", va="center", fontsize=8.2, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.92), zorder=6
        )


def build_short_flowchart():
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    fig, ax = plt.subplots(figsize=(10.5, 9.6), dpi=300)
    ax.set_xlim(0, 12)
    ax.set_ylim(-0.5, 10.6)
    ax.axis("off")

    ax.text(6.0, 10.22, "LƯU ĐỒ THUẬT TOÁN HỆ THỐNG BOOKSORT AI (BẢN RÚT GỌN)",
            ha="center", va="center", fontsize=12.6, fontweight="bold", color="#0F172A")
    ax.text(6.0, 9.85, "ESP32-S3 (V2.7.0 + RFID MFRC522) • AI Hybrid 3 lớp • SQLite WAL",
            ha="center", va="center", fontsize=8.8, color="#475569")

    X0 = 4.6
    draw_oval(ax, X0, 9.15, 2.4, 0.58, "BẮT ĐẦU")
    draw_io(ax, X0, 8.05, 5.2, 0.72, "Đọc cảm biến S0 / RFID MFRC522\n& Chụp ảnh bìa (Stop & Go)")
    draw_rect(ax, X0, 6.80, 5.2, 0.78, "AI Hybrid 3 lớp: pHash (<10 ms) →\nEasyOCR cục bộ → Cloud AI (khóa JSON)")
    draw_diamond(ax, X0, 5.35, 3.6, 1.05, "Sách hợp lệ &\nđúng Mode 1/3/6?")

    # Reject branch on right
    XR = 9.5
    draw_io(ax, XR, 5.35, 3.1, 0.80, "Đảo chiều REJECT\n/ STOP & Còi 2500Hz", skew=0.28, fc="#FEF2F2", ec="#DC2626", tc="#7F1D1D", fs=8.4)

    # Save & FIFO
    draw_rect(ax, X0, 3.92, 5.4, 0.74, "Ghi SQLite WAL (đồng bộ Web)\n& Gửi lệnh UART nạp FIFO ESP32-S3")
    draw_diamond(ax, X0, 2.55, 3.2, 0.94, "Mã ngăn?")

    # 3 bin boxes
    draw_rect(ax, 1.8, 1.05, 2.7, 0.72, "S1 (GPIO 17) →\nServo 1 gạt 1R", fc="#E0F2FE", ec="#0284C7", tc="#0C4A6E", fs=8.5)
    draw_rect(ax, 4.8, 1.05, 2.7, 0.72, "S2 (GPIO 16) →\nServo 2 gạt 2R", fc="#FEF3C7", ec="#D97706", tc="#78350F", fs=8.5)
    draw_rect(ax, 7.8, 1.05, 2.6, 0.72, "Đi thẳng cuối băng\n→ Ngăn PASS", fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=8.5)

    draw_oval(ax, 10.45, 1.05, 2.0, 0.58, "KẾT THÚC", fc="#FEE2E2", ec="#DC2626", tc="#7F1D1D", fs=8.8)

    # Arrows
    draw_arrow(ax, X0, 8.86, X0, 8.41)
    draw_arrow(ax, X0, 7.69, X0, 7.19)
    draw_arrow(ax, X0, 6.41, X0, 5.88)

    # Sai -> Reject -> loop back to S0 read
    draw_arrow(ax, X0 + 1.8, 5.35, XR - 1.72, 5.35, label="Sai", lx=7.12, ly=5.56, col="#DC2626")
    draw_poly_arrow(ax, [(XR, 5.75), (XR, 8.05), (X0 + 2.78, 8.05)], label="Quét tiếp", lx=9.5, ly=7.0, col="#DC2626")

    # Đúng -> Save -> Mã ngăn?
    draw_arrow(ax, X0, 4.82, X0, 4.29, label="Đúng", lx=X0 + 0.45, ly=4.56, col="#15803D")
    draw_arrow(ax, X0, 3.55, X0, 3.02)

    # 1R / 2R / PASS
    draw_poly_arrow(ax, [(X0 - 1.6, 2.55), (1.8, 2.55), (1.8, 1.41)], label="1R", lx=2.55, ly=2.74, col="#0284C7")
    draw_arrow(ax, X0, 2.08, 4.8, 1.41, label="2R", lx=4.95, ly=1.80, col="#D97706")
    draw_poly_arrow(ax, [(X0 + 1.6, 2.55), (7.8, 2.55), (7.8, 1.41)], label="PASS", lx=6.85, ly=2.74, col="#15803D")

    # End
    draw_arrow(ax, 9.1, 1.05, 9.45, 1.05)

    ax.text(6.0, 0.15, "Ký hiệu:  [Oval] Bắt đầu / Kết thúc   •   [Hình bình hành] Nhập / Xuất   •   [Hình chữ nhật] Xử lý   •   [Hình thoi] Điều kiện",
            ha="center", va="center", fontsize=8.0, style="italic", color="#475569")

    plt.tight_layout(pad=0.2)
    plt.savefig(OUT_PATH, dpi=300, facecolor="white", bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)
    print("Saved:", OUT_PATH)


if __name__ == "__main__":
    build_short_flowchart()
