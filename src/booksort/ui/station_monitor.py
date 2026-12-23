"""Read-only conveyor overview. Drawing and data aggregation run on the UI thread."""
from collections import Counter
from math import ceil
from statistics import median
import tkinter as tk

import customtkinter as ctk

from booksort.core.telemetry import infer_tier_hit
from booksort.ui.theme import (
    C_BG, C_BORDER, C_CARD, C_EMERALD, C_HOVER, C_MUTED, C_ROSE, C_SKY, C_SURFACE, C_TEXT,
)

# Tên hằng số cũ được giữ để tương thích; giá trị nay theo bảng màu navy + mint.
GOLD = "#5EEAD4"   # mint sáng — điểm nhấn trạng thái/đường nối
SOFT = C_MUTED     # chữ phụ dịu
TRACK = C_BORDER   # rãnh/đường nền
WINDOW = 100


def source_group(via):
    name = str(via or "").lower().strip()
    if "phash" in name or "nhớ nhanh" in name:
        return "T0_PHASH"
    if any(tag in name for tag in ("openrouter", "cloud", "gemini", "hybrid→", "hybrid->")):
        return "T2_CLOUD"
    if any(tag in name for tag in ("covercnn", "visualcover", "bìa cục bộ", "orb+", "ransac")) or name == "orb":
        return "COVER"
    if name.startswith(("fast-rule", "luật ", "quy tắc", "mode 3 reject")):
        return "RULE"
    return infer_tier_hit(via)


def station_summary(history, outcomes=None, reasons=None):
    """Count every outcome, but time only automatic routes accepted into the TX queue."""
    rows = history[-WINDOW:]
    durations, reads, completions = [], [], []
    sources, counts, failures = Counter(), Counter(), Counter()
    for row in rows:
        route = row.get("bin")
        status, elapsed = (outcomes or {}).get(row.get("op_id"), ("pending", None))
        if route in ("EMPTY", "STOP", "REJECT"):
            counts[route] += 1
            continue
        if row.get("queued") is False:
            counts["failed"] += 1
            failures["send"] += 1
            continue
        if not row.get("from_esp", "bin" not in row):
            counts["manual"] += 1
            continue
        if route not in (None, "1R", "2R", "PASS"):
            counts["other"] += 1
            continue
        counts[status] += 1
        if status == "failed":
            failures[(reasons or {}).get(row.get("op_id"), "unknown")] += 1
        if elapsed is not None and status == "done":
            completions.append(elapsed)
        sources[source_group(row.get("via"))] += 1
        for field, series in (("t_cmd", durations), ("ocr_ms", reads)):
            try:
                value = int(row.get(field) or 0)
            except (ValueError, TypeError, OverflowError):
                continue
            if value > 0:
                series.append(value)
    ordered = sorted(durations)
    return {
        "count": len(rows),
        "durations": durations,
        "sources": sources,
        "counts": counts,
        "failures": failures,
        "ocr": median(reads) if reads else None,
        "done": median(completions) if completions else None,
        "p95": ordered[ceil(len(ordered) * .95) - 1] if ordered else None,
        "under": sum(v < 500 for v in durations),
    }


class StationMonitor(ctk.CTkFrame):
    def __init__(self, parent, demo=False, on_stats=None):
        super().__init__(parent, fg_color=C_BG, corner_radius=0)
        self.demo = demo
        self.on_stats = on_stats
        # Thanh tác vụ mỏng trên cùng: lối vào Thống kê, hiển thị ở cả hai bố cục.
        self._action_bar = ctk.CTkFrame(self, fg_color=C_BG, corner_radius=0)
        self._action_bar.pack(fill="x", padx=6, pady=(6, 0))
        self.stats_btn = ctk.CTkButton(
            self._action_bar, text="Thống kê", height=32, width=116, corner_radius=10,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=GOLD,
            border_width=1, border_color=C_BORDER,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._open_stats,
            state="disabled" if (demo or on_stats is None) else "normal",
        )
        self.stats_btn.pack(side="right")
        self.canvas = tk.Canvas(self, bg=C_BG, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_board_size)
        self.summary = station_summary([])
        self.device = None
        self._version = None

    def set_stats_handler(self, on_stats):
        """Gắn hàm mở cửa sổ Thống kê (bị vô hiệu hóa ở chế độ mô phỏng)."""
        self.on_stats = on_stats
        try:
            self.stats_btn.configure(
                state="disabled" if (self.demo or not callable(on_stats)) else "normal")
        except tk.TclError:
            pass

    def _open_stats(self):
        if self.demo or not callable(self.on_stats):
            return
        self.on_stats()


    def _on_board_size(self, event):
        if self.device:
            self._paint_board()

    def refresh(self, app, now):
        connected = getattr(app, "_station_connected", False)
        flashes = tuple(connected and app.sensor_flash_until.get(k, 0) > now for k in ("s0", "s1", "s2"))
        queues = tuple(app._monitor_queues) if connected else (None, None)
        last = getattr(app, "_station_status_at", now)
        stale = connected and (not last or now - last > 4)
        if stale:
            queues = (None, None)
        running = getattr(app, "_monitor_running", None) if connected and not stale else None
        detail = getattr(app, "_station_motion", "") if connected else ""
        if stale:
            if not last:
                detail = detail or "ESP32 đã nối   /   Chờ trạng thái"
            elif "lỗi" not in detail.lower():
                detail = "Chưa nhận trạng thái mới"
        events = tuple(getattr(app, "_station_events", ()))
        if connected and last and hasattr(app, "_station_status_at"):
            detail = (detail or "Đã nối") + f"  ·  {int(max(0, now-last))} giây trước"
        self.detail, self.events = detail, events
        device = (connected, running, flashes, queues)
        with app.scans_lock:
            version = (app._total_scans_count, len(app.history), detail, events,
                       getattr(app, "_station_revision", 0))
            if self._version == version and device == self.device:
                return
            rows = app.history[-WINDOW:] if self._version != version else None
            outcomes = dict(getattr(app, "_station_outcomes", {})) if rows is not None else None
        if rows is not None:
            self.summary = station_summary(rows, outcomes, getattr(app, "_station_reasons", None))
        self.device, self._version = device, version
        self._paint_board()

    def _paint_board(self):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        if w < 50 or h < 50:
            return
        c.delete("all")
        connected, running, flashes, queues = self.device
        data = self.summary
        scale = min(w / 950, h / 506, 1.35 * self._get_widget_scaling())

        def label(x, y, text, size=13, color=C_TEXT, anchor="w", bold=False):
            c.create_text(x, y, text=text, fill=color, anchor=anchor,
                          font=("Segoe UI", -max(9, round(size * scale)), "bold" if bold else "normal"))

        def card(x, y, right, bottom):
            radius = 12 * scale
            c.create_polygon(x+radius, y, right-radius, y, right, y, right, y+radius,
                             right, bottom-radius, right, bottom, right-radius, bottom,
                             x+radius, bottom, x, bottom, x, bottom-radius, x, y+radius, x, y,
                             smooth=True, fill=C_CARD)

        def line(x, y, end, color=TRACK, thickness=6):
            if end > x:
                c.create_line(x, y, end, y, fill=color, width=max(1, thickness * scale), capstyle="round")

        label(4, h*.041, "Giám sát trạm phân loại", 21, C_TEXT, bold=True)
        if self.demo:
            status, color = "MÔ PHỎNG   /   Dữ liệu minh họa", GOLD
        elif not connected:
            status, color = "ESP32 chưa kết nối", SOFT
        elif self.detail:
            status, color = self.detail, (C_ROSE if "lỗi" in self.detail.lower() else GOLD)
        elif running is None:
            status, color = "ESP32 đã nối   /   Chờ trạng thái", GOLD
        else:
            status, color = ("Băng tải đang chạy", C_EMERALD) if running else ("Băng tải đã dừng", GOLD)
        label(w-6, h*.041, status, 14, color, "e", True)
        card(1, h*.095, w-1, h*.37)
        label(w*.025, h*.14, "TÍN HIỆU TRẠM", 12, GOLD, bold=True)
        failed = data["failures"]
        hint = (f"Lỗi gửi {failed['send']}   /   ESP báo lỗi {failed['esp']}   /   Cần kiểm tra {failed['unknown']}"
                if failed else "Sáng 1 giây sau sự kiện  •  Số chờ theo ngăn đích")
        label(w*.973, h*.14, hint, 12, GOLD if failed else SOFT, "e")
        xs = [w*t for t in (.12, .375, .63, .885)]
        cy = h*.23
        for x, end in zip(xs, xs[1:], strict=False):
            c.create_line(x+21*scale, cy, end-21*scale, cy, fill="#3B5A85", width=2*scale, arrow="last")
        for i, name in enumerate(("Trạm quét", "Gạt ngăn 1", "Gạt ngăn 2", "Ngăn 3")):
            x = xs[i]
            active = i < 3 and flashes[i]
            color = C_EMERALD if active else (GOLD if connected else SOFT)
            radius = 16*scale
            c.create_oval(x-radius, cy-radius, x+radius, cy+radius,
                          outline=color, width=2*scale, fill=color if active else C_BG)
            label(x, cy, ("Q", "1", "2", "3")[i], 13, C_BG if active else color, "center", True)
            label(x, h*.296, name, 14, C_TEXT, "center", True)
            if i in (1, 2):
                count = queues[i-1]
                detail = f"Chờ {count if count is not None else '—'}"
            else:
                detail = "Camera" if not i else "Đi thẳng"
            label(x, h*.338, detail, 12, SOFT, "center")

        times = data["durations"]
        measurements = len(times)
        p95 = data["p95"]
        values = (("Tự động · đã xếp lệnh", str(sum(data["sources"].values())), C_TEXT),
                  ("Xếp lệnh · trung vị", f"{median(times):g} ms" if times else "—", C_SKY),
                  ("Xếp lệnh · P95", f"{p95} ms" if p95 else "—", C_ROSE if p95 and p95 >= 500 else GOLD),
                  ("Dưới 500 ms", f"{data['under']} / {measurements}" if times else "—", C_EMERALD))
        for i, (title, value, color) in enumerate(values):
            x = w*.253*i
            card(x+1, h*.394, x+w*.241-1, h*.557)
            label(x+w*.019, h*.438, title, 13, SOFT)
            label(x+w*.019, h*.509, value, 23, color, bold=True)

        card(1, h*.58, w*.59, h*.844)
        card(w*.603, h*.58, w-1, h*.844)
        label(w*.023, h*.618, "Độ trễ quyết định", 16, bold=True)
        label(w*.563, h*.618, "30 số đo gần nhất", 12, SOFT, "e")
        if times:
            series = times[-30:]
            high = max(650, max(series))
            base = h*.815
            target = base - h*.135 * 500 / high
            for i, value in enumerate(series):
                x = w*(.032+i*.016)
                c.create_rectangle(x, base-h*.135*value/high, x+w*.010, base, outline="",
                                   fill=C_SKY if value < 500 else GOLD)
            c.create_line(w*.024, target, w*.51, target, fill=SOFT, dash=(4, 4))
            label(w*.567, target, "500 ms", 11, SOFT, "e")
            line(w*.024, base, w*.51, thickness=1)
        else:
            label(w*.295, h*.735, "Chờ lượt quét có số đo", 14, SOFT, "center")
        label(w*.626, h*.618, "Nguồn quyết định", 16, bold=True)
        for i, (key, name, color) in enumerate((("T0_PHASH", "Bộ nhớ ảnh", GOLD),
                                                ("COVER", "Bìa sách", "#F0ABFC"),
                                                ("T1_LOCAL", "AI nội bộ", C_SKY),
                                                ("T2_CLOUD", "Cloud", C_EMERALD),
                                                ("RULE", "Quy tắc", "#C4B5FD"),
                                                ("UNKNOWN", "Chưa xác định", SOFT))):
            y = h*(.655 + i*.034)
            count = data["sources"][key]
            label(w*.626, y, name, 12, SOFT)
            line(w*.756, y, w*.925)
            line(w*.756, y, w*(.756+.169*count/max(1, sum(data["sources"].values()))), color)
            label(w*.975, y, str(count), 13, C_TEXT, "e", True)
        counts = data["counts"]
        def fmt(value):
            return "—" if value is None else f"{value:g} ms"
        label(4, h*.872, f"{data['count']} lượt gần nhất   •   ESP xác nhận {counts['done']}   /   Lỗi {counts['failed']}   /   "
              f"Chưa xác nhận {counts['pending']}   /   Trả {counts['REJECT']}   /   Dừng {counts['STOP']}   /   "
              f"Trống {counts['EMPTY']}   /   Quét tay {counts['manual']}", 12, C_TEXT)
        label(4, h*.915, f"Trung vị   •   OCR {fmt(data['ocr'])}   /   Kích hoạt → ESP hoàn tất {fmt(data['done'])}"
              "      |      Biểu đồ chỉ tính lệnh tự động 1R, 2R, PASS", 12, SOFT)
        label(4, h*.966, "Sự kiện", 12, GOLD, bold=True)
        label(w*.085, h*.966, "   •   ".join(self.events[-3:]) or "Chưa có sự kiện", 12, SOFT)


def show_demo():
    """Standalone sample. No app initialisation, device discovery or database access."""
    import threading
    import time
    from types import SimpleNamespace

    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.title("BookSort AI • Giám sát mô phỏng")
    root.geometry("1080x640")
    root.bind("<F11>", lambda e: root.attributes("-fullscreen", not root.attributes("-fullscreen")))
    root.bind("<Escape>", lambda e: root.attributes("-fullscreen", False))
    root.minsize(900, 500)
    root.configure(fg_color=C_BG)
    panel = StationMonitor(root, demo=True)
    panel.pack(fill="both", expand=True, padx=20, pady=12)
    app = SimpleNamespace(scans_lock=threading.Lock(), _station_connected=True, _monitor_running=True,
                          _monitor_queues=[1, 0], sensor_flash_until={}, history=[], _total_scans_count=0)

    def sample(i):
        app._station_outcomes = {j: ("done", 1610 + j % 7 * 80) for j in range(max(0, i-100), i)}
        app.history.append({
            "from_esp": True,
            "queued": True,
            "op_id": i,
            "bin": "1R",
            "ocr_ms": 80 + i % 12,
            "t_cmd": (150, 335, 541, 378, 430, 265, 310, 601, 104, 390)[i % 10],
            "via": ("pHash", "EasyOCR", "OpenRouter", "EasyOCR", "Fast-rule", "CoverCNN")[i % 6],
        })
        app.history = app.history[-WINDOW:]
        app._total_scans_count += 1

    for i in range(30):
        sample(i)

    def tick(i=0):
        now = time.monotonic()
        phase = i % 4
        if phase == 0:
            sample(app._total_scans_count)
        if phase < 3:
            app.sensor_flash_until["s" + str(phase)] = now + 1
        app._monitor_queues = ((1, 0), (0, 1), (0, 0), (0, 0))[phase]
        name = ("Kích hoạt camera", "Qua trạm 1", "Qua trạm 2", "Hoàn tất")[phase]
        app._station_events = (*getattr(app, "_station_events", ())[-2:], time.strftime("%H:%M:%S ") + name)
        panel.refresh(app, now)
        root.after(1000, tick, i+1)

    tick()
    root.mainloop()
