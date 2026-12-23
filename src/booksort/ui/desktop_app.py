#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BookSort AI — Giao diện hiện đại, tối giản, bo tròn (CustomTkinter)
Sử dụng trực tiếp lõi OCR, Fast-Rule, ML, Google Gemini Vision (Cloud) và giao thức ESP32 V2 (FIFO + NVS).
"""

import io
import os
import re
import copy
import math
import time
import wave
import queue
import sqlite3
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import logging

_LOG = logging.getLogger(__name__)
try:
    import winsound
except ImportError:
    winsound = None
from tkinter import ttk, messagebox, filedialog
import tkinter as tk

import cv2
import numpy as np
from PIL import Image
import serial  # noqa: F401
import customtkinter as ctk

from booksort.ocr import core as core
from booksort.data import book_lookup as blookup
from booksort.hardware import camera_utils as cam_utils
from booksort.data import drive_cache_sync as dsync
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.hardware import phone_cam_server as phone_cam
from booksort.core.config import collect_app_config
from booksort.data import ScanLoggingMixin
from booksort.hardware import CameraPreviewMixin, SerialHardwareMixin
from booksort.hardware.route_tracker import get_route_tracker, resolve_app_route_ttl_s
from booksort.hardware.esp32_protocol import (
    SERIAL_CRITICAL_CMDS as _SERIAL_CRITICAL_CMDS,  # noqa: F401
    is_critical_serial_cmd as _is_critical_serial_cmd_impl,
)
from booksort.vision import ClassificationPipelineMixin
from booksort.ui.station_monitor import StationMonitor
from booksort.ui.theme import (
    C_AMBER, C_AMBER_H, C_BG, C_BORDER, C_BTN_SOFT, C_BTN_SOFT_H, C_CARD,
    C_EMERALD, C_EMERALD_H, C_HOVER, C_INDIGO, C_INDIGO_DK, C_INDIGO_DK_H,
    C_INDIGO_H, C_INK, C_MUTED, C_ROSE, C_ROSE_H, C_SIDEBAR, C_SKY, C_SKY_DK,
    C_SKY_DK_H, C_SKY_H, C_SURFACE, C_TEAL_BORDER, C_TEAL_SEL, C_TEAL_SOFT,
    C_TEAL_SOFT_H, C_TEAL_TEXT, C_TEXT, FONT_FAMILY, MAX_HISTORY_ITEMS,
    PREVIEW_DISP_H, PREVIEW_DISP_W, PREVIEW_H, PREVIEW_W,
)

_ALARM_WAV_CACHE = {}
_ALARM_LAST_TS = {}
_ALARM_LOCK = threading.Lock()
_ESP_LOG_LOCK = threading.Lock()
_ESP_LOG_MAX_BYTES = 2 * 1024 * 1024


def _is_critical_serial_cmd(cmd: str) -> bool:
    return _is_critical_serial_cmd_impl(cmd)



from booksort.ui.log_formatter import (  # noqa: F401 - public re-exports
    _LOG_PILL_STYLE,
    _friendly_bin_name,
    _friendly_via_label,
    format_friendly_log_entry,
)
from booksort.ui.controllers.cloud_settings_ctrl import CloudSettingsMixin
from booksort.ui.controllers.log_ctrl import LogViewMixin
from booksort.ui.controllers.mode_rules_ctrl import ModeRulesMixin
from booksort.ui.controllers.station_view_ctrl import StationViewMixin



from booksort.ui.widgets import _TextboxEntryAdapter  # noqa: F401



def _build_alarm_wav_bytes(kind: str = "siren") -> bytes:
    """Tổng hợp âm thanh còi cảnh báo WAV PCM 16-bit mono trong bộ nhớ (0 phụ thuộc ngoài)."""
    k = "stop" if kind == "stop" else "siren"
    with _ALARM_LOCK:
        cached = _ALARM_WAV_CACHE.get(k)
    if cached is not None:
        return cached

    sr = 22050
    if k == "siren":
        segments = [
            (1100.0, 130, 24000), (1520.0, 130, 24000), (0.0, 75, 0),
            (1100.0, 130, 24000), (1520.0, 130, 24000), (0.0, 75, 0),
            (1100.0, 130, 24000), (1520.0, 130, 24000),
        ]
    else:
        segments = [(920.0, 110, 22000), (0.0, 70, 0), (680.0, 150, 22000)]

    fade_n = max(1, int(sr * 0.005))
    samples = []
    for freq, dur_ms, amp in segments:
        n_samp = max(1, int(sr * dur_ms / 1000.0))
        if freq <= 0.0 or amp <= 0:
            samples.extend([0] * n_samp)
            continue
        two_pi_f_over_sr = 2.0 * math.pi * freq / float(sr)
        for i in range(n_samp):
            env = 1.0
            if i < fade_n:
                env = i / float(fade_n)
            elif i >= n_samp - fade_n:
                env = max(0.0, (n_samp - 1 - i) / float(fade_n))
            val = int(amp * env * math.sin(two_pi_f_over_sr * i))
            samples.append(max(-32767, min(32767, val)))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    data = buf.getvalue()
    with _ALARM_LOCK:
        _ALARM_WAV_CACHE[k] = data
    return data


def play_pc_alarm_sound(kind: str = "siren", blocking: bool = False) -> bool:
    """Phát còi cảnh báo qua loa máy tính (không chặn luồng UI khi blocking=False)."""
    if os.environ.get("BOOKSORT_MUTE_ALARM") == "1" or winsound is None:
        return False
    k = "stop" if kind == "stop" else "siren"
    now = time.monotonic()
    with _ALARM_LOCK:
        if now - _ALARM_LAST_TS.get(k, 0.0) < 1.2:
            return False
        _ALARM_LAST_TS[k] = now

    def _play():
        try:
            wav_bytes = _build_alarm_wav_bytes(k)
            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
        except (RuntimeError, OSError, ValueError):
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except (RuntimeError, OSError, ValueError):
                _LOG.debug("Bỏ qua lỗi (%s:511)", __name__, exc_info=True)

    if blocking:
        _play()
    else:
        threading.Thread(target=_play, daemon=True).start()
    return True



from booksort.ui.app_state import AppState
from booksort.ui.controllers.slims_ctrl import SlimsControllerMixin
from booksort.ui.panels.ai_panel import AIPanelMixin
from booksort.ui.panels.hardware_panel import HardwarePanelMixin
from booksort.ui.panels.inventory_panel import InventoryPanelMixin
from booksort.ui.panels.operate_panel import OperatePanelMixin
from booksort.ui.panels.slims_panel import SlimsPanelMixin

class ModernBookSortApp(
    OperatePanelMixin,
    HardwarePanelMixin,
    AIPanelMixin,
    InventoryPanelMixin,
    SlimsPanelMixin,
    SlimsControllerMixin,
    SerialHardwareMixin,
    CameraPreviewMixin,
    ClassificationPipelineMixin,
    ScanLoggingMixin,
    LogViewMixin,
    ModeRulesMixin,
    StationViewMixin,
    CloudSettingsMixin,
):
    def __init__(self, root: ctk.CTk):
        self.root = root
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.root.title("BookSort AI • Phân Loại Sách Thông Minh")
        try:
            sw = int(self.root.winfo_screenwidth() or 1280)
            sh = int(self.root.winfo_screenheight() or 800)
        except (tk.TclError, ValueError, TypeError):
            sw, sh = 1280, 800
        # Tk reports physical pixels while CTk geometry takes logical pixels.
        scale = self.root._get_window_scaling()
        fit = min(1.0, (sw - 40) / (1160 * scale), (sh - 70) / (640 * scale))
        if fit < 1:
            ctk.set_widget_scaling(fit)
            ctk.set_window_scaling(fit)
            scale = self.root._get_window_scaling()
        w = min(1320, max(1160, int((sw - 40) / scale)))
        h = min(780, max(640, int((sh - 70) / scale)))
        self.root.geometry(f"{w}x{h}+20+12")
        self.root.minsize(1160, 640)
        self.root.configure(fg_color=C_BG)

        # ---- Khởi tạo cấu hình & động cơ lõi ----
        self.config = self._load_config()
        self._config_mtime = self._read_config_mtime()
        self._last_ext_sync_ts = 0.0
        self.custom_rules = self.config.get("custom_rules", dict(core.DEFAULT_CUSTOM_RULES))
        self._apply_custom_rules(self.custom_rules)
        self.subject_rules = (
            core.normalize_subject_rules(self.config.get("subject_rules"))
            if hasattr(core, "normalize_subject_rules")
            else dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"}))
        )
        self._apply_subject_rules(self.subject_rules)
        get_route_tracker(self)
        self.class_rules = (
            core.normalize_class_quota_rules(self.config.get("class_rules"))
            if hasattr(core, "normalize_class_quota_rules")
            else copy.deepcopy(getattr(core, "DEFAULT_CLASS_QUOTA_RULES", {}))
        )
        self._apply_class_rules(self.class_rules)
        self.active_mode = self.config.get("active_mode", "mode1")
        if self.active_mode not in core.MODES:
            self.active_mode = "mode1"
        self.ai_engine = self.config.get("ai_engine", "hybrid" if self.config.get("gemini_api_key") else "fast")
        if self.ai_engine not in ("fast", "hybrid", "gemini"):
            self.ai_engine = "fast"
        self.gemini_api_key = str(self.config.get("gemini_api_key") or "").strip()
        self.gemini_model = str(self.config.get("gemini_model") or gv.DEFAULT_GEMINI_MODEL).strip()
        self.cloud_provider = str(self.config.get("cloud_provider") or "gemini").strip().lower()
        if self.cloud_provider not in ("openrouter", "gemini"):
            self.cloud_provider = "gemini"
        self.openrouter_api_key = str(self.config.get("openrouter_api_key") or "").strip()
        self.openrouter_model = str(self.config.get("openrouter_model") or gv.DEFAULT_OPENROUTER_MODEL).strip() or gv.DEFAULT_OPENROUTER_MODEL
        self._show_or_key = False
        self.google_books_api_key = str(self.config.get("google_books_api_key") or "").strip()
        self.book_cache = blookup.BookMetadataCache()
        try:
            self.gemini_timeout = max(2.0, min(60.0, float(self.config.get("gemini_timeout", gv.DEFAULT_GEMINI_TIMEOUT))))
        except (ValueError, TypeError):
            self.gemini_timeout = gv.DEFAULT_GEMINI_TIMEOUT
        self._show_api_key = False
        self._show_gbooks_key = False
        self._show_drive_token = False
        self._checking_models = False
        self.drive_sync_enabled = bool(self.config.get("drive_sync_enabled", False))
        self.classification_sync_enabled = bool(self.config.get("classification_sync_enabled", False))
        self.slims_bg_auto_enrich = bool(self.config.get("slims_bg_auto_enrich", False))
        self.prewarm_cloud_on_startup = bool(self.config.get("prewarm_cloud_on_startup", False))
        self.drive_webhook_url = str(self.config.get("drive_webhook_url") or "").strip()
        self.drive_webhook_token = str(self.config.get("drive_webhook_token") or "").strip()
        self.drive_idle_delay_sec = dsync.clamp_idle_delay(self.config.get("drive_idle_delay_sec", 10.0))
        self.drive_delete_local = bool(self.config.get("drive_delete_local", True))
        self.web_ui_mode = "classic" if str(self.config.get("web_ui_mode") or "refined").strip().lower() == "classic" else "refined"
        self.app_ui_mode = "classic" if str(self.config.get("app_ui_mode") or self.web_ui_mode or "refined").strip().lower() == "classic" else "refined"
        self._refined_recent_items = []
        self._gemini_fail_streak = 0
        self._gemini_cooldown_until = 0.0
        self._gemini_fail_threshold = 2
        self._gemini_cooldown_sec = 60.0
        self.roi_mode = self.config.get("roi_mode", "auto")
        self._bg_ref_path = os.path.join(core.BASE_DIR, "bg_reference.jpg")
        self._bg_ref_frame = None
        if os.path.isfile(self._bg_ref_path):
            try:
                self._bg_ref_frame = cv2.imdecode(np.fromfile(self._bg_ref_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            except (OSError, ValueError, cv2.error):
                self._bg_ref_frame = None
        _sz = str(self.config.get("scan_zone", "bottom") or "bottom").strip().lower()
        self.scan_zone = _sz if _sz in ("bottom", "top", "left", "right", "full") else "bottom"
        try:
            self.scan_zone_frac = min(0.85, max(0.35, float(self.config.get("scan_zone_frac", 0.52) or 0.52)))
        except (TypeError, ValueError):
            self.scan_zone_frac = 0.52
        self.capture_delay_ms = int(self.config.get("capture_delay_ms", 180))
        self.sensor1_delay_ms = min(2000, max(0, int(self.config.get("sensor1_delay_ms", 0) or 0)))
        self.sensor2_delay_ms = min(2000, max(0, int(self.config.get("sensor2_delay_ms", 0) or 0)))
        self.conveyor_speed = int(self.config.get("conveyor_speed", 68))
        self.sweep_hold_ms = max(150, min(5000, int(self.config.get("sweep_hold_ms", 380) or 380)))
        self.sensor_debounce_ms = max(5, min(200, int(self.config.get("sensor_debounce_ms", 25) or 25)))
        self.auto_reject_non_book = bool(self.config.get("auto_reject_non_book", True))
        self.reject_rev_ms = int(self.config.get("reject_rev_ms", 3000) or 3000)
        self.stop_to_capture = bool(self.config.get("stop_to_capture", True))
        self.stop_settle_ms = min(800, max(40, int(self.config.get("stop_settle_ms", 140) or 140)))
        self._micro_stop_active = False
        self._micro_stop_lock = threading.Lock()
        self._conveyor_user_stopped = False
        self._capture_session_id = 0

        self.inventory = core.InventoryManager(core.INVENTORY_FILE)
        self.store = core.LearnStore(core.LEARN_FILE)
        self.ml = core.MLClassifier()

        self.ui_q = queue.Queue()
        self.trigger_q = queue.Queue()
        self._io_q = queue.Queue()
        self.lib_db = ldb.get_db()
        self._serial_tx_q = queue.Queue()
        self._serial_connecting = False
        self._serial_connect_seq = 0
        self._serial_tx_fail_streak = 0
        self._bt_ports = set()
        self._ocr_load_lock = threading.Lock()
        self._ocr_loading = False
        self._cam_open_seq = 0
        self._opening_cam_idx = None
        self._last_preview_fid = -1
        self._last_preview_zone_sig = None
        self._last_fps_fid = 0
        self._preview_tick = 0
        self.ser = None
        self.ser_lock = threading.Lock()
        self._serial_tx_lock = threading.Lock()
        self._serial_cmd_seq = 0
        self._config_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.csv_lock = threading.Lock()
        self.train_lock = threading.Lock()
        self.stats_lock = threading.Lock()
        self.scans_lock = threading.Lock()

        self.reader = None
        self.models_ready = threading.Event()
        self.gpu_active = False
        self.enable_phash_cache = bool(self.config.get("enable_phash_cache", False))
        try:
            pref_cfg = int(self.config.get("preferred_ocr_angle", 0) or 0)
        except (ValueError, TypeError):
            pref_cfg = 0
        self._preferred_ocr_angle = pref_cfg if pref_cfg in (0, 90, 180, 270) else 0
        self.cover_bank = core.VisualCoverBank(max_items=520)
        self.cover_cnn = core.CoverCNNClassifier()
        self.enable_local_llm = bool(self.config.get("enable_local_llm", True))
        self.local_llm_model = str(
            self.config.get("local_llm_model", getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b"))
            or getattr(core, "DEFAULT_LOCAL_LLM_MODEL", "qwen2.5:0.5b")
        ).strip()
        self._vision_cache = []  # LRU pHash cache theo phiên: tối đa 128 bìa sách gần nhất
        self._vision_cache_max = 128
        self._vision_cache_ttl = 3600.0

        self.last_scan = None
        self.history = []
        self._history_max = MAX_HISTORY_ITEMS
        self._total_scans_count = 0
        self._total_cmd_ms_sum = 0
        self.scan_seq = 0
        self.stats = dict.fromkeys(core.STAT_KEYS, 0)
        self._cloud_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="cloud_vis")

        # Camera & Tracking
        self.cap = None
        self.cam_run = False
        self.cam_lock = threading.Lock()
        self.latest_frame = None
        self.latest_frame_ts = 0.0
        self.frame_id = 0
        self.annotated_until = 0.0
        self.last_roi_info = None
        self.smooth_box = None
        self.tracking_active = False
        self.tracked_roi_full = None
        self.lost_frames = 0
        self.fps_frames = 0
        self.fps_last_time = time.monotonic()
        self.live_fps = 30

        # Hardware / FIFO state
        self.conveyor_running = False
        self.sorting_state = "IDLE"
        self._displayed_scan = self._latest_result = None
        self._review_pinned = False
        self._operator_pending = None
        self._operator_uncertain = False
        self._operator_fault = False
        self._operator_state_lock = threading.RLock()
        self._station_connected = False
        self._station_events = []
        self._station_outcomes = {}
        self._station_reasons = {}
        self._station_pending = {}
        self._station_reset_at = 0.0
        self._station_early = {}
        self._next_station_expiry = 0.0
        self._station_revision = 0
        self._station_status_at = 0.0
        self._station_motion = ""
        self._monitor_queues = [None, None]
        self._monitor_running = None
        self._q1 = "0"
        self._q2 = "0"
        self._reject_block_until = 0.0
        self._last_reject_is_book_rule = False
        self._closing = False
        self._poll_job = None
        self._preview_job = None
        self._last_trigger_ts = 0.0
        self._pending_timers = set()
        self._pending_timers_lock = threading.Lock()
        self.sensor_flash_until = {"s0": 0.0, "s1": 0.0, "s2": 0.0}
        self._log_buf = {"ai": [], "esp": [], "events": []}
        self._active_log_tab = "Tất cả"
        self._log_detail_mode = False
        self._active_page = "operate"
        self._scanning_cameras = False
        self.available_cameras = []
        self.current_cam_idx = None

        # ---- Xây dựng giao diện bo tròn tối giản ----
        self._build_layout()
        self._bind_hotkeys()
        self.root.bind("<F11>", lambda e: self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen")))
        self.root.bind("<Escape>", lambda e: self.root.attributes("-fullscreen", False))
        self._update_station_conveyor(False, False)
        self._switch_page("operate")

        # ---- Khởi chạy dịch vụ nền ----
        self.refresh_ports()
        self._refresh_stats()
        self._refresh_inventory()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        threading.Thread(target=self._load_models, daemon=True).start()
        self._ai_thread = threading.Thread(target=self._ai_worker, daemon=True)
        self._io_thread = threading.Thread(target=self._io_worker, daemon=True)
        self._tx_thread = threading.Thread(target=self._serial_tx_worker, daemon=True)
        for worker in (self._ai_thread, self._io_thread, self._tx_thread):
            worker.start()
        self.drive_uploader = dsync.DriveCacheUploader(
            db_getter=ldb.get_db,
            scans_dir=core.SCANS_DIR,
            enabled=self.drive_sync_enabled,
            webhook_url=self.drive_webhook_url,
            token=self.drive_webhook_token,
            idle_delay_sec=self.drive_idle_delay_sec,
            delete_local=self.drive_delete_local,
            log_fn=self.log_ai,
        )
        self.drive_uploader.start()

        sel_port = self.port_var.get()
        saved_port = str(self.config.get("port") or "").strip()
        if sel_port and sel_port != "Không có cổng" and (sel_port not in self._bt_ports or sel_port == saved_port):
            self.root.after(450, self.connect_serial)
        self.root.after(150, lambda: self.refresh_cameras(auto_open=True))
        self._poll_ui()
        self._update_preview()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    @property
    def current_mode(self):
        return core.MODES.get(self.active_mode, core.MODES["mode1"])

    @property
    def current_bins(self):
        return self.current_mode["bins"]

    @property
    def default_bin(self):
        return self.current_mode["default_bin"]

    def _read_config_mtime(self) -> float:
        try:
            return os.path.getmtime(core.CONFIG_FILE) if os.path.exists(core.CONFIG_FILE) else 0.0
        except OSError:
            return 0.0

    def _load_config(self):
        return gv.load_app_config(core.CONFIG_FILE)

    def _save_config(self):
        cfg_lock = getattr(self, "_config_lock", None)
        ctx = cfg_lock if cfg_lock is not None else None
        try:
            if ctx is not None:
                ctx.acquire()
            with getattr(self, "_quota_lock", nullcontext()):
                self.config = collect_app_config(self, core, gv, cam_utils, dsync)
            _ = core.atomic_save_json  # giữ tham chiếu cho test tương thích
            self.config = gv.save_app_config(core.CONFIG_FILE, dict(self.config))
            self._config_mtime = self._read_config_mtime()
            try:
                _cfg_now = self.config if isinstance(getattr(self, "config", None), dict) else {}
                if _cfg_now.get("classification_sync_enabled", False):
                    from booksort.data import firebase_sync as _fbs
                    _fbs.schedule_judge_live_push()
            except (ImportError, OSError, RuntimeError, ValueError):
                _LOG.debug("Bỏ qua lỗi (%s:793)", __name__, exc_info=True)
            du = getattr(self, "drive_uploader", None)
            if du is not None:
                du.configure(
                    enabled=self.config["drive_sync_enabled"],
                    webhook_url=self.config["drive_webhook_url"],
                    token=self.config["drive_webhook_token"],
                    idle_delay_sec=self.config["drive_idle_delay_sec"],
                    delete_local=self.config["drive_delete_local"],
                )
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            try:
                core.dbglog.log_debug_error("ERR_CFG_SAVE", "Lưu cấu hình thất bại", level="WARNING", err=e)
            except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:807)", __name__, exc_info=True)
        finally:
            if ctx is not None:
                ctx.release()

    def _sync_external_changes(self) -> bool:
        """Đồng bộ thay đổi từ Web Dashboard (config.json, learned_books.json, inventory.json) vào App Desktop."""
        changed_any = False
        cur_cfg_mt = self._read_config_mtime()
        if cur_cfg_mt > (getattr(self, "_config_mtime", 0.0) + 1e-6):
            try:
                ext_cfg = self._load_config()
                self._config_mtime = self._read_config_mtime()
                if isinstance(ext_cfg, dict):
                    self.config = ext_cfg
                    new_mode = str(ext_cfg.get("active_mode") or self.active_mode).strip().lower()
                    new_eng = str(ext_cfg.get("ai_engine") or self.ai_engine).strip().lower()
                    new_rules = ext_cfg.get("custom_rules")
                    new_srules = ext_cfg.get("subject_rules")
                    new_crules = ext_cfg.get("class_rules")
                    cfg_changed = False

                    if isinstance(new_srules, dict):
                        norm_sr = (
                            core.normalize_subject_rules(new_srules)
                            if hasattr(core, "normalize_subject_rules")
                            else dict(new_srules)
                        )
                        if norm_sr != getattr(self, "subject_rules", None):
                            self._apply_subject_rules(norm_sr)
                            cfg_changed = True
                            threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if isinstance(new_crules, dict):
                        retrain_cr = False
                        with getattr(self, "_quota_lock", nullcontext()):
                            norm_cr = (
                                core.normalize_class_quota_rules(new_crules)
                                if hasattr(core, "normalize_class_quota_rules")
                                else copy.deepcopy(new_crules)
                            )
                            if norm_cr != getattr(self, "class_rules", None):
                                self._apply_class_rules(norm_cr)
                                cfg_changed = True
                                retrain_cr = True
                        if retrain_cr:
                            threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if isinstance(new_rules, dict) and new_rules != getattr(self, "custom_rules", None):
                        self.custom_rules = dict(new_rules)
                        self._apply_custom_rules(self.custom_rules)
                        cfg_changed = True
                        if hasattr(self, "m3_entries"):
                            root = getattr(self, "root", None)
                            focused = root.focus_get() if root is not None else None
                            for k, ent in self.m3_entries.items():
                                inner = getattr(ent, "_entry", ent)
                                if focused is not None and focused in (ent, inner):
                                    continue
                                new_val = str(self.custom_rules.get(k, "") or "")
                                if ent.get() != new_val:
                                    ent.delete(0, "end")
                                    if new_val:
                                        ent.insert(0, new_val)

                    if new_mode in core.MODES and new_mode != self.active_mode:
                        self.active_mode = new_mode
                        cfg_changed = True
                        if hasattr(self, "mode_menu"):
                            lbl_map = getattr(self, "_mode_key_to_label", {})
                            target_lbl = lbl_map.get(new_mode, core.MODES[new_mode]["name"])
                            cur_vals = list(self.mode_menu.cget("values") or [])
                            if target_lbl not in cur_vals:
                                cur_vals.append(target_lbl)
                                self.mode_menu.configure(values=cur_vals)
                                if hasattr(self, "_mode_label_to_key"):
                                    self._mode_label_to_key[target_lbl] = new_mode
                            self.mode_menu.set(target_lbl)
                        threading.Thread(target=self._retrain_ml, daemon=True).start()

                    if new_eng in ("fast", "hybrid", "gemini") and new_eng != self.ai_engine:
                        self.ai_engine = new_eng
                        cfg_changed = True
                        if hasattr(self, "engine_seg"):
                            self.engine_seg.set({"gemini": "Cloud Vision", "hybrid": "Hybrid"}.get(new_eng, "Cục Bộ"))
                        if new_eng in ("hybrid", "fast") and not self.models_ready.is_set() and hasattr(self, "_ensure_ocr_loaded_async"):
                            self._ensure_ocr_loaded_async()
                        if hasattr(self, "_sync_roi_menu_state"):
                            self._sync_roi_menu_state()
                        if hasattr(self, "_refresh_ai_pill"):
                            self._refresh_ai_pill()

                    new_delay = ext_cfg.get("capture_delay_ms")
                    if new_delay is not None:
                        try:
                            nd = max(0, min(2500, int(float(new_delay))))
                            if nd != int(getattr(self, "capture_delay_ms", nd)):
                                self.capture_delay_ms = nd
                                cfg_changed = True
                                if hasattr(self, "delay_lbl"):
                                    self.delay_lbl.configure(text=f"{nd} ms")
                                if hasattr(self, "delay_slider"):
                                    self.delay_slider.set(nd)
                        except (tk.TclError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:907)", __name__, exc_info=True)

                    if "stop_to_capture" in ext_cfg:
                        try:
                            new_stc = bool(ext_cfg.get("stop_to_capture"))
                            if new_stc != bool(getattr(self, "stop_to_capture", True)):
                                self.stop_to_capture = new_stc
                                cfg_changed = True
                                sw = getattr(self, "sw_stop_capture", None)
                                if sw is not None:
                                    if new_stc:
                                        sw.select()
                                    else:
                                        sw.deselect()
                        except (tk.TclError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:922)", __name__, exc_info=True)

                    new_settle = ext_cfg.get("stop_settle_ms")
                    if new_settle is not None:
                        try:
                            ns = max(40, min(800, int(float(new_settle))))
                            if ns != int(getattr(self, "stop_settle_ms", 140)):
                                self.stop_settle_ms = ns
                                cfg_changed = True
                                if hasattr(self, "settle_lbl"):
                                    self.settle_lbl.configure(text=f"{ns} ms")
                                if hasattr(self, "settle_slider"):
                                    self.settle_slider.set(min(400, max(60, ns)))
                        except (tk.TclError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:936)", __name__, exc_info=True)

                    new_prov = str(ext_cfg.get("cloud_provider") or "").strip().lower()
                    if new_prov in ("gemini", "openrouter") and new_prov != getattr(self, "cloud_provider", "gemini"):
                        try:
                            self.cloud_provider = new_prov
                            cfg_changed = True
                            if hasattr(self, "provider_seg"):
                                self.provider_seg.set("OpenRouter" if new_prov == "openrouter" else "Google Gemini")
                            if hasattr(self, "_refresh_ai_pill"):
                                self._refresh_ai_pill()
                        except (tk.TclError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:948)", __name__, exc_info=True)

                    new_spd = ext_cfg.get("conveyor_speed")
                    if new_spd is not None:
                        try:
                            nsp = max(0, min(255, int(float(new_spd))))
                            if nsp != int(getattr(self, "conveyor_speed", 68)):
                                self.conveyor_speed = nsp
                                cfg_changed = True
                                if hasattr(self, "spd_lbl"):
                                    self.spd_lbl.configure(text=f"{nsp} ({int(nsp*100/255)}%)")
                                if hasattr(self, "spd_slider"):
                                    self.spd_slider.set(nsp)
                        except (tk.TclError, ValueError, TypeError, AttributeError):
                            _LOG.debug("Bỏ qua lỗi (%s:958)", __name__, exc_info=True)

                    if cfg_changed:
                        changed_any = True
                        if hasattr(self, "_update_bin_button_labels"):
                            self._update_bin_button_labels()
                        if hasattr(self, "_refresh_mode5_ui"):
                            self._refresh_mode5_ui()
                        if hasattr(self, "_refresh_mode6_ui"):
                            self._refresh_mode6_ui()
                        m5_card = getattr(self, "_m5_ai_card", None)
                        if m5_card is not None:
                            if getattr(self, "active_mode", "mode1") == "mode5":
                                m5_card.grid()
                            else:
                                m5_card.grid_remove()
                        if hasattr(self, "_refresh_mode_rule_bar"):
                            self._refresh_mode_rule_bar()
                        if hasattr(self, "log_ai"):
                            self.log_ai(f"[Đồng bộ Web] Đã cập nhật cấu hình từ Web Dashboard: {self.active_mode.upper()} ({self.ai_engine})")
            except (OSError, ValueError, TypeError, tk.TclError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:979)", __name__, exc_info=True)

        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "reload_if_changed") and store.reload_if_changed():
            changed_any = True
            threading.Thread(target=self._retrain_ml, daemon=True).start()
            cb = getattr(self, "cover_bank", None)
            if cb is not None and os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1":
                def _reload_cb_web():
                    try:
                        cb.load_from_sqlite(os.path.join(core.BASE_DIR, "booksort_library.db"), base_dir=core.BASE_DIR)
                        cb.load_from_seed_manifest(os.path.join(core.BASE_DIR, "seed_covers", "manifest.json"), base_dir=core.BASE_DIR)
                    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
                        _LOG.debug("Bỏ qua lỗi (%s:992)", __name__, exc_info=True)
                threading.Thread(target=_reload_cb_web, daemon=True).start()
            if hasattr(self, "log_ai"):
                self.log_ai("[Đồng bộ Web] Đã tải lại bộ nhớ tự học AI từ Web Dashboard")

        inv = getattr(self, "inventory", None)
        if inv is not None and hasattr(inv, "reload_if_changed") and inv.reload_if_changed():
            changed_any = True
            if hasattr(self, "inv_tree"):
                self._refresh_inventory()

        return changed_any

    def _apply_custom_rules(self, rules):
        core.MODES["mode3"]["bins"] = {
            "1R": (rules.get("bin1_name", "Ngăn 1"), rules.get("bin1_desc", "")),
            "2R": (rules.get("bin2_name", "Ngăn 2"), rules.get("bin2_desc", "")),
            "PASS": (rules.get("bin3_name", "Ngăn 3"), rules.get("bin3_desc", "")),
        }
        core.MODES["mode3"]["extra_prompt"] = rules.get("extra_prompt", "")

    def _apply_subject_rules(self, rules):
        if hasattr(core, "apply_subject_rules_to_modes"):
            sr = core.apply_subject_rules_to_modes(rules)
        else:
            sr = dict(rules or {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học"})
        self.subject_rules = dict(sr)
        return sr

    def _apply_class_rules(self, rules):
        with getattr(self, "_quota_lock", nullcontext()):
            if hasattr(core, "apply_class_rules_to_modes"):
                cr = core.apply_class_rules_to_modes(rules)
            elif hasattr(core, "normalize_class_quota_rules"):
                cr = core.normalize_class_quota_rules(rules)
            else:
                cr = copy.deepcopy(rules or {})
            self.class_rules = copy.deepcopy(cr)
            return cr

    def _build_layout(self):
        self.root.grid_columnconfigure(0, weight=0)
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # ---------------- 1. SIDEBAR TRÁI TỐI GIẢN (210px) ----------------
        self.sidebar = ctk.CTkFrame(self.root, width=210, corner_radius=0, fg_color=C_SIDEBAR,
                                    border_width=1, border_color=C_BORDER)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        # Brand Header (KHÔNG dùng tên Antigravity)
        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(20, 18))
        ctk.CTkLabel(brand, text="BookSort AI", font=ctk.CTkFont("Segoe UI", 18, "bold"),
                     text_color=C_TEXT).pack(anchor="w")
        sub_row = ctk.CTkFrame(brand, fg_color="transparent")
        sub_row.pack(fill="x", pady=(4, 0))
        ctk.CTkLabel(sub_row, text="Thư viện Số", font=ctk.CTkFont("Segoe UI", 10, "bold"),
                     fg_color=C_SURFACE, text_color=C_INDIGO, corner_radius=8,
                     padx=8, pady=2).pack(side="left")
        self._esp_tag_lbl = ctk.CTkLabel(sub_row, text="ESP32-S3", font=ctk.CTkFont("Segoe UI", 10),
                                         text_color=C_MUTED, padx=6)
        self._esp_tag_lbl.pack(side="left")

        # Navigation Pills — nhóm theo nhiệm vụ (chữ thuần gọn, không dùng icon trang trí)
        self.nav_btns = {}
        nav_groups = [
            ("VẬN HÀNH", [("operate", "Vận hành"), ("monitor", "Giám sát")]),
            ("THIẾT LẬP MÁY", [("hardware", "Phần cứng"), ("ai", "AI & Dạy học")]),
            ("THƯ VIỆN", [("inventory", "Kiểm kê"), ("slims", "Số hóa & SLiMS")]),
        ]
        nav_wrap = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        nav_wrap.pack(fill="x", padx=12, pady=(2, 4))
        for group_idx, (group_label, group_items) in enumerate(nav_groups):
            ctk.CTkLabel(nav_wrap, text=group_label, font=ctk.CTkFont(FONT_FAMILY, 10, "bold"),
                         text_color=C_MUTED).pack(anchor="w", padx=10, pady=(6 if group_idx else 0, 1))
            for key, label in group_items:
                btn = ctk.CTkButton(
                    nav_wrap, text=label, anchor="w", height=36, corner_radius=11,
                    font=ctk.CTkFont("Segoe UI", 13, "bold"),
                    fg_color="transparent", hover_color=C_SURFACE, text_color=C_MUTED,
                    command=lambda k=key: self._switch_page(k)
                )
                btn.pack(fill="x", pady=2)
                self.nav_btns[key] = btn

        ctk.CTkLabel(nav_wrap, text="MÀN HÌNH PHỤ", font=ctk.CTkFont(FONT_FAMILY, 10, "bold"),
                     text_color=C_MUTED).pack(anchor="w", padx=10, pady=(8, 1))
        ctk.CTkButton(
            nav_wrap, text="Mở Dashboard", anchor="w", height=36, corner_radius=11,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_SKY,
            border_width=1, border_color=C_BORDER,
            command=self._open_dashboard
        ).pack(fill="x", pady=(8, 3))

        ctk.CTkButton(
            nav_wrap, text="Màn hình BGK", anchor="w", height=36, corner_radius=11,
            font=ctk.CTkFont("Segoe UI", 12, "bold"),
            fg_color=C_TEAL_SOFT, hover_color=C_TEAL_SOFT_H, text_color=C_TEAL_TEXT,
            border_width=1, border_color=C_TEAL_BORDER,
            command=self._open_judge_view
        ).pack(fill="x", pady=(2, 3))

        # Bottom Live Telemetry Pills
        bottom_box = ctk.CTkFrame(self.sidebar, fg_color=C_CARD, corner_radius=14,
                                  border_width=1, border_color=C_BORDER)
        bottom_box.pack(side="bottom", fill="x", padx=12, pady=14)

        self.pill_esp = ctk.CTkLabel(bottom_box, text="ESP32: Chưa kết nối", anchor="w",
                                     justify="left", wraplength=172,
                                     font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=C_ROSE)
        self.pill_esp.pack(fill="x", padx=12, pady=(10, 4))

        init_ai_txt = f"Cloud: {self._short_cloud_label()}" if (self.ai_engine == "gemini" and self._has_cloud_key()) else "AI: Đang nạp OCR..."
        init_ai_col = C_SKY if (self.ai_engine == "gemini" and self._has_cloud_key()) else C_AMBER
        self.pill_ai = ctk.CTkLabel(bottom_box, text=init_ai_txt, anchor="w",
                                    justify="left", wraplength=172,
                                    font=ctk.CTkFont("Segoe UI", 11, "bold"), text_color=init_ai_col)
        self.pill_ai.pack(fill="x", padx=12, pady=4)

        self.pill_fifo = ctk.CTkLabel(bottom_box, text="FIFO   1R: 0  |  2R: 0", anchor="w",
                                      font=ctk.CTkFont("Consolas", 11, "bold"),
                                      fg_color=C_SURFACE, text_color=C_SKY, corner_radius=8,
                                      padx=10, pady=5)
        self.pill_fifo.pack(fill="x", padx=10, pady=(6, 10))

        # ---------------- 2. VÙNG NỘI DUNG CHÍNH ----------------
        main_wrap = ctk.CTkFrame(self.root, fg_color=C_BG, corner_radius=0)
        main_wrap.grid(row=0, column=1, sticky="nsew")
        main_wrap.grid_rowconfigure(1, weight=1)
        main_wrap.grid_columnconfigure(0, weight=1)
        self._main_wrap = main_wrap

        # Top Minimal Header Bar (Classic)
        topbar = ctk.CTkFrame(main_wrap, height=58, fg_color=C_BG, corner_radius=0)
        topbar.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 6))
        topbar.grid_propagate(False)
        self.classic_topbar = topbar

        self.page_title_lbl = ctk.CTkLabel(topbar, text="Vận hành",
                                           font=ctk.CTkFont("Segoe UI", 18, "bold"), text_color=C_TEXT)
        self.page_title_lbl.pack(side="left")

        # Mode Selector (Bo tròn) — tinh gọn còn 3 chế độ cốt lõi (giữ tương thích ngược cho config cũ)
        _primary_mode_labels = {
            "mode1": "1. Theo Lớp (10 | 11 | 12 | Khác đi lùi)",
            "mode3": "2. Tùy chỉnh AI (3 Ngăn tự do)",
            "mode6": "3. Chia bộ theo Lớp học (Định mức)",
        }
        _primary_mode_keys = [k for k in ("mode1", "mode3", "mode6") if k in core.MODES]
        self._mode_key_to_label = {k: _primary_mode_labels[k] for k in _primary_mode_keys}
        self._mode_label_to_key = {_primary_mode_labels[k]: k for k in _primary_mode_keys}
        if self.active_mode in core.MODES and self.active_mode not in _primary_mode_keys:
            _primary_mode_keys.append(self.active_mode)
            legacy_lbl = core.MODES[self.active_mode]["name"]
            self._mode_key_to_label[self.active_mode] = legacy_lbl
            self._mode_label_to_key[legacy_lbl] = self.active_mode
        mode_names = [self._mode_key_to_label[k] for k in _primary_mode_keys] or [m["name"] for m in core.MODES.values()]
        self.mode_menu = ctk.CTkOptionMenu(
            topbar, values=mode_names, width=290, height=34, corner_radius=10,
            fg_color=C_SURFACE, button_color=C_BTN_SOFT, button_hover_color=C_BTN_SOFT_H,
            dropdown_fg_color=C_CARD, dropdown_hover_color=C_SURFACE,
            font=ctk.CTkFont("Segoe UI", 12), command=self._on_mode_changed
        )
        self.mode_menu.set(self._mode_key_to_label.get(self.active_mode, self.current_mode["name"]))
        self.mode_menu.pack(side="left", padx=(14, 8))

        # Nút thao tác chính bên phải — tách riêng nhóm MÁY (băng tải) khỏi nhóm QUÉT
        self.btn_conv_top = ctk.CTkButton(
            topbar, text="Chạy băng tải", height=36, width=136, corner_radius=12,
            fg_color=C_EMERALD, hover_color=C_EMERALD_H, text_color=C_INK, border_width=0,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self.toggle_conveyor
        )
        self.btn_conv_top.pack(side="right")
        ctk.CTkLabel(topbar, text="MÁY", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self._top_cluster_sep = ctk.CTkFrame(topbar, width=1, height=28, fg_color=C_BORDER)
        self._top_cluster_sep.pack(side="right", padx=10)

        self.btn_scan_top = ctk.CTkButton(
            topbar, text="Quét ngay (Space)", height=36, width=148, corner_radius=12,
            fg_color=C_INDIGO, hover_color=C_INDIGO_H, text_color=C_INK,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._ui_manual_scan
        )
        self.btn_scan_top.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(topbar, text="QUÉT", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        # Floating Editorial Top Header (Refined Studio - không dùng sidebar trái)
        self.refined_header = ctk.CTkFrame(
            main_wrap, height=66, fg_color=C_CARD, corner_radius=18,
            border_width=1, border_color=C_BORDER,
        )
        self.refined_header.grid_propagate(False)

        ref_brand = ctk.CTkFrame(self.refined_header, fg_color="transparent")
        ref_brand.pack(side="left", padx=(16, 4), pady=10)
        ctk.CTkLabel(
            ref_brand, text="BookSort AI",
            font=ctk.CTkFont(FONT_FAMILY, 21, "bold"), text_color=C_TEXT,
        ).pack(side="left")
        # Pill Navigation giữa thanh tiêu đề
        ref_nav_bar = ctk.CTkFrame(
            self.refined_header, fg_color=C_SURFACE, corner_radius=14,
            border_width=1, border_color=C_BORDER,
        )
        ref_nav_bar.pack(side="left", padx=6, pady=12)
        self.refined_nav_btns = {}
        ref_nav_groups = (
            (("operate", "Trạm quét"), ("monitor", "Giám sát")),
            (("hardware", "Thiết bị"), ("ai", "Cài đặt")),
            (("inventory", "Kiểm kê"), ("slims", "Số hóa")),
        )
        for group_idx, ref_group in enumerate(ref_nav_groups):
            if group_idx:
                ctk.CTkFrame(ref_nav_bar, width=1, fg_color=C_BORDER).pack(
                    side="left", fill="y", padx=4, pady=9)
            for k_nav, lbl_nav in ref_group:
                nb = ctk.CTkButton(
                    ref_nav_bar, text=lbl_nav, height=34, width=70, corner_radius=10,
                    font=ctk.CTkFont("Segoe UI", 12, "bold"),
                    fg_color="transparent", hover_color=C_HOVER, text_color=C_MUTED,
                    command=lambda k=k_nav: self._switch_page(k),
                )
                nb.pack(side="left", padx=3, pady=3)
                self.refined_nav_btns[k_nav] = nb

        # Cụm thao tác bên phải — nhóm MÁY tách riêng khỏi nhóm QUÉT/WEB
        ref_right = ctk.CTkFrame(self.refined_header, fg_color="transparent")
        ref_right.pack(side="right", padx=(8, 16), pady=12)

        self.ref_btn_conv = ctk.CTkButton(
            ref_right, text="Chạy băng tải", state="disabled", text_color_disabled=C_MUTED, height=36, width=112, corner_radius=10,
            fg_color=C_SURFACE, hover_color=C_EMERALD_H, text_color=C_INK,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self.toggle_conveyor,
        )
        self.ref_btn_conv.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(ref_right, text="MÁY", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self._ref_cluster_sep = ctk.CTkFrame(ref_right, width=1, height=28, fg_color=C_BORDER)
        self._ref_cluster_sep.pack(side="right", padx=10)

        self.ref_btn_scan = ctk.CTkButton(
            ref_right, text="Quét ngay", height=36, width=94, corner_radius=10,
            fg_color=C_INDIGO, text_color=C_INK, hover_color=C_INDIGO_H, text_color_disabled=C_MUTED,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._ui_manual_scan,
        )
        self.ref_btn_scan.pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            ref_right, text="Web", height=34, width=54, corner_radius=17,
            fg_color=C_SURFACE, hover_color=C_HOVER, text_color=C_INDIGO,
            border_width=1, border_color=C_BTN_SOFT,
            font=ctk.CTkFont("Segoe UI", 12, "bold"), command=self._open_dashboard,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkLabel(ref_right, text="QUÉT · WEB", font=ctk.CTkFont("Segoe UI", 9, "bold"),
                     text_color=C_MUTED).pack(side="right", padx=(0, 8))

        self.ref_esp_pill = ctk.CTkLabel(
            ref_right, text="ESP32 · Chưa nối",
            font=ctk.CTkFont("Segoe UI", 11, "bold"),
            fg_color=C_SURFACE, text_color=C_MUTED, corner_radius=12,
            padx=12, pady=5,
        )
        self.ref_esp_pill.pack(side="right")

        # Container chứa các trang
        self.pages_container = ctk.CTkFrame(main_wrap, fg_color=C_BG, corner_radius=0)
        self.pages_container.grid(row=1, column=0, sticky="nsew", padx=18, pady=(4, 16))
        self.pages_container.grid_rowconfigure(0, weight=1)
        self.pages_container.grid_columnconfigure(0, weight=1)

        self.pages = {}
        self._build_page_operate()
        self.pages["monitor"] = StationMonitor(self.pages_container, on_stats=self._open_statistics_window)
        self._build_page_hardware()
        self._build_page_ai()
        self._build_page_inventory()
        self._build_page_slims()
        self._apply_app_ui_mode()

    def _open_statistics_window(self):
        """Mở cửa sổ Thống kê trạm phân loại (chỉ đọc, không thao tác phần cứng)."""
        if getattr(self, "demo", False):
            return
        existing = getattr(self, "_stats_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return
        try:
            from booksort.ui.statistics_window import StatisticsWindow
            scans_dir = getattr(core, "SCANS_DIR", os.path.join(core.BASE_DIR, "scans"))
            self._stats_window = StatisticsWindow(
                self.root,
                demo=False,
                db_getter=ldb.get_db,
                scans_dir=scans_dir,
                on_close=lambda: setattr(self, "_stats_window", None),
            )
        except (ImportError, tk.TclError, OSError, ValueError, RuntimeError) as exc:
            _LOG.debug("Không mở được cửa sổ thống kê: %s", exc, exc_info=True)

    def _switch_page(self, key):
        self._active_page = key
        titles = {"operate": "Vận hành", "monitor": "Giám sát", "hardware": "Phần cứng",
                  "ai": "AI & Dạy học", "inventory": "Kiểm kê",
                  "slims": "Số hóa & SLiMS"}
        self.page_title_lbl.configure(text=titles.get(key, "Vận hành"))
        for k, btn in self.nav_btns.items():
            if k == key:
                btn.configure(fg_color=C_TEAL_SEL, text_color=C_INDIGO)
            else:
                btn.configure(fg_color="transparent", text_color=C_MUTED)
        if hasattr(self, "refined_nav_btns"):
            for k, btn in self.refined_nav_btns.items():
                if k == key:
                    btn.configure(fg_color=C_CARD, text_color=C_INDIGO)
                else:
                    btn.configure(fg_color="transparent", text_color=C_MUTED)
        for k, page in self.pages.items():
            if k == key:
                page.grid(row=0, column=0, sticky="nsew")
                getattr(page, "_parent_frame", page).tkraise()
            else:
                page.grid_remove()
        if hasattr(self, "btn_scan_top") and hasattr(self, "btn_conv_top"):
            if key == "operate":
                if not self.btn_scan_top.winfo_ismapped():
                    self.btn_scan_top.pack(side="right", padx=(8, 0), after=self._top_cluster_sep)
            else:
                if self.btn_scan_top.winfo_ismapped():
                    self.btn_scan_top.pack_forget()
        if hasattr(self, "ref_btn_scan") and hasattr(self, "ref_btn_conv"):
            if key == "operate":
                if not self.ref_btn_scan.winfo_ismapped():
                    self.ref_btn_scan.pack(side="right", padx=(8, 0), after=self._ref_cluster_sep)
            else:
                if self.ref_btn_scan.winfo_ismapped():
                    self.ref_btn_scan.pack_forget()
        if key == "operate":
            self._last_preview_fid = -1
        elif key == "monitor":
            self.pages[key].refresh(self, time.monotonic())
        elif key == "inventory":
            self._refresh_inventory()
        elif key == "slims":
            self._last_preview_fid = -1
            self._refresh_slims_19_rows()

    def _bind_hotkeys(self):
        def _is_typing(e, block_btn: bool = False):
            w = getattr(e, "widget", None)
            if isinstance(w, (tk.Entry, tk.Text, ttk.Combobox, tk.Spinbox)):
                return True
            if block_btn and isinstance(w, (tk.Button, ttk.Button)):
                return True
            return False

        def _on_op():
            return getattr(self, "_active_page", "operate") == "operate"

        held = set()

        def release(e):
            held.discard(str(e.keysym).lower())

        def dispatch(e, key):
            if _is_typing(e, block_btn=True) or getattr(e, "state", 0) & 0x000C:
                return
            token = str(e.keysym).lower()
            if token in held:
                return "break"
            held.add(token)
            if key == "space":
                if _on_op():
                    self._ui_manual_scan()
                elif self._active_page == "slims":
                    self._slims_scan_camera()
            elif _on_op():
                if key == "return":
                    self.label_last(None)
                else:
                    self._manual_route({"1": "M1R", "2": "M2R", "p": "MPASS", "r": "REJECT_REV"}[key])
            return "break"

        self.root.bind("<KeyRelease>", release, add="+")
        self.root.bind("<FocusOut>", lambda _e: held.clear(), add="+")
        for sequence in ("1", "2", "p", "P", "r", "R", "<space>", "<Return>"):
            _k = sequence.strip("<>").lower()
            self.root.bind(sequence, lambda e, key=_k: dispatch(e, key))

    def _manual_route(self, command):
        if (not getattr(self, "_station_connected", False) or self._operator_locked()
                or getattr(self, "_active_page", "") not in ("operate", "hardware")):
            return False
        # Manual routes have different firmware semantics from automatic FIFO jobs.
        if command == "M1R":
            return self.send_cmd("M1R") is not False
        if command == "M2R":
            return self.send_cmd("M2R") is not False
        if command == "MPASS":
            return self.send_cmd("MPASS") is not False
        if command in ("REJECT_REV", "CONV_REV"):
            return self.send_cmd(command) is not False
        return False

    def _ui_manual_scan(self):
        if (self._active_page == "operate" and not self._operator_locked()
                and self._camera_is_live(time.monotonic())):
            self.manual_scan()

    @staticmethod
    def _short_bin_name(raw_name: str, fallback: str) -> str:
        s = re.sub(r"^Ngăn\s*\d+\s*[-–:]\s*", "", str(raw_name or "").strip()).strip()
        s = s or fallback
        return (s[:13] + "…") if len(s) > 14 else s

    @staticmethod
    def _parse_manual_bin_code(raw_val: str) -> str:
        tok = str(raw_val or "").split("·", 1)[0].strip().upper()
        return tok if tok in ("1R", "2R", "PASS") else "1R"

    def _update_bin_button_labels(self):
        b = self.current_bins
        if getattr(self, "active_mode", "mode1") == "mode6" and hasattr(core, "normalize_class_quota_rules"):
            with getattr(self, "_quota_lock", nullcontext()):
                cr = core.normalize_class_quota_rules(getattr(self, "class_rules", None))
            bc = cr.get("bin_classes") or {}
            c1 = bc.get("1R") or cr["active_class"]
            c2 = bc.get("2R") or cr["active_class"]
            c3 = bc.get("PASS") or cr["active_class"]
            td1, tt1, _ = core._class_quota_totals(cr, c1) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td2, tt2, _ = core._class_quota_totals(cr, c2) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            td3, tt3, _ = core._class_quota_totals(cr, c3) if hasattr(core, "_class_quota_totals") else (0, 0, "")
            if hasattr(self, "btn_1r"):
                self.btn_1r.configure(text=f"1R · Lớp {c1} {td1}/{tt1} [1]")
                self.btn_2r.configure(text=f"2R · Lớp {c2} {td2}/{tt2} [2]")
                self.btn_pass.configure(text=f"PASS · Lớp {c3} {td3}/{tt3} [P]")
            s1_m, s2_m, s3_m = f"Lớp {c1}", f"Lớp {c2}", f"Lớp {c3}"
        else:
            s1_m = self._short_bin_name(b["1R"][0], "1R")
            s2_m = self._short_bin_name(b["2R"][0], "2R")
            s3_m = self._short_bin_name(b["PASS"][0], "PASS")
            if hasattr(self, "btn_1r"):
                self.btn_1r.configure(text=f"1R · {s1_m} [1]")
                self.btn_2r.configure(text=f"2R · {s2_m} [2]")
                self.btn_pass.configure(text=f"PASS · {s3_m} [P]")
        if hasattr(self, "manual_bin_menu"):
            cur_code = self._parse_manual_bin_code(self.manual_bin_menu.get())
            opts = [f"1R · {s1_m}", f"2R · {s2_m}", f"PASS · {s3_m}"]
            self.manual_bin_menu.configure(values=opts)
            chosen = next((o for o in opts if o.startswith(cur_code + " ")), opts[0])
            self.manual_bin_menu.set(chosen)
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()

    def _on_mode_changed(self, selected_name):
        lbl_map = getattr(self, "_mode_label_to_key", {})
        if selected_name in lbl_map:
            self.active_mode = lbl_map[selected_name]
        else:
            for k, m in core.MODES.items():
                if m["name"] == selected_name:
                    self.active_mode = k
                    break
        self._update_bin_button_labels()
        lbl_sync = self._mode_key_to_label.get(self.active_mode, self.current_mode["name"])
        if hasattr(self, "mode_menu"):
            try:
                self.mode_menu.set(lbl_sync)
            except (tk.TclError, ValueError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:3478)", __name__, exc_info=True)
        if hasattr(self, "ref_mode_menu"):
            try:
                self.ref_mode_menu.set(lbl_sync)
            except (tk.TclError, ValueError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:3483)", __name__, exc_info=True)
        if hasattr(self, "_refresh_mode5_ui"):
            self._refresh_mode5_ui()
        if hasattr(self, "_refresh_mode6_ui"):
            self._refresh_mode6_ui()
        m5_card = getattr(self, "_m5_ai_card", None)
        if m5_card is not None:
            if getattr(self, "active_mode", "mode1") == "mode5":
                m5_card.grid()
            else:
                m5_card.grid_remove()
        if hasattr(self, "_refresh_mode_rule_bar"):
            self._refresh_mode_rule_bar()
        if hasattr(self, "_refresh_ai_pill"):
            ModernBookSortApp._refresh_ai_pill(self)
        self._save_config()
        if getattr(self, "cloud_provider", "gemini") == "openrouter" and getattr(self, "openrouter_api_key", ""):
            eff_or = ModernBookSortApp._effective_openrouter_model(self)
            threading.Thread(
                target=gv.prewarm_openrouter_connection,
                args=(self.openrouter_api_key, eff_or),
                daemon=True,
            ).start()
        threading.Thread(target=self._retrain_ml, daemon=True).start()
        self.log_ai(f"Chuyển chế độ: {selected_name}")

    def _on_roi_changed(self, val):
        rev = {
            "Tự động bám sách": "auto",
            "Tách nền ΔLab (Chính xác)": "bg_sub",
            "Trung tâm 84%": "center",
            "Toàn khung 96%": "full",
        }
        self.roi_mode = rev.get(val, "auto")
        self.smooth_box = None
        self.tracking_active = False
        self._save_config()

    def _capture_bg_reference(self):
        frame, _ = self._get_frame()
        if frame is None or getattr(frame, "size", 0) == 0:
            messagebox.showwarning("Chụp nền trống", "Camera chưa sẵn sàng hoặc chưa có khung hình.")
            return
        try:
            self._bg_ref_frame = frame.copy()
            ok, buf = cv2.imencode(".jpg", self._bg_ref_frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if ok:
                with open(self._bg_ref_path, "wb") as f:
                    f.write(buf.tobytes())
            self.roi_mode = "bg_sub"
            if hasattr(self, "roi_menu"):
                self.roi_menu.set("Tách nền ΔLab (Chính xác)")
            self.smooth_box = None
            self.tracking_active = False
            self._save_config()
            self.log_ai("[ROI] Đã lưu ảnh nền băng tải trống & bật chế độ Tách nền ΔLab.")
        except (OSError, ValueError, cv2.error, tk.TclError) as exc:
            messagebox.showerror("Chụp nền trống", str(exc))

    def _on_scan_zone_changed(self, val):
        rev = {
            "Nửa dưới (Dưới→Trên)": "bottom",
            "Nửa trên (Trên→Dưới)": "top",
            "Nửa trái (Trái→Phải)": "left",
            "Nửa phải (Phải→Trái)": "right",
            "Toàn khung (Tắt khóa)": "full",
        }
        self.scan_zone = rev.get(val, "bottom")
        self.smooth_box = None
        self.tracking_active = False
        self._save_config()
        self.log_ai(f"[ROI] Đã đặt Vùng Quét Trạm 1: {val}")

    def _filter_hardware_report(self, payload):
        info = dict(payload) if isinstance(payload, dict) else {}
        editing = getattr(self, "_debounce_jobs", {})
        recently_sent = getattr(self, "_setting_guard_until", {})
        now = time.monotonic()
        for key, field in (("conveyor_speed", "spd"), ("reject_rev_ms", "rej"),
                           ("sweep_hold", "sweep"), ("sensor_debounce_ms", "flt"),
                           ("s1_delay_ms", "sdly"), ("s2_delay_ms", "sdly")):
            if key in editing or now < recently_sent.get(key, 0):
                info.pop(field, None)
        if any(key.startswith("ang_") for key in editing):
            info.pop("limits", None)
        return info

    def _debounce_ui(self, key: str, delay_ms: int, fn):
        jobs = getattr(self, "_debounce_jobs", None)
        if jobs is None:
            jobs = {}
            self._debounce_jobs = jobs
        root = getattr(self, "root", None)
        if root is None:
            fn()
            return
        old = jobs.get(key)
        if old is not None:
            try:
                root.after_cancel(old)
            except tk.TclError:
                _LOG.debug("Bỏ qua lỗi (%s:3570)", __name__, exc_info=True)
        def commit():
            jobs.pop(key, None)
            self.__dict__.setdefault("_setting_guard_until", {})[key] = time.monotonic() + .5
            fn()

        jobs[key] = root.after(delay_ms, commit)

    def _on_delay_slider(self, val):
        ms = int(round(val))
        if ms == getattr(self, "capture_delay_ms", 180):
            return
        self.capture_delay_ms = ms
        self.delay_lbl.configure(text=f"{self.capture_delay_ms} ms")
        self._debounce_ui("capture_delay", 250, self._save_config)

    def _on_speed_slider(self, val):
        spd = int(round(val))
        if spd == getattr(self, "conveyor_speed", 68):
            return
        self.conveyor_speed = spd
        self.spd_lbl.configure(text=f"{self.conveyor_speed} ({int(self.conveyor_speed*100/255)}%)")
        self._debounce_ui("conveyor_speed", 250, lambda v=spd: (self.send_cmd(f"SPEED:{v}"), self._save_config()))

    def _on_stop_capture_toggle(self):
        self.stop_to_capture = bool(self.sw_stop_capture.get())
        self._save_config()
        if hasattr(self, "log_ai"):
            st_lbl = "BẬT (Dừng chụp chống rolling shutter)" if self.stop_to_capture else "TẮT (Chụp liên tục)"
            self.log_ai(f"[Băng tải] Stop & Go: {st_lbl}")

    def _on_settle_slider(self, val):
        ms = min(800, max(40, int(round(val))))
        if ms == getattr(self, "stop_settle_ms", 140):
            return
        self.stop_settle_ms = ms
        if hasattr(self, "settle_lbl"):
            self.settle_lbl.configure(text=f"{self.stop_settle_ms} ms")
        self._debounce_ui("stop_settle", 250, self._save_config)

    def _switch_to_classic_quick(self):
        if hasattr(self, "web_ui_mode_seg"):
            try:
                self.web_ui_mode_seg.set("Đầy đủ (Số liệu)")
            except (tk.TclError, ValueError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:3966)", __name__, exc_info=True)
        self._on_web_ui_mode_change("Đầy đủ (Số liệu)")

    def _apply_app_ui_mode(self):
        if getattr(self, "_review_pinned", False):
            self._resume_live_result()
        is_classic = (getattr(self, "app_ui_mode", "refined") == "classic")
        if is_classic:
            if hasattr(self, "refined_header"):
                self.refined_header.grid_remove()
            if hasattr(self, "sidebar"):
                self.sidebar.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "classic_topbar"):
                self.classic_topbar.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 6))
            if hasattr(self, "pages_container"):
                self.pages_container.grid(row=1, column=0, sticky="nsew", padx=18, pady=(4, 16))
            if hasattr(self, "operate_refined_view"):
                self.operate_refined_view.grid_remove()
            if hasattr(self, "operate_classic_view"):
                self.operate_classic_view.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "inv_refined_cards"):
                self.inv_refined_cards.grid_remove()
            if hasattr(self, "inv_tree_wrap"):
                self.inv_tree_wrap.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
            if hasattr(self, "slims_19_cards"):
                self.slims_19_cards.grid_remove()
            if hasattr(self, "slims_19_box"):
                self.slims_19_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        else:
            if hasattr(self, "sidebar"):
                self.sidebar.grid_remove()
            if hasattr(self, "classic_topbar"):
                self.classic_topbar.grid_remove()
            if hasattr(self, "refined_header"):
                self.refined_header.grid(row=0, column=0, sticky="ew", padx=24, pady=(16, 10))
            if hasattr(self, "pages_container"):
                self.pages_container.grid(row=1, column=0, sticky="nsew", padx=24, pady=(4, 20))
            if hasattr(self, "operate_classic_view"):
                self.operate_classic_view.grid_remove()
            if hasattr(self, "operate_refined_view"):
                self.operate_refined_view.grid(row=0, column=0, sticky="nsew")
            if hasattr(self, "inv_tree_wrap"):
                self.inv_tree_wrap.grid_remove()
            if hasattr(self, "inv_refined_cards"):
                self.inv_refined_cards.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
            if hasattr(self, "slims_19_box"):
                self.slims_19_box.grid_remove()
            if hasattr(self, "slims_19_cards"):
                self.slims_19_cards.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._last_preview_fid = -1

    def _on_web_ui_mode_change(self, val: str):
        mode = "classic" if "Đầy đủ" in str(val or "") else "refined"
        self.web_ui_mode = mode
        self.app_ui_mode = mode
        self._apply_app_ui_mode()
        self._save_config()
        label = "Đầy đủ (Số liệu)" if mode == "classic" else "Tinh gọn (Sang trọng)"
        try:
            self.log_ai(f"[Dashboard] Đã chuyển chế độ giao diện App & Web sang: {label}")
        except (AttributeError, RuntimeError, ValueError):
            _LOG.debug("Bỏ qua lỗi (%s:4025)", __name__, exc_info=True)

    def _save_servo_limits(self):
        s1c, s1o = int(round(self.s1_c.get())), int(round(self.s1_o.get()))
        s2c, s2o = int(round(self.s2_c.get())), int(round(self.s2_o.get()))
        sw_ms = int(getattr(self, "sweep_hold_ms", 380))
        d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.sensor1_delay_ms = d1
        self.sensor2_delay_ms = d2
        self.config.update(
            servo1_close=s1c, servo1_open=s1o, servo2_close=s2c, servo2_open=s2o,
            sweep_hold_ms=sw_ms, sensor1_delay_ms=d1, sensor2_delay_ms=d2,
        )
        self._save_config()
        self.send_cmd(f"SET_LIMITS:{s1c},{s1o},{s2c},{s2o}")
        self.send_cmd(f"SWEEP_HOLD:{sw_ms}")
        self.send_cmd(f"SET_DELAYS:{d1},{d2}")
        self.log_esp(f"[ESP] Đã lưu Flash ESP32: S1({s1c},{s1o}) S2({s2c},{s2o}) | Giữ gạt={sw_ms}ms | Trễ CB=({d1},{d2})ms")

    def _save_sensor_delays(self):
        d1 = min(2000, max(0, int(getattr(self, "sensor1_delay_ms", 0))))
        d2 = min(2000, max(0, int(getattr(self, "sensor2_delay_ms", 0))))
        self.sensor1_delay_ms = d1
        self.sensor2_delay_ms = d2
        self.config.update(sensor1_delay_ms=d1, sensor2_delay_ms=d2)
        self._save_config()
        self.send_cmd(f"SET_DELAYS:{d1},{d2}")
        self.log_esp(f"[ESP] Đã lưu Flash trễ cảm biến: CB1={d1}ms, CB2={d2}ms")

    def _add_manual_sample(self):
        txt = self.manual_entry.get().strip()
        if not txt:
            return
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        mk = getattr(self, "active_mode", "mode1")
        self.store.add(txt, code, src="user", mode_key=mk)
        try:
            ldb.get_db().upsert_learned(txt, code, source="user", mode_key=mk)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:4515)", __name__, exc_info=True)
        self.manual_entry.delete(0, "end")
        self.log_ai(f"[Dạy mẫu] Đã dạy mẫu ({mk.upper()}): '{txt}' -> {code}")
        threading.Thread(target=self._retrain_ml, daemon=True).start()

    def seed_cover_sample(self, img_bgr, title: str, bin_code: str, mode_key: str = None, db=None, scans_dir: str = None) -> dict:
        """Nạp trực tiếp 1 mẫu ảnh bìa + nhãn vào Bộ nhớ Thị giác, LearnStore và SQLite."""
        clean_t = str(title or "").strip()
        if not clean_t or img_bgr is None or getattr(img_bgr, "size", 0) == 0:
            return {"ok": False, "error": "Thiếu tên sách hoặc ảnh bìa hợp lệ"}
        code = bin_code if bin_code in ("1R", "2R", "PASS") else "PASS"
        mk = str(mode_key or getattr(self, "active_mode", "mode1") or "mode1").strip().lower()
        target_scans = scans_dir or getattr(core, "SCANS_DIR", os.path.join(core.BASE_DIR, "scans"))
        os.makedirs(target_scans, exist_ok=True)
        import uuid as _uuid_seed
        fname = f"seed_{int(time.time() * 1000)}_{_uuid_seed.uuid4().hex[:6]}.jpg"
        abs_p = os.path.join(target_scans, fname)
        rel_p = f"scans/{fname}"
        ok_enc, jbuf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok_enc:
            return {"ok": False, "error": "Không mã hóa được ảnh JPEG"}
        with open(abs_p, "wb") as fh:
            fh.write(jbuf.tobytes())

        tight = core.VisualCoverBank.extract_tight_book_crop(img_bgr, scan_zone="full")
        if tight is None and min(img_bgr.shape[:2]) >= 110:
            tight = img_bgr
        vis_ok = False
        cb = getattr(self, "cover_bank", None)
        if cb is not None and tight is not None:
            vis_ok = bool(cb.add_cover(tight, clean_t, conf=0.99, scan_path=rel_p))
        if hasattr(self, "_store_vision_cache") and tight is not None:
            try:
                self._store_vision_cache(tight, code, clean_t, "Mẫu bìa đã nạp", 0.99, mode=mk)
            except (ValueError, TypeError, cv2.error, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:4549)", __name__, exc_info=True)
        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "add"):
            store.add(clean_t, code, src="user", mode_key=mk)
        target_db = db
        if target_db is None and os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG") != "1":
            try:
                target_db = ldb.get_db()
            except (sqlite3.Error, OSError, RuntimeError):
                target_db = None
        if target_db is not None:
            try:
                target_db.upsert_learned(clean_t, code, source="user", mode_key=mk)
                subj, gr = core.detect_subject_and_grade(clean_t)
                target_db.ensure_seed_book({
                    "title": clean_t,
                    "subject": subj,
                    "grade": gr,
                    "default_bin": code,
                    "source": "seed_cover",
                    "cover_image": rel_p,
                    "total_copies": 1,
                    "available_copies": 1,
                })
            except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError):
                _LOG.debug("Bỏ qua lỗi (%s:4574)", __name__, exc_info=True)
        if hasattr(self, "_retrain_ml") and getattr(self, "ml", None) is not None and getattr(self, "store", None) is not None:
            threading.Thread(target=self._retrain_ml, daemon=True).start()
        return {"ok": True, "title": clean_t, "bin": code, "mode_key": mk, "image_path": rel_p, "visual_added": vis_ok}

    def _seed_cover_from_file(self):
        txt = self.manual_entry.get().strip() if hasattr(self, "manual_entry") else ""
        if not txt:
            messagebox.showwarning("Nạp mẫu bìa", "Vui lòng nhập Tên sách vào ô phía trên trước khi chọn ảnh bìa.")
            return
        fp = filedialog.askopenfilename(
            title="Chọn ảnh bìa sách cần nạp mẫu",
            filetypes=[("Ảnh bìa", "*.jpg *.jpeg *.png *.webp *.bmp")],
        )
        if not fp:
            return
        try:
            raw = np.fromfile(fp, dtype=np.uint8)
            im = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        except (OSError, ValueError, cv2.error):
            im = None
        if im is None or getattr(im, "size", 0) == 0:
            messagebox.showerror("Nạp mẫu bìa", "Không đọc được tệp ảnh đã chọn.")
            return
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        res = self.seed_cover_sample(im, txt, code, mode_key=getattr(self, "active_mode", "mode1"))
        if res.get("ok"):
            self.manual_entry.delete(0, "end")
            self.log_ai(f"[Seed Cover] Đã nạp mẫu bìa từ tệp '{txt}' -> {code} (ORB={'OK' if res.get('visual_added') else 'nhỏ'})")
            messagebox.showinfo("Nạp mẫu bìa", f"Đã nạp thành công mẫu bìa:\n{txt} -> {code}")
        else:
            messagebox.showerror("Nạp mẫu bìa", res.get("error", "Không nạp được mẫu bìa"))

    def _seed_cover_from_camera(self):
        txt = self.manual_entry.get().strip() if hasattr(self, "manual_entry") else ""
        if not txt:
            messagebox.showwarning("Chụp bìa từ Camera", "Vui lòng nhập Tên sách vào ô phía trên trước khi chụp mẫu.")
            return
        frame, _ = self._get_frame()
        if frame is None or getattr(frame, "size", 0) == 0:
            messagebox.showwarning("Chụp bìa từ Camera", "Camera chưa sẵn sàng hoặc chưa có khung hình.")
            return
        sz = getattr(self, "scan_zone", "full")
        zf = float(getattr(self, "scan_zone_frac", 0.52))
        tight = core.VisualCoverBank.extract_tight_book_crop(frame, scan_zone=sz, zone_frac=zf)
        if tight is None:
            zx, zy, zw, zh = core.get_scan_zone_rect(frame, sz, zf)
            tight = frame[zy:zy + zh, zx:zx + zw] if sz in ("bottom", "top", "left", "right") else frame
        code = self._parse_manual_bin_code(self.manual_bin_menu.get())
        res = self.seed_cover_sample(tight, txt, code, mode_key=getattr(self, "active_mode", "mode1"))
        if res.get("ok"):
            self.manual_entry.delete(0, "end")
            self.log_ai(f"[Seed Cover] Đã chụp & nạp mẫu bìa '{txt}' -> {code} (ORB={'OK' if res.get('visual_added') else 'nhỏ'})")
            messagebox.showinfo("Nạp mẫu bìa", f"Đã chụp & nạp mẫu bìa:\n{txt} -> {code}")
        else:
            messagebox.showerror("Chụp bìa từ Camera", res.get("error", "Không nạp được mẫu bìa"))

    def _poll_ui(self):
        if getattr(self, "_closing", False):
            return
        need_log_render = False
        dirty_result = dirty_stats = dirty_inventory = False
        # Drain telemetry in order. Only repaint the final visible snapshot in this batch.
        def paint_latest():
            nonlocal dirty_result
            if dirty_result:
                dirty_result = False
                if self._review_pinned:
                    self._render_refined_recent_list()
                    self._follow_latest.configure(text="Về #" + str(self._latest_result["id"]))
                else:
                    self._display_result(self._latest_result)

        paint_deadline = time.perf_counter() + .012
        try:
            for _ in range(128):
                if getattr(self, "_closing", False):
                    break
                if time.perf_counter() > paint_deadline:
                    break
                kind, payload = self.ui_q.get_nowait()
                if dirty_result and kind in ("call", "badge"):
                    paint_latest()
                if kind == "route_outcome":
                    self._station_outcome(payload)
                elif kind == "station_reset":
                    self._expire_station_routes(payload, reset=True)
                elif kind == "station_motion":
                    motion, stamp, full_status, session = payload
                    if self._station_connected and session == getattr(self, "_serial_connect_seq", 0):
                        with self._operator_lock():
                            was_fault = self._operator_fault
                            if full_status or motion == "FAULT":
                                self._operator_fault = motion == "FAULT"
                            if motion not in ("PAUSED",) and not getattr(self, "_micro_stop_active", False):
                                self._accept_conveyor_status(motion not in ("STOPPED", "FAULT"), stamp, session)
                            fault_changed = self._operator_fault != was_fault
                        if fault_changed:
                            self._refresh_operator_controls()
                        if full_status:
                            self._station_status_at = stamp
                        status = {"PAUSED": "Tạm dừng chụp", "REVERSE": "Đang đảo chiều",
                                  "FORWARD": "Đang chạy tiến", "STOPPED": "Đã dừng",
                                  "FAULT": "Lỗi · đã dừng"}.get(motion, "Chưa rõ chiều chạy")
                        if status != self._station_motion:
                            self._record_station_event(status)
                        self._station_motion = status
                elif kind == "log":
                    tab, line = payload
                    buf = getattr(self, "_log_buf", None)
                    if not isinstance(buf, dict):
                        buf = {"ai": [], "esp": [], "events": []}
                        self._log_buf = buf
                    buf.setdefault(tab, []).append(line)
                    if len(buf[tab]) > 400:
                        del buf[tab][:-400]
                    events = buf.setdefault("events", [])
                    entry = format_friendly_log_entry(tab, line, bins_dict=getattr(self, "current_bins", None))
                    now_m = time.monotonic()
                    entry["mono"] = now_m
                    entry["count"] = 1
                    if (
                        events
                        and entry.get("dedup_key")
                        and events[-1].get("dedup_key") == entry["dedup_key"]
                        and (now_m - float(events[-1].get("mono", 0.0))) <= 10.0
                    ):
                        events[-1]["count"] = int(events[-1].get("count", 1)) + 1
                        events[-1]["ts"] = entry["ts"]
                        events[-1]["mono"] = now_m
                    else:
                        events.append(entry)
                        if len(events) > 500:
                            del events[:-500]
                    need_log_render = True
                elif kind == "esp_pill":
                    txt, col, connected = payload
                    self.pill_esp.configure(text=txt, text_color=col)
                    if hasattr(self, "ref_esp_pill"):
                        if not connected or not getattr(self, "_station_connected", False):
                            self._monitor_queues = [None, None]
                            self._q1 = self._q2 = "—"
                            self.pill_fifo.configure(text="FIFO   1R: —  |  2R: —")
                            self._monitor_running = None
                            with self._operator_lock():
                                self._operator_pending = None
                                self._operator_uncertain = bool(connected)
                                self._operator_fault = False
                            self._station_motion = ""
                            self._station_status_at = 0.0
                            self._record_station_event("Đã nối ESP32" if connected else "Chưa nối ESP32")
                            self.sensor_flash_until = dict.fromkeys(self.sensor_flash_until, 0.0)
                        self._station_connected = connected
                        self._update_station_conveyor(connected, self.conveyor_running)
                    self.btn_connect.configure(text="Ngắt kết nối" if connected else "Kết nối",
                                               fg_color=C_ROSE if connected else C_INDIGO)
                elif kind == "ocr_device":
                    self._ocr_device.configure(text=payload[0], text_color=payload[1])
                elif kind == "ai_pill":
                    self.pill_ai.configure(text=payload[0], text_color=payload[1])
                elif kind == "gemini_detail":
                    if hasattr(self, "gemini_detail_lbl"):
                        self.gemini_detail_lbl.configure(text=payload[0], text_color=payload[1])
                elif kind == "drive_detail":
                    if hasattr(self, "drive_detail_lbl"):
                        self.drive_detail_lbl.configure(text=payload[0], text_color=payload[1])
                elif kind == "models_checked":
                    self._checking_models = False
                    if hasattr(self, "btn_scan_models"):
                        self.btn_scan_models.configure(state="normal", text="Quét")
                    res = payload if isinstance(payload, dict) else {}
                    avail = list(res.get("available") or [])
                    fastest = res.get("fastest") or (avail[0] if avail else "")
                    if res.get("ok") and avail:
                        self.gemini_model_box.configure(values=avail)
                        if self.gemini_model not in avail and fastest:
                            self.gemini_model = fastest
                            self.gemini_model_var.set(fastest)
                            self._save_config()
                        note = f"Tìm thấy {len(avail)} model khả dụng • Nhanh nhất: {fastest}"
                        self.gemini_detail_lbl.configure(text=note, text_color=C_EMERALD)
                        self.log_ai(f"[OK] {note}")
                    else:
                        err = res.get("error") or "Không tìm thấy model khả dụng"
                        self.gemini_detail_lbl.configure(text=f"Lỗi quét: {err[:65]}", text_color=C_ROSE)
                        self.log_ai(f"[LỖI] Quét model thất bại: {err}")
                elif kind == "fifo":
                    if getattr(self, "_station_connected", False):
                        for index, value in enumerate(payload[:2]):
                            if value is not None:
                                self._monitor_queues[index] = value
                    else:
                        continue
                    if payload[0] is not None: self._q1 = payload[0]
                    if payload[1] is not None: self._q2 = payload[1]
                    self.pill_fifo.configure(text=f"FIFO   1R: {self._q1}  |  2R: {self._q2}")
                elif kind == "conv":
                    running = bool(payload)
                    if not self._station_connected or self._monitor_running is running:
                        continue
                    self._monitor_running = running
                    self._update_station_conveyor(True, running)
                    if hasattr(self, "btn_hw_conv_on") and hasattr(self, "btn_hw_conv_off"):
                        self.btn_hw_conv_on.configure(border_width=2 if running else 0, border_color=C_TEXT)
                        self.btn_hw_conv_off.configure(border_width=0 if running else 2, border_color=C_TEXT)
                elif kind == "hw_status":
                    info = self._filter_hardware_report(payload)
                    pol = info.get("pol")
                    if pol in ("HIGH", "LOW") and hasattr(self, "btn_pol_high") and hasattr(self, "btn_pol_low"):
                        self.btn_pol_high.configure(fg_color=C_INDIGO if pol == "HIGH" else C_SURFACE)
                        self.btn_pol_low.configure(fg_color=C_INDIGO if pol == "LOW" else C_SURFACE)
                    if "spd" in info and hasattr(self, "spd_slider") and hasattr(self, "spd_lbl"):
                        spd = max(0, min(255, int(info["spd"])))
                        self.conveyor_speed = spd
                        self.spd_lbl.configure(text=f"{spd} ({int(spd*100/255)}%)")
                        self.spd_slider.set(spd)
                    if "sweep" in info and hasattr(self, "sweep_hold_slider") and hasattr(self, "sweep_hold_lbl"):
                        sw = max(150, min(5000, int(info["sweep"])))
                        self.sweep_hold_ms = sw
                        self.sweep_hold_lbl.configure(text=f"{sw} ms")
                        self.sweep_hold_slider.set(sw)
                    if "rej" in info and hasattr(self, "rej_ms_slider") and hasattr(self, "rej_ms_lbl"):
                        rj = max(800, min(10000, int(info["rej"])))
                        self.reject_rev_ms = rj
                        self.rej_ms_lbl.configure(text=f"{rj} ms")
                        self.rej_ms_slider.set(rj)
                    if "sdly" in info and isinstance(info["sdly"], (list, tuple)) and len(info["sdly"]) >= 2:
                        d1 = max(0, min(2000, int(info["sdly"][0])))
                        d2 = max(0, min(2000, int(info["sdly"][1])))
                        self.sensor1_delay_ms = d1
                        self.sensor2_delay_ms = d2
                        if hasattr(self, "s1_delay_lbl") and hasattr(self, "s1_delay_slider"):
                            self.s1_delay_lbl.configure(text=f"{d1} ms")
                            self.s1_delay_slider.set(d1)
                        if hasattr(self, "s2_delay_lbl") and hasattr(self, "s2_delay_slider"):
                            self.s2_delay_lbl.configure(text=f"{d2} ms")
                            self.s2_delay_slider.set(d2)
                    if "limits" in info and all(hasattr(self, k) for k in ("s1_c", "s1_o", "s2_c", "s2_o")):
                        lvals = info["limits"]
                        for sl, val in zip((self.s1_c, self.s1_o, self.s2_c, self.s2_o), lvals, strict=False):
                            sl.set(val)
                    if "flt" in info and hasattr(self, "debounce_lbl") and hasattr(self, "debounce_slider"):
                        flt = max(5, min(200, int(info["flt"])))
                        self.sensor_debounce_ms = flt
                        self.debounce_lbl.configure(text=f"{flt} ms")
                        self.debounce_slider.set(flt)
                    if "rfid" in info and isinstance(info["rfid"], dict):
                        r_ready = bool(info["rfid"].get("ready"))
                        r_en = bool(info["rfid"].get("enabled"))
                        self.rfid_ready = r_ready
                        self.rfid_enabled = r_en
                        if hasattr(self, "rfid_status_lbl"):
                            last_uid = getattr(self, "last_rfid_uid", "") or "—"
                            if r_ready and r_en:
                                r_txt, r_col = f"RFID MFRC522: Sẵn sàng | UID: {last_uid}", C_EMERALD
                            elif r_ready and not r_en:
                                r_txt, r_col = f"RFID MFRC522: Đang tắt | UID: {last_uid}", C_AMBER
                            else:
                                r_txt, r_col = f"RFID MFRC522: Chưa kết nối | UID: {last_uid}", C_ROSE
                            self.rfid_status_lbl.configure(text=r_txt, text_color=r_col)
                    if "door" in info and isinstance(info["door"], dict) and hasattr(self, "door_status_lbl"):
                        d_open = bool(info["door"].get("open"))
                        self.door_status_lbl.configure(
                            text=f"Cửa trước (GPIO 10): {'Đang mở' if d_open else 'Đang đóng'}",
                            text_color=C_EMERALD if d_open else C_MUTED,
                        )
                elif kind == "door_state":
                    d_open = bool((payload or {}).get("open"))
                    if hasattr(self, "door_status_lbl"):
                        self.door_status_lbl.configure(
                            text=f"Cửa trước (GPIO 10): {'Đang mở' if d_open else 'Đang đóng'}",
                            text_color=C_EMERALD if d_open else C_MUTED,
                        )
                elif kind == "rfid_scan":
                    uid = str((payload or {}).get("uid") or "").strip().upper()
                    if uid:
                        self.last_rfid_uid = uid
                        tag = None
                        try:
                            tag = ldb.get_db().get_rfid_tag(uid)
                        except (sqlite3.Error, OSError, ValueError, RuntimeError):
                            tag = None
                        if isinstance(tag, dict) and tag.get("tag_type") == "borrower":
                            cnt = int(tag.get("active_loan_count") or 0)
                            loan_note = f"Đang mượn {cnt} cuốn" if cnt > 0 else "Chưa mượn cuốn nào"
                            b_txt = f"Học sinh: {tag.get('borrower_name') or uid} ({tag.get('borrower_class') or '—'}) — {loan_note}"
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(text=f"RFID: {b_txt}", text_color=C_EMERALD)
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=b_txt, fg_color=C_EMERALD, text_color=C_INK)
                        elif isinstance(tag, dict):
                            bk_t = tag.get("book_title") or uid
                            sh_loc = tag.get("shelf_location") or "Chưa ghi vị trí kệ"
                            r_msg = f"RFID: {bk_t} → {sh_loc}"
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(text=r_msg, text_color=C_EMERALD)
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=f"Vị trí: {sh_loc}", fg_color=C_EMERALD, text_color=C_INK)
                        else:
                            if hasattr(self, "rfid_status_lbl"):
                                self.rfid_status_lbl.configure(
                                    text=f"Thẻ học sinh mới: {uid} (Chưa đăng ký)",
                                    text_color=C_SKY,
                                )
                            if hasattr(self, "bin_badge"):
                                self.bin_badge.configure(text=f"Thẻ mới: {uid}", fg_color=C_SKY, text_color=C_INK)
                        tap_cb = getattr(self, "_rfid_mgr_on_tap", None)
                        mgr_win = getattr(self, "_rfid_mgr_win", None)
                        if callable(tap_cb) and mgr_win is not None:
                            try:
                                if mgr_win.winfo_exists():
                                    tap_cb(uid, tag)
                            except (tk.TclError, RuntimeError, TypeError, AttributeError):
                                pass
                elif kind == "call":
                    if callable(payload):
                        try:
                            payload()
                        except (
                            tk.TclError, OSError, ValueError, TypeError,
                            KeyError, LookupError, ArithmeticError,
                            AttributeError, RuntimeError, ImportError,
                            sqlite3.Error, cv2.error,
                        ):
                            _LOG.debug("Bỏ qua lỗi UI callback", exc_info=True)
                elif kind == "badge":
                    self.bin_badge.configure(text=payload[0], fg_color=payload[1], text_color=C_TEXT)
                elif kind == "result":
                    if self._latest_result and payload["id"] <= self._latest_result["id"]:
                        continue  # Ignore a replay, including feedback already counted.
                    self._track_station_scan(payload)
                    self._latest_result = payload
                    self._push_refined_recent(payload)
                    self._record_station_event("Quét #" + str(payload["id"]))
                    dirty_result = True
                elif kind == "stats":
                    dirty_stats = True
                elif kind == "refresh_inv":
                    dirty_inventory = True
                elif kind == "refresh_mode6":
                    if hasattr(self, "_update_bin_button_labels"):
                        self._update_bin_button_labels()
                    if hasattr(self, "_refresh_mode6_ui"):
                        self._refresh_mode6_ui()
                elif kind == "sensor_flash":
                    self.sensor_flash_until[payload] = time.monotonic() + 1.0
                elif kind == "cameras_found":
                    cams, auto_open = payload
                    self._scanning_cameras = False
                    if hasattr(self, "btn_refresh_cams"):
                        self.btn_refresh_cams.configure(state="normal", text="Tải lại")
                    self.available_cameras = list(cams or [])
                    if self.available_cameras:
                        labels = [c["label"] for c in self.available_cameras]
                        self.cam_menu.configure(values=labels)
                        saved_idx = cam_utils.parse_camera_source(self.cam_entry.get(), default=0)
                        matched = next((c for c in self.available_cameras if c["index"] == saved_idx), None)
                        chosen = matched or self.available_cameras[0]
                        self.cam_var.set(chosen["label"])
                        self.log_ai(f"[Camera] Tìm thấy {len(labels)} camera khả dụng: {', '.join(labels)}")
                        if auto_open and self.current_cam_idx != chosen["index"] and getattr(self, "_opening_cam_idx", None) != chosen["index"]:
                            self.open_camera()
                    else:
                        self.cam_menu.configure(values=["Không có camera khả dụng"])
                        self.log_ai("[CẢNH BÁO] Không phát hiện thấy camera nào đang khả dụng")
                elif kind == "serial_closed":
                    if self.ser is payload:
                        self.disconnect_serial()
        except queue.Empty:
            pass
        except (
            tk.TclError, OSError, ValueError, TypeError,
            KeyError, LookupError, ArithmeticError,
            AttributeError, RuntimeError, ImportError,
            sqlite3.Error, cv2.error,
        ):
            _LOG.exception("Không cập nhật được sự kiện UI")
        if getattr(self, "_closing", False):
            return
        try:
            paint_latest()
            if dirty_stats:
                self._refresh_stats()
            if dirty_inventory:
                self._refresh_inventory()
            if need_log_render:
                self._render_log_box()

            now = time.monotonic()
            if (now - float(getattr(self, "_last_ext_sync_ts", 0.0) or 0.0)) >= 1.5:
                self._last_ext_sync_ts = now
                self._sync_external_changes()
            for k, pill in self.s_pills.items():
                active = now < self.sensor_flash_until.get(k, 0.0)
                pill.configure(fg_color=C_EMERALD if active else C_SURFACE,
                               text_color=C_INK if active else C_MUTED)

            self._expire_operator_request(now)
            if now >= self._next_station_expiry:
                self._next_station_expiry = now + 1
                if self._station_pending:
                    self._expire_station_routes(now)
            if hasattr(self, "_camera_hint"):
                self._update_station_camera(now)
            if self._active_page == "monitor":
                self.pages["monitor"].refresh(self, now)
            elif self._active_page == "inventory":
                tracker = get_route_tracker(self)
                with tracker.lock:
                    n = len(tracker.inventory_pending)
                inv_version = (self._station_revision, self._total_scans_count)
                if inv_version != getattr(self, "_inv_review_version", None):
                    self._inv_review_version = inv_version
                    failed = len(self._inventory_exceptions())
                    self._inv_review_button.configure(text=f"Cần kiểm tra · {failed}", state="normal" if failed else "disabled")
                if n != getattr(self, "_last_inv_pending", None):
                    self._pending_inv_label.configure(text=f"Chờ ESP32: {n}")
                    self._last_inv_pending = n
        finally:
            if not getattr(self, "_closing", False):
                self._poll_job = self.root.after(45 if self.ui_q.empty() else 5, self._poll_ui)

    def on_close(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        self._conveyor_user_stopped = True
        if getattr(self, "ser", None) is not None:
            _stop_thr = threading.Thread(target=lambda: self._write_serial_cmd_sync("CONV_OFF"), daemon=True)
            _stop_thr.start()
            _stop_thr.join(timeout=0.5)
        self._invalidate_pending_captures()
        for job_attr in ("_poll_job", "_preview_job"):
            jid = getattr(self, job_attr, None)
            if jid is not None:
                try:
                    self.root.after_cancel(jid)
                except tk.TclError:
                    _LOG.debug("Bỏ qua lỗi (%s:5136)", __name__, exc_info=True)
                setattr(self, job_attr, None)
        for jid in list(getattr(self, "_debounce_jobs", {}).values()):
            try:
                self.root.after_cancel(jid)
            except tk.TclError:
                _LOG.debug("Bỏ qua lỗi (%s:5142)", __name__, exc_info=True)
        lock = getattr(self, "_pending_timers_lock", None)
        timers = getattr(self, "_pending_timers", None)
        if lock is not None and timers is not None:
            with lock:
                preload = getattr(self, "_preload_timer", None)
                if preload is not None:
                    preload.cancel()
                for tm in list(timers):
                    try:
                        tm.cancel()
                    except (RuntimeError, AttributeError):
                        _LOG.debug("Bỏ qua lỗi (%s:5151)", __name__, exc_info=True)
                timers.clear()
        stats_win = getattr(self, "_stats_window", None)
        if stats_win is not None:
            try:
                stats_win.close()
            except (OSError, ValueError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi khi đóng cửa sổ thống kê", exc_info=True)
            self._stats_window = None
        self._save_config()
        bc = getattr(self, "book_cache", None)
        if bc is not None and hasattr(bc, "flush"):
            try:
                bc.flush()
            except (OSError, ValueError, RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:5159)", __name__, exc_info=True)
        cp = getattr(self, "_cloud_pool", None)
        if cp is not None:
            try:
                cp.shutdown(wait=False, cancel_futures=True)
            except (RuntimeError, AttributeError):
                _LOG.debug("Bỏ qua lỗi (%s:5165)", __name__, exc_info=True)
        du = getattr(self, "drive_uploader", None)
        if du is not None:
            du.stop()
        for q_name in ("trigger_q", "_serial_tx_q", "_capture_q"):
            q = getattr(self, q_name, None)
            if q is not None:
                try:
                    q.put_nowait(None)
                except (queue.Full, ValueError, RuntimeError, AttributeError):
                    _LOG.debug("Bỏ qua lỗi (%s:5180)", __name__, exc_info=True)
        self.close_camera()
        self.disconnect_serial()
        try:
            from booksort.web import server_app as dashboard_server
            dashboard_server.stop_dashboard_server()
        except (ImportError, OSError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:5187)", __name__, exc_info=True)
        try:
            phone_cam.stop_phone_cam_servers()
        except (OSError, RuntimeError):
            _LOG.debug("Bỏ qua lỗi (%s:5191)", __name__, exc_info=True)
        # Tiếp tục xử lý sự kiện Tk trong lúc đợi lượt quét cuối ghi xong.
        def drain_workers():
            for attr in ("_serial_close_thread", "_cam_release_thread", "_tx_thread",
                         "_capture_thread", "_ai_thread"):
                worker = getattr(self, attr, None)
                if worker is not None:
                    worker.join(timeout=5.0 if attr == "_ai_thread" else 1.5)
            if getattr(self, "_io_thread", None) is not None:
                self._io_q.put(None)
                self._io_thread.join(timeout=2.0)
            from booksort.vision.slims_bg_worker import get_slims_bg_pool
            if hasattr(self, "_slims_jobs"):
                self._slims_jobs.shutdown(wait=False, cancel_futures=True)
            get_slims_bg_pool().shutdown(wait=False)

        self.root.withdraw()
        drain = threading.Thread(target=drain_workers, name="BookSortShutdown")
        drain.start()

        def finish():
            if drain.is_alive():
                self.root.after(50, finish)
                return
            try:
                ldb.close_shared_db()
            finally:
                self.root.destroy()

        finish()



def run_modern_app():
    root = ctk.CTk()
    ModernBookSortApp(root)
    root.mainloop()


if __name__ == "__main__":
    run_modern_app()
