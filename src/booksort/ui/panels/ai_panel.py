# -*- coding: utf-8 -*-
"""AI & cloud settings page UI builder."""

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


class AIPanelMixin:
    def _build_page_ai(self):
        page = ctk.CTkScrollableFrame(self.pages_container, fg_color="transparent", corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure((0, 1), weight=1)
        self.pages["ai"] = page

        # Card 1: Động cơ AI (Cục bộ EasyOCR / Hybrid / Cloud Vision)
        c1 = self._make_card(page, "Động cơ AI & Cloud Vision", 0, 0)
        self._ocr_device = ctk.CTkLabel(c1, text="EasyOCR · Chưa nạp mô hình", anchor="w",
                                         font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_AMBER)
        self._ocr_device.pack(fill="x", padx=14, pady=(0, 4))
        self.engine_seg = ctk.CTkSegmentedButton(
            c1, values=["Cục Bộ", "Hybrid", "Cloud Vision"], height=36, corner_radius=10,
            fg_color=C_SURFACE, selected_color=C_INDIGO_DK, selected_hover_color=C_INDIGO_DK_H,
            command=self._on_engine_changed
        )
        _eng_label = {"gemini": "Cloud Vision", "hybrid": "Hybrid"}.get(self.ai_engine, "Cục Bộ")
        self.engine_seg.set(_eng_label)
        self.engine_seg.pack(fill="x", padx=14, pady=(8, 6))
        ctk.CTkLabel(c1, text="Cục Bộ = nhanh, không cần mạng. Hybrid = tự dùng Cloud khi ảnh mờ. Cloud = chính xác cao khi có mạng.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=400, justify="left").pack(fill="x", padx=14, pady=(0, 6))

        r_prov = ctk.CTkFrame(c1, fg_color="transparent")
        r_prov.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_prov, text="Cloud chính", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.provider_seg = ctk.CTkSegmentedButton(
            r_prov, values=["OpenRouter", "Google Gemini"], height=28, corner_radius=8,
            fg_color=C_SURFACE, selected_color=C_SKY_DK, selected_hover_color=C_SKY_DK_H,
            command=self._on_cloud_provider_changed,
        )
        self.provider_seg.set("OpenRouter" if self.cloud_provider == "openrouter" else "Google Gemini")
        self.provider_seg.pack(side="left", fill="x", expand=True)

        # Cấu hình Google Gemini Cloud
        r_gkey = ctk.CTkFrame(c1, fg_color="transparent")
        r_gkey.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gkey, text="Gemini Key", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.api_key_entry = ctk.CTkEntry(
            r_gkey, placeholder_text="AIza...", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.gemini_api_key:
            self.api_key_entry.insert(0, self.gemini_api_key)
        self.api_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_show_gkey = ctk.CTkButton(
            r_gkey, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_api_key_visibility
        )
        self.btn_show_gkey.pack(side="right")

        r_gmod = ctk.CTkFrame(c1, fg_color="transparent")
        r_gmod.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gmod, text="Model Gemini", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.gemini_model_var = ctk.StringVar(value=self.gemini_model)
        g_models = list(gv.GEMINI_MODELS)
        if self.gemini_model and self.gemini_model not in g_models:
            g_models.insert(0, self.gemini_model)
        self.gemini_model_box = ctk.CTkComboBox(
            r_gmod, variable=self.gemini_model_var, values=g_models, width=110,
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
            button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            command=self._on_cloud_model_changed,
        )
        self.gemini_model_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_scan_models = ctk.CTkButton(
            r_gmod, text="Quét", width=64, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self.check_available_models
        )
        self.btn_scan_models.pack(side="right")

        # OpenRouter Vision Cloud
        r_orkey = ctk.CTkFrame(c1, fg_color="transparent")
        r_orkey.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_orkey, text="OpenRouter", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.or_key_entry = ctk.CTkEntry(
            r_orkey, placeholder_text="sk-or-v1-...", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•",
        )
        if self.openrouter_api_key:
            self.or_key_entry.insert(0, self.openrouter_api_key)
        self.or_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_show_orkey = ctk.CTkButton(
            r_orkey, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_or_key_visibility,
        )
        self.btn_show_orkey.pack(side="right")

        r_ormod = ctk.CTkFrame(c1, fg_color="transparent")
        r_ormod.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_ormod, text="Model OR", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.or_model_var = ctk.StringVar(value=self.openrouter_model)
        or_models = list(gv.OPENROUTER_MODELS)
        if self.openrouter_model and self.openrouter_model not in or_models:
            or_models.insert(0, self.openrouter_model)
        self.or_model_box = ctk.CTkComboBox(
            r_ormod, variable=self.or_model_var, values=or_models, width=110,
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
            button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            command=self._on_cloud_model_changed,
        )
        self.or_model_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            r_ormod, text="Test OR", width=68, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_openrouter_connection,
        ).pack(side="right")

        r_gb = ctk.CTkFrame(c1, fg_color="transparent")
        r_gb.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gb, text="Books Key", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        ctk.CTkButton(
            r_gb, text="Tra thử", width=66, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_book_lookup
        ).pack(side="right")
        self.btn_show_gbkey = ctk.CTkButton(
            r_gb, text="Hiện", width=46, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_gbooks_key_visibility,
        )
        self.btn_show_gbkey.pack(side="right", padx=(0, 4))
        self.gbooks_key_entry = ctk.CTkEntry(
            r_gb, placeholder_text="Google Books Key (tùy chọn)", height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.google_books_api_key:
            self.gbooks_key_entry.insert(0, self.google_books_api_key)
        self.gbooks_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))

        r_gact = ctk.CTkFrame(c1, fg_color="transparent")
        r_gact.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_gact, text="Timeout (s)", width=82, anchor="w", text_color=C_MUTED).pack(side="left")
        self.gemini_timeout_entry = ctk.CTkEntry(
            r_gact, width=50, height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        self.gemini_timeout_entry.insert(0, str(int(self.gemini_timeout) if self.gemini_timeout.is_integer() else self.gemini_timeout))
        self.gemini_timeout_entry.pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            r_gact, text="Lưu tất cả", width=88, height=30, corner_radius=9,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, command=self.save_gemini_settings
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            r_gact, text="Test Gemini", width=90, height=30, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_gemini_connection
        ).pack(side="left")

        self.gemini_detail_lbl = ctk.CTkLabel(
            c1, text=f"Cloud: {self._active_cloud_label() if self._has_cloud_key() else 'Chưa có API Key'}",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_SKY if self._has_cloud_key() else C_MUTED,
            anchor="w", justify="left", wraplength=360
        )
        self.gemini_detail_lbl.pack(fill="x", padx=14, pady=(2, 4))

        self.web_switch = ctk.CTkSwitch(c1, text="Tra cứu Google Books + kiểm chứng PPDVN (VN)",
                                        progress_color=C_INDIGO, command=self._save_config)
        if self.config.get("web_lookup", True):
            self.web_switch.select()
        self.web_switch.pack(anchor="w", padx=14, pady=(4, 10))

        ctk.CTkLabel(
            c1, text="Chế độ giao diện (App & Web)",
            font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT
        ).pack(anchor="w", padx=14, pady=(2, 4))
        self.web_ui_mode_seg = ctk.CTkSegmentedButton(
            c1,
            values=["Tinh gọn (Sang trọng)", "Đầy đủ (Số liệu)"],
            height=30,
            corner_radius=9,
            selected_color=C_INDIGO_DK,
            selected_hover_color=C_INDIGO_DK_H,
            command=self._on_web_ui_mode_change,
        )
        self.web_ui_mode_seg.set("Đầy đủ (Số liệu)" if self.app_ui_mode == "classic" else "Tinh gọn (Sang trọng)")
        self.web_ui_mode_seg.pack(fill="x", padx=14, pady=(0, 12))

        # Card 2: Dạy AI nhanh (Active Learning)
        c2 = self._make_card(page, "Dạy thêm mẫu cho Bộ nhớ AI", 0, 1)
        self.manual_entry = ctk.CTkEntry(c2, placeholder_text="Nhập tên sách / từ khóa cần dạy...",
                                         height=36, corner_radius=10, fg_color=C_SURFACE, border_color=C_BORDER)
        self.manual_entry.pack(fill="x", padx=14, pady=6)

        m_row = ctk.CTkFrame(c2, fg_color="transparent")
        m_row.pack(fill="x", padx=14, pady=(4, 12))
        self.manual_bin_menu = ctk.CTkOptionMenu(m_row, values=["1R · Ngăn 1", "2R · Ngăn 2", "PASS · Đi thẳng"], width=148,
                                                 height=34, corner_radius=9, fg_color=C_SURFACE)
        self.manual_bin_menu.set("1R · Ngăn 1")
        self.manual_bin_menu.pack(side="left", padx=(0, 8))
        self._update_bin_button_labels()
        ctk.CTkButton(m_row, text="+ Lưu mẫu & Huấn luyện", height=34, corner_radius=10,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                      command=self._add_manual_sample).pack(side="left", fill="x", expand=True)

        seed_row = ctk.CTkFrame(c2, fg_color="transparent")
        seed_row.pack(fill="x", padx=14, pady=(0, 10))
        seed_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            seed_row, text="Nạp bìa từ Tệp ảnh", height=32, width=0, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._seed_cover_from_file,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            seed_row, text="Chụp bìa từ Camera", height=32, width=0, corner_radius=9,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._seed_cover_from_camera,
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        # Cô lập dữ liệu & kiểm soát chi phí API nền
        ctk.CTkFrame(c2, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(c2, text="Đồng bộ & Chi phí API nền",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT).pack(anchor="w", padx=14, pady=(0, 4))

        def _toggle_cls_sync():
            self.classification_sync_enabled = bool(self.cls_sync_switch.get())
            self._save_config()

        self.cls_sync_switch = ctk.CTkSwitch(
            c2, text="Lưu & đồng bộ Mode Phân loại lên Web/SQLite/Thống kê",
            progress_color=C_EMERALD, command=_toggle_cls_sync,
        )
        if self.classification_sync_enabled:
            self.cls_sync_switch.select()
        self.cls_sync_switch.pack(anchor="w", padx=14, pady=(2, 4))

        def _toggle_slims_bg():
            self.slims_bg_auto_enrich = bool(self.slims_bg_switch.get())
            self._save_config()

        self.slims_bg_switch = ctk.CTkSwitch(
            c2, text="Tự làm giàu SLiMS chạy nền sau khi quét (tốn API)",
            progress_color=C_AMBER, command=_toggle_slims_bg,
        )
        if self.slims_bg_auto_enrich:
            self.slims_bg_switch.select()
        self.slims_bg_switch.pack(anchor="w", padx=14, pady=(2, 6))

        # Google Drive Cache Uploader (Training Data thật sau 10s rảnh)
        ctk.CTkFrame(c2, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(c2, text="Lưu Training Data lên Google Drive (Cache máy)",
                     font=ctk.CTkFont("Segoe UI", 12, "bold"), text_color=C_TEXT).pack(anchor="w", padx=14, pady=(0, 4))
        self.drive_sync_switch = ctk.CTkSwitch(
            c2, text="Tự đẩy ảnh lên Drive khi rảnh & xóa cache máy",
            progress_color=C_EMERALD, command=self.save_drive_settings
        )
        if self.drive_sync_enabled:
            self.drive_sync_switch.select()
        self.drive_sync_switch.pack(anchor="w", padx=14, pady=(2, 6))

        r_durl = ctk.CTkFrame(c2, fg_color="transparent")
        r_durl.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(r_durl, text="Webhook", width=64, anchor="w", text_color=C_MUTED).pack(side="left")
        self.drive_url_entry = ctk.CTkEntry(
            r_durl, placeholder_text="URL Web App Apps Script (https://script.google.com/.../exec)",
            height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        if self.drive_webhook_url:
            self.drive_url_entry.insert(0, self.drive_webhook_url)
        self.drive_url_entry.pack(side="left", fill="x", expand=True)

        r_dopt = ctk.CTkFrame(c2, fg_color="transparent")
        r_dopt.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_dopt, text="Chờ (s)", width=46, anchor="w", text_color=C_MUTED).pack(side="left")
        self.drive_delay_entry = ctk.CTkEntry(
            r_dopt, width=42, height=30, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER
        )
        self.drive_delay_entry.insert(0, str(int(self.drive_idle_delay_sec)))
        self.drive_delay_entry.pack(side="left", padx=(0, 4))
        ctk.CTkButton(r_dopt, text="Script", width=54, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self._open_drive_script).pack(side="right")
        ctk.CTkButton(r_dopt, text="Test", width=48, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self.test_drive_connection).pack(side="right", padx=(0, 4))
        ctk.CTkButton(r_dopt, text="Lưu", width=42, height=30, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, command=self.save_drive_settings).pack(side="right", padx=(0, 4))
        self.btn_show_dtoken = ctk.CTkButton(r_dopt, text="Hiện", width=44, height=30, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_HOVER, command=self._toggle_drive_token_visibility)
        self.btn_show_dtoken.pack(side="right", padx=(0, 4))
        self.drive_token_entry = ctk.CTkEntry(
            r_dopt, placeholder_text="Token bí mật", width=70, height=30, corner_radius=9,
            fg_color=C_SURFACE, border_color=C_BORDER, show="•"
        )
        if self.drive_webhook_token:
            self.drive_token_entry.insert(0, self.drive_webhook_token)
        self.drive_token_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))

        drive_txt = (
            f"Drive Cache: Đã bật (chờ {int(self.drive_idle_delay_sec)}s rảnh rồi tải & xóa cache)"
            if (self.drive_sync_enabled and self.drive_webhook_url)
            else "Drive Cache: Chưa bật (bấm Script để lấy mã dán lên Google Apps Script)"
        )
        self.drive_detail_lbl = ctk.CTkLabel(
            c2, text=drive_txt, font=ctk.CTkFont("Segoe UI", 11),
            text_color=C_EMERALD if (self.drive_sync_enabled and self.drive_webhook_url) else C_MUTED,
            anchor="w", justify="left", wraplength=380
        )
        self.drive_detail_lbl.pack(fill="x", padx=14, pady=(2, 10))

        # Card 3: Tùy chỉnh Mode 3 (Span 2 cột)
        c3 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c3.grid(row=1, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        ctk.CTkLabel(c3, text="Quy tắc Tùy chỉnh (Mode 3)", font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT).pack(anchor="w", padx=14, pady=(12, 8))

        self.m3_entries = {}
        for key, lbl in [
            ("bin1_name", "Tên Ngăn 1 (1R)"), ("bin1_desc", "Mô tả / Từ khóa Ngăn 1"),
            ("bin2_name", "Tên Ngăn 2 (2R)"), ("bin2_desc", "Mô tả / Từ khóa Ngăn 2"),
            ("bin3_name", "Tên Ngăn 3 (PASS)"), ("bin3_desc", "Mô tả / Từ khóa Ngăn 3"),
            ("extra_prompt", "Ghi chú thêm cho AI"),
        ]:
            row = ctk.CTkFrame(c3, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=4)
            ctk.CTkLabel(row, text=lbl, width=180, anchor="w", text_color=C_MUTED).pack(side="left", anchor="n", pady=5)
            if key == "extra_prompt":
                col_ep = ctk.CTkFrame(row, fg_color="transparent")
                col_ep.pack(side="left", fill="x", expand=True)
                tb = ctk.CTkTextbox(
                    col_ep, height=68, corner_radius=9, fg_color=C_SURFACE,
                    border_width=1, border_color=C_BORDER, wrap="word",
                    font=ctk.CTkFont("Segoe UI", 12),
                )
                tb.pack(fill="x", expand=True)
                ent = _TextboxEntryAdapter(tb)
                ent.insert(0, self.custom_rules.get(key, ""))
                ctk.CTkLabel(
                    col_ep,
                    text="VD: bìa đỏ vào ngăn 1, lớp 1-9 hoặc truyện thì đi lùi, vật lạ dừng băng tải...",
                    font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                ).pack(anchor="w", pady=(2, 0))
            else:
                ent = ctk.CTkEntry(row, height=32, corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER)
                ent.insert(0, self.custom_rules.get(key, ""))
                ent.pack(side="left", fill="x", expand=True)
            self.m3_entries[key] = ent

        m3_pre_row = ctk.CTkFrame(c3, fg_color="transparent")
        m3_pre_row.pack(fill="x", padx=14, pady=(6, 4))
        ctk.CTkLabel(m3_pre_row, text="Mẫu nhanh:", width=90, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        m3_presets_row1 = [
            ("SGK / Nâng cao / Truyện lùi", {
                "bin1_name": "Sách Ngoại Ngữ",
                "bin1_desc": "Sách tiếng Anh, tiếng Pháp, tiếng Trung, từ điển, IELTS, TOEIC",
                "bin2_name": "Nâng Cao & Luyện Thi",
                "bin2_desc": "Sách nâng cao, bồi dưỡng học sinh giỏi, bộ đề luyện thi THPT",
                "bin3_name": "SGK Chính Khóa",
                "bin3_desc": "Sách giáo khoa, sách bài tập lớp 10, 11, 12",
                "extra_prompt": "Truyện tranh, tiểu thuyết và sách lớp 1-9 cho băng tải đi lùi; vật lạ không phải sách thì dừng băng tải.",
            }),
            ("3 Bộ sách (KNTT/CTST/CD)", {
                "bin1_name": "Kết nối tri thức",
                "bin1_desc": "Sách giáo khoa, chuyên đề bộ Kết nối tri thức với cuộc sống",
                "bin2_name": "Chân trời sáng tạo",
                "bin2_desc": "Sách giáo khoa, chuyên đề bộ Chân trời sáng tạo",
                "bin3_name": "Cánh diều",
                "bin3_desc": "Sách giáo khoa, chuyên đề bộ Cánh diều",
                "extra_prompt": "Sách ngoài 3 bộ sách trên và sách lớp 1-9 cho đi lùi; vật lạ không phải sách thì dừng băng tải.",
            }),
            ("Khối Tự Nhiên / Xã Hội", {
                "bin1_name": "Khối Tự Nhiên",
                "bin1_desc": "Toán, Vật lí, Hóa học, Sinh học, Tin học, Công nghệ",
                "bin2_name": "Khối Xã Hội",
                "bin2_desc": "Ngữ văn, Lịch sử, Địa lí, GDKT & PL, Tiếng Anh",
                "bin3_name": "Khác & Truyện",
                "bin3_desc": "Truyện tranh, tiểu thuyết, sách kỹ năng sống, sách khác",
                "extra_prompt": "Vật lạ không phải sách thì cho băng tải đi lùi.",
            }),
        ]
        m3_presets_row2 = [
            ("3 Môn (Lí / Hóa / Toán)", {
                "bin1_name": "Vật Lí",
                "bin1_desc": "Toàn bộ sách môn Vật Lí (lớp 10, 11, 12, SBT, chuyên đề)",
                "bin2_name": "Hóa Học",
                "bin2_desc": "Toàn bộ sách môn Hóa Học (lớp 10, 11, 12, SBT, chuyên đề)",
                "bin3_name": "Toán",
                "bin3_desc": "Toàn bộ sách môn Toán (lớp 10, 11, 12, SBT, chuyên đề)",
                "extra_prompt": "Các môn học khác ngoài Vật Lí, Hóa Học, Toán và vật lạ thì cho đi lùi.",
            }),
            ("Màu bìa (Cloud)", {
                "bin1_name": "Bìa Đỏ / Cam",
                "bin1_desc": "Sách có bìa chủ đạo màu đỏ, cam hoặc hồng",
                "bin2_name": "Bìa Xanh",
                "bin2_desc": "Sách có bìa chủ đạo màu xanh dương hoặc xanh lá",
                "bin3_name": "Màu bìa khác",
                "bin3_desc": "Sách bìa vàng, trắng, tím, đen hoặc màu khác",
                "extra_prompt": "Phân loại theo màu sắc chủ đạo trên bìa sách; vật lạ không phải sách thì đi lùi.",
            }),
        ]
        for p_lbl, p_data in m3_presets_row1:
            ctk.CTkButton(
                m3_pre_row, text=p_lbl, height=28, corner_radius=8,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                font=ctk.CTkFont("Segoe UI", 10, "bold"),
                command=lambda pd=p_data, pn=p_lbl: self._apply_mode3_preset(pd, pn),
            ).pack(side="left", padx=(0, 6))

        m3_pre_row2 = ctk.CTkFrame(c3, fg_color="transparent")
        m3_pre_row2.pack(fill="x", padx=14, pady=(2, 12))
        ctk.CTkLabel(m3_pre_row2, text="", width=90).pack(side="left")
        for p_lbl, p_data in m3_presets_row2:
            ctk.CTkButton(
                m3_pre_row2, text=p_lbl, height=28, corner_radius=8,
                fg_color=C_SURFACE, hover_color=C_HOVER, text_color="#D3DEF0",
                font=ctk.CTkFont("Segoe UI", 10, "bold"),
                command=lambda pd=p_data, pn=p_lbl: self._apply_mode3_preset(pd, pn),
            ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(m3_pre_row2, text="Lưu quy tắc Mode 3", height=34, corner_radius=10,
                      fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
                      font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._save_mode3_rules).pack(side="right")

        # Card 4: Cấu hình Môn học Mode 5 (Ẩn mặc định, chỉ hiện khi đang dùng legacy mode5)
        c4 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c4.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        self._m5_ai_card = c4
        if getattr(self, "active_mode", "mode1") != "mode5":
            c4.grid_remove()
        ctk.CTkLabel(
            c4, text="Cấu hình 3 Môn học (Mode 5 — Gộp lớp 10–11–12 | Khác đi lùi)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))

        subj_choices = list(getattr(core, "SUBJECT_MODE_CHOICES", ["Vật Lí", "Hóa Học", "Toán"]))
        other_tok = getattr(core, "SUBJECT_MODE_PASS_OTHER", "Các môn khác")
        subj_choices_b3 = subj_choices + [other_tok]
        sr_now = getattr(self, "subject_rules", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
        r_m5 = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m5, text="Môn Ngăn 1 (1R)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b1 = ctk.CTkOptionMenu(
            r_m5, values=subj_choices, width=150, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            command=lambda v: self._on_m5_subject_changed("bin1_subject", v),
        )
        self.m5_ai_b1.set(sr_now.get("bin1_subject", "Vật Lí"))
        self.m5_ai_b1.pack(side="left", padx=(0, 14))

        ctk.CTkLabel(r_m5, text="Môn Ngăn 2 (2R)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b2 = ctk.CTkOptionMenu(
            r_m5, values=subj_choices, width=150, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            command=lambda v: self._on_m5_subject_changed("bin2_subject", v),
        )
        self.m5_ai_b2.set(sr_now.get("bin2_subject", "Hóa Học"))
        self.m5_ai_b2.pack(side="left")

        r_m5_b3 = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5_b3.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m5_b3, text="Môn Ngăn 3 (PASS)", width=124, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m5_ai_b3 = ctk.CTkOptionMenu(
            r_m5_b3, values=subj_choices_b3, width=165, height=32, corner_radius=9,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            command=lambda v: self._on_m5_subject_changed("bin3_subject", v),
        )
        self.m5_ai_b3.set(sr_now.get("bin3_subject", "Toán"))
        self.m5_ai_b3.pack(side="left")

        r_m5_btn = ctk.CTkFrame(c4, fg_color="transparent")
        r_m5_btn.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkLabel(
            r_m5_btn, text="Môn ngoài 3 ngăn & vật không phải sách: băng tải tự động đi lùi",
            font=ctk.CTkFont("Segoe UI", 11), text_color=C_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            r_m5_btn, text="Lưu cấu hình Mode 5", height=34, corner_radius=10,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._save_mode5_rules,
        ).pack(side="right")
        self._refresh_mode5_ui()

        # Card 5: Chia sách theo Từng Lớp (Mode 6 - Span 2 cột)
        c5 = ctk.CTkFrame(page, fg_color=C_CARD, corner_radius=16,
                          border_width=1, border_color=C_BORDER)
        c5.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        c5_hdr = ctk.CTkFrame(c5, fg_color="transparent")
        c5_hdr.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            c5_hdr, text="Cấu hình Chia sách theo Từng Lớp (Mode 6 — 10/1, 10/2, 10/3...)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(side="left")
        ctk.CTkLabel(
            c5_hdr, text="Mẫu khởi tạo có thể sửa / thêm lớp / đặt lại bất kỳ lúc nào",
            font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED,
        ).pack(side="right")

        with getattr(self, "_quota_lock", nullcontext()):
            cr6 = getattr(self, "class_rules", getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
            cr6 = core.normalize_class_quota_rules(cr6) if hasattr(core, "normalize_class_quota_rules") else copy.deepcopy(cr6)
        ac6 = cr6.get("active_class") or "10/1"
        cls_names = list((cr6.get("classes") or {"10/1": {}}).keys())
        ac_cfg = (cr6.get("classes") or {}).get(ac6, {})

        r_m6_top = ctk.CTkFrame(c5, fg_color="transparent")
        r_m6_top.pack(fill="x", padx=14, pady=(4, 6))
        ctk.CTkLabel(r_m6_top, text="Lớp đang chia", width=96, anchor="w", text_color=C_MUTED).pack(side="left")
        self.m6_ai_cls = ctk.CTkOptionMenu(
            r_m6_top, values=cls_names or ["10/1"], width=106, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._on_m6_class_changed,
        )
        self.m6_ai_cls.set(ac6)
        self.m6_ai_cls.pack(side="left", padx=(0, 8))

        self.m6_new_cls_entry = ctk.CTkEntry(
            r_m6_top, placeholder_text="VD: 10/4, 11/1...", width=136, height=30, corner_radius=8,
            fg_color=C_SURFACE, border_color=C_BORDER,
        )
        self.m6_new_cls_entry.pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            r_m6_top, text="+ Thêm lớp", width=86, height=30, corner_radius=8,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._add_m6_class,
        ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            r_m6_top, text="Xóa lớp", width=68, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_ROSE_H, font=ctk.CTkFont("Segoe UI", 11),
            command=self._delete_m6_class,
        ).pack(side="left", padx=(0, 10))

        self.m6_strict_grade_sw = ctk.CTkSwitch(
            r_m6_top, text="Đúng khối lớp", progress_color=C_INDIGO,
            command=self._save_mode6_rules,
        )
        if cr6.get("strict_grade", True):
            self.m6_strict_grade_sw.select()
        self.m6_strict_grade_sw.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            r_m6_top, text="Xuất CSV", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
            command=self._export_m6_csv,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            r_m6_top, text="Nhập CSV", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 11),
            command=self._import_m6_csv,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            r_m6_top, text="Đặt lại 0", width=76, height=30, corner_radius=8,
            fg_color=C_SURFACE, hover_color=C_AMBER_H, font=ctk.CTkFont("Segoe UI", 11),
            command=self._reset_m6_active_done,
        ).pack(side="right")

        r_m6_bins = ctk.CTkFrame(c5, fg_color="transparent")
        r_m6_bins.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(r_m6_bins, text="1R:", width=34, anchor="w", text_color=C_SKY, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b1 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
        )
        self.m6_ai_b1.set(ac_cfg.get("bin1_subject", "Vật Lí"))
        self.m6_ai_b1.pack(side="left", padx=(0, 4))
        self.m6_ai_t1 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t1.insert(0, str(ac_cfg.get("bin1_target", 3)))
        self.m6_ai_t1.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r_m6_bins, text="2R:", width=34, anchor="w", text_color=C_AMBER, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b2 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
        )
        self.m6_ai_b2.set(ac_cfg.get("bin2_subject", "Hóa Học"))
        self.m6_ai_b2.pack(side="left", padx=(0, 4))
        self.m6_ai_t2 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t2.insert(0, str(ac_cfg.get("bin2_target", 4)))
        self.m6_ai_t2.pack(side="left", padx=(0, 12))

        ctk.CTkLabel(r_m6_bins, text="PASS:", width=44, anchor="w", text_color=C_EMERALD, font=ctk.CTkFont("Segoe UI", 11, "bold")).pack(side="left")
        self.m6_ai_b3 = ctk.CTkOptionMenu(
            r_m6_bins, values=subj_choices, width=116, height=30, corner_radius=8,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
        )
        self.m6_ai_b3.set(ac_cfg.get("bin3_subject", "Toán"))
        self.m6_ai_b3.pack(side="left", padx=(0, 4))
        self.m6_ai_t3 = ctk.CTkEntry(r_m6_bins, width=48, height=30, corner_radius=8, fg_color=C_SURFACE, border_color=C_BORDER)
        self.m6_ai_t3.insert(0, str(ac_cfg.get("bin3_target", 6)))
        self.m6_ai_t3.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            r_m6_bins, text="Lưu & Đồng bộ Lớp", height=30, corner_radius=9,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._save_mode6_rules,
        ).pack(side="right")

        self.m6_ai_progress_lbl = ctk.CTkLabel(
            c5, text="", font=ctk.CTkFont("Segoe UI", 11), text_color="#D3DEF0", anchor="w",
        )
        self.m6_ai_progress_lbl.pack(fill="x", padx=14, pady=(2, 4))

        m6_style = ttk.Style()
        m6_style.theme_use("clam")
        m6_style.configure("Modern.Treeview", background="#0E182A", fieldbackground="#0E182A",
                           foreground=C_TEXT, rowheight=26, borderwidth=0, font=("Segoe UI", 10))
        m6_style.configure("Modern.Treeview.Heading", background=C_SURFACE, foreground="#A5B4FC",
                           relief="flat", font=("Segoe UI", 10, "bold"))
        m6_style.map("Modern.Treeview", background=[("selected", C_INDIGO_DK)], foreground=[("selected", C_TEXT)])

        m6_tbl_wrap = ctk.CTkFrame(c5, fg_color="#0E182A", corner_radius=10)
        m6_tbl_wrap.pack(fill="x", padx=14, pady=(0, 12))
        self.m6_tree = ttk.Treeview(
            m6_tbl_wrap, columns=("cls", "grade", "b1", "b2", "b3", "total"),
            show="headings", height=4, style="Modern.Treeview",
        )
        for col, txt, w in [
            ("cls", "Lớp", 78), ("grade", "Khối", 60),
            ("b1", "Ngăn 1 (1R)", 175), ("b2", "Ngăn 2 (2R)", 175),
            ("b3", "Ngăn 3 (PASS)", 175), ("total", "Tiến độ", 90),
        ]:
            self.m6_tree.heading(col, text=txt)
            self.m6_tree.column(col, width=w, anchor="w" if col == "cls" else "center")
        self.m6_tree.bind("<Double-1>", self._on_m6_tree_select)
        self.m6_tree.pack(fill="x", expand=True, padx=6, pady=6)
        self._refresh_mode6_ui()

    # ---------------- TRANG 4: KIỂM KÊ ----------------
