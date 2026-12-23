# -*- coding: utf-8 -*-
"""Hardware & servo calibration page UI builder."""

from __future__ import annotations

import logging
import os
import queue
import re
import sqlite3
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


class HardwarePanelMixin:
    def _build_page_hardware(self):
        page = ctk.CTkScrollableFrame(self.pages_container, fg_color="transparent", corner_radius=0)
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure((0, 1), weight=1)
        self.pages["hardware"] = page

        # Card 1: Kết nối ESP32 & Camera
        c1 = self._make_card(page, "Cơ bản · Kết nối ESP32-S3 và camera", 0, 0)
        r1 = ctk.CTkFrame(c1, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r1, text="Cổng COM", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        self.btn_connect = ctk.CTkButton(r1, text="Kết nối", width=96, corner_radius=9,
                                         fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
                                         command=self.toggle_serial)
        self.btn_connect.pack(side="right")
        ctk.CTkButton(r1, text="Tải lại", width=58, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=self.refresh_ports).pack(side="right", padx=(0, 4))
        self.port_var = ctk.StringVar(value=self.config.get("port", "COM6"))
        self.port_menu = ctk.CTkOptionMenu(r1, variable=self.port_var, values=[self.port_var.get() or "COM6"],
                                           width=90, corner_radius=9, fg_color=C_SURFACE)
        self.port_menu.pack(side="left", fill="x", expand=True, padx=(0, 4))

        r2 = ctk.CTkFrame(c1, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2, text="Camera", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        ctk.CTkButton(r2, text="Mở", width=46, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=self.open_camera).pack(side="right")
        ctk.CTkButton(r2, text="Phone", width=54, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_INDIGO, command=self._open_phone_cam_dialog).pack(side="right", padx=(0, 4))
        self.btn_refresh_cams = ctk.CTkButton(r2, text="Tải lại", width=56, corner_radius=9, fg_color=C_SURFACE,
                                              hover_color=C_HOVER, command=self.refresh_cameras)
        self.btn_refresh_cams.pack(side="right", padx=(0, 4))
        init_cam = str(self.config.get("cam_idx", 0))
        self.cam_var = ctk.StringVar(value=init_cam)
        self.cam_menu = ctk.CTkComboBox(r2, variable=self.cam_var, values=[init_cam], width=90,
                                        corner_radius=9, fg_color=C_SURFACE, border_color=C_BORDER,
                                        button_color="#1E3050", button_hover_color=C_HOVER,
                                        command=self._on_camera_selected)
        self.cam_menu.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.cam_entry = self.cam_menu._entry

        r2b = ctk.CTkFrame(c1, fg_color="transparent")
        r2b.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2b, text="Vùng ROI", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        roi_map = {
            "auto": "Tự động bám sách",
            "bg_sub": "Tách nền ΔLab (Chính xác)",
            "center": "Trung tâm 84%",
            "full": "Toàn khung 96%",
        }
        self.roi_menu = ctk.CTkOptionMenu(r2b, values=list(roi_map.values()), width=145, corner_radius=9,
                                          fg_color=C_SURFACE, command=self._on_roi_changed)
        self.roi_menu.set(roi_map.get(self.roi_mode, "Tự động bám sách"))
        self.roi_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            r2b, text="Chụp nền trống", width=106, height=28, corner_radius=9,
            fg_color=C_INDIGO, text_color=C_INK, hover_color=C_INDIGO_H,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._capture_bg_reference,
        ).pack(side="right")

        self.roi_hint_lbl = ctk.CTkLabel(c1, text="", font=ctk.CTkFont("Segoe UI", 10),
                                         text_color=C_AMBER, anchor="w")
        self.roi_hint_lbl.pack(fill="x", padx=(90, 14), pady=(0, 2))
        self._sync_roi_menu_state()

        r2c = ctk.CTkFrame(c1, fg_color="transparent")
        r2c.pack(fill="x", padx=14, pady=6)
        ctk.CTkLabel(r2c, text="Vùng Trạm 1", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        zone_map = {
            "bottom": "Nửa dưới (Dưới→Trên)",
            "top": "Nửa trên (Trên→Dưới)",
            "left": "Nửa trái (Trái→Phải)",
            "right": "Nửa phải (Phải→Trái)",
            "full": "Toàn khung (Tắt khóa)",
        }
        self.zone_menu = ctk.CTkOptionMenu(r2c, values=list(zone_map.values()), width=145, corner_radius=9,
                                           fg_color=C_SURFACE, command=self._on_scan_zone_changed)
        self.zone_menu.set(zone_map.get(self.scan_zone, "Nửa dưới (Dưới→Trên)"))
        self.zone_menu.pack(side="left", fill="x", expand=True)

        r3 = ctk.CTkFrame(c1, fg_color="transparent")
        r3.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkLabel(r3, text="Trễ chụp (ms)", width=76, anchor="w", text_color=C_MUTED).pack(side="left")
        self.delay_lbl = ctk.CTkLabel(r3, text=f"{self.capture_delay_ms} ms", width=58,
                                      font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.delay_lbl.pack(side="right")
        self.delay_slider = ctk.CTkSlider(r3, from_=0, to=2500, number_of_steps=250,
                                          button_color=C_INDIGO, progress_color=C_INDIGO,
                                          command=self._on_delay_slider)
        self.delay_slider.set(min(2500, max(0, self.capture_delay_ms)))
        self.delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(c1, text="Mẹo: cắm cáp USB vào máy rồi bấm 'Tải lại' để nhận cổng COM; chọn đúng camera đang chiếu vào băng tải.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=440, justify="left").pack(fill="x", padx=14, pady=(0, 12))

        # Card 2: Băng tải BTS7960
        c2 = self._make_card(page, "Cơ bản · Băng tải (BTS7960)", 0, 1)
        br1 = ctk.CTkFrame(c2, fg_color="transparent")
        br1.pack(fill="x", padx=14, pady=6)
        br1.grid_columnconfigure((0, 1, 2), weight=1)
        self.btn_hw_conv_on = ctk.CTkButton(br1, text="Chạy", width=0, corner_radius=10, fg_color=C_EMERALD,
                                            hover_color=C_EMERALD_H, text_color=C_INK, command=self._ui_conv_on)
        self.btn_hw_conv_on.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_hw_conv_off = ctk.CTkButton(br1, text="Dừng", width=0, corner_radius=10, fg_color=C_ROSE,
                                             hover_color=C_ROSE_H, command=self._ui_conv_off)
        self.btn_hw_conv_off.grid(row=0, column=1, sticky="ew", padx=3)
        self.btn_hw_reverse = ctk.CTkButton(br1, text="Đảo chiều", width=0, corner_radius=10, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self._manual_route("CONV_REV"))
        self.btn_hw_reverse.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        br2 = ctk.CTkFrame(c2, fg_color="transparent")
        br2.pack(fill="x", padx=14, pady=(8, 10))
        ctk.CTkLabel(br2, text="Tốc độ PWM", width=78, anchor="w", text_color=C_MUTED).pack(side="left")
        self.spd_lbl = ctk.CTkLabel(br2, text=f"{self.conveyor_speed} ({int(self.conveyor_speed*100/255)}%)",
                                    width=80, font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_EMERALD)
        self.spd_lbl.pack(side="right")
        self.spd_slider = ctk.CTkSlider(br2, from_=0, to=255, number_of_steps=51,
                                        button_color=C_EMERALD, progress_color=C_EMERALD,
                                        command=self._on_speed_slider)
        self.spd_slider.set(self.conveyor_speed)
        self.spd_slider.pack(side="left", fill="x", expand=True, padx=6)

        br3 = ctk.CTkFrame(c2, fg_color="transparent")
        br3.pack(fill="x", padx=14, pady=(0, 8))
        br3.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(br3, text="Xóa FIFO", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("CLEAR_QUEUE")).grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 4))
        ctk.CTkButton(br3, text="Reset ESP32", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_ROSE_H, command=self._ui_reset_esp).grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 4))
        self.btn_hw_reject = ctk.CTkButton(br3, text="Đảo loại vật lạ", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_ROSE_H, command=lambda: self._manual_route("REJECT_REV"))
        self.btn_hw_reject.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(br3, text="Test còi", width=0, height=30, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("BEEP")).grid(row=1, column=1, sticky="ew", padx=(4, 0))

        # Card An toàn vận hành — luôn hiển thị, KHÔNG nằm trong nhóm nâng cao có thể ẩn
        c2b = self._make_card(page, "An toàn vận hành · Luôn hiển thị", 1, 0)
        c2b.grid_configure(columnspan=2)

        br4 = ctk.CTkFrame(c2b, fg_color="transparent")
        br4.pack(fill="x", padx=14, pady=(4, 6))
        self.sw_stop_capture = ctk.CTkSwitch(
            br4,
            text="Dừng chụp nét (Stop & Go)",
            progress_color=C_EMERALD,
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=self._on_stop_capture_toggle,
        )
        if getattr(self, "stop_to_capture", True):
            self.sw_stop_capture.select()
        self.sw_stop_capture.pack(side="left")

        br4_s = ctk.CTkFrame(c2b, fg_color="transparent")
        br4_s.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(br4_s, text="Ổn định dừng (ms)", width=108, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        self.settle_lbl = ctk.CTkLabel(br4_s, text=f"{self.stop_settle_ms} ms", width=54,
                                       font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.settle_lbl.pack(side="right")
        self.settle_slider = ctk.CTkSlider(br4_s, from_=60, to=400, number_of_steps=17,
                                           button_color=C_SKY, progress_color=C_SKY,
                                           command=self._on_settle_slider)
        self.settle_slider.set(min(400, max(60, self.stop_settle_ms)))
        self.settle_slider.pack(side="left", fill="x", expand=True, padx=6)

        def _on_auto_reject_toggle():
            self.auto_reject_non_book = bool(self.auto_reject_switch.get())
            self._save_config()
            self.log_ai(
                "[Vật lạ] Đã BẬT tự xử lý vật lạ (Đảo loại CB18 / Dừng an toàn + còi khi có sách khác)"
                if self.auto_reject_non_book else
                "[CẢNH BÁO] Đã TẮT tự xử lý vật lạ (đẩy về ngăn mặc định)"
            )

        self.auto_reject_switch = ctk.CTkSwitch(
            c2b, text="Tự xử lý vật lạ (Đảo loại / Dừng an toàn)",
            progress_color=C_ROSE, font=ctk.CTkFont("Segoe UI", 11, "bold"),
            command=_on_auto_reject_toggle,
        )
        if self.auto_reject_non_book:
            self.auto_reject_switch.select()
        self.auto_reject_switch.pack(anchor="w", padx=14, pady=(0, 4))

        br5 = ctk.CTkFrame(c2b, fg_color="transparent")
        br5.pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(br5, text="Đảo loại (ms)", width=78, anchor="w", text_color=C_MUTED).pack(side="left")
        init_rej = min(10000, max(800, int(getattr(self, "reject_rev_ms", 3000))))
        self.rej_ms_lbl = ctk.CTkLabel(br5, text=f"{init_rej} ms", width=64,
                                       font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_ROSE)
        self.rej_ms_lbl.pack(side="right")

        def _on_rej_slider(v):
            ms = int(round(v))
            if ms == getattr(self, "reject_rev_ms", 3000):
                return
            self.reject_rev_ms = ms
            self.rej_ms_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("reject_rev_ms", 250, lambda val=ms: (self.send_cmd(f"REJECT_MS:{val}"), self._save_config()))

        self.rej_ms_slider = ctk.CTkSlider(br5, from_=800, to=10000, number_of_steps=46,
                                           button_color=C_ROSE, progress_color=C_ROSE,
                                           command=_on_rej_slider)
        self.rej_ms_slider.set(init_rej)
        self.rej_ms_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(c2b, text="Đảo loại đẩy sách ngoài quy tắc / vật lạ ra khỏi băng tải. Nên bật để máy tự xử lý an toàn.",
                     font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w",
                     wraplength=880, justify="left").pack(fill="x", padx=14, pady=(0, 10))

        # Nhóm Nâng cao (ẩn/hiện được) — không chứa điều khiển an toàn
        self._advanced_toggle = ctk.CTkButton(page, text="Mở nâng cao · Tay gạt, cảm biến và RFID",
                                              height=34, fg_color=C_SURFACE, text_color=C_AMBER,
                                              command=self._toggle_hardware_settings)
        self._advanced_toggle.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        c3 = self._make_card(page, "Nâng cao · Cân chỉnh hai tay gạt (NVS)", 3, 0)
        self.s1_c = self._make_angle_row(c3, "Servo 1 Nghỉ (GPIO 11)", self.config.get("servo1_close", 25), "SERVO1_SET")
        self.s1_o = self._make_angle_row(c3, "Servo 1 Gạt  (GPIO 11)", self.config.get("servo1_open", 125), "SERVO1_SET")
        self.s2_c = self._make_angle_row(c3, "Servo 2 Nghỉ (GPIO 9)",  self.config.get("servo2_close", 20), "SERVO2_SET")
        self.s2_o = self._make_angle_row(c3, "Servo 2 Gạt  (GPIO 9)",  self.config.get("servo2_open", 85),  "SERVO2_SET")

        sw_row = ctk.CTkFrame(c3, fg_color="transparent")
        sw_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(sw_row, text="Giữ gạt (ms)", width=132, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_sw = min(5000, max(150, int(getattr(self, "sweep_hold_ms", 380))))
        self.sweep_hold_lbl = ctk.CTkLabel(sw_row, text=f"{init_sw} ms", width=56,
                                           font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.sweep_hold_lbl.pack(side="right")

        def _on_sweep_hold(v):
            ms = int(round(v))
            if ms == getattr(self, "sweep_hold_ms", 380):
                return
            self.sweep_hold_ms = ms
            self.sweep_hold_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("sweep_hold", 250, lambda val=ms: (self.send_cmd(f"SWEEP_HOLD:{val}"), self._save_config()))

        self.sweep_hold_slider = ctk.CTkSlider(sw_row, from_=150, to=5000, number_of_steps=97,
                                               button_color=C_SKY, progress_color=C_SKY,
                                               command=_on_sweep_hold)
        self.sweep_hold_slider.set(init_sw)
        self.sweep_hold_slider.pack(side="left", fill="x", expand=True, padx=6)

        sr = ctk.CTkFrame(c3, fg_color="transparent")
        sr.pack(fill="x", padx=14, pady=(8, 12))
        sr.grid_columnconfigure((0, 1), weight=1)
        sr.grid_columnconfigure(2, weight=2)
        ctk.CTkButton(sr, text="Gạt thử S1", width=0, corner_radius=9, fg_color=C_SKY,
                      hover_color=C_SKY_H, text_color=C_INK, command=lambda: self.send_cmd("SWEEP1")).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(sr, text="Gạt thử S2", width=0, corner_radius=9, fg_color=C_AMBER,
                      hover_color=C_AMBER_H, text_color=C_INK, command=lambda: self.send_cmd("SWEEP2")).grid(row=0, column=1, sticky="ew", padx=3)
        ctk.CTkButton(sr, text="Lưu Flash ESP32", width=0, corner_radius=9, fg_color=C_INDIGO,
                      hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
                      command=self._save_servo_limits).grid(row=0, column=2, sticky="ew", padx=(4, 0))

        # Card 4: Cảm biến IR & Cực tính
        c4 = self._make_card(page, "Nâng cao · Cảm biến và RFID", 3, 1)
        self._advanced_cards = (c3, c4)
        self._advanced_visible = True
        self._toggle_hardware_settings()
        srow = ctk.CTkFrame(c4, fg_color="transparent")
        srow.pack(fill="x", padx=14, pady=10)
        srow.grid_columnconfigure((0, 1, 2), weight=1)
        self.s_pills = {}
        for idx, (k, lbl) in enumerate([("s0", "Trạm 1\nGPIO 18"), ("s1", "Ngăn 1 (1R)\nGPIO 17"), ("s2", "Ngăn 2 (2R)\nGPIO 15")]):
            p = ctk.CTkLabel(srow, text=lbl, height=58, corner_radius=12,
                             fg_color=C_SURFACE, text_color=C_MUTED,
                             font=ctk.CTkFont("Segoe UI", 11, "bold"))
            p.grid(row=0, column=idx, sticky="ew", padx=4)
            self.s_pills[k] = p

        prow = ctk.CTkFrame(c4, fg_color="transparent")
        prow.pack(fill="x", padx=14, pady=(4, 8))
        prow.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(prow, text="Đọc trạng thái", width=0, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=lambda: self.send_cmd("STATUS")).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_pol_high = ctk.CTkButton(prow, text="Active HIGH", width=0, corner_radius=9, fg_color=C_SURFACE,
                                          hover_color=C_HOVER, command=lambda: self.send_cmd("POLARITY:HIGH"))
        self.btn_pol_high.grid(row=0, column=1, sticky="ew", padx=3)
        self.btn_pol_low = ctk.CTkButton(prow, text="Active LOW", width=0, corner_radius=9, fg_color=C_SURFACE,
                                         hover_color=C_HOVER, command=lambda: self.send_cmd("POLARITY:LOW"))
        self.btn_pol_low.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        preset_row = ctk.CTkFrame(c4, fg_color="transparent")
        preset_row.pack(fill="x", padx=14, pady=(0, 6))
        preset_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            preset_row, text="Preset Omron E3Z-LS61", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: (self.send_cmd("SENSOR_PRESET:OMRON"), self.send_cmd("STATUS")),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            preset_row, text="Preset IR thường", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: (self.send_cmd("SENSOR_PRESET:IR"), self.send_cmd("STATUS")),
        ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        deb_row = ctk.CTkFrame(c4, fg_color="transparent")
        deb_row.pack(fill="x", padx=14, pady=2)
        ctk.CTkLabel(deb_row, text="Lọc nhiễu (Debounce)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_deb = min(200, max(5, int(getattr(self, "sensor_debounce_ms", 25))))
        self.debounce_lbl = ctk.CTkLabel(deb_row, text=f"{init_deb} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_EMERALD)
        self.debounce_lbl.pack(side="right")

        def _on_debounce_ms(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor_debounce_ms", 25):
                return
            self.sensor_debounce_ms = ms
            self.debounce_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("sensor_debounce_ms", 250, lambda val=ms: (self.send_cmd(f"DEBOUNCE:{val}"), self._save_config()))

        self.debounce_slider = ctk.CTkSlider(deb_row, from_=5, to=200, number_of_steps=39,
                                             button_color=C_EMERALD, progress_color=C_EMERALD,
                                             command=_on_debounce_ms)
        self.debounce_slider.set(init_deb)
        self.debounce_slider.pack(side="left", fill="x", expand=True, padx=6)

        # Chỉnh độ trễ từ lúc Cảm biến 1 (Ngăn 1) & Cảm biến 2 (Ngăn 2) kích tới khi gạt
        ctk.CTkFrame(c4, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))

        d1_row = ctk.CTkFrame(c4, fg_color="transparent")
        d1_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(d1_row, text="Trễ CB 1 (Ngăn 1)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        self.s1_delay_lbl = ctk.CTkLabel(d1_row, text=f"{init_d1} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_SKY)
        self.s1_delay_lbl.pack(side="right")

        def _on_s1_delay(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor1_delay_ms", 0):
                return
            self.sensor1_delay_ms = ms
            self.s1_delay_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("s1_delay_ms", 250, lambda val=ms: (self.send_cmd(f"S1_DELAY:{val}"), self._save_config()))

        self.s1_delay_slider = ctk.CTkSlider(d1_row, from_=0, to=2000, number_of_steps=200,
                                             button_color=C_SKY, progress_color=C_SKY,
                                             command=_on_s1_delay)
        self.s1_delay_slider.set(init_d1)
        self.s1_delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        d2_row = ctk.CTkFrame(c4, fg_color="transparent")
        d2_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(d2_row, text="Trễ CB 2 (Ngăn 2)", width=118, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        init_d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.s2_delay_lbl = ctk.CTkLabel(d2_row, text=f"{init_d2} ms", width=58,
                                         font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_AMBER)
        self.s2_delay_lbl.pack(side="right")

        def _on_s2_delay(v):
            ms = int(round(v))
            if ms == getattr(self, "sensor2_delay_ms", 0):
                return
            self.sensor2_delay_ms = ms
            self.s2_delay_lbl.configure(text=f"{ms} ms")
            self._debounce_ui("s2_delay_ms", 250, lambda val=ms: (self.send_cmd(f"S2_DELAY:{val}"), self._save_config()))

        self.s2_delay_slider = ctk.CTkSlider(d2_row, from_=0, to=2000, number_of_steps=200,
                                             button_color=C_AMBER, progress_color=C_AMBER,
                                             command=_on_s2_delay)
        self.s2_delay_slider.set(init_d2)
        self.s2_delay_slider.pack(side="left", fill="x", expand=True, padx=6)

        ctk.CTkLabel(
            c4, text="Độ trễ từ lúc cảm biến CB17 / CB15 nhận sách đến khi tay gạt đẩy (0 ms = gạt ngay)",
            font=ctk.CTkFont("Segoe UI", 10), text_color=C_MUTED, anchor="w", wraplength=440, justify="left",
        ).pack(fill="x", padx=14, pady=(2, 6))

        def _reset_sensor_delays():
            self.sensor1_delay_ms = 0
            self.sensor2_delay_ms = 0
            self.s1_delay_lbl.configure(text="0 ms")
            self.s2_delay_lbl.configure(text="0 ms")
            self.s1_delay_slider.set(0)
            self.s2_delay_slider.set(0)
            self._save_sensor_delays()

        d_btns = ctk.CTkFrame(c4, fg_color="transparent")
        d_btns.pack(fill="x", padx=14, pady=(0, 12))
        d_btns.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(d_btns, text="Đặt về 0 ms", width=0, corner_radius=9, fg_color=C_SURFACE,
                      hover_color=C_HOVER, command=_reset_sensor_delays).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(d_btns, text="Lưu trễ vào Flash ESP32", width=0, corner_radius=9, fg_color=C_INDIGO,
                      hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 11, "bold"),
                      command=self._save_sensor_delays).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        ctk.CTkFrame(c4, height=1, fg_color=C_BORDER).pack(fill="x", padx=14, pady=(2, 8))
        self.door_status_lbl = ctk.CTkLabel(
            c4, text="Cửa trước (GPIO 10): Đang đóng",
            font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_MUTED, anchor="w",
        )
        self.door_status_lbl.pack(fill="x", padx=14, pady=(0, 6))
        door_btns = ctk.CTkFrame(c4, fg_color="transparent")
        door_btns.pack(fill="x", padx=14, pady=(0, 12))
        door_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            door_btns, text="Mở cửa", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_OPEN"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            door_btns, text="Đóng cửa", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_CLOSE"),
        ).grid(row=0, column=1, sticky="ew", padx=3)
        ctk.CTkButton(
            door_btns, text="Mở 3s tự đóng", width=0, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, command=lambda: self.send_cmd("DOOR_OPEN:3000"),
        ).grid(row=0, column=2, sticky="ew", padx=(4, 0))
        ctk.CTkButton(
            c4, text="Quản lý Thẻ Học Sinh RFID...", height=34, corner_radius=9, fg_color=C_INDIGO,
            hover_color=C_INDIGO_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._open_rfid_manager_popup,
        ).pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkButton(
            c4, text="Mở Quầy Mượn – Trả (Web)", height=32, corner_radius=9, fg_color=C_SURFACE,
            hover_color=C_HOVER, font=ctk.CTkFont("Segoe UI", 12, "bold"),
            command=self._open_loans_web_desk,
        ).pack(fill="x", padx=14, pady=(0, 12))

    def _open_loans_web_desk(self):
        try:
            from booksort.web import server_app as dashboard_server
            url = dashboard_server.ensure_dashboard_running(open_browser=False)
            webbrowser.open(f"{url}/#loans")
        except (ImportError, OSError, RuntimeError, ValueError):
            webbrowser.open("http://127.0.0.1:8080/#loans")

    def _open_rfid_manager_popup(self):
        existing = getattr(self, "_rfid_mgr_win", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return

        win = ctk.CTkToplevel(self.root)
        win.title("Quản lý Thẻ Học Sinh RFID (MFRC522)")
        win.geometry("920x560")
        win.configure(fg_color=C_BG)
        win.lift()
        win.focus_force()
        self._rfid_mgr_win = win

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        body.grid_columnconfigure(0, weight=5)
        body.grid_columnconfigure(1, weight=6)
        body.grid_rowconfigure(0, weight=1)

        form_card = ctk.CTkFrame(body, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(
            form_card, text="Đăng ký / Sửa Thẻ Học Sinh (Quẹt thẻ tự điền UID)",
            font=ctk.CTkFont("Segoe UI", 13, "bold"), text_color=C_TEXT,
        ).pack(anchor="w", padx=14, pady=(12, 8))

        uid_var = ctk.StringVar(value=getattr(self, "last_rfid_uid", "") or "")
        name_var = ctk.StringVar()
        class_var = ctk.StringVar()
        code_var = ctk.StringVar()
        notes_var = ctk.StringVar()

        def _add_row(lbl_txt, var_obj, placeholder=""):
            r = ctk.CTkFrame(form_card, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=5)
            ctk.CTkLabel(r, text=lbl_txt, width=135, anchor="w", font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_MUTED).pack(side="left")
            ent = ctk.CTkEntry(r, textvariable=var_obj, placeholder_text=placeholder, height=32, corner_radius=8)
            ent.pack(side="left", fill="x", expand=True)
            return ent

        _add_row("UID thẻ RFID:", uid_var, "Quẹt thẻ hoặc nhập UID (vd A1B2C3D4)")
        _add_row("Họ tên học sinh *:", name_var, "Vd: Nguyễn Văn A")
        _add_row("Lớp:", class_var, "Vd: 10/3")
        _add_row("Mã học sinh / thẻ:", code_var, "Vd: HS10301 (để trống lấy UID)")
        _add_row("Ghi chú:", notes_var, "")

        status_lbl = ctk.CTkLabel(form_card, text="Sẵn sàng — chạm thẻ học sinh lên đầu đọc MFRC522.", font=ctk.CTkFont("Segoe UI", 11), text_color=C_SKY, anchor="w", wraplength=340)
        status_lbl.pack(fill="x", padx=14, pady=(10, 6))

        list_card = ctk.CTkFrame(body, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        list_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        list_card.grid_rowconfigure(1, weight=1)
        list_card.grid_columnconfigure(0, weight=1)

        top_bar = ctk.CTkFrame(list_card, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        search_var = ctk.StringVar()
        ctk.CTkEntry(top_bar, textvariable=search_var, placeholder_text="Tìm theo UID, tên học sinh, lớp, mã HS...", height=30, corner_radius=8).pack(side="left", fill="x", expand=True, padx=(0, 6))

        tags_box = ctk.CTkTextbox(list_card, font=ctk.CTkFont("Consolas", 11), fg_color=C_BG, text_color=C_TEXT, corner_radius=8)
        tags_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        tags_box.configure(state="disabled")

        def _refresh_list():
            items = ldb.get_db().list_rfid_tags(q=search_var.get(), tag_type="borrower", limit=200)
            tags_box.configure(state="normal")
            tags_box.delete("1.0", "end")
            if not items:
                tags_box.insert("1.0", "Chưa có thẻ học sinh nào được đăng ký.\nHãy quẹt thẻ hoặc nhập UID ở cột bên trái rồi bấm 'Lưu thẻ học sinh'.")
            else:
                lines = [f"Tổng: {len(items)} thẻ học sinh RFID", "=" * 54]
                for it in items:
                    cnt = int(it.get("active_loan_count") or 0)
                    b_code = it.get("borrower_code") or it["uid"]
                    lines.append(
                        f"[{it['uid']}] {it.get('borrower_name') or '—'} | Lớp: {it.get('borrower_class') or '—'} | Mã: {b_code} | Đang mượn: {cnt} cuốn"
                    )
                tags_box.insert("1.0", "\n".join(lines))
            tags_box.configure(state="disabled")

        def _save_tag():
            u = uid_var.get().strip().upper()
            bname = name_var.get().strip()
            if not u:
                status_lbl.configure(text="Vui lòng nhập hoặc quẹt UID thẻ RFID!", text_color=C_ROSE)
                return
            if not bname:
                status_lbl.configure(text="Vui lòng nhập họ tên học sinh!", text_color=C_ROSE)
                return
            try:
                ldb.get_db().upsert_rfid_tag(
                    uid=u,
                    tag_type="borrower",
                    borrower_name=bname,
                    borrower_class=class_var.get().strip(),
                    borrower_code=code_var.get().strip(),
                    notes=notes_var.get().strip(),
                )
                status_lbl.configure(text=f"Đã lưu thẻ học sinh [{u}] — {bname}!", text_color=C_EMERALD)
                _refresh_list()
            except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError) as exc:
                status_lbl.configure(text=f"Lỗi lưu thẻ: {exc}", text_color=C_ROSE)

        def _delete_tag():
            u = uid_var.get().strip().upper()
            if not u:
                return
            if ldb.get_db().delete_rfid_tag(u):
                status_lbl.configure(text=f"Đã xóa thẻ [{u}].", text_color=C_AMBER)
                _refresh_list()
            else:
                status_lbl.configure(text=f"Không tìm thấy thẻ [{u}] để xóa.", text_color=C_MUTED)

        def _on_tap_fill(t_uid: str, tag_info):
            if not win.winfo_exists():
                return
            uid_var.set(t_uid)
            if isinstance(tag_info, dict) and tag_info.get("tag_type") == "borrower":
                name_var.set(tag_info.get("borrower_name") or "")
                class_var.set(tag_info.get("borrower_class") or "")
                code_var.set(tag_info.get("borrower_code") or "")
                notes_var.set(tag_info.get("notes") or "")
                cnt = int(tag_info.get("active_loan_count") or 0)
                status_lbl.configure(text=f"Đã nhận diện thẻ [{t_uid}] — Đang mượn {cnt} cuốn!", text_color=C_EMERALD)
            else:
                status_lbl.configure(text=f"Thẻ học sinh mới [{t_uid}] — nhập họ tên rồi bấm 'Lưu thẻ học sinh'.", text_color=C_SKY)

        self._rfid_mgr_on_tap = _on_tap_fill

        btn_row = ctk.CTkFrame(form_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(4, 12))
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(btn_row, text="Lưu thẻ học sinh", height=34, corner_radius=9, fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, font=ctk.CTkFont("Segoe UI", 12, "bold"), command=_save_tag).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(btn_row, text="Xóa thẻ", height=34, corner_radius=9, fg_color=C_ROSE, hover_color=C_ROSE_H, font=ctk.CTkFont("Segoe UI", 12, "bold"), command=_delete_tag).grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ctk.CTkButton(top_bar, text="Tìm / Tải lại", width=96, height=30, corner_radius=8, command=_refresh_list).pack(side="right")

        def _on_close_mgr():
            self._rfid_mgr_on_tap = None
            self._rfid_mgr_win = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_close_mgr)
        _refresh_list()

    def _toggle_hardware_settings(self):
        self._advanced_visible = not self._advanced_visible
        for card in self._advanced_cards:
            if self._advanced_visible:
                card.grid()
            else:
                card.grid_remove()
        self._advanced_toggle.configure(text=("Thu gọn" if self._advanced_visible else "Mở")
                                        + " nâng cao · Tay gạt, cảm biến và RFID")

    def _make_card(self, parent, title, row, col):
        card = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=16,
                            border_width=1, border_color=C_BORDER)
        card.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
        ctk.CTkLabel(card, text=title, font=ctk.CTkFont("Segoe UI", 13, "bold"),
                     text_color=C_TEXT).pack(anchor="w", padx=14, pady=(12, 6))
        return card

    def _make_angle_row(self, parent, label, init_val, cmd_prefix):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(row, text=label, width=140, anchor="w", text_color=C_MUTED,
                     font=ctk.CTkFont("Segoe UI", 11)).pack(side="left")
        val_lbl = ctk.CTkLabel(row, text=f"{int(init_val)}°", width=40,
                               font=ctk.CTkFont("Consolas", 11, "bold"), text_color=C_TEXT)
        val_lbl.pack(side="right")

        last_ang = [int(round(init_val))]

        def _on_slide(v):
            ang = int(round(v))
            if ang == last_ang[0]:
                return
            last_ang[0] = ang
            val_lbl.configure(text=f"{ang}°")
            self._debounce_ui(f"ang_{label}", 60, lambda a=ang: self.send_cmd(f"{cmd_prefix}:{a}"))

        sl = ctk.CTkSlider(row, from_=0, to=180, number_of_steps=180,
                           button_color=C_INDIGO, progress_color=C_INDIGO, command=_on_slide)
        sl.set(init_val)
        sl.pack(side="left", fill="x", expand=True, padx=6)
        return sl

    # ---------------- TRANG 3: AI & DẠY HỌC ----------------
