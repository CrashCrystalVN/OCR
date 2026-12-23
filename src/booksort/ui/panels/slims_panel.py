# -*- coding: utf-8 -*-
"""SLiMS digitization page UI builder."""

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
    C_EMERALD, C_EMERALD_H, C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H,
    C_INDIGO_H, C_INK, C_MUTED, C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK,
    C_SKY_DK_H, C_SKY_H, C_SURFACE, C_TEXT, PREVIEW_DISP_H, PREVIEW_DISP_W,
    PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger(__name__)


class SlimsPanelMixin:
    def _build_page_slims(self):
        page = ctk.CTkFrame(self.pages_container, fg_color="transparent")
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=3, uniform="catalog")
        page.grid_columnconfigure(1, weight=2, uniform="catalog")
        self.pages["slims"] = page
        self._last_slims_info = None
        self._slims_inflight = 0
        self._slims_batch_saved = 0
        self._slims_batch_lock = threading.Lock()
        self._slims_write_lock = threading.Lock()
        self._slims_jobs = ThreadPoolExecutor(max_workers=3, thread_name_prefix="catalog")
        self._slims_errors = 0
        self._slims_version = 0
        self._slims_busy = False

        bar = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 8))
        b_row = ctk.CTkFrame(bar, fg_color="transparent")
        b_row.pack(fill="x", padx=12, pady=10)

        self._slims_camera_btn = ctk.CTkButton(b_row, width=108, text="Quét camera", height=34, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._slims_scan_camera)
        self._slims_camera_btn.pack(side="left", padx=(0, 6))
        ctk.CTkButton(b_row, width=108, text="Chọn ảnh sách...", height=34, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 12),
                      command=self._slims_scan_file).pack(side="left", padx=(0, 6))
        self._slims_add_btn = ctk.CTkButton(b_row, width=108, text="+ Bổ sung (Cam)", height=34, corner_radius=9,
                      fg_color=C_BTN_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_TEXT, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_merge_camera)
        self._slims_add_btn.pack(side="left", padx=(0, 4))
        ctk.CTkButton(b_row, width=108, text="+ Bổ sung (Ảnh)", height=34, corner_radius=9,
                      fg_color=C_BTN_SOFT, hover_color=C_BTN_SOFT_H, text_color=C_TEXT, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_merge_file).pack(side="left", padx=(0, 6))
        self._slims_save_btn = ctk.CTkButton(b_row, width=108, text="Lưu vào Kho", height=34, corner_radius=9,
                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._slims_save_last)
        self._slims_save_btn.pack(side="left", padx=(0, 6))
        ctk.CTkButton(b_row, width=108, text="Nạp chứng từ", height=34, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_upload_voucher).pack(side="left", padx=(0, 12))

        exports = ctk.CTkFrame(bar, fg_color="transparent")
        exports.pack(fill="x", padx=12, pady=(0, 6))
        ctk.CTkButton(exports, width=150, text="In Nhãn gáy PDF", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_labels_pdf).pack(side="left", padx=(6, 0))
        ctk.CTkButton(exports, width=150, text="Xuất MARC21 (.mrk)", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_marc21).pack(side="left", padx=(6, 0))
        ctk.CTkButton(exports, width=150, text="Xuất SLiMS + 19 dãy (.xlsx)", height=32, corner_radius=9,
                      fg_color=C_SKY_DK, hover_color=C_SKY_DK_H, text_color=C_TEXT, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._slims_export_xlsx).pack(side="left")
        ctk.CTkButton(exports, width=150, text="Mẫu 31 cột (.xlsx)", height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
                      command=self._slims_export_maubmmoi_xlsx).pack(side="left", padx=(0, 6))

        b_row2 = ctk.CTkFrame(bar, fg_color="transparent")
        b_row2.pack(fill="x", padx=12, pady=(0, 8))
        self.slims_batch_auto_switch = ctk.CTkSwitch(
            b_row2,
            text="Tự lưu khi quét liên tiếp (Space)",
            progress_color=C_EMERALD,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
        )
        self.slims_batch_auto_switch.pack(side="left")
        self._slims_save_status = ctk.CTkLabel(b_row2, text="Chưa có phiếu", text_color=C_MUTED,
                                               font=ctk.CTkFont("Segoe UI", 11, "bold"))
        self._slims_save_status.pack(side="left", padx=14)
        self.slims_queue_lbl = ctk.CTkLabel(
            b_row2,
            text="Hàng đợi: 0 đang xử lý  •  Đã tự lưu: 0 cuốn",
            font=ctk.CTkFont("Segoe UI", 11),
            text_color=C_MUTED,
        )
        self.slims_queue_lbl.pack(side="right")

        ctk.CTkLabel(bar, text="Quy trình: quét hoặc chọn ảnh bìa → kiểm tra & sửa nhanh → Lưu vào Kho → xuất SLiMS / MARC21 / nhãn gáy.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=1000, justify="left").pack(fill="x", padx=12, pady=(0, 8))

        # Cột trái: Camera + Sửa nhanh (hàng trên) & Phiếu biên mục SLiMS 37 trường (hàng dưới)
        left = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        left.grid(row=1, column=0, sticky="nsew", padx=(12, 6), pady=(0, 12))
        left.grid_rowconfigure(3, weight=1)
        left.grid_columnconfigure(0, weight=1)

        top_split = ctk.CTkFrame(left, fg_color="transparent")
        top_split.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        top_split.grid_columnconfigure(0, weight=0)
        top_split.grid_columnconfigure(1, weight=1)

        slims_cam_card = ctk.CTkFrame(top_split, fg_color=C_BG, corner_radius=10, border_width=1, border_color=C_BORDER)
        slims_cam_card.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        sc_hdr = ctk.CTkFrame(slims_cam_card, fg_color="transparent")
        sc_hdr.pack(fill="x", padx=8, pady=(5, 2))
        ctk.CTkLabel(sc_hdr, text="Camera", font=ctk.CTkFont("Segoe UI", 11, "bold"),
                     text_color=C_TEXT).pack(side="left")
        self._slims_cam_visible = True
        self._slims_cam_toggle_btn = ctk.CTkButton(
            sc_hdr, text="Thu gọn", width=64, height=20, corner_radius=6,
            font=ctk.CTkFont("Segoe UI", 10), fg_color=C_SURFACE, hover_color=C_HOVER,
            command=self._toggle_slims_camera_preview,
        )
        self._slims_cam_toggle_btn.pack(side="right", padx=(6, 0))
        self.slims_cam_meta_lbl = ctk.CTkLabel(sc_hdr, text="0 FPS", font=ctk.CTkFont("Consolas", 10),
                                               text_color=C_MUTED)
        self.slims_cam_meta_lbl.pack(side="right", padx=4)
        self._slims_preview_size = (200, 112)
        self._slims_blank_img = ctk.CTkImage(Image.new("RGB", (PREVIEW_W, PREVIEW_H), C_BG), size=self._slims_preview_size)
        self.slims_cam_label = ctk.CTkLabel(slims_cam_card, text="Chờ hình mới", image=self._slims_blank_img, compound="center", corner_radius=8)
        self.slims_cam_label.pack(padx=6, pady=(0, 6))

        # Khung sửa nhanh đặt ngang cạnh Camera để chừa toàn bộ nửa dưới cho Phiếu SLiMS & Log
        edit_card = ctk.CTkFrame(top_split, fg_color=C_SURFACE, corner_radius=8, border_width=1, border_color=C_BORDER)
        edit_card.grid(row=0, column=1, sticky="nsew")
        edit_card.grid_columnconfigure((1, 3), weight=1)
        self.slims_edit_vars = {}
        _quick_fields = [
            (0, 0, "title", "Nhan đề"),
            (0, 2, "isbn", "ISBN"),
            (1, 0, "author", "Tác giả chính"),
            (1, 2, "co_authors", "Đồng tác giả"),
            (2, 0, "publisher", "Nhà XB"),
            (2, 2, "publish_year", "Năm XB"),
            (3, 0, "price_vnd", "Giá bìa (đ)"),
        ]
        for r_i, c_i, fk, flbl in _quick_fields:
            ctk.CTkLabel(edit_card, text=flbl, font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED).grid(
                row=r_i, column=c_i, sticky="w", padx=(8, 4), pady=4
            )
            ent_q = ctk.CTkEntry(edit_card, height=26, corner_radius=6, fg_color=C_SURFACE, border_color=C_BORDER,
                                 font=ctk.CTkFont("Segoe UI", 11))
            ent_q.grid(row=r_i, column=c_i + 1, sticky="ew", padx=(0, 8), pady=4)
            self.slims_edit_vars[fk] = ent_q
            ent_q.bind("<KeyRelease>", lambda _e: self._mark_slims_changed(), add="+")

        slims_hdr_row = ctk.CTkFrame(left, fg_color="transparent")
        slims_hdr_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(4, 2))
        ctk.CTkLabel(slims_hdr_row, text="Phiếu SLiMS · 37 trường",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(
            slims_hdr_row, text="Mở toàn bộ phiếu", width=135, height=26, corner_radius=7,
            font=ctk.CTkFont("Segoe UI", 11, "bold"), fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
            command=self._open_slims_full_popup,
        ).pack(side="right")
        self.slims_badge_lbl = ctk.CTkLabel(
            left, text="Chưa quét · Chọn ảnh sách hoặc kết nối camera.",
            font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_SKY, anchor="w", justify="left", wraplength=540
        )
        self.slims_badge_lbl.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 4))

        self.slims_detail_box = ctk.CTkTextbox(left, height=260, font=ctk.CTkFont("Consolas", 11),
                                               fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        self.slims_detail_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.slims_detail_box.configure(state="disabled")

        # Cột phải: Thống kê 19 Dãy theo Năm / Sổ ĐKTQ
        right = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        right.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=(0, 12))
        right.grid_rowconfigure(3, weight=1)
        right.grid_columnconfigure(0, weight=1)

        rhdr = ctk.CTkFrame(right, fg_color="transparent")
        rhdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(rhdr, text="Phân bổ 19 dãy · BBK",
                     font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(rhdr, text="Làm mới", width=72, height=28, corner_radius=8,
                      fg_color=C_SURFACE, hover_color=C_HOVER,
                      command=self._refresh_slims_19_rows).pack(side="right", padx=(6, 0))
        self.slims_src_seg = ctk.CTkSegmentedButton(
            right, values=["Hóa đơn", "Kho đã quét"], height=32, dynamic_resizing=False,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            command=lambda _v: self._refresh_slims_19_rows()
        )
        self.slims_src_seg.set("Hóa đơn")
        self.slims_src_seg.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 4))

        self.slims_year_lbl = ctk.CTkLabel(right, text="Đang tải thống kê...",
                                           font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED, anchor="w")
        self.slims_year_lbl.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 6))

        self.slims_19_box = ctk.CTkTextbox(right, font=ctk.CTkFont("Consolas", 11),
                                           fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        self.slims_19_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.slims_19_box.configure(state="disabled")

        self.slims_19_cards = ctk.CTkScrollableFrame(right, fg_color=C_BG, corner_radius=10)
        self.slims_19_cards.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))

