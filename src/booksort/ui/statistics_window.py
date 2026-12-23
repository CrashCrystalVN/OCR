# -*- coding: utf-8 -*-
"""Cửa sổ "Thống kê trạm phân loại" (desktop, chỉ đọc).

Chỉ đọc dữ liệu qua ``station_stats.report`` / ``station_stats.export_bytes``
(với db lấy từ ``library_db.get_db()``). Không thực hiện bất kỳ thao tác phần cứng nào.

Quy tắc luồng:
    * Mọi truy vấn/khai thác dữ liệu chạy trên luồng nền.
    * Kết quả trả về luồng UI qua ``queue.Queue`` + ``after()``.
    * Không bao giờ chạm vào widget Tk từ luồng nền.

Giao diện theo bảng màu "Midnight Navy & Mint" của ứng dụng.
"""

from __future__ import annotations

import os
import time
import queue
import sqlite3
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import customtkinter as ctk

try:  # Pillow chỉ cần cho xem trước ảnh bìa; thiếu vẫn dùng được phần số liệu.
    from PIL import Image
except ImportError:  # pragma: no cover - môi trường không có Pillow
    Image = None

from booksort.ui.theme import (
    C_AMBER, C_BG, C_BORDER, C_CARD, C_EMERALD, C_HOVER, C_INDIGO, C_INDIGO_H,
    C_INK, C_MUTED, C_ROSE, C_SKY, C_SURFACE, C_TEAL_SEL, C_TEXT,
)

__all__ = ["StatisticsWindow", "open_statistics_window"]

# Nhãn hiển thị -> khóa kỳ báo cáo theo hợp đồng station_stats.report.
_PERIODS = (("Giờ", "hour"), ("Ngày", "day"), ("Tuần", "week"), ("Tháng", "month"))
_PERIOD_LABEL = {key: label for label, key in _PERIODS}

# Bộ lọc ngăn. "Tất cả" tương ứng chuỗi rỗng (không lọc).
_BINS = ("Tất cả", "1R", "2R", "PASS", "REJECT", "STOP", "EMPTY")

_AUTO_REFRESH_MS = 15000
_POLL_MS = 120

# (khóa, nhãn, định nghĩa) cho toàn bộ chỉ số theo hợp đồng.
# wrong_pct / ocr_avg_ms / ocr_p95_ms là các chỉ số riêng, tách khỏi
# avg_ms / p95_ms (thời gian tới lệnh) và error_pct (tỷ lệ lỗi tuyến).
_METRICS = (
    ("total", "Tổng lượt quét", "Tổng số lượt quét ghi nhận trong khoảng lọc."),
    ("classified", "Xác nhận thành công", "Lượt phân loại thành công đã được ESP xác nhận."),
    ("pending", "Chờ xác nhận", "Lượt đang chờ ESP phản hồi."),
    ("errors", "Thất bại", "Lượt phân loại thất bại."),
    ("unknown", "Không bằng chứng", "Lượt không có bằng chứng nhận diện."),
    ("verified", "Đã kiểm chứng", "Lượt đã được người vận hành kiểm chứng."),
    ("wrong", "Kiểm chứng sai", "Lượt bị đánh dấu sai (chỉ tính khi đã kiểm chứng)."),
    ("wrong_pct", "Tỷ lệ kiểm chứng sai", "Phần trăm lượt sai trên số lượt đã kiểm chứng (— nếu chưa kiểm chứng)."),
    ("error_pct", "Tỷ lệ lỗi tuyến", "Phần trăm lượt thất bại trên tổng số lượt quét."),
    ("recognized", "Nhận diện được", "Lượt có kết quả OCR không trống."),
    ("recognition_pct", "Tỷ lệ nhận diện", "Phần trăm lượt nhận diện được trên tổng số lượt quét."),
    ("avg_ms", "Độ trễ trung bình", "Thời gian trung bình từ lúc bắt đầu đến khi ra lệnh (ms)."),
    ("p95_ms", "Độ trễ P95", "Phân vị 95 độ trễ end-to-end (ms)."),
    ("ocr_avg_ms", "OCR trung bình", "Thời gian trung bình từ lúc kích hoạt đến khi nhận diện xong (ms)."),
    ("ocr_p95_ms", "OCR P95", "Phân vị 95 thời gian từ kích hoạt đến khi nhận diện xong (ms)."),
    ("per_min", "Lượt mỗi phút", "Số lượt quét trên mỗi phút vận hành quan sát được."),
    ("running_s", "Thời gian chạy", "Tổng thời gian băng tải chạy quan sát được (giây)."),
    ("stopped_s", "Thời gian dừng", "Tổng thời gian băng tải dừng quan sát được (giây)."),
)

_DIST_SPECS = (
    ("bins", "Theo ngăn"),
    ("subjects", "Theo môn"),
    ("grades", "Theo lớp"),
    ("sources", "Theo nguồn"),
    ("hardware", "Phần cứng"),
)

# Dịch khóa hợp đồng sang nhãn tiếng Việt khi hiển thị lịch sử / phân bố.
_STATUS_VI = {
    "classified": "Đã phân loại",
    "error": "Lỗi",
    "pending": "Chờ xác nhận",
    "unknown": "Không xác định",
}
_SOURCE_VI = {
    "cloud": "Đám mây",
    "local": "Nội bộ",
    "unknown": "Không xác định",
}
_HARDWARE_VI = {
    "SENSOR_TR1": "Cảm biến kích hoạt",
    "SENSOR_1R": "Cảm biến ngăn 1",
    "SENSOR_2R": "Cảm biến ngăn 2",
    "SERVO_1": "Servo ngăn 1",
    "SERVO_2": "Servo ngăn 2",
    "DISCONNECT": "Mất kết nối",
}


def _vi_status(value):
    if value is None or value == "":
        return "—"
    text = str(value)
    return _STATUS_VI.get(text.strip().lower(), text)


def _vi_source(value):
    if value is None or value == "":
        return "—"
    text = str(value)
    return _SOURCE_VI.get(text.strip().lower(), text)


def _vi_hardware(value):
    text = str(value)
    return _HARDWARE_VI.get(text.strip().upper(), text)


# Bộ dịch nhãn dùng cho biểu đồ phân bố theo từng khóa.
_DIST_TRANSLATORS = {
    "sources": _vi_source,
    "hardware": _vi_hardware,
}

_stats_module = None


def _load_stats_module():
    """Nạp module ``station_stats`` (ưu tiên cấp gốc, sau đó trong gói booksort)."""
    global _stats_module
    if _stats_module is not None:
        return _stats_module
    try:
        from booksort.data import station_stats as _s  # type: ignore
        _stats_module = _s
        return _s
    except ImportError:
        pass
    try:
        from booksort import station_stats as _s  # type: ignore
        _stats_module = _s
        return _s
    except ImportError:
        return None


def _fmt_duration(seconds):
    if seconds is None or seconds == "":
        return "—"
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return str(seconds)
    if total < 0:
        total = 0
    if total < 60:
        return f"{total} giây"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} phút {sec} giây"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} giờ {minutes} phút"


def _format_metric(key, value):
    """Định dạng một chỉ số. Giá trị rỗng/không hợp lệ hiển thị '—' (không bịa số)."""
    if value is None or value == "":
        return "—"
    if key in ("error_pct", "recognition_pct", "wrong_pct"):
        try:
            return f"{float(value):.1f}%"
        except (TypeError, ValueError):
            return str(value)
    if key in ("avg_ms", "p95_ms", "ocr_avg_ms", "ocr_p95_ms"):
        try:
            return f"{float(value):,.0f} ms".replace(",", ".")
        except (TypeError, ValueError):
            return str(value)
    if key == "per_min":
        try:
            return f"{float(value):.1f}"
        except (TypeError, ValueError):
            return str(value)
    if key in ("running_s", "stopped_s"):
        return _fmt_duration(value)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(num)) if num == int(num) else f"{num:g}"


def _cell(value):
    """Giá trị hiển thị trong bảng lịch sử; None -> '—'."""
    if value is None or value == "":
        return "—"
    return str(value)


def _yn(value):
    if value is None or value == "":
        return "—"
    return "Có" if bool(value) else "Không"


class StatisticsWindow(ctk.CTkToplevel):
    """Cửa sổ thống kê trạm phân loại (CTkToplevel, tiếng Việt, chỉ đọc)."""

    def __init__(
        self,
        master,
        demo=False,
        db_getter=None,
        scans_dir=None,
        period="day",
        auto_refresh=True,
        on_close=None,
    ):
        super().__init__(master, fg_color=C_BG)
        self.demo = bool(demo)
        self._db_getter = db_getter
        self.scans_dir = os.path.realpath(scans_dir) if scans_dir else None
        self._on_close = on_close

        self._closed = False
        self._seq = 0
        self._result_q = queue.Queue()
        self._data = None
        self._filters = {"period": period if period in _PERIOD_LABEL else "day",
                         "start": "", "end": "", "q": "", "bin_filter": ""}
        self._page = 1
        self._per_page = 30
        self._auto_refresh = bool(auto_refresh)
        self._auto_job = None
        self._poll_job = None

        self._rows_by_iid = {}
        self._cover_image = None
        self._metric_labels = {}
        self._hw_labels = {}
        self._dist_canvases = {}
        self._dist_data = {key: {} for key, _ in _DIST_SPECS}
        self._timeline = {}
        self._export_btns = []

        self.title("BookSort AI • Thống kê trạm phân loại")
        self._apply_window_size()
        self.configure(fg_color=C_BG)
        try:
            self.transient(master)
        except tk.TclError:
            pass
        self.protocol("WM_DELETE_WINDOW", self.close)

        self._build_ui()
        self._schedule_poll()

        if self.demo:
            self._apply_demo_state()
        else:
            self.refresh(reset_page=True)
            if self._auto_refresh:
                self._schedule_auto()

        self.after(60, self._bring_to_front)

    # ---------------------------------------------------------------- UI dựng
    def _apply_window_size(self):
        """Đặt kích thước cửa sổ vừa màn hình laptop 1280x720 (150% scaling, có taskbar).

        Tk/CustomTkinter dùng đơn vị logic: kích thước hình học bị nhân với
        hệ số ``window_scaling`` (≈1.5 ở 150%). Vì vậy chia kích thước màn hình
        thật cho hệ số này rồi trừ chỗ cho thanh tác vụ, phần còn lại do người
        dùng tự chỉnh và các tab đã có thanh cuộn khi thiếu chỗ.
        """
        try:
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
        except tk.TclError:
            screen_w, screen_h = 1280, 720
        try:
            scale = float(self._get_window_scaling())
        except (tk.TclError, ValueError, TypeError, AttributeError):
            scale = 1.0
        if scale <= 0:
            scale = 1.0
        avail_w = int(screen_w / scale) - 32
        avail_h = int(screen_h / scale) - 72  # chừa chỗ cho thanh tác vụ Windows
        width = max(640, min(1180, avail_w))
        height = max(420, min(720, avail_h))
        try:
            self.geometry(f"{width}x{height}")
            self.minsize(min(760, width), min(500, height))
        except tk.TclError:
            self.geometry("1000x600")

    def _bring_to_front(self):
        if self._closed:
            return
        try:
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def _build_ui(self):
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(header, text="Thống kê trạm phân loại",
                     font=ctk.CTkFont("Segoe UI", 20, "bold"),
                     text_color=C_TEXT).pack(side="left")
        self.status_lbl = ctk.CTkLabel(header, text="", font=ctk.CTkFont("Segoe UI", 12),
                                       text_color=C_MUTED)
        self.status_lbl.pack(side="left", padx=(12, 0))

        self.btn_refresh = ctk.CTkButton(header, text="Làm mới", width=96, height=32,
                                         corner_radius=10, fg_color=C_SURFACE,
                                         hover_color=C_HOVER, text_color=C_INDIGO,
                                         font=ctk.CTkFont("Segoe UI", 12, "bold"),
                                         command=lambda: self.refresh(reset_page=False))
        self.btn_refresh.pack(side="right")
        self.auto_switch = ctk.CTkSwitch(header, text="Tự động", command=self._toggle_auto,
                                         font=ctk.CTkFont("Segoe UI", 12),
                                         text_color=C_MUTED, progress_color=C_INDIGO)
        self.auto_switch.pack(side="right", padx=12)
        if self._auto_refresh:
            self.auto_switch.select()

        self._build_filter_bar()

        self.tabs = ctk.CTkTabview(
            self, fg_color=C_BG,
            segmented_button_fg_color=C_SURFACE,
            segmented_button_selected_color=C_INDIGO,
            segmented_button_selected_hover_color=C_INDIGO_H,
            segmented_button_unselected_color=C_SURFACE,
            text_color=C_TEXT,
        )
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        self._build_overview(self.tabs.add("Tổng quan"))
        self._build_charts(self.tabs.add("Biểu đồ"))
        self._build_hardware(self.tabs.add("Phần cứng"))
        self._build_history(self.tabs.add("Lịch sử"))

    def _build_filter_bar(self):
        bar = ctk.CTkFrame(self, fg_color=C_CARD, corner_radius=12,
                           border_width=1, border_color=C_BORDER)
        bar.pack(fill="x", padx=16, pady=(0, 8))

        # Chia điều khiển thành nhiều hàng để vừa chiều ngang ở 1280x720 @150%.
        row1 = ctk.CTkFrame(bar, fg_color="transparent")
        row1.pack(fill="x", padx=12, pady=(10, 2))

        ctk.CTkLabel(row1, text="Kỳ:", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C_MUTED).pack(side="left", padx=(0, 6))
        self.period_seg = ctk.CTkSegmentedButton(
            row1, values=[label for label, _ in _PERIODS], command=self._on_period,
            font=ctk.CTkFont("Segoe UI", 11),
        )
        self.period_seg.set(_PERIOD_LABEL.get(self._filters["period"], "Ngày"))
        self.period_seg.pack(side="left", padx=(0, 14))

        self.start_var = tk.StringVar(value="")
        self.end_var = tk.StringVar(value="")
        self.q_var = tk.StringVar(value="")
        self.bin_var = tk.StringVar(value="Tất cả")

        ctk.CTkLabel(row1, text="Từ ngày:", font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C_MUTED).pack(side="left")
        ctk.CTkEntry(row1, textvariable=self.start_var, width=104, height=30,
                     corner_radius=8, placeholder_text="YYYY-MM-DD").pack(side="left", padx=(4, 10))
        ctk.CTkLabel(row1, text="Đến ngày:", font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C_MUTED).pack(side="left")
        ctk.CTkEntry(row1, textvariable=self.end_var, width=104, height=30,
                     corner_radius=8, placeholder_text="YYYY-MM-DD").pack(side="left", padx=(4, 0))

        row2 = ctk.CTkFrame(bar, fg_color="transparent")
        row2.pack(fill="x", padx=12, pady=(2, 4))

        ctk.CTkLabel(row2, text="Ngăn:", font=ctk.CTkFont("Segoe UI", 11),
                     text_color=C_MUTED).pack(side="left")
        ctk.CTkOptionMenu(row2, values=list(_BINS), variable=self.bin_var, width=104, height=30,
                          corner_radius=8, fg_color=C_SURFACE, button_color=C_BORDER,
                          button_hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                          command=lambda _v: self.refresh(reset_page=True)).pack(side="left", padx=(4, 10))

        self.q_entry = ctk.CTkEntry(row2, textvariable=self.q_var, width=210, height=30,
                                    corner_radius=8, placeholder_text="Tìm tiêu đề / tên sách…")
        self.q_entry.pack(side="left", padx=(0, 10))
        self.q_entry.bind("<Return>", lambda _e: self.refresh(reset_page=True))

        self.btn_apply = ctk.CTkButton(row2, text="Áp dụng", width=88, height=30, corner_radius=8,
                                       fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                                       font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                       command=lambda: self.refresh(reset_page=True))
        self.btn_apply.pack(side="left")

        exp = ctk.CTkFrame(bar, fg_color="transparent")
        exp.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkLabel(exp, text="Xuất toàn bộ kết quả đang lọc (mọi trang):",
                     font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED).pack(side="left")
        for fmt, label in (("csv", "CSV"), ("xlsx", "XLSX"), ("pdf", "PDF")):
            btn = ctk.CTkButton(exp, text=label, width=72, height=30, corner_radius=8,
                                fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_EMERALD,
                                border_width=1, border_color=C_BORDER,
                                font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                command=lambda f=fmt: self._export(f))
            btn.pack(side="left", padx=(8, 0))
            self._export_btns.append(btn)

    def _build_overview(self, tab):
        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        for col in range(3):
            try:
                scroll.grid_columnconfigure(col, weight=1)
            except tk.TclError:
                pass

        for index, (key, title, _definition) in enumerate(_METRICS):
            r, c = divmod(index, 3)
            card = ctk.CTkFrame(scroll, fg_color=C_CARD, corner_radius=12,
                                border_width=1, border_color=C_BORDER)
            card.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
            ctk.CTkLabel(card, text=title, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                         text_color=C_MUTED, anchor="w").pack(fill="x", padx=14, pady=(12, 0))
            value_lbl = ctk.CTkLabel(card, text="—", font=ctk.CTkFont("Segoe UI", 24, "bold"),
                                     text_color=C_TEXT, anchor="w")
            value_lbl.pack(fill="x", padx=14, pady=(0, 12))
            self._metric_labels[key] = value_lbl

        defs_row = (len(_METRICS) + 2) // 3
        defs_card = ctk.CTkFrame(scroll, fg_color=C_CARD, corner_radius=12,
                                 border_width=1, border_color=C_BORDER)
        defs_card.grid(row=defs_row, column=0, columnspan=3, sticky="nsew", padx=6, pady=(14, 6))
        ctk.CTkLabel(defs_card, text="Định nghĩa chỉ số",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_INDIGO, anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        box = ctk.CTkTextbox(defs_card, height=250, fg_color=C_BG, text_color=C_TEXT,
                             font=ctk.CTkFont("Segoe UI", 11), wrap="word", corner_radius=8)
        box.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        lines = [f"• {title}: {definition}" for _key, title, definition in _METRICS]
        lines.append("• Lượt quét: mỗi lần trạm ghi nhận một vật thể (một dòng lịch sử).")
        lines.append("• Độ trễ (avg_ms, p95_ms): từ lúc bắt đầu quét đến khi ra lệnh điều khiển.")
        lines.append("• Độ trễ OCR (ocr_avg_ms, ocr_p95_ms): từ lúc kích hoạt đến khi nhận diện xong.")
        lines.append("• Thời gian chạy/dừng được quan sát từ các mẫu liền kề cách nhau tối đa 15 giây.")
        lines.append("• Tỷ lệ kiểm chứng sai (wrong_pct) chỉ tính trên các lượt đã được kiểm chứng.")
        lines.append("• Chỉ số phần cứng & vận hành tính theo khoảng ngày đã chọn, độc lập với ô tìm kiếm sách.")
        lines.append("• Chỉ số '—' nghĩa là chưa có dữ liệu (không hiển thị số giả).")
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")

    def _build_charts(self, tab):
        wrap = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        wrap.pack(fill="both", expand=True)
        try:
            wrap.grid_columnconfigure(0, weight=1)
        except tk.TclError:
            pass

        tl_card = ctk.CTkFrame(wrap, fg_color=C_CARD, corner_radius=12,
                               border_width=1, border_color=C_BORDER)
        tl_card.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        ctk.CTkLabel(tl_card, text="Dòng thời gian lượt quét",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT, anchor="w").pack(fill="x", padx=14, pady=(10, 2))
        self.timeline_canvas = tk.Canvas(tl_card, bg=C_CARD, highlightthickness=0, height=200)
        self.timeline_canvas.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.timeline_canvas.bind("<Configure>", lambda _e: self._draw_timeline())

        dist_row = ctk.CTkFrame(wrap, fg_color="transparent")
        dist_row.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)
        for col in range(2):
            dist_row.grid_columnconfigure(col, weight=1)

        for index, (key, title) in enumerate(_DIST_SPECS):
            r, c = divmod(index, 2)
            card = ctk.CTkFrame(dist_row, fg_color=C_CARD, corner_radius=12,
                                border_width=1, border_color=C_BORDER)
            card.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
            ctk.CTkLabel(card, text=title, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                         text_color=C_TEXT, anchor="w").pack(fill="x", padx=14, pady=(10, 2))
            canvas = tk.Canvas(card, bg=C_CARD, highlightthickness=0, height=150)
            canvas.pack(fill="both", expand=True, padx=12, pady=(0, 12))
            canvas.bind("<Configure>", lambda _e, k=key: self._draw_dist(k))
            self._dist_canvases[key] = canvas

    def _build_hardware(self, tab):
        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        try:
            scroll.grid_columnconfigure(0, weight=1)
        except tk.TclError:
            pass

        row = ctk.CTkFrame(scroll, fg_color="transparent")
        row.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        try:
            row.grid_columnconfigure(0, weight=1)
            row.grid_columnconfigure(1, weight=1)
        except tk.TclError:
            pass

        metrics_card = ctk.CTkFrame(row, fg_color=C_CARD, corner_radius=12,
                                    border_width=1, border_color=C_BORDER)
        metrics_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=6)
        ctk.CTkLabel(metrics_card, text="Chỉ số phần cứng & vận hành",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_INDIGO, anchor="w").pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(metrics_card, text="Tính theo khoảng ngày đã chọn, độc lập ô tìm kiếm.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     justify="left").pack(fill="x", padx=14, pady=(0, 4))
        hw_rows = (
            ("running_s", "Thời gian chạy"),
            ("stopped_s", "Thời gian dừng"),
            ("per_min", "Lượt mỗi phút"),
            ("avg_ms", "Độ trễ tới lệnh TB"),
            ("p95_ms", "Độ trễ tới lệnh P95"),
            ("ocr_avg_ms", "OCR trung bình"),
            ("ocr_p95_ms", "OCR P95"),
            ("wrong_pct", "Tỷ lệ kiểm chứng sai"),
            ("errors", "Thất bại"),
            ("classified", "Xác nhận thành công"),
        )
        for key, title in hw_rows:
            item = ctk.CTkFrame(metrics_card, fg_color="transparent")
            item.pack(fill="x", padx=14, pady=5)
            ctk.CTkLabel(item, text=title, font=ctk.CTkFont("Segoe UI", 12),
                         text_color=C_MUTED, anchor="w").pack(side="left")
            value_lbl = ctk.CTkLabel(item, text="—", font=ctk.CTkFont("Segoe UI", 13, "bold"),
                                     text_color=C_TEXT, anchor="e")
            value_lbl.pack(side="right")
            self._hw_labels[key] = value_lbl

        dist_card = ctk.CTkFrame(row, fg_color=C_CARD, corner_radius=12,
                                 border_width=1, border_color=C_BORDER)
        dist_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=6)
        ctk.CTkLabel(dist_card, text="Phân bố phần cứng",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT, anchor="w").pack(fill="x", padx=14, pady=(12, 2))
        self.hw_canvas = tk.Canvas(dist_card, bg=C_CARD, highlightthickness=0, height=280)
        self.hw_canvas.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.hw_canvas.bind("<Configure>", lambda _e: self._draw_hw())

    def _build_history(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(tab, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(4, 6))
        self.page_lbl = ctk.CTkLabel(bar, text="Trang —", font=ctk.CTkFont("Segoe UI", 12),
                                     text_color=C_MUTED)
        self.page_lbl.pack(side="left")
        self.btn_next = ctk.CTkButton(bar, text="Sau ›", width=76, height=30, corner_radius=8,
                                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_INDIGO,
                                      font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._next_page)
        self.btn_next.pack(side="right")
        self.btn_prev = ctk.CTkButton(bar, text="‹ Trước", width=76, height=30, corner_radius=8,
                                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_INDIGO,
                                      font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._prev_page)
        self.btn_prev.pack(side="right", padx=6)

        split = ctk.CTkFrame(tab, fg_color="transparent")
        split.grid(row=1, column=0, sticky="nsew")
        split.grid_columnconfigure(0, weight=1)
        split.grid_rowconfigure(0, weight=1)

        tree_wrap = ctk.CTkFrame(split, fg_color=C_CARD, corner_radius=12,
                                 border_width=1, border_color=C_BORDER)
        tree_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        style = ttk.Style(self)
        try:
            style.configure("Stats.Treeview", background=C_CARD, fieldbackground=C_CARD,
                            foreground=C_TEXT, rowheight=26, borderwidth=0,
                            font=("Segoe UI", 10))
            style.configure("Stats.Treeview.Heading", background=C_SURFACE, foreground=C_MUTED,
                            font=("Segoe UI", 10, "bold"), relief="flat")
            style.map("Stats.Treeview",
                      background=[("selected", C_TEAL_SEL)],
                      foreground=[("selected", C_INDIGO)])
        except tk.TclError:
            pass

        columns = ("id", "scanned_at", "title", "bin", "via", "latency_ms",
                   "status", "expected_bin", "verified")
        headings = ("#", "Thời gian", "Tiêu đề", "Ngăn", "Nguồn", "ms",
                    "Trạng thái", "Mong đợi", "Kiểm chứng")
        widths = (48, 132, 250, 60, 128, 58, 96, 82, 84)
        tree_holder = ctk.CTkFrame(tree_wrap, fg_color="transparent")
        tree_holder.pack(fill="both", expand=True, padx=6, pady=6)
        tree_holder.grid_rowconfigure(0, weight=1)
        tree_holder.grid_columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(tree_holder, columns=columns, show="headings",
                                 style="Stats.Treeview", selectmode="browse")
        for col, head, width in zip(columns, headings, widths, strict=True):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=width, anchor="w", stretch=(col == "title"))
        vsb = ttk.Scrollbar(tree_holder, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(tree_holder, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_select)

        preview = ctk.CTkFrame(split, fg_color=C_CARD, corner_radius=12,
                               border_width=1, border_color=C_BORDER, width=300)
        preview.grid(row=0, column=1, sticky="nsew")
        preview.grid_propagate(False)
        ctk.CTkLabel(preview, text="Xem trước ảnh bìa",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C_INDIGO, anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        self.cover_lbl = ctk.CTkLabel(preview, text="Chọn một lượt quét để xem ảnh",
                                      text_color=C_MUTED, width=272, height=200,
                                      fg_color=C_BG, corner_radius=10)
        self.cover_lbl.pack(padx=14, pady=6)
        self.preview_info = ctk.CTkLabel(preview, text="", justify="left", anchor="w",
                                         wraplength=272, text_color=C_TEXT,
                                         font=ctk.CTkFont("Segoe UI", 11))
        self.preview_info.pack(fill="x", padx=14, pady=(4, 12))

    # ---------------------------------------------------------- Lọc / điều khiển
    def _current_period_key(self):
        label = self.period_seg.get() if hasattr(self, "period_seg") else ""
        for lbl, key in _PERIODS:
            if lbl == label:
                return key
        return self._filters.get("period", "day")

    def _collect_filters(self):
        bin_choice = self.bin_var.get() if hasattr(self, "bin_var") else "Tất cả"
        return {
            "period": self._current_period_key(),
            "start": self.start_var.get().strip() if hasattr(self, "start_var") else "",
            "end": self.end_var.get().strip() if hasattr(self, "end_var") else "",
            "q": self.q_var.get().strip() if hasattr(self, "q_var") else "",
            "bin_filter": "" if bin_choice == "Tất cả" else str(bin_choice).strip(),
        }

    def _on_period(self, _value=None):
        self.refresh(reset_page=True)

    def _next_page(self):
        if self._closed:
            return
        pages = int((self._data or {}).get("pages") or 1)
        if self._page < pages:
            self._page += 1
            self.refresh(reset_page=False)

    def _prev_page(self):
        if self._closed:
            return
        if self._page > 1:
            self._page -= 1
            self.refresh(reset_page=False)

    def _toggle_auto(self):
        self._auto_refresh = bool(self.auto_switch.get())
        if self._auto_refresh and not self._closed and not self.demo:
            self.refresh(reset_page=False)

    def _set_status(self, text, color=C_MUTED):
        if self._closed:
            return
        try:
            self.status_lbl.configure(text=text, text_color=color)
        except tk.TclError:
            pass

    # -------------------------------------------------------------- Nạp dữ liệu
    def _get_db(self):
        if self._db_getter is not None:
            return self._db_getter()
        from booksort.library import db as library_db  # type: ignore
        return library_db.get_db()

    def refresh(self, reset_page=False):
        if self._closed or self.demo:
            return
        if reset_page:
            self._page = 1
        self._filters = self._collect_filters()
        self._seq += 1
        seq = self._seq
        params = dict(self._filters)
        params["page"] = self._page
        params["per_page"] = self._per_page
        self._set_status("Đang tải…", C_SKY)

        def work():
            db = None
            try:
                stats = _load_stats_module()
                if stats is None:
                    raise RuntimeError("Không tìm thấy module station_stats")
                db = self._get_db()
                data = stats.report(db, **params)
                self._result_q.put(("report", seq, ("ok", data)))
            except Exception as exc:  # noqa: BLE001 - hiển thị lỗi cho người dùng
                self._result_q.put(("report", seq, ("err", str(exc))))
            finally:
                if db is not None and hasattr(db, "release_thread_connection"):
                    try:
                        db.release_thread_connection()
                    except (sqlite3.Error, AttributeError, RuntimeError):
                        pass

        threading.Thread(target=work, daemon=True, name="stats-report").start()

    def _schedule_poll(self):
        if self._closed:
            return
        self._poll_job = self.after(_POLL_MS, self._poll)

    def _poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, tag, payload = self._result_q.get_nowait()
                status, value = payload
                if kind == "report":
                    if tag != self._seq:
                        continue
                    if status == "ok":
                        self._render(value)
                        self._set_status("Cập nhật lúc " + time.strftime("%H:%M:%S"), C_MUTED)
                    else:
                        self._set_status("Lỗi tải dữ liệu: " + str(value), C_ROSE)
                elif kind == "export":
                    if status == "ok":
                        messagebox.showinfo("Xuất dữ liệu", f"Đã lưu tệp:\n{value}", parent=self)
                        self._set_status("Đã xuất " + str(tag).upper(), C_EMERALD)
                    else:
                        messagebox.showerror("Xuất dữ liệu", str(value), parent=self)
                        self._set_status("Xuất thất bại", C_ROSE)
        except queue.Empty:
            pass
        self._schedule_poll()

    def _schedule_auto(self):
        if self._closed:
            return
        self._auto_job = self.after(_AUTO_REFRESH_MS, self._auto_tick)

    def _auto_tick(self):
        if self._closed:
            return
        if self._auto_refresh and not self.demo:
            self.refresh(reset_page=False)
        self._schedule_auto()

    # ------------------------------------------------------------------ Render
    def _render(self, data):
        self._data = data if isinstance(data, dict) else {}
        d = self._data
        for key, _title, _definition in _METRICS:
            lbl = self._metric_labels.get(key)
            if lbl is not None:
                lbl.configure(text=_format_metric(key, d.get(key)))
        self._render_charts(d)
        self._render_hardware(d)
        self._render_history(d)

    def _render_charts(self, d):
        timeline = d.get("timeline")
        self._timeline = dict(timeline) if isinstance(timeline, dict) else {}
        for key, _title in _DIST_SPECS:
            value = d.get(key)
            self._dist_data[key] = dict(value) if isinstance(value, dict) else {}
        self._draw_timeline()
        for key, _title in _DIST_SPECS:
            self._draw_dist(key)

    def _render_hardware(self, d):
        for key in self._hw_labels:
            self._hw_labels[key].configure(text=_format_metric(key, d.get(key)))
        self._draw_hw()

    def _render_history(self, d):
        rows = d.get("rows")
        rows = rows if isinstance(rows, list) else []
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._rows_by_iid = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            iid = str(row.get("id", "")) or f"row{len(self._rows_by_iid)}"
            values = (
                _cell(row.get("id")),
                _cell(row.get("scanned_at")),
                _cell(row.get("title")),
                _cell(row.get("bin")),
                _vi_source(row.get("source") or row.get("via")),
                _cell(row.get("latency_ms")),
                _vi_status(row.get("status")),
                _cell(row.get("expected_bin")),
                _yn(row.get("verified")),
            )
            try:
                self.tree.insert("", "end", iid=iid, values=values)
            except tk.TclError:
                self.tree.insert("", "end", values=values)
            self._rows_by_iid[iid] = row

        page = int(d.get("page") or 1)
        pages = int(d.get("pages") or 1)
        self._page = page
        total = d.get("total")
        self.page_lbl.configure(
            text=f"Trang {page}/{max(1, pages)} · {_cell(total)} lượt"
        )
        self.btn_prev.configure(state="normal" if page > 1 else "disabled")
        self.btn_next.configure(state="normal" if page < pages else "disabled")

        self._cover_image = None
        self.cover_lbl.configure(image=None, text="Chọn một lượt quét để xem ảnh",
                                 text_color=C_MUTED)
        self.preview_info.configure(text="")

    # ------------------------------------------------------------------ Charts
    def _draw_timeline(self):
        canvas = getattr(self, "timeline_canvas", None)
        if canvas is None:
            return
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        canvas.delete("all")
        if width < 40 or height < 40:
            return
        items = list((self._timeline or {}).items())
        if not items:
            canvas.create_text(width / 2, height / 2, text="Chưa có dữ liệu theo thời gian",
                               fill=C_MUTED, font=("Segoe UI", -12))
            return
        values = [int(v or 0) for _label, v in items]
        vmax = max(values) or 1
        count = len(items)
        pad_l, pad_r, pad_t, pad_b = 42, 14, 14, 26
        plot_w = max(1, width - pad_l - pad_r)
        plot_h = max(1, height - pad_t - pad_b)
        base = height - pad_b
        canvas.create_line(pad_l, pad_t, pad_l, base, fill=C_BORDER)
        canvas.create_line(pad_l, base, width - pad_r, base, fill=C_BORDER)
        step = plot_w / (count - 1) if count > 1 else 0
        points = []
        for index, value in enumerate(values):
            x = pad_l + (index * step if count > 1 else plot_w / 2)
            y = pad_t + plot_h * (1 - value / vmax)
            points.append((x, y))
        polygon = [pad_l, base]
        for x, y in points:
            polygon += [x, y]
        polygon += [points[-1][0], base]
        canvas.create_polygon(polygon, fill=C_TEAL_SEL, outline="")
        for index in range(len(points) - 1):
            canvas.create_line(points[index][0], points[index][1],
                               points[index + 1][0], points[index + 1][1],
                               fill=C_INDIGO, width=2)
        for x, y in points:
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=C_INDIGO, outline="")
        for index in sorted({0, count // 2, count - 1}):
            x, _y = points[index]
            canvas.create_text(x, base + 10, text=str(items[index][0]), fill=C_MUTED,
                               font=("Segoe UI", -11), anchor="n")
        canvas.create_text(pad_l - 6, pad_t, text=str(vmax), fill=C_MUTED,
                           font=("Segoe UI", -11), anchor="e")
        canvas.create_text(pad_l - 6, base, text="0", fill=C_MUTED,
                           font=("Segoe UI", -11), anchor="e")

    def _draw_dist(self, key):
        canvas = self._dist_canvases.get(key)
        if canvas is not None:
            self._draw_mapping(canvas, self._dist_data.get(key, {}),
                               _DIST_TRANSLATORS.get(key))

    def _draw_hw(self):
        canvas = getattr(self, "hw_canvas", None)
        if canvas is not None:
            self._draw_mapping(canvas, self._dist_data.get("hardware", {}), _vi_hardware)

    def _draw_mapping(self, canvas, mapping, translator=None):
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        canvas.delete("all")
        if width < 40 or height < 20:
            return
        if translator is not None:
            items = [(translator(k), int(v or 0)) for k, v in (mapping or {}).items()]
        else:
            items = [(str(k), int(v or 0)) for k, v in (mapping or {}).items()]
        if not items:
            canvas.create_text(width / 2, height / 2, text="Chưa có dữ liệu",
                               fill=C_MUTED, font=("Segoe UI", -11))
            return
        items.sort(key=lambda kv: kv[1], reverse=True)
        items = items[:8]
        vmax = max(v for _label, v in items) or 1
        row_h = height / max(1, len(items))
        label_w = min(150, max(80, int(width * 0.34)))
        bar_max = max(10, width - label_w - 46)
        for index, (label, value) in enumerate(items):
            y = index * row_h + row_h / 2
            canvas.create_text(4, y, text=label, fill=C_TEXT,
                               font=("Segoe UI", -11), anchor="w")
            canvas.create_rectangle(label_w, y - 5, label_w + bar_max, y + 5,
                                    fill=C_SURFACE, outline="")
            canvas.create_rectangle(label_w, y - 5,
                                    label_w + max(2, bar_max * value / vmax), y + 5,
                                    fill=C_INDIGO, outline="")
            canvas.create_text(width - 4, y, text=str(value), fill=C_MUTED,
                               font=("Segoe UI", -11), anchor="e")

    # --------------------------------------------------------------- Lịch sử/ảnh
    def _on_row_select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        row = self._rows_by_iid.get(selection[0])
        if row is not None:
            self._show_cover(row)

    def _safe_cover_path(self, image_path):
        """Chỉ trả về đường dẫn thật nằm trong thư mục scans (chống thoát thư mục)."""
        if not image_path or not self.scans_dir:
            return None
        root = self.scans_dir
        raw = str(image_path)
        candidates = []
        if os.path.isabs(raw):
            candidates.append(raw)
        else:
            candidates.append(os.path.join(root, raw))
            candidates.append(os.path.join(root, os.path.basename(raw)))
        for candidate in candidates:
            real = os.path.realpath(candidate)
            if real == root or real.startswith(root + os.sep):
                if os.path.isfile(real):
                    return real
        return None

    def _show_cover(self, row):
        info = (
            f"#{_cell(row.get('id'))}  ·  {_cell(row.get('scanned_at'))}\n"
            f"{_cell(row.get('title'))}\n"
            f"Ngăn: {_cell(row.get('bin'))}   Mong đợi: {_cell(row.get('expected_bin'))}\n"
            f"Nguồn: {_vi_source(row.get('source') or row.get('via'))}\n"
            f"Trạng thái: {_vi_status(row.get('status'))}   Kiểm chứng: {_yn(row.get('verified'))}"
        )
        self.preview_info.configure(text=info)

        path = self._safe_cover_path(row.get("image_path"))
        if not path:
            self._cover_image = None
            self.cover_lbl.configure(image=None,
                                     text="Không có ảnh bìa\n(ngoài thư mục scans hoặc thiếu tệp)",
                                     text_color=C_MUTED)
            return
        if Image is None:
            self._cover_image = None
            self.cover_lbl.configure(image=None, text="Thiếu thư viện ảnh (Pillow)",
                                     text_color=C_ROSE)
            return
        try:
            image = Image.open(path)
            image.load()
            image = image.convert("RGB")
            image.thumbnail((272, 200))
            cimage = ctk.CTkImage(light_image=image, dark_image=image, size=image.size)
            self._cover_image = cimage
            self.cover_lbl.configure(image=cimage, text="")
        except (OSError, ValueError, TypeError, tk.TclError, RuntimeError):
            self._cover_image = None
            self.cover_lbl.configure(image=None, text="Không đọc được ảnh bìa",
                                     text_color=C_ROSE)

    # ------------------------------------------------------------------ Export
    def _export(self, fmt):
        if self._closed or self.demo:
            return
        ext = {"csv": ".csv", "xlsx": ".xlsx", "pdf": ".pdf"}.get(fmt, "." + str(fmt))
        path = filedialog.asksaveasfilename(
            parent=self,
            title=f"Lưu tệp thống kê ({str(fmt).upper()})",
            defaultextension=ext,
            initialfile=f"thong-ke-tram.{fmt}",
            filetypes=[(str(fmt).upper(), f"*{ext}"), ("Tất cả tệp", "*.*")],
        )
        if not path:
            return
        params = self._collect_filters()
        self._set_status(f"Đang xuất {str(fmt).upper()}…", C_SKY)

        def work():
            db = None
            try:
                stats = _load_stats_module()
                if stats is None:
                    raise RuntimeError("Không tìm thấy module station_stats")
                db = self._get_db()
                blob = stats.export_bytes(db, fmt, **params)
                with open(path, "wb") as handle:
                    handle.write(blob)
                self._result_q.put(("export", fmt, ("ok", path)))
            except Exception as exc:  # noqa: BLE001 - hiển thị lỗi cho người dùng
                self._result_q.put(("export", fmt, ("err", str(exc))))
            finally:
                if db is not None and hasattr(db, "release_thread_connection"):
                    try:
                        db.release_thread_connection()
                    except (sqlite3.Error, AttributeError, RuntimeError):
                        pass

        threading.Thread(target=work, daemon=True, name="stats-export").start()

    # ------------------------------------------------------------------- Demo
    def _apply_demo_state(self):
        for widget in (self.btn_refresh, self.btn_apply, *self._export_btns):
            try:
                widget.configure(state="disabled")
            except tk.TclError:
                pass
        for widget in (self.period_seg, self.q_entry):
            try:
                widget.configure(state="disabled")
            except tk.TclError:
                pass
        try:
            self.auto_switch.configure(state="disabled")
        except tk.TclError:
            pass
        for key in self._metric_labels:
            self._metric_labels[key].configure(text="—")
        self._set_status("Chế độ mô phỏng — Thống kê tạm tắt", C_AMBER)

    # ------------------------------------------------------------------- Đóng
    def close(self):
        if self._closed:
            return
        self._closed = True
        for job in (self._poll_job, self._auto_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._poll_job = None
        self._auto_job = None
        callback = self._on_close
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callable(callback):
            try:
                callback()
            except (tk.TclError, RuntimeError, AttributeError):
                pass


def open_statistics_window(master, demo=False, db_getter=None, scans_dir=None,
                           period="day", on_close=None):
    """Tạo và trả về cửa sổ thống kê mới."""
    return StatisticsWindow(master, demo=demo, db_getter=db_getter, scans_dir=scans_dir,
                            period=period, on_close=on_close)
