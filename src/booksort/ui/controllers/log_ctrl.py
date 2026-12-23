# -*- coding: utf-8 -*-
"""Activity log rendering, filtering, copy, and clear mixin."""

from __future__ import annotations

import copy
import io
import logging
import math
import os
import queue
import re
import struct
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
from PIL import Image
import customtkinter as ctk

from booksort.core.config import collect_app_config
from booksort.data import book_lookup as blookup
from booksort.data import drive_cache_sync as dsync
from booksort.hardware import camera_utils as cam_utils
from booksort.hardware import phone_cam_server as phone_cam
from booksort.hardware.route_tracker import get_route_tracker, resolve_app_route_ttl_s
from booksort.library import db as ldb
from booksort.ocr import core as core
from booksort.ui.log_formatter import (
    _LOG_PILL_STYLE,
    _friendly_bin_name,
    _friendly_via_label,
    format_friendly_log_entry,
)
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_BTN_SOFT, C_BTN_SOFT_H, C_CARD,
    C_EMERALD, C_EMERALD_H, C_EMERALD_SOFT, C_HOVER, C_INDIGO, C_INDIGO_DK,
    C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED, C_PANEL_DEEP, C_PURPLE_TEXT,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEAL_SOFT_H, C_TEAL_TEXT, C_TEXT, C_TEXT_2,
    MAX_HISTORY_ITEMS, PREVIEW_DISP_H, PREVIEW_DISP_W, PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger("booksort.ui.desktop_app")
_ESP_LOG_LOCK = threading.Lock()
_ESP_LOG_MAX_BYTES = 2 * 1024 * 1024

class LogViewMixin:
    """Activity log rendering, filtering, copy, and clear mixin."""

    def _init_log_tags(self):
        tb = getattr(getattr(self, "log_box", None), "_textbox", None)
        if tb is None:
            return
        try:
            # Tk Text widget chỉ nhận spacing1/spacing3; lmargin1/lmargin2 là tùy chọn của tag_config
            tb.configure(spacing1=2, spacing3=4)
            for tag_n, kw in {
                "ts": {"foreground": C_MUTED, "font": ("Consolas", 11), "lmargin1": 4, "lmargin2": 14},
                "b_1r": {"foreground": C_SKY, "font": ("Segoe UI", 11, "bold")},
                "b_2r": {"foreground": C_AMBER, "font": ("Segoe UI", 11, "bold")},
                "b_pass": {"foreground": C_EMERALD, "font": ("Segoe UI", 11, "bold")},
                "b_rej": {"foreground": C_ROSE, "font": ("Segoe UI", 11, "bold")},
                "b_err": {"foreground": C_ROSE_H, "font": ("Segoe UI", 11, "bold")},
                "b_warn": {"foreground": C_AMBER_H, "font": ("Segoe UI", 11, "bold")},
                "b_ok": {"foreground": C_EMERALD_H, "font": ("Segoe UI", 11, "bold")},
                "b_hw": {"foreground": C_PURPLE_TEXT, "font": ("Segoe UI", 11, "bold")},
                "b_sys": {"foreground": C_TEXT_2, "font": ("Segoe UI", 11, "bold")},
                "msg_bold": {"foreground": C_TEXT, "font": ("Segoe UI", 11, "bold"), "lmargin1": 4, "lmargin2": 14},
                "msg_norm": {"foreground": C_TEXT_2, "font": ("Consolas", 11), "lmargin1": 4, "lmargin2": 14},
                "msg_dim": {"foreground": C_MUTED, "font": ("Segoe UI", 11), "lmargin1": 4, "lmargin2": 14},
            }.items():
                tb.tag_config(tag_n, **kw)
        except (tk.TclError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:4656)", __name__, exc_info=True)

    def log_ai(self, msg):
        ui_q = getattr(self, "ui_q", None)
        if ui_q is not None:
            ui_q.put(("log", ("ai", f"{time.strftime('%H:%M:%S')}  {msg}")))

    def log_esp(self, msg):
        ui_q = getattr(self, "ui_q", None)
        if ui_q is not None:
            ui_q.put(("log", ("esp", f"{time.strftime('%H:%M:%S')}  {msg}")))
        try:
            log_path = os.path.join(core.BASE_DIR, "esp_serial.log")
            with _ESP_LOG_LOCK:
                try:
                    if os.path.exists(log_path) and os.path.getsize(log_path) >= _ESP_LOG_MAX_BYTES:
                        os.replace(log_path, log_path + ".1")
                except OSError:
                    _LOG.debug("Bỏ qua lỗi (%s:4670)", __name__, exc_info=True)
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        except OSError:
            _LOG.debug("Bỏ qua lỗi (%s:4674)", __name__, exc_info=True)

    def _on_log_tab_changed(self, val):
        alias = {
            "AI Python": "Sách",
            "Kết quả": "Sách",
            "ESP32": "Băng tải",
            "Phần cứng": "Băng tải",
        }
        self._active_log_tab = alias.get(val, val)
        self._render_log_box(force_scroll=True)

    def _toggle_log_detail(self):
        self._log_detail_mode = not getattr(self, "_log_detail_mode", False)
        btn = getattr(self, "btn_log_detail", None)
        if btn is not None:
            if self._log_detail_mode:
                btn.configure(text="Kỹ thuật", fg_color=C_BTN_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_TEXT)
            else:
                btn.configure(text="Dễ hiểu", fg_color=C_EMERALD_SOFT, hover_color=C_TEAL_SOFT_H, text_color=C_TEAL_TEXT)
        self._render_log_box(force_scroll=True)

    def _filtered_log_events(self):
        events = (getattr(self, "_log_buf", None) or {}).get("events") or []
        tab = getattr(self, "_active_log_tab", "Tất cả")
        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        out = []
        for e in events:
            if not detail_mode and not e.get("show_in_friendly", True):
                continue
            cat = e.get("category", "sys")
            src = e.get("source", "ai")
            if tab in ("Sách", "Kết quả") and cat != "scan":
                continue
            if tab in ("Băng tải", "Phần cứng") and not (cat == "hw" or src == "esp"):
                continue
            if tab == "Cảnh báo" and cat != "warn":
                continue
            out.append(e)
        return out

    def _copy_log(self):
        shown = self._filtered_log_events()
        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        lines = []
        for e in shown[-150:]:
            cnt_s = f" (x{e['count']})" if e.get("count", 1) > 1 else ""
            if detail_mode:
                lines.append(f"{e['ts']}  {e['raw']}{cnt_s}")
            else:
                det_s = f" ({e['detail']})" if e.get("detail") else ""
                lbl = e.get("pill_label") or e.get("badge", "").strip("[]")
                lines.append(f"{e['ts']}  [{lbl}] {e['title']}{cnt_s}{det_s}")
        txt = "\n".join(lines) or "(Nhật ký trống)"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
        except tk.TclError:
            _LOG.debug("Bỏ qua lỗi (%s:4732)", __name__, exc_info=True)

    def _clear_log(self):
        buf = getattr(self, "_log_buf", None)
        if isinstance(buf, dict):
            buf.setdefault("ai", []).clear()
            buf.setdefault("esp", []).clear()
            buf.setdefault("events", []).clear()
        self._render_log_box(force_scroll=True)

    def _render_log_cards(self, shown):
        cards_frame = getattr(self, "log_cards_frame", None)
        if cards_frame is None:
            return
        for child in list(cards_frame.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                _LOG.debug("Bỏ qua lỗi (%s:4750)", __name__, exc_info=True)
        try:
            cards_frame._parent_canvas.yview_moveto(0.0)
        except (tk.TclError, AttributeError):
            _LOG.debug("Bỏ qua lỗi (%s:4754)", __name__, exc_info=True)

        fonts = getattr(self, "_log_card_fonts", None)
        if not isinstance(fonts, dict):
            fonts = {
                "pill": ctk.CTkFont("Segoe UI", 11, "bold"),
                "cnt": ctk.CTkFont("Segoe UI", 10, "bold"),
                "ts": ctk.CTkFont("Segoe UI", 11),
                "title": ctk.CTkFont("Segoe UI", 12, "bold"),
                "detail": ctk.CTkFont("Segoe UI", 11),
            }
            self._log_card_fonts = fonts

        try:
            cur_w = int(cards_frame.winfo_width() or 0)
        except (tk.TclError, ValueError, TypeError):
            cur_w = 0
        wrap_w = max(240, min(330, cur_w - 64)) if cur_w > 180 else 260

        if not shown:
            empty_card = ctk.CTkFrame(
                cards_frame, fg_color=C_PANEL_DEEP, border_width=1, border_color=C_BORDER, corner_radius=11,
            )
            empty_card.pack(fill="x", padx=2, pady=4)
            ctk.CTkLabel(
                empty_card, text="Sẵn sàng hoạt động", font=fonts["title"], text_color=C_TEXT,
                anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", padx=12, pady=(10, 2))
            ctk.CTkLabel(
                empty_card, text="Đặt sách lên băng tải hoặc nhấn Space để quét thử.",
                font=fonts["detail"], text_color=C_MUTED, anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", padx=12, pady=(0, 10))
            return

        recent = list(reversed(shown[-25:]))
        for e in recent:
            card = ctk.CTkFrame(
                cards_frame, fg_color=C_CARD, border_width=1, border_color=C_BORDER, corner_radius=11,
            )
            card.pack(fill="x", padx=2, pady=(0, 6))

            ctk.CTkFrame(
                card, width=3, corner_radius=2, fg_color=e.get("accent", C_MUTED),
            ).pack(side="left", fill="y", padx=(6, 0), pady=7)

            body_fr = ctk.CTkFrame(card, fg_color="transparent")
            body_fr.pack(side="left", fill="both", expand=True, padx=(8, 10), pady=7)

            meta_row = ctk.CTkFrame(body_fr, fg_color="transparent")
            meta_row.pack(fill="x")
            ctk.CTkLabel(
                meta_row,
                text=e.get("pill_label") or e.get("badge", "").strip("[]") or "Hệ thống",
                fg_color=e.get("pill_bg", C_BORDER),
                text_color=e.get("pill_fg", C_TEXT_2),
                corner_radius=6, padx=7, pady=1, font=fonts["pill"],
            ).pack(side="left")

            cnt_v = int(e.get("count", 1) or 1)
            if cnt_v > 1:
                ctk.CTkLabel(
                    meta_row, text=f"x{cnt_v}", fg_color=C_HOVER, text_color=C_TEXT_2,
                    corner_radius=6, padx=6, pady=1, font=fonts["cnt"],
                ).pack(side="left", padx=(6, 0))

            ctk.CTkLabel(
                meta_row, text=e.get("ts", ""), text_color=C_MUTED, font=fonts["ts"],
            ).pack(side="right")

            ctk.CTkLabel(
                body_fr, text=e.get("title", ""), font=fonts["title"], text_color=C_TEXT,
                anchor="w", justify="left", wraplength=wrap_w,
            ).pack(fill="x", pady=(4, 0))

            if e.get("detail"):
                ctk.CTkLabel(
                    body_fr, text=e["detail"], font=fonts["detail"], text_color=C_TEXT_2,
                    anchor="w", justify="left", wraplength=wrap_w,
                ).pack(fill="x", pady=(2, 0))

        if len(shown) > 25:
            ctk.CTkLabel(
                cards_frame,
                text=f"Hiển thị 25 hoạt động mới nhất (tổng {len(shown)}) — bật Kỹ thuật để xem toàn bộ",
                font=fonts["detail"], text_color=C_MUTED, anchor="center", wraplength=wrap_w,
            ).pack(fill="x", padx=6, pady=(2, 6))

    def _render_log_box(self, force_scroll: bool = False):
        shown = self._filtered_log_events()
        cnt_lbl = getattr(self, "log_count_lbl", None)
        if cnt_lbl is not None:
            cnt_lbl.configure(text=f"({len(shown)})")

        detail_mode = bool(getattr(self, "_log_detail_mode", False))
        cards = getattr(self, "log_cards_frame", None)
        lb = getattr(self, "log_box", None)

        if not detail_mode and cards is not None:
            if lb is not None:
                lb.grid_remove()
            cards.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
            self._render_log_cards(shown)
            return

        if cards is not None:
            cards.grid_remove()
        if lb is None:
            return
        lb.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))

        tb = getattr(lb, "_textbox", None)
        at_bottom = True
        if tb is not None and not force_scroll:
            try:
                _, y1 = tb.yview()
                at_bottom = (y1 >= 0.96)
            except (tk.TclError, ValueError, TypeError):
                at_bottom = True

        lb.configure(state="normal")
        lb.delete("1.0", "end")
        if not shown:
            empty_msg = "Chưa có hoạt động nào. Bấm 'Chạy băng tải' hoặc nhấn phím Space để quét thử sách."
            if tb is not None:
                tb.insert("end", empty_msg, ("msg_dim",))
            else:
                lb.insert("end", empty_msg)
            lb.configure(state="disabled")
            return

        slice_ev = shown[-150:]
        for idx, e in enumerate(slice_ev):
            if idx > 0:
                if tb is not None:
                    tb.insert("end", "\n")
                else:
                    lb.insert("end", "\n")
            cnt_s = f" (x{e['count']})" if e.get("count", 1) > 1 else ""
            if tb is not None:
                tb.insert("end", f"{e['ts']} ", ("ts",))
                tb.insert("end", f"{e['badge']} ", (e.get("badge_tag", "b_sys"),))
                body_txt = f"{e['raw']}{cnt_s}" if detail_mode else f"{e['title']}{cnt_s}"
                body_tag = "msg_bold" if (not detail_mode and e.get("category") in ("scan", "warn")) else "msg_norm"
                tb.insert("end", body_txt, (body_tag,))
                if not detail_mode and e.get("detail"):
                    tb.insert("end", f"\n    {e['detail']}", ("msg_dim",))
            else:
                body_txt = e["raw"] if detail_mode else e["title"]
                det_s = f"\n    {e['detail']}" if (not detail_mode and e.get("detail")) else ""
                lb.insert("end", f"{e['ts']} {e['badge']} {body_txt}{cnt_s}{det_s}")
        if at_bottom or force_scroll:
            lb.see("end")
        lb.configure(state="disabled")

