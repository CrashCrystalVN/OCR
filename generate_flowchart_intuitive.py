import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon

plt.rcParams["font.sans-serif"] = ["Segoe UI", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diagrams", "so_do_truc_quan.png")


def draw_oval(ax, cx, cy, w, h, text, fc="#DCFCE7", ec="#15803D", tc="#14532D", fs=10.0):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle=f"round,pad=0,rounding_size={h / 2}",
        facecolor=fc, edgecolor=ec, linewidth=1.8, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5)


def draw_rect(ax, cx, cy, w, h, text, fc="#EFF6FF", ec="#1D4ED8", tc="#0F172A", fs=9.2):
    patch = FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle="round,pad=0,rounding_size=0.14",
        facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4
    )
    ax.add_patch(patch)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.30)


def draw_io(ax, cx, cy, w, h, text, skew=0.35, fc="#F0FDFA", ec="#0F766E", tc="#134E4A", fs=9.2):
    pts = [
        (cx - w / 2 + skew, cy + h / 2),
        (cx + w / 2 + skew, cy + h / 2),
        (cx + w / 2 - skew, cy - h / 2),
        (cx - w / 2 - skew, cy - h / 2),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="semibold", color=tc, zorder=5, linespacing=1.28)


def draw_diamond(ax, cx, cy, w, h, text, fc="#FEF3C7", ec="#B45309", tc="#78350F", fs=9.2):
    pts = [
        (cx, cy + h / 2),
        (cx + w / 2, cy),
        (cx, cy - h / 2),
        (cx - w / 2, cy),
    ]
    poly = Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=1.7, zorder=4)
    ax.add_patch(poly)
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, fontweight="bold", color=tc, zorder=5, linespacing=1.2)


def draw_arrow(ax, x1, y1, x2, y2, col="#334155"):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(arrowstyle="-|>", color=col, lw=1.7, mutation_scale=14),
        zorder=3
    )


def draw_poly_arrow(ax, pts, label="", lx=0, ly=0, col="#334155"):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if len(pts) > 2:
        ax.plot(xs[:-1], ys[:-1], color=col, lw=1.7, zorder=3)
    ax.annotate(
        "", xy=pts[-1], xytext=pts[-2],
        arrowprops=dict(arrowstyle="-|>", color=col, lw=1.7, mutation_scale=14),
        zorder=3
    )
    if label:
        ax.text(
            lx, ly, label, ha="center", va="center", fontsize=8.6, fontweight="bold",
            color=col, bbox=dict(boxstyle="round,pad=0.18", fc="white", ec="none", alpha=0.95), zorder=6
        )


def build_intuitive_flowchart():
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    fig, ax = plt.subplots(figsize=(10.2, 6.8), dpi=300)
    ax.set_xlim(0, 12)
    ax.set_ylim(0.5, 8.2)
    ax.axis("off")

    ax.text(6.0, 7.80, "QUY TRÌNH HOẠT ĐỘNG HỆ THỐNG PHÂN LOẠI & SỐ HÓA SÁCH",
            ha="center", va="center", fontsize=12.6, fontweight="bold", color="#0F172A")

    X0 = 6.0
    draw_oval(ax, X0, 7.12, 2.3, 0.54, "Bắt đầu")
    draw_io(ax, X0, 6.14, 5.8, 0.68, "Đặt sách lên băng tải → Camera tự động chụp bìa")
    draw_rect(ax, X0, 5.05, 5.8, 0.72, "AI đọc bìa sách (tên sách, môn học, khối lớp)")
    draw_diamond(ax, X0, 3.82, 3.6, 0.96, "Chế độ làm việc?")

    XL, XR = 3.0, 9.0
    draw_rect(ax, XL, 2.58, 4.7, 0.84, "Tự động gạt sách vào đúng ngăn\n(đẩy vật lạ ra ngoài)", fc="#E0F2FE", ec="#0284C7", tc="#0C4A6E", fs=8.8)
    draw_rect(ax, XR, 2.58, 4.7, 0.84, "Tự động điền đầy đủ thông tin\nphiếu thư viện SLiMS", fc="#EEF2FF", ec="#4F46E5", tc="#312E81", fs=8.8)

    draw_io(ax, XR, 1.32, 5.0, 0.72, "Cập nhật ngay lên Web Thư viện\n(Thủ thư & Học sinh)", skew=0.30, fs=8.8)

    draw_arrow(ax, X0, 6.85, X0, 6.48)
    draw_arrow(ax, X0, 5.80, X0, 5.41)
    draw_arrow(ax, X0, 4.69, X0, 4.30)

    draw_poly_arrow(ax, [(X0 - 1.8, 3.82), (XL, 3.82), (XL, 3.00)], label="Phân loại sách", lx=3.35, ly=4.04, col="#0284C7")
    draw_poly_arrow(ax, [(X0 + 1.8, 3.82), (XR, 3.82), (XR, 3.00)], label="Biên mục SLiMS", lx=8.65, ly=4.04, col="#4F46E5")

    draw_arrow(ax, XR, 2.16, XR, 1.68, col="#4F46E5")

    plt.tight_layout(pad=0.18)
    plt.savefig(OUT_PATH, dpi=300, facecolor="white", bbox_inches="tight", pad_inches=0.16)
    plt.close(fig)
    print("Saved:", OUT_PATH)


if __name__ == "__main__":
    build_intuitive_flowchart()
