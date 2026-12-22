import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon

plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diagrams", "luu_do_sieu_gon_slims.png")


def draw_oval(ax, cx, cy, w, h, text, fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=9.5):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle=f"round,pad=0,rounding_size={h / 2}",
        facecolor=fc, edgecolor=ec, linewidth=1.8, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5)


def draw_rect(ax, cx, cy, w, h, text, fc="#EFF6FF", ec="#1D4ED8", tc="#0F172A", fs=8.8):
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
            tx, ty, label, ha="center", va="center", fontsize=8.1, fontweight="bold",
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
            lx, ly, label, ha="center", va="center", fontsize=8.1, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.92), zorder=6
        )


def build_ultrashort_flowchart():
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    fig, ax = plt.subplots(figsize=(10.2, 7.6), dpi=300)
    ax.set_xlim(0, 12)
    ax.set_ylim(-0.3, 8.2)
    ax.axis("off")

    ax.text(6.0, 7.82, "LƯU ĐỒ HỆ THỐNG BOOKSORT AI (PHÂN LOẠI & BIÊN MỤC SLiMS)",
            ha="center", va="center", fontsize=12.4, fontweight="bold", color="#0F172A")

    X0 = 6.0
    draw_oval(ax, X0, 7.15, 2.3, 0.54, "BẮT ĐẦU")
    draw_io(ax, X0, 6.18, 5.6, 0.68, "Đọc cảm biến S0 / RFID MFRC522 & Chụp ảnh bìa")
    draw_rect(ax, X0, 5.10, 5.6, 0.72, "AI Hybrid: pHash → EasyOCR cục bộ → Cloud AI (khóa JSON)")
    draw_diamond(ax, X0, 3.85, 3.3, 0.96, "Chế độ?")

    # 2 Branches: Left = Phân loại Mode 1/3/6, Right = Biên mục SLiMS
    XL, XR = 3.0, 9.0
    draw_rect(ax, XL, 2.65, 4.6, 0.80, "Gửi UART FIFO → Servo gạt 1R / 2R / PASS\n(hoặc Đảo chiều REJECT / Còi 2500Hz)", fc="#E0F2FE", ec="#0284C7", tc="#0C4A6E", fs=8.4)
    draw_rect(ax, XR, 2.65, 4.6, 0.80, "Tra cứu & Biên mục SLiMS 37 trường\n(DDC / BBK / ĐKCB / ISBD / MARC21)", fc="#EEF2FF", ec="#4F46E5", tc="#312E81", fs=8.4)

    draw_io(ax, X0, 1.38, 5.6, 0.68, "Lưu SQLite WAL & Đồng bộ Web Thủ thư / Public")
    draw_oval(ax, X0, 0.42, 2.3, 0.54, "KẾT THÚC", fc="#FEE2E2", ec="#DC2626", tc="#7F1D1D")

    # Arrows
    draw_arrow(ax, X0, 6.88, X0, 6.52)
    draw_arrow(ax, X0, 5.84, X0, 5.46)
    draw_arrow(ax, X0, 4.74, X0, 4.33)

    draw_poly_arrow(ax, [(X0 - 1.65, 3.85), (XL, 3.85), (XL, 3.05)], label="Phân loại (Mode 1/3/6)", lx=3.35, ly=4.06, col="#0284C7")
    draw_poly_arrow(ax, [(X0 + 1.65, 3.85), (XR, 3.85), (XR, 3.05)], label="Biên mục SLiMS", lx=8.65, ly=4.06, col="#4F46E5")

    draw_poly_arrow(ax, [(XL, 2.25), (XL, 1.38), (X0 - 2.82, 1.38)], col="#0284C7")
    draw_poly_arrow(ax, [(XR, 2.25), (XR, 1.38), (X0 + 2.82, 1.38)], col="#4F46E5")

    draw_arrow(ax, X0, 1.04, X0, 0.69)

    ax.text(6.0, -0.10, "Ký hiệu:  [Oval] Bắt đầu / Kết thúc   •   [Hình bình hành] Nhập / Xuất   •   [Hình chữ nhật] Xử lý   •   [Hình thoi] Rẽ nhánh",
            ha="center", va="center", fontsize=7.8, style="italic", color="#475569")

    plt.tight_layout(pad=0.18)
    plt.savefig(OUT_PATH, dpi=300, facecolor="white", bbox_inches="tight", pad_inches=0.16)
    plt.close(fig)
    print("Saved:", OUT_PATH)


if __name__ == "__main__":
    build_ultrashort_flowchart()
