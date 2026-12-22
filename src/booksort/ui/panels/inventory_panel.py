# -*- coding: utf-8 -*-
"""Inventory page UI builder."""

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
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_CARD, C_EMERALD, C_EMERALD_H,
    C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H, C_INDIGO_H, C_INK, C_MUTED,
    C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK, C_SKY_DK_H, C_SKY_H,
    C_SURFACE, C_TEXT, PREVIEW_DISP_H, PREVIEW_DISP_W, PREVIEW_H, PREVIEW_W,
)
from booksort.vision import gemini_vision as gv

_LOG = logging.getLogger(__name__)


class InventoryPanelMixin:
    def _build_page_inventory(self):
        page = ctk.CTkFrame(self.pages_container, fg_color=C_CARD, corner_radius=16,
                            border_width=1, border_color=C_BORDER)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=1)
        self.pages["inventory"] = page

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=12)
        hdr.grid_columnconfigure(0, weight=1)

        hdr_row = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_row.grid(row=0, column=0, sticky="ew")
        self.inv_total_lbl = ctk.CTkLabel(hdr_row, text="Tổng số sách đã kiểm kê: 0 cuốn",
                                          font=ctk.CTkFont("Segoe UI", 14, "bold"), text_color=C_TEXT)
        self.inv_total_lbl.pack(side="left")
        self._pending_inv_label = ctk.CTkLabel(hdr_row, text="Chờ ESP32: 0", text_color=C_AMBER)
        self._pending_inv_label.pack(side="left", padx=12)
        self._inv_review_button = ctk.CTkButton(hdr_row, text="Cần kiểm tra · 0", state="disabled",
                                                width=132, height=32, fg_color=C_SURFACE,
                                                text_color=C_AMBER, command=self._show_inventory_exceptions)
        self._inv_review_button.pack(side="left")
        ctk.CTkButton(hdr_row, text="Xuất CSV", width=96, height=32, corner_radius=9,
                      fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                      command=self._export_inventory).pack(side="right", padx=(6, 0))
        ctk.CTkButton(hdr_row, text="Xóa bảng", width=88, height=32, corner_radius=9,
                      fg_color=C_SURFACE, hover_color=C_ROSE_H,
                      command=self._clear_inventory).pack(side="right")

        ctk.CTkLabel(hdr, text="Kiểm kê tủ sách theo môn học & khối lớp. Bấm 'Cần kiểm tra' để xem các lượt chưa được ESP32 xác nhận.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     justify="left", wraplength=820).grid(row=1, column=0, sticky="ew", pady=(8, 0))

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Modern.Treeview", background=C_BG, fieldbackground=C_BG,
                        foreground=C_TEXT, rowheight=30, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Modern.Treeview.Heading", background=C_SURFACE, foreground=C_INDIGO,
                        relief="flat", font=("Segoe UI", 10, "bold"))
        style.map("Modern.Treeview", background=[("selected", C_INDIGO_DK)], foreground=[("selected", C_TEXT)])

        tree_wrap = ctk.CTkFrame(page, fg_color=C_BG, corner_radius=12)
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        self.inv_tree_wrap = tree_wrap
        inv_scroll = ttk.Scrollbar(tree_wrap, orient="vertical")
        self.inv_tree = ttk.Treeview(tree_wrap, columns=("subject", "g10", "g11", "g12", "g_other", "total"),
                                     show="headings", style="Modern.Treeview", yscrollcommand=inv_scroll.set)
        inv_scroll.configure(command=self.inv_tree.yview)
        for col, text, w in [("subject", "Môn học", 240), ("g10", "Lớp 10", 95),
                             ("g11", "Lớp 11", 95), ("g12", "Lớp 12", 95),
                             ("g_other", "Khác", 90), ("total", "Tổng", 95)]:
            self.inv_tree.heading(col, text=text)
            self.inv_tree.column(col, width=w, anchor="w" if col == "subject" else "center")
        inv_scroll.pack(side="right", fill="y", padx=(0, 4), pady=6)
        self.inv_tree.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)

        self.inv_refined_cards = ctk.CTkScrollableFrame(page, fg_color=C_BG, corner_radius=12)
        self.inv_refined_cards.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))

    # ---------------- TRANG 5: SỐ HÓA & SLIMS ----------------
