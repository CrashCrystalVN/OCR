#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=============================================================================================
CÔNG CỤ CÂN CHỈNH GÓC GẠT & GÓC NGHỈ 2 SERVO (MG996R / SG90) • ESP32-S3
=============================================================================================
Chức năng:
  - Thanh trượt chỉnh góc trực tiếp thời gian thực (0° - 180°) cho từng Servo.
  - Tinh chỉnh từng độ (±1°, ±5°, ±10°) để ép sát máng trượt và thanh gạt sách.
  - Cài đặt và lưu Góc Nghỉ (Close) & Góc Gạt (Open) cho Servo 1 (Chân 11) và Servo 2 (Chân 9).
  - Tự động đồng bộ vào file config.json và gửi lệnh SET_LIMITS lưu trực tiếp vào ESP32.
=============================================================================================
"""

import os
import sys
import json
import time
import queue
import threading    
import tkinter as tk
from tkinter import ttk, messagebox
import logging

_LOG = logging.getLogger(__name__)

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    messagebox.showerror(
        "Thiếu thư viện",
        "Vui lòng cài đặt pyserial bằng lệnh:\npip install pyserial"
    )
    sys.exit(1)

from booksort.hardware.esp32_protocol import encode_serial_cmd

# Đường dẫn file config
from booksort.core.paths import project_root as _project_root
BASE_DIR = _project_root()
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
BAUD_RATE = 115200


class ServoCalibratorApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Cân Chỉnh 2 Servo & Băng Tải BTS7960 • ESP32-S3 Book Sorting")
        self.root.geometry("880x880")
        self.root.minsize(820, 780)

        # Biến Serial
        self.ser = None
        self.ser_lock = threading.Lock()
        self.serial_q = queue.Queue()
        self._closing = False
        self._poll_job = None
        self.last_send_time = {"s1": 0.0, "s2": 0.0, "conv": 0.0}

        # Đọc cấu hình hiện tại
        self.config = self._load_config()

        # Biến góc Servo 1 (Chân 11)
        self.s1_live_angle = tk.IntVar(value=self.config.get("servo1_close", 27))
        self.s1_close_angle = tk.IntVar(value=self.config.get("servo1_close", 27))
        self.s1_open_angle = tk.IntVar(value=self.config.get("servo1_open", 80))

        # Biến góc Servo 2 (Chân 9)
        self.s2_live_angle = tk.IntVar(value=self.config.get("servo2_close", 20))
        self.s2_close_angle = tk.IntVar(value=self.config.get("servo2_close", 20))
        self.s2_open_angle = tk.IntVar(value=self.config.get("servo2_open", 80))

        # Biến Băng Tải BTS7960
        self.conv_running = tk.BooleanVar(value=False)
        self.conv_forward = tk.BooleanVar(value=True)
        self.conv_speed_var = tk.IntVar(value=self.config.get("conveyor_speed", 200))
        self.conv_pct_text = tk.StringVar(value=f"{int(self.conv_speed_var.get() * 100 / 255)}% công suất")
        self.conv_dir_text = tk.StringVar(value="Chiều: Thuận (Tiến)")

        # Giao diện & Chủ đề Dark Mode
        self._setup_theme()
        self._build_ui()

        # Quét cổng COM và tự kết nối
        self.refresh_ports()
        if self.port_var.get():
            self.root.after(400, self.connect_serial)

        # Vòng lặp nhận dữ liệu UI
        self._poll_serial_q()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ========================== CẤU HÌNH CONFIG ==========================
    def _load_config(self):
        cfg = {
            "port": "COM6",
            "servo1_close": 27,
            "servo1_open": 80,
            "servo2_close": 20,
            "servo2_open": 80,
            "conveyor_speed": 200,
        }
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    cfg.update(json.load(f))
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                _LOG.debug("Bỏ qua lỗi (%s:101)", __name__, exc_info=True)
        return cfg

    def _save_config(self):
        try:
            updates = {
                "servo1_close": int(self.s1_close_angle.get()),
                "servo1_open": int(self.s1_open_angle.get()),
                "servo2_close": int(self.s2_close_angle.get()),
                "servo2_open": int(self.s2_open_angle.get()),
                "conveyor_speed": int(self.conv_speed_var.get()),
                "port": self.port_var.get(),
            }
            from booksort.vision import gemini_vision as gv
            self.config = gv.save_app_config(CONFIG_FILE, updates)
            return True
        except (OSError, ValueError, TypeError, RuntimeError, tk.TclError, ImportError) as e:
            self.log(f"Lỗi lưu config.json: {e}")
            return False

    # ========================== GIAO DIỆN DARK MODE ==========================
    def _setup_theme(self):
        self.style = ttk.Style()
        self.style.theme_use("clam")

        self.C_BG = "#070b14"        # Nền chính siêu tối
        self.C_CARD = "#0f172a"      # Nền thẻ Card
        self.C_SURFACE = "#1e293b"   # Nền ô nhập liệu / nút thường
        self.C_BORDER = "#334155"    # Viền
        self.C_TEXT = "#f8fafc"      # Chữ sáng
        self.C_MUTED = "#94a3b8"     # Chữ phụ

        self.root.configure(bg=self.C_BG)

        self.style.configure(".", background=self.C_BG, foreground=self.C_TEXT, font=("Segoe UI", 9))
        self.style.configure("TFrame", background=self.C_BG)
        self.style.configure("Card.TFrame", background=self.C_CARD)
        self.style.configure("TLabel", background=self.C_BG, foreground=self.C_TEXT)

        # LabelFrame
        self.style.configure("TLabelframe", background=self.C_CARD, bordercolor=self.C_BORDER, relief="solid", borderwidth=1)
        self.style.configure("TLabelframe.Label", background=self.C_CARD, foreground="#38bdf8", font=("Segoe UI", 10, "bold"))

        # Combobox, Entry, Spinbox
        self.style.configure("TCombobox", fieldbackground=self.C_SURFACE, background="#334155", foreground=self.C_TEXT,
                             bordercolor=self.C_BORDER, arrowcolor="#38bdf8", padding=4)
        self.style.map("TCombobox", fieldbackground=[("readonly", self.C_SURFACE)])

        self.style.configure("TEntry", fieldbackground=self.C_SURFACE, foreground=self.C_TEXT, bordercolor=self.C_BORDER, padding=4)
        self.style.configure("TSpinbox", fieldbackground=self.C_SURFACE, background="#334155", foreground=self.C_TEXT, bordercolor=self.C_BORDER, padding=4)

        # Buttons
        self.style.configure("Primary.TButton", background="#2563eb", foreground="#ffffff", font=("Segoe UI", 9, "bold"),
                             borderwidth=0, focuscolor="none", padding=6)
        self.style.map("Primary.TButton", background=[("active", "#1d4ed8"), ("pressed", "#1e40af")])

        self.style.configure("Success.TButton", background="#059669", foreground="#ffffff", font=("Segoe UI", 9, "bold"),
                             borderwidth=0, focuscolor="none", padding=6)
        self.style.map("Success.TButton", background=[("active", "#047857"), ("pressed", "#065f46")])

        self.style.configure("Danger.TButton", background="#dc2626", foreground="#ffffff", font=("Segoe UI", 9, "bold"),
                             borderwidth=0, focuscolor="none", padding=6)
        self.style.map("Danger.TButton", background=[("active", "#b91c1c"), ("pressed", "#991b1b")])

        self.style.configure("Card.TButton", background="#1e293b", foreground=self.C_TEXT, font=("Segoe UI", 9),
                             borderwidth=1, bordercolor=self.C_BORDER, focuscolor="none", padding=5)
        self.style.map("Card.TButton", background=[("active", "#334155"), ("pressed", "#0f172a")])

        self.style.configure("Servo1.TButton", background="#0284c7", foreground="#ffffff", font=("Segoe UI", 9, "bold"),
                             borderwidth=0, focuscolor="none", padding=6)
        self.style.map("Servo1.TButton", background=[("active", "#0369a1"), ("pressed", "#075985")])

        self.style.configure("Servo2.TButton", background="#d97706", foreground="#ffffff", font=("Segoe UI", 9, "bold"),
                             borderwidth=0, focuscolor="none", padding=6)
        self.style.map("Servo2.TButton", background=[("active", "#b45309"), ("pressed", "#92400e")])

    def _build_ui(self):
        # 1. TOP BAR: Tiêu đề & Cổng Serial COM
        top_bar = tk.Frame(self.root, bg=self.C_CARD, highlightthickness=1, highlightbackground=self.C_BORDER, padx=12, pady=10)
        top_bar.pack(fill="x", padx=12, pady=(12, 6))

        # Tiêu đề bên trái
        t_left = tk.Frame(top_bar, bg=self.C_CARD)
        t_left.pack(side="left")
        tk.Label(t_left, text="CÂN CHỈNH GÓC GẠT & GÓC NGHỈ 2 SERVO", bg=self.C_CARD, fg="#38bdf8",
                 font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(t_left, text="ESP32-S3 Book Sorting • Servo 1: GPIO 11 | Servo 2: GPIO 9", bg=self.C_CARD,
                 fg=self.C_MUTED, font=("Segoe UI", 8)).pack(anchor="w")

        # Cổng COM bên phải
        t_right = tk.Frame(top_bar, bg=self.C_CARD)
        t_right.pack(side="right")

        tk.Label(t_right, text="Cổng COM:", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 4))
        self.port_var = tk.StringVar(value=self.config.get("port", "COM6"))
        self.port_cb = ttk.Combobox(t_right, textvariable=self.port_var, width=9, state="readonly")
        self.port_cb.pack(side="left", padx=2)

        ttk.Button(t_right, text="Tải lại", width=7, style="Card.TButton", command=self.refresh_ports).pack(side="left", padx=2)
        self.btn_connect = ttk.Button(t_right, text="Kết nối", style="Primary.TButton", command=self.toggle_serial)
        self.btn_connect.pack(side="left", padx=(4, 0))

        self.lbl_hw_status = tk.Label(t_right, text="Chưa kết nối", bg=self.C_CARD, fg="#f87171",
                                      font=("Segoe UI", 9, "bold"), padx=6)
        self.lbl_hw_status.pack(side="left", padx=4)

        # 2. KHUNG CHÍNH: 2 THẺ SERVO 1 & SERVO 2
        main_cols = tk.Frame(self.root, bg=self.C_BG)
        main_cols.pack(fill="x", padx=12, pady=4)

        # Cột 1: Servo 1 (Chân 11)
        self._build_servo_card(
            parent=main_cols,
            title="SERVO 1 (GẠT NGĂN 1 - 1R • GPIO 11)",
            accent_color="#38bdf8",
            btn_style="Servo1.TButton",
            servo_id=1,
            live_var=self.s1_live_angle,
            close_var=self.s1_close_angle,
            open_var=self.s1_open_angle,
            side="left"
        )

        # Cột 2: Servo 2 (Chân 9)
        self._build_servo_card(
            parent=main_cols,
            title="SERVO 2 (GẠT NGĂN 2 - 2R • GPIO 9)",
            accent_color="#fbbf24",
            btn_style="Servo2.TButton",
            servo_id=2,
            live_var=self.s2_live_angle,
            close_var=self.s2_close_angle,
            open_var=self.s2_open_angle,
            side="right"
        )

        # 3. KHUNG BĂNG TẢI BTS7960 CHUYÊN DỤNG
        self._build_conveyor_card(self.root)

        # 4. BOTTOM BAR: LƯU CẤU HÌNH & HÀNH ĐỘNG HỆ THỐNG
        bot_card = tk.Frame(self.root, bg=self.C_CARD, highlightthickness=1, highlightbackground=self.C_BORDER, padx=12, pady=8)
        bot_card.pack(fill="x", padx=12, pady=(0, 6))

        b_row = tk.Frame(bot_card, bg=self.C_CARD)
        b_row.pack(fill="x")

        # Nút Lưu to nổi bật màu Xanh lá
        ttk.Button(b_row, text="LƯU TOÀN BỘ CẤU HÌNH (SERVO + BĂNG TẢI) & ÁP DỤNG", style="Success.TButton",
                   command=self.save_and_apply_all).pack(side="left", padx=(0, 6))

        ttk.Button(b_row, text="Về 0° Cả 2 Servo", style="Card.TButton",
                   command=self.reset_both_servos).pack(side="left", padx=4)

        ttk.Button(b_row, text="Test Còi (14)", style="Card.TButton",
                   command=lambda: self.send_cmd("BEEP")).pack(side="left", padx=4)

        ttk.Button(b_row, text="Đọc Trạng Thái ESP32", style="Card.TButton",
                   command=lambda: self.send_cmd("STATUS")).pack(side="left", padx=4)

        # Hàng 2: Chế độ Khóa trục Giữ Góc Chủ Động (Active Holding Torque)
        b_row2 = tk.Frame(bot_card, bg=self.C_CARD)
        b_row2.pack(fill="x", pady=(6, 2))

        self.active_hold_var = tk.BooleanVar(value=True)
        cb_hold = tk.Checkbutton(b_row2, text="Luôn Khóa Trục Giữ Góc (Không Thả Trôi - Chống Đẩy Lệch)",
                                 variable=self.active_hold_var, bg=self.C_CARD, fg="#34d399",
                                 selectcolor="#070a12", activebackground=self.C_CARD, activeforeground="#34d399",
                                 font=("Segoe UI", 9, "bold"), command=self._toggle_active_hold)
        cb_hold.pack(side="left", padx=(0, 10))

        ttk.Button(b_row2, text="Khóa Cứng 2 Servo", style="Success.TButton",
                   command=self.lock_both_servos).pack(side="left", padx=3)
        ttk.Button(b_row2, text="Thả Lỏng Cả 2", style="Card.TButton",
                   command=self.relax_both_servos).pack(side="left", padx=3)

        # 5. KHUNG NHẬT KÝ SERIAL
        log_frame = ttk.LabelFrame(self.root, text="NHẬT KÝ GIAO TIẾP SERIAL VỚI ESP32", padding=8)
        log_frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.txt_log = tk.Text(log_frame, bg="#070a12", fg="#e2e8f0", insertbackground="#ffffff",
                               font=("Consolas", 9), relief="flat", height=6)
        self.txt_log.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(log_frame, orient="vertical", command=self.txt_log.yview)
        sb.pack(side="right", fill="y")
        self.txt_log.configure(yscrollcommand=sb.set)

    def _build_servo_card(self, parent, title, accent_color, btn_style, servo_id, live_var, close_var, open_var, side):
        card = ttk.LabelFrame(parent, text=title, padding=12)
        card.pack(side=side, fill="both", expand=True, padx=4)

        # 1. Hiển thị góc lớn
        disp_box = tk.Frame(card, bg="#070a12", highlightthickness=1, highlightbackground=self.C_BORDER, pady=8)
        disp_box.pack(fill="x", pady=(0, 10))

        tk.Label(disp_box, text="GÓC HIỆN TẠI TRÊN THANH GẠT:", bg="#070a12", fg=self.C_MUTED,
                 font=("Segoe UI", 8, "bold")).pack()
        lbl_deg = tk.Label(disp_box, textvariable=live_var, bg="#070a12", fg=accent_color,
                           font=("Segoe UI", 26, "bold"))
        lbl_deg.pack()
        tk.Label(disp_box, text="ĐỘ (°)", bg="#070a12", fg=self.C_MUTED, font=("Segoe UI", 8)).pack()

        # 2. Thanh trượt kéo góc thời gian thực
        tk.Label(card, text="Kéo trượt để xoay Servo trực tiếp (0° - 180°):", bg=self.C_CARD, fg=self.C_TEXT,
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 2))

        slider = tk.Scale(
            card, from_=0, to=180, orient="horizontal", variable=live_var,
            bg=self.C_CARD, fg=self.C_TEXT, highlightthickness=0, troughcolor=self.C_SURFACE,
            activebackground=accent_color, font=("Segoe UI", 8),
            command=lambda val, s_id=servo_id: self._on_slider_change(s_id, val)
        )
        slider.pack(fill="x", pady=(0, 6))

        # 3. Hàng nút tinh chỉnh mịn
        nudge_frame = tk.Frame(card, bg=self.C_CARD)
        nudge_frame.pack(fill="x", pady=(0, 12))
        for step in (-10, -5, -1, 1, 5, 10):
            txt = f"{step:+d}°"
            ttk.Button(nudge_frame, text=txt, style="Card.TButton",
                       command=lambda s_id=servo_id, st=step, var=live_var: self._nudge_angle(s_id, var, st)).pack(side="left", fill="x", expand=True, padx=1)

        # 4. Khung cài đặt Góc Nghỉ & Góc Gạt
        cfg_box = tk.Frame(card, bg="#0b1120", highlightthickness=1, highlightbackground=self.C_BORDER, padx=8, pady=8)
        cfg_box.pack(fill="x", pady=(0, 10))

        # Hàng Góc Nghỉ (Đóng)
        r1 = tk.Frame(cfg_box, bg="#0b1120")
        r1.pack(fill="x", pady=3)
        tk.Label(r1, text="Góc Nghỉ (Đóng):", bg="#0b1120", fg=self.C_TEXT, width=15, anchor="w", font=("Segoe UI", 9, "bold")).pack(side="left")
        sp_close = ttk.Spinbox(r1, from_=0, to=180, textvariable=close_var, width=5)
        sp_close.pack(side="left", padx=4)
        ttk.Button(r1, text="Lấy góc thanh trượt", style="Card.TButton",
                   command=lambda v_src=live_var, v_dst=close_var: v_dst.set(v_src.get())).pack(side="left", padx=4)

        # Hàng Góc Gạt (Mở)
        r2 = tk.Frame(cfg_box, bg="#0b1120")
        r2.pack(fill="x", pady=3)
        tk.Label(r2, text="Góc Gạt (Mở):", bg="#0b1120", fg=self.C_TEXT, width=15, anchor="w", font=("Segoe UI", 9, "bold")).pack(side="left")
        sp_open = ttk.Spinbox(r2, from_=0, to=180, textvariable=open_var, width=5)
        sp_open.pack(side="left", padx=4)
        ttk.Button(r2, text="Lấy góc thanh trượt", style="Card.TButton",
                   command=lambda v_src=live_var, v_dst=open_var: v_dst.set(v_src.get())).pack(side="left", padx=4)

        # 5. Khung Thử Nghiệm Nhanh
        t_box = tk.Frame(card, bg=self.C_CARD)
        t_box.pack(fill="x")

        r3 = tk.Frame(t_box, bg=self.C_CARD)
        r3.pack(fill="x", pady=2)
        ttk.Button(r3, text="Về Góc Nghỉ", style="Card.TButton",
                   command=lambda s_id=servo_id, var=close_var, l_var=live_var: self._apply_target_angle(s_id, var.get(), l_var)).pack(side="left", fill="x", expand=True, padx=2)
        ttk.Button(r3, text="Đến Góc Gạt", style=btn_style,
                   command=lambda s_id=servo_id, var=open_var, l_var=live_var: self._apply_target_angle(s_id, var.get(), l_var)).pack(side="left", fill="x", expand=True, padx=2)

        r4 = tk.Frame(t_box, bg=self.C_CARD)
        r4.pack(fill="x", pady=2)
        ttk.Button(r4, text="Test Chu Trình (Mở -> 1.2s -> Đóng)", style="Card.TButton",
                   command=lambda s_id=servo_id, c_var=close_var, o_var=open_var, l_var=live_var: self._test_sweep_cycle(s_id, c_var.get(), o_var.get(), l_var)).pack(side="left", fill="x", expand=True, padx=(0, 2))
        ttk.Button(r4, text="Khóa", style="Success.TButton", width=7,
                   command=lambda s_id=servo_id, l_var=live_var: self._lock_single_servo(s_id, l_var.get())).pack(side="left", padx=2)
        ttk.Button(r4, text="Nhả", style="Card.TButton", width=6,
                   command=lambda s_id=servo_id: self.send_cmd(f"RELAX:{s_id}")).pack(side="right", padx=(2, 0))

    # ========================== KHUNG ĐIỀU KHIỂN BĂNG TẢI BTS7960 ==========================
    def _build_conveyor_card(self, parent):
        card = ttk.LabelFrame(parent, text="ĐIỀU KHIỂN & CÂN CHỈNH BĂNG TẢI BTS7960 (LPWM: GPIO 3 • RPWM: GPIO 8 • EN=5V)", padding=10)
        card.pack(fill="x", padx=12, pady=(0, 6))

        # Hàng 1: Badge trạng thái + Nút Chạy/Dừng/Đảo chiều + Hướng
        r1 = tk.Frame(card, bg=self.C_CARD)
        r1.pack(fill="x", pady=(0, 6))

        self.lbl_conv_status = tk.Label(
            r1, text="BĂNG TẢI: ĐÃ DỪNG",
            bg="#334155", fg="#ffffff", font=("Segoe UI", 9, "bold"), padx=10, pady=4
        )
        self.lbl_conv_status.pack(side="left", padx=(0, 8))

        ttk.Button(r1, text="BẬT BĂNG TẢI", style="Success.TButton",
                   command=self.start_conveyor).pack(side="left", padx=3)
        ttk.Button(r1, text="DỪNG HẲN", style="Danger.TButton",
                   command=self.stop_conveyor).pack(side="left", padx=3)
        ttk.Button(r1, text="Đảo Chiều", style="Card.TButton",
                   command=self.reverse_conveyor).pack(side="left", padx=3)

        self.lbl_conv_dir = tk.Label(r1, textvariable=self.conv_dir_text, bg=self.C_CARD, fg="#38bdf8",
                                     font=("Segoe UI", 9, "bold"))
        self.lbl_conv_dir.pack(side="left", padx=(8, 0))

        # Hàng 2: Thanh trượt tốc độ PWM & Preset
        r2 = tk.Frame(card, bg="#0b1120", highlightthickness=1, highlightbackground=self.C_BORDER, padx=8, pady=6)
        r2.pack(fill="x", pady=(0, 6))

        tk.Label(r2, text="Tốc độ PWM (0 - 255):", bg="#0b1120", fg=self.C_TEXT, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))

        sp_speed = ttk.Spinbox(r2, from_=0, to=255, textvariable=self.conv_speed_var, width=5,
                               command=lambda: self._on_speed_slider_change(self.conv_speed_var.get()))
        sp_speed.pack(side="left", padx=4)

        slider = tk.Scale(
            r2, from_=0, to=255, orient="horizontal", variable=self.conv_speed_var,
            bg="#0b1120", fg=self.C_TEXT, highlightthickness=0, troughcolor=self.C_SURFACE,
            activebackground="#10b981", font=("Segoe UI", 8),
            command=self._on_speed_slider_change
        )
        slider.pack(side="left", fill="x", expand=True, padx=6)

        lbl_pct = tk.Label(r2, textvariable=self.conv_pct_text, bg="#0b1120", fg="#34d399",
                           font=("Segoe UI", 9, "bold"), width=14)
        lbl_pct.pack(side="left", padx=4)

        # Các nút preset tốc độ
        for label, val in (("Chậm", 100), ("Vừa", 160), ("Nhanh", 200), ("Max", 255)):
            ttk.Button(r2, text=label, style="Card.TButton", width=7,
                       command=lambda v=val: self.set_speed_preset(v)).pack(side="left", padx=2)

        # Hàng 3: Chẩn đoán mạch BTS7960 & Ép mức logic an toàn
        r3 = tk.Frame(card, bg=self.C_CARD)
        r3.pack(fill="x")

        tk.Label(r3, text="Chẩn đoán Driver BTS7960:", bg=self.C_CARD, fg=self.C_MUTED,
                 font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 4))
        ttk.Button(r3, text="Kích Mức CAO (0V=Dừng)", style="Card.TButton",
                   command=lambda: self.send_cmd("CONV_INV:0")).pack(side="left", padx=2)
        ttk.Button(r3, text="Kích Mức THẤP (3.3V=Dừng)", style="Card.TButton",
                   command=lambda: self.send_cmd("CONV_INV:1")).pack(side="left", padx=2)
        ttk.Button(r3, text="Ép 0.0V (Dừng triệt để)", style="Card.TButton",
                   command=lambda: self.send_cmd("FORCE_LOW")).pack(side="left", padx=2)
        ttk.Button(r3, text="Ép 3.3V (Nếu mạch đảo)", style="Card.TButton",
                   command=lambda: self.send_cmd("FORCE_HIGH")).pack(side="left", padx=2)

    # ========================== ĐIỀU KHIỂN BĂNG TẢI ==========================
    def start_conveyor(self):
        spd = self.conv_speed_var.get()
        if spd <= 0:
            spd = 200
            self.conv_speed_var.set(spd)
        self.send_cmd(f"SPEED:{spd}")
        self.send_cmd("CONV_ON")
        self.conv_running.set(True)
        self._update_conv_ui(True)

    def stop_conveyor(self):
        self.send_cmd("CONV_OFF")
        self.conv_running.set(False)
        self._update_conv_ui(False)

    def reverse_conveyor(self):
        self.send_cmd("CONV_REV")

    def _on_speed_slider_change(self, val):
        spd = int(float(val))
        self._update_speed_label(spd)
        now = time.time()
        if now - self.last_send_time.get("conv", 0.0) > 0.05:
            self.last_send_time["conv"] = now
            self.send_cmd(f"SPEED:{spd}")

    def _update_speed_label(self, spd: int):
        pct = int(spd * 100 / 255)
        self.conv_pct_text.set(f"{pct}% công suất")

    def set_speed_preset(self, val: int):
        self.conv_speed_var.set(val)
        self._update_speed_label(val)
        self.send_cmd(f"SPEED:{val}")

    def _update_conv_ui(self, is_running: bool):
        if is_running:
            spd = self.conv_speed_var.get()
            self.lbl_conv_status.configure(
                text=f"BĂNG TẢI: ĐANG CHẠY ({spd}/255)",
                bg="#059669", fg="#ffffff"
            )
        else:
            self.lbl_conv_status.configure(
                text="BĂNG TẢI: ĐÃ DỪNG",
                bg="#334155", fg="#ffffff"
            )

    # ========================== ĐIỀU KHIỂN SERVO THỜI GIAN THỰC ==========================
    def _toggle_active_hold(self):
        if self.active_hold_var.get():
            self.send_cmd("AUTO_RELAX:0")
            self.lock_both_servos()
            self.log("Chế độ: KHÓA CỨNG GIỮ GÓC LIÊN TỤC (Không thả trôi)")
        else:
            self.send_cmd("AUTO_RELAX:1")
            self.log("Chế độ: Tự động ngắt xung (Auto-Relax)")

    def _lock_single_servo(self, servo_id: int, angle: int):
        self.send_cmd("AUTO_RELAX:0")
        self.send_cmd(f"SERVO{servo_id}_SET:{angle}")
        self.log(f"Đã khóa cứng Servo {servo_id} tại {angle}° (giữ vị trí chủ động, chống đẩy lệch)")

    def lock_both_servos(self):
        s1 = self.s1_live_angle.get()
        s2 = self.s2_live_angle.get()
        self.send_cmd("AUTO_RELAX:0")
        self.send_cmd(f"SERVO1_SET:{s1}")
        self.send_cmd(f"SERVO2_SET:{s2}")
        self.log(f"Đã phát xung khóa cứng: Servo 1={s1}°, Servo 2={s2}°")

    def relax_both_servos(self):
        self.send_cmd("RELAX:1")
        self.send_cmd("RELAX:2")
        self.log("Đã thả lỏng cả 2 Servo (thả trôi)")

    def _on_slider_change(self, servo_id, val):
        now = time.time()
        s_key = f"s{servo_id}"
        # Giới hạn tần suất gửi lệnh qua Serial tối đa 25Hz để tránh nghẽn
        if now - self.last_send_time[s_key] > 0.04:
            self.last_send_time[s_key] = now
            ang = int(float(val))
            self.send_cmd(f"SERVO{servo_id}_SET:{ang}")

    def _nudge_angle(self, servo_id, live_var, delta):
        cur = live_var.get()
        new_ang = max(0, min(180, cur + delta))
        live_var.set(new_ang)
        self.send_cmd(f"SERVO{servo_id}_SET:{new_ang}")

    def _apply_target_angle(self, servo_id, angle, live_var):
        ang = max(0, min(180, int(angle)))
        live_var.set(ang)
        self.send_cmd(f"SERVO{servo_id}_SET:{ang}")

    def _test_sweep_cycle(self, servo_id, close_ang, open_ang, live_var):
        def _run_on_ui(fn):
            try:
                self.root.after(0, fn)
            except (RuntimeError, tk.TclError, AttributeError):
                pass

        def _worker():
            _run_on_ui(lambda: self.log(f"Bắt đầu test chu trình Servo {servo_id}: Mở {open_ang}° -> Giữ 1.2s -> Đóng {close_ang}°"))
            # 1. Mở ra góc gạt
            _run_on_ui(lambda: self._apply_target_angle(servo_id, open_ang, live_var))
            time.sleep(1.2)
            # 2. Đóng về góc nghỉ
            _run_on_ui(lambda: self._apply_target_angle(servo_id, close_ang, live_var))
            _run_on_ui(lambda: self.log(f"[OK] Đã hoàn thành test chu trình Servo {servo_id}"))

        threading.Thread(target=_worker, daemon=True).start()

    def reset_both_servos(self):
        self.s1_live_angle.set(0)
        self.s2_live_angle.set(0)
        self.send_cmd("RESET")

    def save_and_apply_all(self):
        s1_c = int(self.s1_close_angle.get())
        s1_o = int(self.s1_open_angle.get())
        s2_c = int(self.s2_close_angle.get())
        s2_o = int(self.s2_open_angle.get())
        spd  = int(self.conv_speed_var.get())

        # 1. Gửi lệnh SET_LIMITS xuống ESP32
        cmd = f"SET_LIMITS:{s1_c},{s1_o},{s2_c},{s2_o}"
        self.send_cmd(cmd)

        # 2. Gửi tốc độ băng tải SPEED xuống ESP32
        self.send_cmd(f"SPEED:{spd}")

        # 3. Bíp còi xác nhận
        self.send_cmd("BEEP")

        # 4. Lưu vào config.json
        if self._save_config():
            self.log(f"ĐÃ LƯU THÀNH CÔNG VÀO config.json & ESP32: S1({s1_c}°, {s1_o}°) | S2({s2_c}°, {s2_o}°) | Băng tải({spd}/255)")
            messagebox.showinfo(
                "Đã lưu thành công!",
                f"Đã lưu toàn bộ cấu hình vào hệ thống:\n\n"
                f"- Servo 1 (Chân 11): Nghỉ = {s1_c}°, Gạt = {s1_o}°\n"
                f"- Servo 2 (Chân 9): Nghỉ = {s2_c}°, Gạt = {s2_o}°\n"
                f"- Tốc độ Băng tải BTS7960: {spd}/255 (~{int(spd * 100 / 255)}%)\n\n"
                f"Cả ESP32 và phần mềm phân loại sách chính (app_gui_ocr.py) sẽ tự động sử dụng chuẩn xác các thông số này!"
            )
        else:
            messagebox.showwarning("Cảnh báo", "Không lưu được file config.json!")

    # ========================== KẾT NỐI SERIAL ==========================
    def refresh_ports(self):
        ports = list(serial.tools.list_ports.comports())
        names = [p.device for p in ports]
        self.port_cb["values"] = names

        usb_ports = [p for p in ports if "bluetooth" not in p.description.lower()]
        usb_names = [p.device for p in usb_ports]
        esp = next((p.device for p in ports if p.vid == 0x303A), None)
        saved = self.config.get("port", "")

        if esp:
            chosen = esp
        elif saved and saved in usb_names:
            chosen = saved
        elif usb_names:
            chosen = usb_names[0]
        elif saved in names:
            chosen = saved
        else:
            chosen = names[0] if names else ""
        self.port_var.set(chosen)

    def toggle_serial(self):
        if self.ser is None:
            self.connect_serial()
        else:
            self.disconnect_serial()

    def connect_serial(self):
        port = self.port_var.get()
        if not port:
            self.log("Chưa chọn cổng COM!")
            return
        if self.ser is not None:
            self.disconnect_serial()
        ser = None
        try:
            ser = serial.Serial()
            ser.port = port
            ser.baudrate = BAUD_RATE
            ser.timeout = 0.1
            ser.write_timeout = 1.0
            ser.dtr = False
            ser.rts = False
            ser.open()
            ser.reset_input_buffer()
        except (serial.SerialException, OSError, ValueError, RuntimeError) as e:
            if ser is not None:
                try:
                    ser.close()
                except (OSError, ValueError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi đóng ser sau lỗi mở", exc_info=True)
            self.log(f"Không mở được {port}: {e}")
            return

        with self.ser_lock:
            self.ser = ser
        self.btn_connect.configure(text="Ngắt", style="Danger.TButton")
        self.lbl_hw_status.configure(text=f"Đã kết nối: {port}", fg="#34d399")
        self.log(f"Đã kết nối {port} @ {BAUD_RATE}")

        threading.Thread(target=self._serial_reader_thread, args=(ser,), daemon=True).start()
        threading.Thread(target=self._heartbeat_thread, args=(ser,), daemon=True).start()
        # Đọc trạng thái ban đầu & Ép chế độ giữ góc chủ động (Khóa cứng, không thả trôi)
        self.root.after(300, lambda: self.send_cmd("AUTO_RELAX:0"))
        self.root.after(500, lambda: self.send_cmd("STATUS"))

    def disconnect_serial(self):
        with self.ser_lock:
            ser, self.ser = self.ser, None
        if ser is not None:
            try:
                ser.close()
            except (OSError, ValueError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:642)", __name__, exc_info=True)
        self.btn_connect.configure(text="Kết nối", style="Primary.TButton")
        self.lbl_hw_status.configure(text="Chưa kết nối", fg="#f87171")
        self.log("Đã ngắt kết nối Serial")

    def send_cmd(self, cmd: str) -> bool:
        with self.ser_lock:
            ser = self.ser
            if ser is None:
                self.log(f"(Chưa kết nối) Không gửi được lệnh: '{cmd}'")
                return False
            try:
                ser.write((encode_serial_cmd(cmd) + "\n").encode("utf-8"))
                ser.flush()
                self.log(f"-> Gửi: '{cmd}'")
                return True
            except (serial.SerialException, OSError, ValueError, RuntimeError) as e:
                self.log(f"Lỗi gửi lệnh '{cmd}': {e}")
                return False

    def _heartbeat_thread(self, ser):
        """Gửi PING mỗi 1s để firmware không kích hoạt watchdog mất kết nối khi băng tải đang chạy."""
        while self.ser is ser:
            time.sleep(1.0)
            with self.ser_lock:
                if self.ser is not ser:
                    break
                try:
                    ser.write((encode_serial_cmd("PING") + "\n").encode("utf-8"))
                    ser.flush()
                except (serial.SerialException, OSError, ValueError, RuntimeError):
                    break

    def _serial_reader_thread(self, ser):
        buf = b""
        while self.ser is ser:
            try:
                chunk = ser.read(ser.in_waiting or 1)
            except (serial.SerialException, OSError, ValueError, RuntimeError, AttributeError) as e:
                if self.ser is ser:
                    self.serial_q.put(("err", f"Mất kết nối: {e}"))
                break
            if not chunk:
                continue
            buf += chunk
            if len(buf) > 8192:
                buf = b""
                continue
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", errors="ignore").strip()
                if text:
                    self.serial_q.put(("data", text))
        self.serial_q.put(("closed", ser))

    def _poll_serial_q(self):
        if getattr(self, "_closing", False):
            return
        try:
            while True:
                kind, payload = self.serial_q.get_nowait()
                if kind == "data":
                    self.log(f"<- ESP32: {payload}")
                    self._handle_serial_data(payload)
                elif kind == "err":
                    self.log(f"[Cảnh báo] {payload}")
                elif kind == "closed":
                    if self.ser is payload:
                        self.disconnect_serial()
        except queue.Empty:
            _LOG.debug("Bỏ qua lỗi (%s:694)", __name__, exc_info=True)
        if not getattr(self, "_closing", False):
            self._poll_job = self.root.after(50, self._poll_serial_q)

    def _handle_serial_data(self, text: str):
        # 1. Trạng thái Băng Tải
        if text == "CONV:ON" or text.startswith("CONV:ON"):
            self.conv_running.set(True)
            self._update_conv_ui(True)
        elif text == "CONV:OFF" or text.startswith("CONV:OFF"):
            self.conv_running.set(False)
            self._update_conv_ui(False)
        elif "ACK: CONV_REV" in text:
            is_fwd = "Forward=TRUE" in text
            self.conv_forward.set(is_fwd)
            self.conv_dir_text.set("Chiều: Thuận (Tiến)" if is_fwd else "Chiều: Nghịch (Lùi)")

        # 2. STATUS chuỗi đầy đủ:
        # SENSORS:0,0,0|RAW:0,0,0|POL:HIGH|C_POL:HIGH|CONV:OFF|SPD:200|LIMITS:27,80,20,80
        if "LIMITS:" in text:
            try:
                parts = text.split("|")
                for p in parts:
                    if p.startswith("CONV:"):
                        state = (p[5:] == "ON")
                        self.conv_running.set(state)
                        self._update_conv_ui(state)
                    elif p.startswith("SPD:"):
                        spd = int(p[4:])
                        self.conv_speed_var.set(spd)
                        self._update_speed_label(spd)
                    elif p.startswith("LIMITS:"):
                        lims = [int(x) for x in p[7:].split(",")]
                        if len(lims) == 4:
                            self.s1_close_angle.set(lims[0])
                            self.s1_open_angle.set(lims[1])
                            self.s2_close_angle.set(lims[2])
                            self.s2_open_angle.set(lims[3])
            except (ValueError, TypeError, IndexError, tk.TclError):
                _LOG.debug("Bỏ qua lỗi (%s:732)", __name__, exc_info=True)

    def log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.txt_log.insert("end", f"[{ts}] {msg}\n")
        self.txt_log.see("end")

    def on_close(self):
        self._closing = True
        job = getattr(self, "_poll_job", None)
        if job is not None and hasattr(self.root, "after_cancel"):
            try:
                self.root.after_cancel(job)
            except (tk.TclError, ValueError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi hủy _poll_job", exc_info=True)
            self._poll_job = None
        self.disconnect_serial()
        self.root.destroy()


def main():
    root = tk.Tk()
    ServoCalibratorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

