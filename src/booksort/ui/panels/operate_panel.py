# -*- coding: utf-8 -*-
"""Operate page UI builder."""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import webbrowser

import customtkinter as ctk
import cv2
import numpy as np
from PIL import Image, ImageTk

from booksort.core import telemetry as _telemetry
from booksort.data import book_lookup as blookup
from booksort.hardware import camera_utils as cam_utils
from booksort.hardware.esp32_protocol import SERIAL_CRITICAL_CMDS as _SERIAL_CRITICAL_CMDS
from booksort.library import db as ldb
from booksort.library import digitization as ldig
from booksort.library import slims_exporter as sx
from booksort.library import standards as lstd
from booksort.ocr import core
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import copy
from tkinter import ttk
from booksort.ui.widgets import _TextboxEntryAdapter
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_BTN_SOFT, C_BTN_SOFT_H, C_CARD,
    C_DANGER_SOFT, C_EMERALD, C_EMERALD_H, C_EMERALD_SOFT, C_HOVER, C_INDIGO,
    C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED, C_PANEL_DEEP,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEAL_SOFT_H, C_TEAL_TEXT, C_TEXT, C_TEXT_2, C_VIEWPORT_BG,
    FONT_FAMILY, PREVIEW_DISP_H, PREVIEW_DISP_W, PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger(__name__)


class OperatePanelMixin:
    def _build_page_operate(self):
        page = ctk.CTkFrame(self.pages_container, fg_color="transparent")
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        self.pages["operate"] = page

        # Container chế độ Cổ điển (Đầy đủ số liệu)
        self.operate_classic_view = ctk.CTkFrame(page, fg_color="transparent")
        self.operate_classic_view.grid(row=0, column=0, sticky="nsew")
        self.operate_classic_view.grid_columnconfigure(0, weight=3)
        self.operate_classic_view.grid_columnconfigure(1, weight=2, minsize=368)
        self.operate_classic_view.grid_rowconfigure(0, weight=1)

        # --- Cột trái: Camera Viewport + Tóm tắt chế độ + Nút điều hướng nhanh ---
        left_col = ctk.CTkFrame(self.operate_classic_view, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_col.grid_rowconfigure(0, weight=1)
        left_col.grid_columnconfigure(0, weight=1)

        cam_card = ctk.CTkFrame(left_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        cam_card.grid(row=0, column=0, sticky="nsew")

        cam_hdr = ctk.CTkFrame(cam_card, fg_color="transparent")
        cam_hdr.pack(fill="x", padx=14, pady=(10, 6))
        ctk.CTkLabel(cam_hdr, text="Camera trực tiếp", font=ctk.CTkFont("Segoe UI", 12, "bold"),
                     text_color=C_TEXT).pack(side="left")
        self.cam_meta_lbl = ctk.CTkLabel(cam_hdr, text="ROI: Tự động • 0 FPS",
                                         font=ctk.CTkFont("Consolas", 11), text_color=C_MUTED)
        self.cam_meta_lbl.pack(side="right", padx=(8, 0))

        self._blank_img = ctk.CTkImage(Image.new("RGB", (PREVIEW_W, PREVIEW_H), C_BG),
                                       size=(PREVIEW_DISP_W, PREVIEW_DISP_H))
        self.cam_label = ctk.CTkLabel(cam_card, text="", image=self._blank_img, corner_radius=12)
        self.cam_label.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        # Thanh tóm tắt quy tắc đang chạy & nút phân loại thủ công gọn đẹp không cắt chữ
        action_card = ctk.CTkFrame(left_col, fg_color=C_CARD, corner_radius=16,
                                   border_width=1, border_color=C_BORDER)
        action_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))

        self.mode_rule_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        self.mode_rule_lbl = ctk.CTkLabel(
            self.mode_rule_bar, text="", font=ctk.CTkFont(FONT_FAMILY, 11),
            text_color=C_TEXT_2, anchor="w", justify="left",
        )
        self.mode_rule_lbl.pack(side="left", fill="x", expand=True, padx=(10, 6), pady=6)
        self.btn_mode_rule_act = ctk.CTkButton(
            self.mode_rule_bar, text="Sửa quy tắc", width=92, height=26, corner_radius=7,
            fg_color=C_BTN_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_TEXT,
            font=ctk.CTkFont(FONT_FAMILY, 11, "bold"),
            command=self._on_mode_rule_action,
        )

        subj_choices = list(getattr(core, "SUBJECT_MODE_CHOICES", ["Vật Lí", "Hóa Học", "Toán"]))
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        subj_choices_b3 = subj_choices + [other_tok]
        sr_now = getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
        self.m5_quick_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        ctk.CTkLabel(
            self.m5_quick_bar, text="1R:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_SKY,
        ).pack(side="left", padx=(8, 3), pady=6)
        self.m5_op_b1 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices, width=98, height=28, corner_radius=8,
            fg_color=C_CARD, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin1_subject", v),
        )
        self.m5_op_b1.set(sr_now.get("bin1_subject", "Vật Lí"))
        self.m5_op_b1.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="2R:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_AMBER,
        ).pack(side="left", padx=(0, 3), pady=6)
        self.m5_op_b2 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices, width=98, height=28, corner_radius=8,
            fg_color=C_CARD, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin2_subject", v),
        )
        self.m5_op_b2.set(sr_now.get("bin2_subject", "Hóa Học"))
        self.m5_op_b2.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="PASS:", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_EMERALD,
        ).pack(side="left", padx=(0, 3), pady=6)
        self.m5_op_b3 = ctk.CTkOptionMenu(
            self.m5_quick_bar, values=subj_choices_b3, width=104, height=28, corner_radius=8,
            fg_color=C_CARD, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            font=ctk.CTkFont("Segoe UI", 11),
            command=lambda v: self._on_m5_subject_changed("bin3_subject", v),
        )
        self.m5_op_b3.set(sr_now.get("bin3_subject", "Toán"))
        self.m5_op_b3.pack(side="left", padx=(0, 6), pady=6)

        ctk.CTkLabel(
            self.m5_quick_bar, text="Khác→Lùi", font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
        ).pack(side="right", padx=(2, 8), pady=6)

        # Thanh hiển thị tiến độ tự động chia 3 lớp / 3 ngăn Mode 6 ngay trên trang Vận hành
        self.m6_quick_bar = ctk.CTkFrame(action_card, fg_color=C_SURFACE, corner_radius=10)
        self.m6_op_summary_lbl = ctk.CTkLabel(
            self.m6_quick_bar, text="", font=ctk.CTkFont(FONT_FAMILY, 11, "bold"), text_color=C_TEXT_2, anchor="w",
        )
        self.m6_op_summary_lbl.pack(side="left", fill="x", expand=True, padx=(10, 6), pady=6)
        ctk.CTkButton(
            self.m6_quick_bar, text="Sửa định mức", width=92, height=26, corner_radius=7,
            fg_color=C_BTN_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_TEXT,
            font=ctk.CTkFont(FONT_FAMILY, 11, "bold"),
            command=lambda: self._switch_page("ai"),
        ).pack(side="right", padx=(2, 8), pady=5)
        ctk.CTkButton(
            self.m6_quick_bar, text="Đặt lại 0", width=72, height=26, corner_radius=7,
            fg_color=C_DANGER_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_ROSE,
            font=ctk.CTkFont(FONT_FAMILY, 11, "bold"),
            command=self._reset_m6_active_done,
        ).pack(side="right", padx=(2, 4), pady=5)

        btn_row = ctk.CTkFrame(action_card, fg_color="transparent")
        self._op_btn_row = btn_row
        btn_row.pack(fill="x", padx=12, pady=(2, 8))
        btn_row.grid_columnconfigure((0, 1, 2), weight=3)
        btn_row.grid_columnconfigure(3, weight=2)

        man_hdr = ctk.CTkFrame(action_card, fg_color="transparent")
        self._op_manual_hdr = man_hdr
        ctk.CTkLabel(man_hdr, text="PHÂN LOẠI THỦ CÔNG", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        ctk.CTkLabel(man_hdr, text="Phím tắt: 1 · 2 · P · R", font=ctk.CTkFont("Segoe UI", 10),
                     text_color=C_MUTED).pack(side="right")
        man_hdr.pack(fill="x", padx=12, pady=(8, 0), before=btn_row)

        self.btn_1r = ctk.CTkButton(btn_row, text="1R [1]", height=38, width=0, corner_radius=11,
                                    fg_color=C_SKY, hover_color=C_SKY_H, text_color=C_INK,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                    command=lambda: self._manual_route("M1R"))
        self.btn_1r.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_2r = ctk.CTkButton(btn_row, text="2R [2]", height=38, width=0, corner_radius=11,
                                    fg_color=C_AMBER, hover_color=C_AMBER_H, text_color=C_INK,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                    command=lambda: self._manual_route("M2R"))
        self.btn_2r.grid(row=0, column=1, sticky="ew", padx=3)

        self.btn_pass = ctk.CTkButton(btn_row, text="PASS [P]", height=38, width=0, corner_radius=11,
                                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
                                      font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                      command=lambda: self._manual_route("MPASS"))
        self.btn_pass.grid(row=0, column=2, sticky="ew", padx=3)

        self.btn_rev = ctk.CTkButton(btn_row, text="Đi lùi [R]", height=38, width=0, corner_radius=11,
                                     fg_color="#3B1D2A", hover_color=C_ROSE_H, text_color="#FDA4AF",
                                     font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                     command=lambda: self._manual_route("REJECT_REV"))
        self.btn_rev.grid(row=0, column=3, sticky="ew", padx=(4, 0))

        self._update_bin_button_labels()
        self._refresh_mode5_ui()
        if hasattr(self, "_refresh_mode6_ui"):
            self._refresh_mode6_ui()
        self._refresh_mode_rule_bar()

        # --- Cột phải: Quyết định + KPI + Nhật ký Hoạt động ---
        right_col = ctk.CTkFrame(self.operate_classic_view, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_rowconfigure(2, weight=1)
        right_col.grid_columnconfigure(0, weight=1)

        # Card Kết quả gần nhất
        dec_card = ctk.CTkFrame(right_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        dec_card.grid(row=0, column=0, sticky="ew")
        self._dec_card = dec_card

        dec_top = ctk.CTkFrame(dec_card, fg_color="transparent")
        dec_top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(dec_top, text="KẾT QUẢ GẦN NHẤT", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self.bin_badge = ctk.CTkLabel(dec_top, text="CHỜ LỆNH", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                                      fg_color=C_SURFACE, text_color=C_TEXT, corner_radius=9, padx=10, pady=3)
        self.bin_badge.pack(side="right")

        self.res_title_lbl = ctk.CTkLabel(dec_card, text="Chờ sách đến Trạm 1...",
                                          font=ctk.CTkFont("Segoe UI", 15, "bold"), text_color=C_TEXT,
                                          anchor="w", justify="left", wraplength=325)
        self.res_title_lbl.pack(fill="x", padx=14, pady=(4, 2))

        self.res_note_lbl = ctk.CTkLabel(dec_card, text="",
                                         font=ctk.CTkFont("Segoe UI", 11), text_color="#93C5FD",
                                         anchor="w", justify="left", wraplength=325)
        self.res_note_lbl.pack(fill="x", padx=14, pady=(0, 6))

        # Thanh độ tin cậy mượt mà
        self.conf_bar = ctk.CTkProgressBar(dec_card, height=8, corner_radius=4,
                                           fg_color=C_SURFACE, progress_color=C_EMERALD)
        self.conf_bar.set(0.0)
        self.conf_bar.pack(fill="x", padx=14, pady=(0, 6))

        self.res_meta_lbl = ctk.CTkLabel(dec_card, text="Độ tin cậy: --  •  Phản hồi: --ms  •  Nguồn: --",
                                         font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
                                         anchor="w", justify="left", wraplength=325)
        self.res_meta_lbl.pack(fill="x", padx=14, pady=(0, 10))

        # Phản hồi nhanh Đúng / Sửa ngăn (co giãn đều không cắt chữ ở mọi kích thước)
        fb_row = ctk.CTkFrame(dec_card, fg_color="transparent")
        fb_row.pack(fill="x", padx=14, pady=(0, 12))
        self._fb_row = fb_row
        fb_row.grid_columnconfigure((0, 1, 2, 3, 4), weight=1, uniform="fb")
        ctk.CTkButton(fb_row, text="Đúng", height=30, width=0, corner_radius=9,
                      fg_color="#1D3A2F", hover_color="#22543D", text_color="#6EE7B7",
                      font=ctk.CTkFont("Segoe UI", 10, "bold"),
                      command=lambda: self.label_last(None)).grid(row=0, column=0, sticky="ew", padx=(0, 2))
        for idx, (code, lbl_fb, col) in enumerate(
            (("1R", "Sửa 1R", C_SKY), ("2R", "Sửa 2R", C_AMBER), ("PASS", "Sửa PASS", C_EMERALD), ("REJECT", "Sửa Lùi", C_ROSE)),
            start=1,
        ):
            ctk.CTkButton(fb_row, text=lbl_fb, height=30, width=0, corner_radius=9,
                          fg_color=C_SURFACE, hover_color=C_HOVER, text_color=col,
                          font=ctk.CTkFont("Segoe UI", 10, "bold"),
                          command=lambda c=code: self.label_last(c)).grid(
                              row=0, column=idx, sticky="ew",
                              padx=(2 if idx > 0 else 0, 0 if idx == 4 else 2),
                          )

        # 3 Thẻ KPI tối giản
        kpi_row = ctk.CTkFrame(right_col, fg_color="transparent")
        kpi_row.grid(row=1, column=0, sticky="ew", pady=10)
        kpi_row.grid_columnconfigure((0, 1, 2), weight=1)
        self._kpi_row = kpi_row

        self.kpi_total = self._make_kpi(kpi_row, 0, "ĐÃ QUÉT", "0", C_SKY)
        self.kpi_acc = self._make_kpi(kpi_row, 1, "ĐÚNG / XÁC NHẬN", "--", C_EMERALD)
        self.kpi_acc.configure(font=ctk.CTkFont("Segoe UI", 13, "bold"))
        self.kpi_time  = self._make_kpi(kpi_row, 2, "PHẢN HỒI", "0ms", C_AMBER)

        # Card Nhật ký hoạt động trực quan, phân màu & lọc theo nhóm
        log_card = ctk.CTkFrame(right_col, fg_color=C_CARD, corner_radius=16,
                                border_width=1, border_color=C_BORDER)
        log_card.grid(row=2, column=0, sticky="nsew")
        self._log_card = log_card
        log_card.grid_rowconfigure(2, weight=1)
        log_card.grid_columnconfigure(0, weight=1)

        log_hdr_top = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr_top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(log_hdr_top, text="NHẬT KÝ HOẠT ĐỘNG", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self.log_count_lbl = ctk.CTkLabel(log_hdr_top, text="(0)", font=ctk.CTkFont("Segoe UI", 10),
                                          text_color="#8AA0C0")
        self.log_count_lbl.pack(side="left", padx=(4, 0))

        ctk.CTkButton(log_hdr_top, text="Xóa", width=42, height=24, corner_radius=7,
                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_MUTED,
                      font=ctk.CTkFont("Segoe UI", 10), command=self._clear_log).pack(side="right")
        ctk.CTkButton(log_hdr_top, text="Sao chép", width=60, height=24, corner_radius=7,
                      fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                      font=ctk.CTkFont("Segoe UI", 10), command=self._copy_log).pack(side="right", padx=(0, 4))
        self.btn_log_detail = ctk.CTkButton(
            log_hdr_top, text="Dễ hiểu", width=74, height=24, corner_radius=7,
            fg_color=C_EMERALD_SOFT, hover_color=C_TEAL_SOFT_H, text_color=C_TEAL_TEXT,
            font=ctk.CTkFont("Segoe UI", 10, "bold"), command=self._toggle_log_detail,
        )
        self.btn_log_detail.pack(side="right", padx=(0, 4))

        log_hdr_seg = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr_seg.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        self.log_seg = ctk.CTkSegmentedButton(
            log_hdr_seg, values=["Tất cả", "Sách", "Băng tải", "Cảnh báo"], corner_radius=9, height=28,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            unselected_color=C_SURFACE, unselected_hover_color=C_HOVER,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._on_log_tab_changed,
        )
        self.log_seg.set("Tất cả")
        self.log_seg.pack(fill="x", expand=True)

        self._log_card_fonts = {
            "pill": ctk.CTkFont("Segoe UI", 11, "bold"),
            "cnt": ctk.CTkFont("Segoe UI", 10, "bold"),
            "ts": ctk.CTkFont("Segoe UI", 11),
            "title": ctk.CTkFont("Segoe UI", 12, "bold"),
            "detail": ctk.CTkFont("Segoe UI", 11),
        }
        self.log_cards_frame = ctk.CTkScrollableFrame(
            log_card, corner_radius=12, fg_color=C_PANEL_DEEP, border_width=0,
            scrollbar_button_color=C_BTN_SOFT, scrollbar_button_hover_color=C_BTN_SOFT_H,
        )
        self.log_cards_frame.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))

        self.log_box = ctk.CTkTextbox(log_card, corner_radius=12, fg_color=C_PANEL_DEEP,
                                      text_color=C_TEXT_2, font=ctk.CTkFont("Consolas", 11),
                                      border_width=0, wrap="word")
        self.log_box.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._init_log_tags()
        self.log_box.configure(state="disabled")
        self.log_box.grid_remove()
        self._render_log_box(force_scroll=True)

        # ================= CHẾ ĐỘ STUDIO TINH GỌN (BỐ CỤC MỚI HOÀN TOÀN) =================
        self.operate_refined_view = ctk.CTkFrame(page, fg_color="transparent")
        self.operate_refined_view.grid_columnconfigure(0, weight=5, uniform="station")
        self.operate_refined_view.grid_columnconfigure(1, weight=3, minsize=380, uniform="station")
        self.operate_refined_view.grid_rowconfigure(0, weight=1)
        self.operate_refined_view.grid_rowconfigure(1, weight=0)

        # Cột trái Studio: Cinema Camera Stage + Điều khiển tay tối giản
        stage_card = ctk.CTkFrame(
            self.operate_refined_view, fg_color=C_CARD, corner_radius=22,
            border_width=1, border_color=C_BORDER,
        )
        stage_card.grid(row=0, column=0, sticky="nsew", padx=(0, 18))

        stage_top = ctk.CTkFrame(stage_card, fg_color="transparent")
        stage_top.pack(fill="x", padx=20, pady=(16, 8))
        ctk.CTkLabel(
            stage_top, text="KHUNG HÌNH TRỰC TIẾP",
            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_INDIGO,
        ).pack(side="left")

        ref_mode_vals = list(self._mode_key_to_label.values()) if hasattr(self, "_mode_key_to_label") else [m["name"] for m in core.MODES.values()]
        self.ref_mode_menu = ctk.CTkOptionMenu(
            stage_top, values=ref_mode_vals, width=268, height=32, corner_radius=12,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            dropdown_fg_color=C_CARD, dropdown_hover_color=C_SURFACE,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), command=self._on_mode_changed,
        )
        self.ref_mode_menu.set(self._mode_key_to_label.get(self.active_mode, self.current_mode["name"]))
        self.ref_mode_menu.pack(side="right")

        # Keep the manual controls visible even at the minimum window height.
        viewport = ctk.CTkFrame(stage_card, fg_color=C_VIEWPORT_BG, corner_radius=14, height=1, width=1)
        self._ref_blank_img = ctk.CTkImage(
            Image.new("RGB", (680, 382), C_BG), size=(680, 382)
        )
        self.refined_cam_label = ctk.CTkLabel(
            viewport, text="", image=self._ref_blank_img, corner_radius=0,
        )
        self.refined_cam_label.place(relx=.5, rely=.5, anchor="center")
        self._camera_hint = ctk.CTkFrame(viewport, fg_color=C_VIEWPORT_BG, corner_radius=0)
        self._camera_hint.place(relwidth=1, relheight=1)
        prompt = ctk.CTkFrame(self._camera_hint, fg_color="transparent")
        prompt.place(relx=.5, rely=.5, anchor="center")
        self._camera_heading = ctk.CTkLabel(
            prompt, text="Chưa có hình từ camera", font=ctk.CTkFont("Segoe UI", 21, "bold"), text_color=C_TEXT)
        self._camera_heading.pack()
        ctk.CTkLabel(prompt, text="Chọn nguồn hình và kiểm tra kết nối trong Thiết bị.",
                     font=ctk.CTkFont("Segoe UI", 13), text_color=C_MUTED).pack(pady=(2, 14))
        ctk.CTkButton(prompt, text="Mở thiết bị  →", command=lambda: self._switch_page("hardware"),
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                      height=36, corner_radius=9, font=ctk.CTkFont("Segoe UI", 13, "bold")).pack()
        viewport.bind("<Configure>", self._size_station_preview, add="+")

        # Thanh điều khiển ngăn thủ công (Tonal sang trọng, không chói)
        dock_row = ctk.CTkFrame(stage_card, fg_color="transparent")
        dock_row.pack(side="bottom", fill="x", padx=18, pady=(0, 16))
        ctk.CTkLabel(stage_card, text="ĐIỀU KHIỂN TAY", anchor="w", height=22, text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="bottom", fill="x", padx=20, pady=(5, 3))
        viewport.pack(fill="both", expand=True, padx=18, pady=(4, 2))
        dock_row.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="refdock")
        for idx_d, (lbl_d, cmd_d, fg_d, txt_d, bdr_d) in enumerate((
            ("Ngăn 1   ·   1", "M1R", "#16232D", "#7DD3FC", "#1F3647"),
            ("Ngăn 2   ·   2", "M2R", "#282112", "#FDE047", "#3F331B"),
            ("Ngăn 3   ·   P", "MPASS", "#14261C", "#86EFAC", "#1E3B2B"),
            ("Trả lại   ·   R", "REJECT_REV", "#2A161B", "#FDA4AF", "#422028"),
        )):
            ctk.CTkButton(
                dock_row, text=lbl_d, width=1, height=38, corner_radius=12,
                fg_color=fg_d, hover_color=C_HOVER, text_color=txt_d,
                border_width=1, border_color=bdr_d,
                font=ctk.CTkFont("Segoe UI", 12, "bold"),
                command=lambda c=cmd_d: self._manual_route(c),
            ).grid(row=0, column=idx_d, sticky="ew", padx=(0 if idx_d == 0 else 5, 0 if idx_d == 3 else 5))

        self._station_manual_buttons = dock_row.winfo_children()
        self._update_station_conveyor(False, False)

        # Cột phải Studio: Thẻ Editorial Spotlight + Sách vừa nhận diện
        spot_card = ctk.CTkFrame(
            self.operate_refined_view, fg_color=C_CARD, corner_radius=22,
            border_width=1, border_color=C_BORDER,
        )
        spot_card.grid(row=0, column=1, sticky="nsew")

        scan_header = ctk.CTkFrame(spot_card, fg_color="transparent", height=28)
        scan_header.pack(fill="x", padx=22, pady=(12, 2))
        self._result_button = ctk.CTkButton(
            scan_header, text="Chi tiết", width=108, height=26, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_TEXT,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), state="disabled",
            command=self._open_result_detail)
        self._result_button.pack(side="right")
        self._result_header = ctk.CTkLabel(
            scan_header, text="KẾT QUẢ QUÉT",
            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_INDIGO, anchor="w")
        self._result_header.pack(side="left", fill="x", expand=True)

        cover_row = ctk.CTkFrame(spot_card, fg_color="transparent", height=62)
        cover_row.pack(fill="x", padx=22, pady=(0, 5))
        cover_row.pack_propagate(False)
        self._cover_preview = ctk.CTkLabel(cover_row, text="Bìa", width=52, height=60, corner_radius=6,
                                           fg_color=C_SURFACE, text_color=C_MUTED)
        self._cover_preview.pack(side="left", padx=(0, 10))
        self.ref_title_lbl = ctk.CTkLabel(
            cover_row, text="Chưa có kết quả",
            font=ctk.CTkFont(FONT_FAMILY, 20, "bold"), text_color=C_TEXT,
            anchor="w", justify="left", wraplength=340,
        )
        self.ref_title_lbl.configure(wraplength=255, font=ctk.CTkFont(FONT_FAMILY, 16, "bold"))
        self.ref_title_lbl.pack(fill="x", expand=True)

        self.ref_bin_banner = ctk.CTkLabel(
            spot_card, text="Chưa phân ngăn",
            font=ctk.CTkFont("Segoe UI", 14, "bold"),
            fg_color=C_SURFACE, text_color=C_INDIGO,
            corner_radius=12, height=44,
        )
        self.ref_bin_banner.pack(fill="x", padx=22, pady=(0, 4))

        self.ref_note_lbl = ctk.CTkLabel(
            spot_card, text="Nhấn phím cách để quét khi đã có hình.",
            font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED,
            anchor="w", justify="left", wraplength=340,
        )
        self.ref_note_lbl.pack(fill="x", padx=22, pady=(0, 1))
        self._result_ack = ctk.CTkLabel(spot_card, text="Chưa có lệnh", height=20, anchor="w",
                                        font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_MUTED)
        self._result_ack.pack(fill="x", padx=22)

        self._scan_details = ctk.CTkLabel(spot_card, text="Chưa có số liệu", anchor="w", height=23,
                                           font=ctk.CTkFont("Segoe UI", 12), text_color=C_MUTED)
        self._scan_details.pack(fill="x", padx=22)
        self._feedback_header = ctk.CTkLabel(spot_card, text="XÁC NHẬN HOẶC SỬA KẾT QUẢ", anchor="w", height=22,
                                              font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_MUTED)
        self._feedback_header.pack(fill="x", padx=22, pady=(3, 3))
        ref_fb = ctk.CTkFrame(spot_card, fg_color="transparent")
        ref_fb.pack(fill="x", padx=22, pady=(0, 10))
        ref_fb.grid_columnconfigure((0, 1, 2, 3, 4), weight=1, uniform="reffb")
        ctk.CTkButton(
            ref_fb, text="Đúng", height=32, width=0, corner_radius=10,
            fg_color=C_EMERALD_SOFT, hover_color=C_TEAL_SOFT_H, text_color=C_TEAL_TEXT,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=lambda: self.label_last(None),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        for i_fb, (c_fb, l_fb, tc_fb) in enumerate((
            ("1R", "Sửa 1", C_SKY), ("2R", "Sửa 2", C_AMBER),
            ("PASS", "Sửa 3", C_EMERALD), ("REJECT", "Ghi trả", C_ROSE),
        ), start=1):
            ctk.CTkButton(
                ref_fb, text=l_fb, height=32, width=0, corner_radius=10,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color=tc_fb,
                font=ctk.CTkFont("Segoe UI", 11, "bold"),
                command=lambda c=c_fb: self.label_last(c),
            ).grid(row=0, column=i_fb, sticky="ew", padx=(3, 0 if i_fb == 4 else 3))

        self._feedback_buttons = ref_fb.winfo_children() + self._fb_row.winfo_children()
        for button in self._feedback_buttons:
            button.configure(state="disabled")
        ctk.CTkFrame(spot_card, height=1, fg_color=C_BORDER).pack(fill="x", padx=22, pady=(0, 6))

        recent_header = ctk.CTkFrame(spot_card, fg_color="transparent")
        recent_header.pack(fill="x", padx=22, pady=(0, 4))
        ctk.CTkLabel(recent_header, text="CHỌN LƯỢT ĐỂ SỬA", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C_MUTED).pack(side="left")
        self._follow_latest = ctk.CTkButton(recent_header, text="Đang theo dõi", width=116, height=24,
                                            state="disabled", fg_color=C_SURFACE, text_color=C_AMBER,
                                            command=self._resume_live_result)
        self._follow_latest.pack(side="right")
        self._refined_recent_list = ctk.CTkScrollableFrame(spot_card, height=80, fg_color="transparent",
                                                           scrollbar_button_color=C_BORDER, scrollbar_button_hover_color=C_MUTED)
        self._refined_recent_list.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self._render_refined_recent_list()

        # Thanh quy tắc mỏng bên dưới
        ref_bottom = ctk.CTkFrame(
            self.operate_refined_view, height=40, fg_color=C_CARD, corner_radius=12,
            border_width=1, border_color=C_BORDER,
        )
        ref_bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ref_bottom.grid_propagate(False)
        self.ref_rule_lbl = ctk.CTkLabel(
            ref_bottom, text="Quy tắc: Lớp 10 -> Ngăn 1  |  Lớp 11 -> Ngăn 2  |  Lớp 12 -> Ngăn 3",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED, anchor="w",
        )
        self.ref_rule_lbl.pack(side="left", fill="x", expand=True, padx=16)
        ctk.CTkButton(
            ref_bottom, text="Xem số liệu", height=26, width=128, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_TEXT,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._switch_to_classic_quick,
        ).pack(side="right", padx=10)

    def _make_kpi(self, parent, col, title, value, color):
        tile = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=14,
                            border_width=1, border_color=C_BORDER)
        tile.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0 if col == 2 else 5))
        ctk.CTkLabel(tile, text=title, font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     text_color=C_MUTED).pack(pady=(10, 2))
        val = ctk.CTkLabel(tile, text=value, font=ctk.CTkFont("Segoe UI", 18, "bold"),
                           text_color=color)
        val.pack(pady=(0, 10))
        return val

    # ---------------- TRANG 2: PHẦN CỨNG & CÂN CHỈNH SERVO ----------------
