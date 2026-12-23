# -*- coding: utf-8 -*-
"""Headless widget-stub unit tests for desktop UI panels, controllers, and statistics window.

Runs 100% headless without requiring a display server or Tk mainloop.
"""

from __future__ import annotations

import os
import queue
import tempfile
import threading
import time
import tkinter as tk
import types
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from booksort.ocr import core as core
from booksort.ui import desktop_app, statistics_window
from booksort.ui.controllers import (
    cloud_settings_ctrl,
    log_ctrl,
    mode_rules_ctrl,
    slims_ctrl,
    station_view_ctrl,
)
from booksort.ui.panels import ai_panel, hardware_panel, operate_panel
from booksort.vision import gemini_vision as gv


class _FakeVar:
    def __init__(self, value=""):
        self._val = value

    def get(self):
        return self._val

    def set(self, value):
        self._val = value


class _FakeWidget:
    """Universal lightweight headless Tk/CTk widget stub."""

    def __init__(self, master=None, *args, **kwargs):
        self.master = master
        self._children = []
        self._config = dict(kwargs)
        self._value = kwargs.get("value", "")
        if "variable" in kwargs and isinstance(kwargs["variable"], _FakeVar):
            self._var = kwargs["variable"]
        elif "textvariable" in kwargs and isinstance(kwargs["textvariable"], _FakeVar):
            self._var = kwargs["textvariable"]
        else:
            self._var = None
        if "values" in kwargs and kwargs["values"] and not self._value:
            self._value = kwargs["values"][0]
        self._text = kwargs.get("text", "")
        self._buf = ""
        self._managed = ""
        self._exists = True
        self._selected = False
        self._tags = {}
        self._items = {}
        self._selection = ()
        self._canvas_ops = []
        self._bindings = {}
        self._tabs = {}
        self._parent_canvas = types.SimpleNamespace(yview_moveto=lambda *_a: None)
        self._textbox = self
        self._entry = self
        if master is not None and hasattr(master, "_children"):
            master._children.append(self)

    def pack(self, *args, **kwargs):
        self._managed = "pack"
        return self

    def pack_forget(self):
        self._managed = ""

    def pack_propagate(self, *_a):
        pass

    def grid(self, *args, **kwargs):
        self._managed = "grid"
        return self

    def grid_remove(self):
        self._managed = ""

    def grid_forget(self):
        self._managed = ""

    def grid_propagate(self, *_a):
        pass

    def grid_configure(self, *args, **kwargs):
        pass

    def grid_columnconfigure(self, *args, **kwargs):
        pass

    def grid_rowconfigure(self, *args, **kwargs):
        pass

    def place(self, *args, **kwargs):
        self._managed = "place"
        return self

    def place_forget(self):
        self._managed = ""

    def configure(self, **kwargs):
        self._config.update(kwargs)
        if "text" in kwargs:
            self._text = kwargs["text"]

    config = configure

    def cget(self, key):
        return self._config.get(key)

    def get(self, *args):
        if self._var is not None:
            return self._var.get()
        if args:
            return self._buf
        if self._buf:
            return self._buf
        if self._selected:
            return 1
        return self._value

    def set(self, val):
        self._value = val
        if self._var is not None:
            self._var.set(val)

    def insert(self, index, text="", *args, **kwargs):
        if "values" in kwargs or (isinstance(text, str) and text == "end" and args):
            iid = kwargs.get("iid") or f"item{len(self._items)}"
            if iid in self._items and "iid" in kwargs:
                raise tk.TclError("duplicate iid")
            self._items[iid] = kwargs.get("values", args)
            return iid
        self._buf += str(text)
        return None

    def delete(self, *args):
        if len(args) == 1 and args[0] in self._items:
            self._items.pop(args[0], None)
        else:
            self._buf = ""

    def select(self):
        self._selected = True
        self._value = 1

    def deselect(self):
        self._selected = False
        self._value = 0

    def winfo_children(self):
        return list(self._children)

    def winfo_width(self):
        return int(self._config.get("width") or 420)

    def winfo_height(self):
        return int(self._config.get("height") or 220)

    def winfo_screenwidth(self):
        return 1920

    def winfo_screenheight(self):
        return 1080

    def winfo_manager(self):
        return self._managed

    def winfo_exists(self):
        return self._exists

    def destroy(self):
        self._exists = False
        self._children.clear()

    def bind(self, event, cb, add=None):
        self._bindings[event] = cb

    def tkraise(self):
        pass

    def lift(self):
        pass

    def focus_force(self):
        pass

    def focus_set(self):
        pass

    def transient(self, *_a):
        pass

    def focus_get(self):
        return None

    def tag_config(self, tag, **kw):
        self._tags[tag] = kw

    def yview(self, *_a):
        return (0.0, 1.0)

    def xview(self, *_a):
        return (0.0, 1.0)

    def see(self, *_a):
        pass

    def heading(self, *_a, **_kw):
        pass

    def column(self, *_a, **_kw):
        pass

    def get_children(self):
        return list(self._items.keys())

    def selection(self):
        return self._selection

    def selection_set(self, iid):
        self._selection = (iid,)

    def exists(self, iid):
        return iid in self._items

    def add(self, name):
        tab = _FakeWidget(self)
        self._tabs[name] = tab
        return tab

    def tab(self, name):
        return self._tabs.setdefault(name, _FakeWidget(self))

    def create_line(self, *args, **kwargs):
        self._canvas_ops.append(("line", args, kwargs))

    def create_polygon(self, *args, **kwargs):
        self._canvas_ops.append(("polygon", args, kwargs))

    def create_oval(self, *args, **kwargs):
        self._canvas_ops.append(("oval", args, kwargs))

    def create_rectangle(self, *args, **kwargs):
        self._canvas_ops.append(("rectangle", args, kwargs))

    def create_text(self, *args, **kwargs):
        self._canvas_ops.append(("text", args, kwargs))

    def clipboard_clear(self):
        self._clipboard = ""

    def clipboard_append(self, txt):
        self._clipboard = getattr(self, "_clipboard", "") + txt

    def after(self, delay, fn):
        return f"job_{delay}_{id(fn)}"

    def after_cancel(self, job):
        pass

    def geometry(self, spec=None):
        self._geometry = spec

    def minsize(self, w, h):
        self._minsize = (w, h)

    def title(self, t=None):
        self._title = t

    def withdraw(self):
        self._withdrawn = True

    def protocol(self, name, fn=None):
        self._bindings[name] = fn

    def update(self):
        pass

    def update_idletasks(self):
        pass

    def quit(self):
        pass


class _FakeStyle:
    def __init__(self, *args, **kwargs):
        pass

    def theme_use(self, *_a):
        pass

    def configure(self, *_a, **_kw):
        pass

    def map(self, *_a, **_kw):
        pass


def _make_fake_ctk():
    return types.SimpleNamespace(
        CTkFrame=_FakeWidget,
        CTkScrollableFrame=_FakeWidget,
        CTkLabel=_FakeWidget,
        CTkButton=_FakeWidget,
        CTkEntry=_FakeWidget,
        CTkTextbox=_FakeWidget,
        CTkOptionMenu=_FakeWidget,
        CTkComboBox=_FakeWidget,
        CTkSegmentedButton=_FakeWidget,
        CTkSlider=_FakeWidget,
        CTkSwitch=_FakeWidget,
        CTkCheckBox=_FakeWidget,
        CTkProgressBar=_FakeWidget,
        CTkRadioButton=_FakeWidget,
        CTkTabview=_FakeWidget,
        CTkToplevel=_FakeWidget,
        CTkFont=lambda *a, **kw: ("font", a, kw),
        CTkImage=lambda *a, **kw: ("img", a, kw),
        StringVar=_FakeVar,
        BooleanVar=lambda value=False: _FakeVar(value),
        IntVar=lambda value=0: _FakeVar(value),
        DoubleVar=lambda value=0.0: _FakeVar(value),
    )


def _make_fake_ttk():
    return types.SimpleNamespace(
        Style=_FakeStyle,
        Treeview=_FakeWidget,
        Scrollbar=_FakeWidget,
    )


def _make_headless_app():
    app = desktop_app.ModernBookSortApp.__new__(desktop_app.ModernBookSortApp)
    app.root = _FakeWidget()
    app.pages_container = _FakeWidget()
    app.pages = {}
    app.config = {
        "port": "COM6",
        "cam_idx": 0,
        "servo1_close": 30,
        "servo1_open": 120,
        "servo2_close": 25,
        "servo2_open": 115,
        "sweep_hold_ms": 380,
        "sensor1_delay_ms": 0,
        "sensor2_delay_ms": 0,
    }
    app.active_mode = "mode1"
    app._mode_key_to_label = {k: v["name"] for k, v in core.MODES.items()}
    app._mode_label_to_key = {v["name"]: k for k, v in core.MODES.items()}
    app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
    app.subject_rules = dict(getattr(core, "DEFAULT_SUBJECT_RULES", {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"}))
    app.class_rules = core.normalize_class_quota_rules(None)
    app.ai_engine = "hybrid"
    app.cloud_provider = "gemini"
    app.gemini_api_key = ""
    app.gemini_model = gv.DEFAULT_GEMINI_MODEL
    app.gemini_timeout = 8.0
    app.openrouter_api_key = ""
    app.openrouter_model = gv.DEFAULT_OPENROUTER_MODEL
    app.google_books_api_key = ""
    app.drive_sync_enabled = False
    app.classification_sync_enabled = False
    app.slims_bg_auto_enrich = False
    app.prewarm_cloud_on_startup = False
    app.drive_webhook_url = ""
    app.drive_webhook_token = ""
    app.drive_idle_delay_sec = 10.0
    app.drive_delete_local = True
    app.web_ui_mode = "refined"
    app.app_ui_mode = "refined"
    app.roi_mode = "auto"
    app.scan_zone = "bottom"
    app.scan_zone_frac = 0.52
    app.capture_delay_ms = 180
    app.sensor1_delay_ms = 0
    app.sensor2_delay_ms = 0
    app.conveyor_speed = 68
    app.stop_to_capture = True
    app.stop_settle_ms = 140
    app.sweep_hold_ms = 380
    app.reject_rev_ms = 2600
    app.sensor_debounce_ms = 120
    app.auto_reject_non_book = True
    app.enable_phash_cache = False
    app.smooth_box = None
    app.tracking_active = False
    app.conveyor_running = False
    app._review_pinned = False
    app._active_page = "operate"
    app._closing = False
    app._last_ext_sync_ts = time.monotonic()
    app._next_station_expiry = time.monotonic() + 60
    app._station_pending = {}
    app._station_revision = 0
    app._total_scans_count = 0
    app._total_cmd_ms_sum = 0
    app._latest_result = None
    app._refined_recent_items = []
    app.history = []
    app.scans_lock = threading.Lock()
    app.stats_lock = threading.Lock()
    app._quota_lock = threading.RLock()
    app._pending_timers_lock = threading.Lock()
    app._pending_timers = []
    app.stats = {"ok": 0, "fix": 0}
    app.sensor_flash_until = {}
    app.s_pills = {"tr1": _FakeWidget(), "s1": _FakeWidget(), "s2": _FakeWidget()}
    app.ui_q = queue.Queue()
    app.ser = None
    app._log_buf = {"ai": [], "esp": [], "events": []}
    app._active_log_tab = "Tất cả"
    app._log_detail_mode = False
    app.models_ready = threading.Event()
    app.models_ready.set()
    app.store = Mock()
    app.ml = Mock()
    app._save_config = Mock()
    app.send_cmd = Mock()
    app._retrain_ml = Mock()
    app._make_card = lambda parent, title, row, col, **kw: _FakeWidget(parent)
    app._sync_roi_menu_state = Mock()
    app._update_bin_button_labels = Mock()
    app._refresh_mode_rule_bar = Mock()
    app._refresh_mode5_ui = Mock()
    app._refresh_mode6_ui = Mock()
    app._refresh_ai_pill = Mock()
    app._refresh_stats = Mock()
    app._refresh_inventory = Mock()
    app._update_station_camera = Mock()
    app._expire_operator_request = Mock()
    app._track_station_scan = Mock()
    app._push_refined_recent = Mock()
    app._record_station_event = Mock()
    app._paint_latest = Mock()
    app.close_camera = Mock()
    app.disconnect_serial = Mock()
    return app


class TestStatisticsWindowHeadless(unittest.TestCase):
    def test_pure_formatters_and_translators(self):
        self.assertEqual(statistics_window._vi_status("classified"), "Đã phân loại")
        self.assertEqual(statistics_window._vi_status("ERROR"), "Lỗi")
        self.assertEqual(statistics_window._vi_status(""), "—")
        self.assertEqual(statistics_window._vi_status("custom_st"), "custom_st")

        self.assertEqual(statistics_window._vi_source("cloud"), "Đám mây")
        self.assertEqual(statistics_window._vi_source("local"), "Nội bộ")
        self.assertEqual(statistics_window._vi_source(None), "—")

        self.assertEqual(statistics_window._vi_hardware("sensor_tr1"), "Cảm biến kích hoạt")
        self.assertEqual(statistics_window._vi_hardware("OTHER"), "OTHER")

        self.assertEqual(statistics_window._fmt_duration(None), "—")
        self.assertEqual(statistics_window._fmt_duration(-5), "0 giây")
        self.assertEqual(statistics_window._fmt_duration(45), "45 giây")
        self.assertEqual(statistics_window._fmt_duration(125), "2 phút 5 giây")
        self.assertEqual(statistics_window._fmt_duration(3720), "1 giờ 2 phút")
        self.assertEqual(statistics_window._fmt_duration("bad"), "bad")

        self.assertEqual(statistics_window._format_metric("total", None), "—")
        self.assertEqual(statistics_window._format_metric("error_pct", 2.34), "2.3%")
        self.assertEqual(statistics_window._format_metric("avg_ms", 1234), "1.234 ms")
        self.assertEqual(statistics_window._format_metric("per_min", 18.25), "18.2")
        self.assertEqual(statistics_window._format_metric("running_s", 90), "1 phút 30 giây")
        self.assertEqual(statistics_window._format_metric("total", 10.0), "10")
        self.assertEqual(statistics_window._format_metric("total", 10.5), "10.5")
        self.assertEqual(statistics_window._cell(""), "—")
        self.assertEqual(statistics_window._cell(7), "7")
        self.assertEqual(statistics_window._yn(None), "—")
        self.assertEqual(statistics_window._yn(True), "Có")
        self.assertEqual(statistics_window._yn(0), "Không")
        self.assertIsNotNone(statistics_window._load_stats_module())

    def test_build_ui_render_charts_history_cover_and_close(self):
        fake_ctk = _make_fake_ctk()
        fake_ttk = _make_fake_ttk()
        with patch.object(statistics_window, "ctk", fake_ctk), \
                patch.object(statistics_window, "ttk", fake_ttk), \
                patch.object(statistics_window.tk, "Canvas", _FakeWidget), \
                patch.object(statistics_window.tk, "StringVar", _FakeVar), \
                patch.object(statistics_window.tk, "BooleanVar", _FakeVar), \
                patch.object(statistics_window, "messagebox") as mock_mb:
            win = statistics_window.StatisticsWindow.__new__(statistics_window.StatisticsWindow)
            win._config = {}
            win._children = []
            win.demo = False
            win._db_getter = None
            win._on_close = Mock()
            win._closed = False
            win._seq = 1
            win._result_q = queue.Queue()
            win._data = None
            win._filters = {"period": "day", "start": "", "end": "", "q": "", "bin_filter": ""}
            win._page = 1
            win._per_page = 30
            win._auto_refresh = True
            win._auto_job = "j_auto"
            win._poll_job = "j_poll"
            win._rows_by_iid = {}
            win._cover_image = None
            win._metric_labels = {}
            win._hw_labels = {}
            win._dist_canvases = {}
            win._dist_data = {k: {} for k, _ in statistics_window._DIST_SPECS}
            win._timeline = {}
            win._export_btns = []
            win.winfo_screenwidth = lambda: 1920
            win.winfo_screenheight = lambda: 1080
            win._get_window_scaling = lambda: 1.5
            win.geometry = Mock()
            win.minsize = Mock()
            win.lift = Mock()
            win.focus_force = Mock()
            win.after = Mock(return_value="job1")
            win.after_cancel = Mock()
            win.destroy = Mock()

            with tempfile.TemporaryDirectory() as td:
                win.scans_dir = os.path.realpath(td)
                img_p = os.path.join(td, "cover1.jpg")
                Image.new("RGB", (120, 160), (20, 40, 80)).save(img_p, "JPEG")
                bad_p = os.path.join(td, "corrupt.jpg")
                with open(bad_p, "wb") as fh:
                    fh.write(b"not-a-jpeg")

                win._apply_window_size()
                win.geometry.assert_called_once()
                win._bring_to_front()
                win._build_ui()

                # Collect filters & period key
                self.assertEqual(win._current_period_key(), "day")
                filt = win._collect_filters()
                self.assertEqual(filt["bin_filter"], "")

                # Render full dataset (metrics + timeline + dist + hw + rows + duplicate iid)
                sample_data = {
                    "total": 12, "classified": 10, "pending": 1, "errors": 1,
                    "unknown": 0, "verified": 5, "wrong": 1, "wrong_pct": 20.0,
                    "error_pct": 8.3, "recognized": 11, "recognition_pct": 91.7,
                    "avg_ms": 180, "p95_ms": 420, "ocr_avg_ms": 150, "ocr_p95_ms": 350,
                    "per_min": 22.5, "running_s": 300, "stopped_s": 40,
                    "page": 1, "pages": 2,
                    "timeline": {"10:00": 5, "11:00": 7},
                    "bins": {"1R": 4, "2R": 4, "PASS": 4},
                    "subjects": {"Toán": 6, "Ngữ Văn": 6},
                    "grades": {"10": 4, "11": 4, "12": 4},
                    "sources": {"local": 10, "cloud": 2},
                    "hardware": {"SENSOR_TR1": 12, "SERVO_1": 4},
                    "rows": [
                        {"id": 1, "scanned_at": "10:00", "title": "Toán 10", "bin": "1R",
                         "via": "local", "latency_ms": 120, "status": "classified",
                         "expected_bin": "1R", "verified": 1, "image_path": "cover1.jpg"},
                        {"id": 1, "scanned_at": "10:01", "title": "Dup ID", "bin": "2R",
                         "via": "cloud", "latency_ms": 220, "status": "error",
                         "expected_bin": "1R", "verified": 0, "image_path": "corrupt.jpg"},
                    ],
                }
                win._render(sample_data)
                self.assertEqual(win._metric_labels["total"]._text, "12")
                self.assertEqual(len(win.tree.get_children()), 2)
                self.assertGreater(len(win.timeline_canvas._canvas_ops), 3)

                # Row select -> valid cover + corrupt cover + missing cover
                win.tree.selection_set("1")
                win._on_row_select()
                win._show_cover({"id": 1, "image_path": "cover1.jpg", "title": "Toán 10"})
                self.assertIsNotNone(win._cover_image)
                win._show_cover({"id": 2, "image_path": "corrupt.jpg", "title": "Bad"})
                self.assertIsNone(win._cover_image)
                win._show_cover({"id": 3, "image_path": "../escape.jpg", "title": "Esc"})
                self.assertIsNone(win._cover_image)

                # Poll queue (report ok/stale/err + export ok/err)
                win._result_q.put(("report", 0, ("ok", {})))  # stale seq ignored
                win._result_q.put(("report", 1, ("err", "db busy")))
                win._result_q.put(("export", "csv", ("ok", "/tmp/a.csv")))
                win._result_q.put(("export", "pdf", ("err", "disk full")))
                win._poll()
                mock_mb.showinfo.assert_called_once()
                mock_mb.showerror.assert_called_once()

                # Pagination, demo state, and close
                win.refresh = Mock()
                win._next_page()
                self.assertEqual(win._page, 2)
                win._prev_page()
                self.assertEqual(win._page, 1)
                win._toggle_auto()
                win._apply_demo_state()
                self.assertEqual(win._metric_labels["total"]._text, "—")
                win.close()
                self.assertTrue(win._closed)
                win._on_close.assert_called_once()


class TestPanelsAndControllersHeadless(unittest.TestCase):
    def test_operate_hardware_and_ai_panel_builders_headless(self):
        fake_ctk = _make_fake_ctk()
        fake_ttk = _make_fake_ttk()
        app = _make_headless_app()
        with patch.object(operate_panel, "ctk", fake_ctk), \
                patch.object(hardware_panel, "ctk", fake_ctk), \
                patch.object(hardware_panel, "ttk", fake_ttk), \
                patch.object(ai_panel, "ctk", fake_ctk), \
                patch.object(ai_panel, "ttk", fake_ttk), \
                patch.object(log_ctrl, "ctk", fake_ctk), \
                patch.object(station_view_ctrl, "ctk", fake_ctk), \
                patch.object(desktop_app, "ctk", fake_ctk):
            app._build_page_operate()
            self.assertIn("operate", app.pages)
            self.assertTrue(hasattr(app, "operate_refined_view"))
            self.assertTrue(hasattr(app, "log_cards_frame"))

            app._build_page_hardware()
            self.assertIn("hardware", app.pages)
            self.assertTrue(hasattr(app, "btn_connect"))
            self.assertTrue(hasattr(app, "spd_slider"))

            app._build_page_ai()
            self.assertIn("ai", app.pages)
            self.assertTrue(hasattr(app, "engine_seg"))
            self.assertTrue(hasattr(app, "m6_tree"))

            # Exercise RFID manager popup builder with mocked DB
            fake_db = Mock()
            fake_db.list_rfid_tags.return_value = [
                {"uid": "AA11", "borrower_name": "Nguyen Van A", "borrower_class": "10A1", "borrower_code": "HS01", "active_loan_count": 1}
            ]
            with patch.object(hardware_panel.ldb, "get_db", return_value=fake_db):
                app._open_rfid_manager_popup()
                self.assertTrue(hasattr(app, "_rfid_mgr_win"))

            # Test _open_loans_web_desk fallback cleanly without opening browser
            with patch.object(hardware_panel.webbrowser, "open") as mock_open:
                with patch("booksort.web.server_app.ensure_dashboard_running", side_effect=OSError("offline")):
                    app._open_loans_web_desk()
                mock_open.assert_called_once_with("http://127.0.0.1:8080/#loans")

    def test_log_ctrl_lifecycle_cards_and_technical_mode(self):
        fake_ctk = _make_fake_ctk()
        app = _make_headless_app()
        app.log_box = _FakeWidget()
        app.log_cards_frame = _FakeWidget()
        app.log_count_lbl = _FakeWidget()
        app.btn_log_detail = _FakeWidget()

        with patch.object(log_ctrl, "ctk", fake_ctk):
            app._init_log_tags()
            self.assertIn("b_1r", app.log_box._tags)
            self.assertIn("msg_norm", app.log_box._tags)

            # Empty card render
            app._render_log_box(force_scroll=True)
            self.assertEqual(app.log_count_lbl._text, "(0)")

            # Populate >25 events across categories
            events = []
            for i in range(28):
                events.append({
                    "ts": f"10:00:{i:02d}",
                    "raw": f"[AI] Toán 10 #{i} -> 1R",
                    "title": f"Toán 10 #{i}",
                    "detail": "Fast-Rule 40ms" if i % 2 == 0 else "",
                    "badge": "[1R]",
                    "pill_label": "Ngăn 1",
                    "category": "scan" if i % 3 == 0 else ("hw" if i % 3 == 1 else "warn"),
                    "source": "esp" if i % 3 == 1 else "ai",
                    "count": 2 if i == 0 else 1,
                    "show_in_friendly": True,
                })
            app._log_buf["events"] = events
            app._render_log_box(force_scroll=True)
            self.assertEqual(app.log_count_lbl._text, "(28)")

            # Filter tabs
            app._on_log_tab_changed("Sách")
            self.assertTrue(all(e["category"] == "scan" for e in app._filtered_log_events()))
            app._on_log_tab_changed("Băng tải")
            self.assertTrue(all(e["category"] == "hw" or e["source"] == "esp" for e in app._filtered_log_events()))
            app._on_log_tab_changed("Cảnh báo")
            self.assertTrue(all(e["category"] == "warn" for e in app._filtered_log_events()))
            app._on_log_tab_changed("Tất cả")

            # Copy friendly + toggle technical mode + copy technical + clear
            app._copy_log()
            self.assertIn("Toán 10", app.root._clipboard)
            app._toggle_log_detail()
            self.assertTrue(app._log_detail_mode)
            app._copy_log()
            self.assertIn("[AI] Toán 10", app.root._clipboard)
            app._clear_log()
            self.assertEqual(app._filtered_log_events(), [])

            # log_esp writes and rotates in temp BASE_DIR
            with tempfile.TemporaryDirectory() as td, \
                    patch.object(log_ctrl.core, "BASE_DIR", td), \
                    patch.object(log_ctrl, "_ESP_LOG_MAX_BYTES", 10):
                app.log_esp("STATE:RUN")
                app.log_esp("STATE:STOP")
                self.assertTrue(os.path.isfile(os.path.join(td, "esp_serial.log")))
                self.assertTrue(os.path.isfile(os.path.join(td, "esp_serial.log.1")))

    def test_desktop_app_state_transitions_poll_and_close(self):
        app = _make_headless_app()
        app.page_title_lbl = _FakeWidget()
        app.nav_btns = {"operate": _FakeWidget(), "hardware": _FakeWidget()}
        app.refined_nav_btns = {"operate": _FakeWidget(), "hardware": _FakeWidget()}
        app.pages = {"operate": _FakeWidget(), "hardware": _FakeWidget(), "monitor": Mock()}
        app.sidebar = _FakeWidget()
        app.classic_topbar = _FakeWidget()
        app.refined_header = _FakeWidget()
        app.operate_classic_view = _FakeWidget()
        app.operate_refined_view = _FakeWidget()
        app.inv_tree_wrap = _FakeWidget()
        app.inv_refined_cards = _FakeWidget()
        app.slims_19_box = _FakeWidget()
        app.slims_19_cards = _FakeWidget()
        app.mode_menu = _FakeWidget()
        app.ref_mode_menu = _FakeWidget()
        app.delay_lbl = _FakeWidget()
        app.spd_lbl = _FakeWidget()
        app.settle_lbl = _FakeWidget()
        app.sw_stop_capture = _FakeWidget()
        app.sw_stop_capture.deselect()
        app.s1_c = _FakeWidget(value=25)
        app.s1_o = _FakeWidget(value=120)
        app.s2_c = _FakeWidget(value=20)
        app.s2_o = _FakeWidget(value=110)
        app.manual_entry = _FakeWidget()
        app.manual_entry.insert(0, "Toán 10 Tập 1")
        app.manual_bin_menu = _FakeWidget(value="1R")
        app._parse_manual_bin_code = lambda v: "1R"
        app.bin_badge = _FakeWidget()
        app.pill_ai = _FakeWidget()
        app.pill_esp = _FakeWidget()
        app.pill_cam = _FakeWidget()
        app.door_status_lbl = _FakeWidget()
        app.rfid_status_lbl = _FakeWidget()
        app.btn_refresh_cams = _FakeWidget()
        app.cam_menu = _FakeWidget()
        app.cam_var = _FakeVar("")
        app.cam_entry = _FakeWidget(value="0")
        app.current_cam_idx = -1
        app.open_camera = Mock()

        # Alarm wav synthesis + mute guard
        wav = desktop_app._build_alarm_wav_bytes("stop")
        self.assertTrue(wav.startswith(b"RIFF"))
        with patch.dict(os.environ, {"BOOKSORT_MUTE_ALARM": "1"}):
            self.assertFalse(desktop_app.play_pc_alarm_sound("siren", blocking=True))

        # Page switching, mode switching, ROI/zone, sliders, UI mode
        app._switch_page("hardware")
        self.assertEqual(app._active_page, "hardware")
        self.assertEqual(app.page_title_lbl._text, "Phần cứng")

        app._on_mode_changed(core.MODES["mode2"]["name"])
        self.assertEqual(app.active_mode, "mode2")

        app._on_roi_changed("Trung tâm 84%")
        self.assertEqual(app.roi_mode, "center")
        app._on_scan_zone_changed("Nửa trên (Trên→Dưới)")
        self.assertEqual(app.scan_zone, "top")

        app._debounce_ui("k1", 50, lambda: None)
        filtered = app._filter_hardware_report({"spd": 100, "rej": 2000})
        self.assertEqual(filtered["spd"], 100)

        app._on_delay_slider(250)
        self.assertEqual(app.capture_delay_ms, 250)
        app._on_speed_slider(95)
        self.assertEqual(app.conveyor_speed, 95)
        app._on_stop_capture_toggle()
        self.assertFalse(app.stop_to_capture)
        app._on_settle_slider(220)
        self.assertEqual(app.stop_settle_ms, 220)

        app._on_web_ui_mode_change("Đầy đủ (Số liệu)")
        self.assertEqual(app.app_ui_mode, "classic")
        app._on_web_ui_mode_change("Tinh gọn")
        self.assertEqual(app.app_ui_mode, "refined")

        app._save_servo_limits()
        app._save_sensor_delays()
        with patch.object(desktop_app.ldb, "get_db", side_effect=OSError("no db")):
            app._add_manual_sample()
        app.store.add.assert_called_once()

        # Poll UI across diverse message kinds including faulty callback recovery
        app._render_log_box = Mock()
        app._display_result = Mock()
        while not app.ui_q.empty():
            app.ui_q.get_nowait()
        app.ui_q.put(("door_state", {"open": True}))
        app.ui_q.put(("badge", ("Ngăn 1", "#38BDF8")))
        app.ui_q.put(("call", lambda: (_ for _ in ()).throw(ValueError("boom"))))
        app.ui_q.put(("call", lambda: 1 / 0))
        app.ui_q.put(("call", lambda: [][0]))
        app.ui_q.put(("sensor_flash", "s1"))
        app.ui_q.put(("stats", None))
        app.ui_q.put(("refresh_inv", None))
        app.ui_q.put(("refresh_mode6", None))
        app.ui_q.put(("cameras_found", ([{"index": 0, "label": "Cam 0"}], False)))
        app.ui_q.put(("result", {"id": 10, "bin": "1R", "text": "Toán 10"}))
        app._poll_job = None
        with patch.object(app, "_sync_external_changes", return_value=False):
            app._poll_ui()
        self.assertIsNotNone(app._poll_job)
        self.assertEqual(app._latest_result["id"], 10)
        self.assertIn("Đang mở", app.door_status_lbl._text)

        # on_close cleans up cleanly
        app._invalidate_pending_captures = Mock()
        app.on_close()
        self.assertTrue(app._closing)
        app.close_camera.assert_called_once()
        app.disconnect_serial.assert_called_once()

    def test_desktop_app_build_ui_and_helpers_headless(self):
        fake_ctk = _make_fake_ctk()
        fake_ttk = _make_fake_ttk()
        app = _make_headless_app()
        app._build_page_operate = Mock()
        app._build_page_hardware = Mock()
        app._build_page_ai = Mock()
        app._build_page_inventory = Mock()
        app._build_page_slims = Mock()
        app._apply_app_ui_mode = Mock()
        with patch.object(desktop_app, "ctk", fake_ctk), \
                patch.object(desktop_app, "ttk", fake_ttk), \
                patch.object(hardware_panel, "ctk", fake_ctk), \
                patch.object(desktop_app, "StationMonitor", _FakeWidget):
            app._build_layout()
            self.assertTrue(hasattr(app, "sidebar"))
            self.assertTrue(hasattr(app, "refined_header"))
            self.assertTrue(hasattr(app, "mode_menu"))
            self.assertIn("monitor", app.pages)
            # Exercise _make_card directly
            card = desktop_app.ModernBookSortApp._make_card(app, _FakeWidget(), "Thẻ thử nghiệm", 0, 0)
            self.assertIsInstance(card, _FakeWidget)
            # Exercise _parse_manual_bin_code & _apply_custom_rules / _apply_subject_rules
            self.assertEqual(app._parse_manual_bin_code("1R · Lớp 10"), "1R")
            self.assertEqual(app._parse_manual_bin_code("2R · Lớp 11"), "2R")
            self.assertEqual(app._parse_manual_bin_code("PASS · Lớp 12"), "PASS")
            app._apply_custom_rules(dict(core.DEFAULT_CUSTOM_RULES))
            app._apply_subject_rules(dict(app.subject_rules))


class TestControllersRound3Headless(unittest.TestCase):
    def test_cloud_settings_ctrl_headless(self):
        app = _make_headless_app()
        app.log_ai = Mock()
        app.roi_menu = _FakeWidget()
        app.roi_hint_lbl = _FakeWidget()
        app.gemini_detail_lbl = _FakeWidget()
        app.drive_detail_lbl = _FakeWidget()
        app.or_key_entry = _FakeWidget()
        app.btn_show_orkey = _FakeWidget()
        app.gbooks_key_entry = _FakeWidget()
        app.btn_show_gbkey = _FakeWidget()
        app.drive_token_entry = _FakeWidget()
        app.btn_show_dtoken = _FakeWidget()
        app.api_key_entry = _FakeWidget()
        app.btn_show_gkey = _FakeWidget()
        app._show_api_key = False
        app._show_or_key = False
        app._show_gbooks_key = False
        app._show_drive_token = False
        app._checking_models = False
        app._ensure_ocr_loaded_async = Mock()
        app._effective_openrouter_model = lambda: "google/gemini-2.5-flash-lite"

        self.assertFalse(app._has_cloud_key())
        app.openrouter_api_key = "or-test-123456"
        app.cloud_provider = "openrouter"
        self.assertTrue(app._has_cloud_key())
        self.assertTrue(app._active_cloud_label().startswith("OR: "))
        self.assertLessEqual(len(app._short_cloud_label("OR: provider/very-long-model-name-here")), 22)

        with patch.object(cloud_settings_ctrl.gv, "reset_model_cooldowns"):
            app._sync_roi_menu_state()
            app._refresh_ai_pill()
            app._on_cloud_model_changed("x")
            app._on_cloud_provider_changed("Google Gemini")
            self.assertEqual(app.cloud_provider, "gemini")
            app._on_cloud_provider_changed("OpenRouter")
            self.assertEqual(app.cloud_provider, "openrouter")

            app._on_engine_changed("Hybrid")
            self.assertEqual(app.ai_engine, "hybrid")
            app._on_engine_changed("Cloud Vision")
            self.assertEqual(app.ai_engine, "gemini")
            app._on_engine_changed("Cục Bộ")
            self.assertEqual(app.ai_engine, "fast")

            app._toggle_or_key_visibility()
            app._toggle_gbooks_key_visibility()
            app._toggle_drive_token_visibility()
            app._toggle_api_key_visibility()

            # save_gemini_settings branches
            app.save_gemini_settings()
            self.assertIn("OpenRouter", app.gemini_detail_lbl._text)
            app.cloud_provider = "gemini"
            app.gemini_api_key = "AIzaTest9999"
            app.save_gemini_settings()
            self.assertIn("Gemini", app.gemini_detail_lbl._text)
            app.gemini_api_key = ""
            app.openrouter_api_key = ""
            app.google_books_api_key = "gb-key"
            app.save_gemini_settings()
            self.assertIn("Google Books", app.gemini_detail_lbl._text)
            app.google_books_api_key = ""
            app.save_gemini_settings()
            self.assertIn("Chưa có", app.gemini_detail_lbl._text)

        # save_drive_settings branches
        app.drive_sync_enabled = True
        app.drive_webhook_url = "https://example.invalid/hook"
        app.save_drive_settings()
        self.assertIn("Drive Cache", app.drive_detail_lbl._text)
        app.drive_sync_enabled = False
        app.save_drive_settings()
        self.assertIn("tắt tự đồng bộ", app.drive_detail_lbl._text)
        app.drive_webhook_url = ""
        app.save_drive_settings()
        self.assertIn("Chưa nhập", app.drive_detail_lbl._text)

        with patch.object(cloud_settings_ctrl, "messagebox") as mock_mb, \
                patch.object(cloud_settings_ctrl.os.path, "isfile", return_value=False):
            app._open_drive_script()
            mock_mb.showwarning.assert_called_once()

    def test_mode_rules_ctrl_headless(self):
        app = _make_headless_app()
        app.log_ai = Mock()
        app._switch_page = Mock()
        app._op_btn_row = _FakeWidget()
        app.mode_rule_bar = _FakeWidget()
        app.mode_rule_lbl = _FakeWidget()
        app.btn_mode_rule_act = _FakeWidget()
        app.ref_rule_lbl = _FakeWidget()
        app.m5_quick_bar = _FakeWidget()
        app.m6_quick_bar = _FakeWidget()
        app._m5_ai_card = _FakeWidget()
        app.m5_op_b1 = _FakeWidget(value="Vật Lí")
        app.m5_op_b2 = _FakeWidget(value="Hóa Học")
        app.m5_op_b3 = _FakeWidget(value="Toán")
        app.m5_ai_b1 = _FakeWidget(value="Vật Lí")
        app.m5_ai_b2 = _FakeWidget(value="Hóa Học")
        app.m5_ai_b3 = _FakeWidget(value="Toán")
        app.m6_op_cls = _FakeWidget(value="10/1")
        app.m6_ai_cls = _FakeWidget(value="10/1")
        app.m6_op_summary_lbl = _FakeWidget()
        app.m6_ai_progress_lbl = _FakeWidget()
        app.m6_ai_b1 = _FakeWidget(value="Vật Lí")
        app.m6_ai_b2 = _FakeWidget(value="Hóa Học")
        app.m6_ai_b3 = _FakeWidget(value="Toán")
        app.m6_ai_t1 = _FakeWidget()
        app.m6_ai_t1.insert(0, "3")
        app.m6_ai_t2 = _FakeWidget()
        app.m6_ai_t2.insert(0, "4")
        app.m6_ai_t3 = _FakeWidget()
        app.m6_ai_t3.insert(0, "6")
        app.m6_strict_grade_sw = _FakeWidget()
        app.m6_new_cls_entry = _FakeWidget()
        app.m6_tree = _FakeWidget()
        app.inventory = types.SimpleNamespace(data={"Toán": {"10": 2, "11": 1}})
        app.m3_entries = {
            k: _FakeWidget()
            for k in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc", "extra_prompt")
        }
        app.m3_entries["bin1_name"].insert(0, "SGK")
        app.m3_entries["extra_prompt"].insert(0, "Ưu tiên sách mới")

        # Restore real methods (undo _make_headless_app mocks)
        app._refresh_mode_rule_bar = types.MethodType(mode_rules_ctrl.ModeRulesMixin._refresh_mode_rule_bar, app)
        app._refresh_mode5_ui = types.MethodType(mode_rules_ctrl.ModeRulesMixin._refresh_mode5_ui, app)
        app._refresh_mode6_ui = types.MethodType(mode_rules_ctrl.ModeRulesMixin._refresh_mode6_ui, app)

        app._save_mode3_rules()
        app._apply_mode3_preset({"bin1_name": "A", "bin2_name": "B", "bin3_name": "C"}, "Mẫu")
        app.active_mode = "mode1"
        app._refresh_mode_rule_bar()
        self.assertIn("1R", app.mode_rule_lbl._text)
        app.active_mode = "mode2"
        app._refresh_mode_rule_bar()
        app.active_mode = "mode3"
        app._refresh_mode_rule_bar()
        app._on_mode_rule_action()
        app.active_mode = "mode4"
        app._refresh_mode_rule_bar()
        app._on_mode_rule_action()

        # Mode 5 swap + refresh
        app.active_mode = "mode5"
        app._refresh_mode5_ui()
        app._on_m5_subject_changed("bin1_subject", "Hóa Học")
        app._save_mode5_rules()

        # Mode 6 CRUD + CSV export/import error handling
        app.active_mode = "mode6"
        app._refresh_mode6_ui()
        app._on_m6_class_changed(next(iter(app.class_rules["classes"])))
        app._save_mode6_rules()
        app.m6_new_cls_entry.insert(0, "10/9")
        app._add_m6_class()
        self.assertIn("10/9", app.class_rules["classes"])
        app._reset_m6_active_done()
        app._delete_m6_class()
        self.assertNotIn("10/9", app.class_rules["classes"])

        with tempfile.TemporaryDirectory() as td:
            csv_p = os.path.join(td, "rules.csv")
            with patch.object(mode_rules_ctrl.filedialog, "asksaveasfilename", return_value=csv_p), \
                    patch.object(mode_rules_ctrl, "messagebox") as mock_mb:
                app._export_m6_csv()
                self.assertTrue(os.path.isfile(csv_p))
                mock_mb.showinfo.assert_called_once()
            with patch.object(mode_rules_ctrl.filedialog, "askopenfilename", return_value=csv_p):
                app._import_m6_csv()

    def test_station_view_ctrl_headless(self):
        fake_ctk = _make_fake_ctk()
        app = _make_headless_app()
        app._station_outcomes = {}
        app._station_early = {}
        app._station_reasons = {}
        app._station_events = []
        app._station_reset_at = 0.0
        app._displayed_scan = None
        app._feedback_buttons = [_FakeWidget(), _FakeWidget()]
        app._station_manual_buttons = [_FakeWidget()]
        app._operator_lock = threading.Lock
        app._operator_locked = lambda: False
        app.bin_badge = _FakeWidget()
        app.res_title_lbl = _FakeWidget()
        app.res_note_lbl = _FakeWidget()
        app.ref_title_lbl = _FakeWidget()
        app.ref_note_lbl = _FakeWidget()
        app.ref_bin_banner = _FakeWidget()
        app.res_meta_lbl = _FakeWidget()
        app.conf_bar = _FakeWidget()
        app._scan_details = _FakeWidget()
        app._result_header = _FakeWidget()
        app._result_button = _FakeWidget()
        app._result_ack = _FakeWidget()
        app._feedback_header = _FakeWidget()
        app._cover_preview = _FakeWidget()
        app._cover_preview._label = _FakeWidget()
        app._follow_latest = _FakeWidget()
        app._refined_recent_list = _FakeWidget()
        app.ref_esp_pill = _FakeWidget()
        app.ref_btn_conv = _FakeWidget()
        app.btn_conv_top = _FakeWidget()
        app.btn_scan_top = _FakeWidget()
        app.ref_btn_scan = _FakeWidget()
        app.inv_refined_cards = _FakeWidget()
        app._refresh_operator_controls = Mock()
        app._ui_conv_off = Mock()
        app.toggle_conveyor = Mock()
        app.inventory = types.SimpleNamespace(data={"Toán": {"10": 3, "11": 2, "12": 1, "Khác": 0}})

        app._display_result = types.MethodType(station_view_ctrl.StationViewMixin._display_result, app)
        app._push_refined_recent = types.MethodType(station_view_ctrl.StationViewMixin._push_refined_recent, app)
        app._record_station_event = types.MethodType(station_view_ctrl.StationViewMixin._record_station_event, app)
        app._track_station_scan = types.MethodType(station_view_ctrl.StationViewMixin._track_station_scan, app)

        with patch.object(station_view_ctrl, "ctk", fake_ctk):
            app._update_station_conveyor(True, False)
            app._update_station_conveyor(True, True)
            scans = [
                {"id": 1, "bin": "1R", "bin_name": "Ngăn 1", "text": "Toán 10", "conf": 0.9, "t_cmd": 120, "via": "local", "queued": True, "op_id": "op1", "mode_key": "mode1"},
                {"id": 2, "bin": "REJECT", "is_book_rule": True, "text": "Truyện", "conf": 0.5, "t_cmd": 210, "via": "cloud", "queued": False},
                {"id": 3, "bin": "STOP", "text": "", "conf": 0.2, "t_cmd": 50, "via": "", "queued": False},
                {"id": 4, "bin": "EMPTY", "text": "", "conf": 0.0, "t_cmd": 20, "via": "", "queued": False},
            ]
            app.history = list(scans)
            for s in scans:
                app._push_refined_recent(s)
                app._display_result(s)
                app._track_station_scan(s)
            self.assertIn("Chưa đọc được tên", app._detail_text(scans[2]))
            app._open_result_detail()
            app._review_scan(scans[0])
            app._resume_live_result()
            app._station_outcome(("op1", True, time.monotonic() + 0.1))
            app._station_outcome(("op_early", False, time.monotonic(), "SEND_FAILED"))
            app._expire_station_routes(time.monotonic() + 100, reset=True)
            app._show_inventory_exceptions()
            app._render_refined_inventory_cards(total_all=6)

    def test_slims_ctrl_helpers_and_corrupt_voucher_headless(self):
        fake_ctk = _make_fake_ctk()
        app = _make_headless_app()
        app.log_ai = Mock()
        app._slims_batch_lock = threading.Lock()
        app._slims_inflight = 0
        app._slims_batch_saved = 0
        app._slims_errors = 0
        app._slims_version = 1
        app._slims_busy = False
        app.slims_badge_lbl = _FakeWidget()
        app.slims_queue_lbl = _FakeWidget()
        app._slims_save_status = _FakeWidget()
        app._slims_save_btn = _FakeWidget()
        app.slims_detail_box = _FakeWidget()
        app.slims_cam_label = _FakeWidget()
        app._slims_cam_toggle_btn = _FakeWidget()
        app.slims_edit_vars = {"title": _FakeWidget(), "author": _FakeWidget()}

        with patch.object(slims_ctrl, "ctk", fake_ctk):
            app._lock_slims_form(True)
            self.assertTrue(app._slims_busy)
            app._lock_slims_form(False)
            app._update_slims_queue_label()
            app._slims_error(1, "lỗi test")
            self.assertEqual(app._slims_errors, 1)

            sample_info = {
                "save_uid": "uid1",
                "title": "Toán 12 Tập 1",
                "author": "Hà Huy Khoái",
                "publisher": "NXB Giáo Dục VN",
                "ddc": "510",
                "bbk_code": "22.1",
                "lcc_code": "QA",
                "price_vnd": 24000,
                "price_source": "cover",
                "school_year": "2026-2027",
                "standard_bin_13": {"label": "SGK"},
                "standard_row_19": {"label": "Toán"},
                "book_size_class": {"label": "19x26.5"},
                "slims_record": {"title": "Toán 12 Tập 1", "author": "Hà Huy Khoái"},
                "isbd_card": "Toán 12 / Hà Huy Khoái",
                "marc21_mrk": "=245 00$aToán 12",
                "web_match_info": {"source": "google", "matched_title": "Toán 12", "cover_similarity": 0.92},
                "edition_warning": "Cảnh báo ấn bản",
                "author_source": "ai_cover_match",
            }
            app._render_slims_result(sample_info, "Cam")
            self.assertIn("Toán 12 Tập 1", app.slims_badge_lbl._text)
            app._mark_slims_changed()
            app._slims_state("Bỏ qua", "#000", uid="other_uid")
            app._toggle_slims_camera_preview()
            app._toggle_slims_camera_preview()
            app._open_slims_full_popup()

            # Corrupt PDF voucher upload is caught gracefully (no uncaught exception)
            with tempfile.TemporaryDirectory() as td:
                bad_pdf = os.path.join(td, "bad.pdf")
                with open(bad_pdf, "wb") as fh:
                    fh.write(b"not-a-pdf")
                with patch.object(slims_ctrl.filedialog, "askopenfilename", return_value=bad_pdf), \
                        patch.object(slims_ctrl, "messagebox") as mock_mb:
                    app._slims_upload_voucher()
                    mock_mb.showerror.assert_called_once()


class TestSlimsCtrlAndDesktopAppRound4(unittest.TestCase):
    def test_slims_ctrl_save_refresh_and_exports(self):
        from contextlib import nullcontext
        fake_ctk = _make_fake_ctk()
        app = _make_headless_app()
        app.log_ai = Mock()
        app._slims_batch_lock = threading.Lock()
        app._slims_write_lock = threading.Lock()
        app._slims_inflight = 0
        app._slims_batch_saved = 0
        app._slims_errors = 0
        app._slims_version = 1
        app._slims_busy = False
        app.slims_badge_lbl = _FakeWidget()
        app.slims_queue_lbl = _FakeWidget()
        app._slims_save_status = _FakeWidget()
        app._slims_save_btn = _FakeWidget()
        app.slims_detail_box = _FakeWidget()
        app.slims_year_lbl = _FakeWidget()
        app.slims_19_box = _FakeWidget()
        app.slims_19_cards = _FakeWidget()
        app.slims_src_seg = _FakeWidget(value="Hóa đơn")
        app.slims_edit_vars = {"title": _FakeWidget()}
        app.slims_edit_vars["title"].insert(0, "Toán 12")
        app._last_slims_info = {"title": "Toán 12", "save_uid": "u1"}

        fake_db = Mock()
        fake_db.transaction = lambda immediate=True: nullcontext()
        fake_db.get_book_by_save_op.return_value = None
        app.lib_db = fake_db

        fake_bm = Mock()
        fake_bm.allocate_dkcb_range.return_value = {"dkcb_first": "SH-0001"}
        fake_bm.get_state.return_value = {"items": [], "header": {}, "so_so_dktq": "01/NH26-27", "next_dkcb_seq": 1}

        with patch.object(slims_ctrl, "ctk", fake_ctk), \
                patch("booksort.library.digitization.InvoiceBatchManager", return_value=fake_bm), \
                patch("booksort.library.digitization.save_slims_book_to_db", return_value={"id": 42}), \
                patch("booksort.library.digitization.generate_spine_labels_pdf", return_value=b"%PDF-1.4"), \
                patch.object(slims_ctrl.sx, "build_slims_from_invoice", return_value=([{"title": "Toán 12"}], [{"dkcb": "SH-0001"}])), \
                patch.object(slims_ctrl.sx, "export_slims_xlsx_bytes", return_value=b"XLSX"), \
                patch.object(slims_ctrl.sx, "export_maubmmoi_xlsx_bytes", return_value=b"MAU"), \
                patch.object(slims_ctrl.lstd, "export_marc21_bytes", return_value=b"MRK"), \
                patch.object(slims_ctrl.lstd, "build_yearly_19_row_report", return_value={
                    "by_year": [{"import_year": 2026, "school_year": "2026-2027", "titles_count": 1, "copies_count": 1, "total_amount_vnd": 24000}],
                    "by_19_rows": [{"row_id": "01", "bbk_code": "22.1", "name": "Toán học", "titles_count": 1, "copies_count": 1}],
                    "totals": {"titles_count": 1, "copies_count": 1},
                }), \
                patch.object(slims_ctrl, "messagebox") as mock_mb:
            # _save_slims_info_to_db (new + existing)
            saved = app._save_slims_info_to_db({"title": "Toán 12"})
            self.assertEqual(saved["id"], 42)
            fake_db.get_book_by_save_op.return_value = {"id": 42}
            app._slims_save_last()
            mock_mb.showinfo.assert_called()

            # _refresh_slims_19_rows
            app._refresh_slims_19_rows()
            self.assertIn("Toán học", app.slims_19_box._buf)

            # _write_slims_export_file PermissionError + OSError + exports
            with tempfile.TemporaryDirectory() as td:
                out_p = os.path.join(td, "out.xlsx")
                with patch("builtins.open", side_effect=PermissionError("locked")):
                    app._write_slims_export_file(out_p, b"x", "T", "OK")
                with patch("builtins.open", side_effect=OSError("disk")):
                    app._write_slims_export_file(out_p, b"x", "T", "OK")
                with patch.object(slims_ctrl.filedialog, "asksaveasfilename", return_value=out_p):
                    app._slims_export_xlsx()
                    app._slims_export_maubmmoi_xlsx()
                    app._slims_export_marc21()
                    with patch.object(slims_ctrl.os, "startfile", create=True, side_effect=OSError("no app")):
                        app._slims_export_labels_pdf()
                self.assertTrue(os.path.isfile(out_p))

            # _slims_merge_camera / _slims_scan_camera / _slims_scan_file / _slims_merge_file
            app._fresh_slims_frame = lambda: (None, "no frame")
            app._slims_scan_camera()
            app._slims_merge_camera()
            with patch.object(slims_ctrl.filedialog, "askopenfilenames", return_value=()), \
                    patch.object(slims_ctrl.filedialog, "askopenfilename", return_value=""):
                app._slims_scan_file()
                app._slims_merge_file()

    def test_slims_ctrl_async_worker_inline(self):
        import numpy as np
        app = _make_headless_app()
        app.log_ai = Mock()
        app._slims_batch_lock = threading.Lock()
        app._slims_write_lock = threading.Lock()
        app._slims_inflight = 0
        app._slims_batch_saved = 0
        app._slims_errors = 0
        app._slims_version = 0
        app._slims_busy = False
        app.slims_badge_lbl = _FakeWidget()
        app.slims_queue_lbl = _FakeWidget()
        app._slims_save_status = _FakeWidget()
        app._slims_save_btn = _FakeWidget()
        app.slims_detail_box = _FakeWidget()
        app.slims_batch_auto_switch = _FakeWidget()
        app.slims_batch_auto_switch.select()
        app.slims_edit_vars = {}
        app._slims_jobs = types.SimpleNamespace(submit=lambda fn: fn())

        fake_bm = Mock()
        fake_bm.get_state.return_value = {"items": [], "header": {}, "so_so_dktq": "", "next_dkcb_seq": 1}
        fake_img = np.zeros((32, 32, 3), dtype=np.uint8)

        with patch("booksort.library.digitization.InvoiceBatchManager", return_value=fake_bm), \
                patch("booksort.library.digitization.digitize_book_image", return_value={"title": "Vật Lí 10", "save_uid": "s1"}), \
                patch.object(slims_ctrl.gv, "load_app_config", return_value={}), \
                patch.object(app, "_save_slims_info_to_db", return_value={"id": 7}):
            app._run_slims_scan_async(fake_img, source_label="cam", auto_save=True)
            self.assertEqual(app._slims_inflight, 0)
            self.assertEqual(app._slims_batch_saved, 1)
            # Drain queued UI callbacks
            while not app.ui_q.empty():
                kind, payload = app.ui_q.get_nowait()
                if kind == "call":
                    payload()

            # Non-existent path triggers ValueError handled cleanly inside _worker
            app._run_slims_scan_async("C:/nonexistent_booksort_img.jpg", source_label="missing", auto_save=False)
            self.assertEqual(app._slims_inflight, 0)

    def test_desktop_app_poll_events_and_seed_cover_round4(self):
        import numpy as np
        app = _make_headless_app()
        app.log_ai = Mock()
        app._operator_lock = threading.Lock
        app._display_result = Mock()
        app._render_log_box = Mock()
        app._update_station_conveyor = Mock()
        app.pill_esp = _FakeWidget()
        app.pill_fifo = _FakeWidget()
        app.pill_ai = _FakeWidget()
        app._ocr_device = _FakeWidget()
        app.ref_esp_pill = _FakeWidget()
        app.btn_connect = _FakeWidget()
        app.gemini_detail_lbl = _FakeWidget()
        app.drive_detail_lbl = _FakeWidget()
        app.btn_scan_models = _FakeWidget()
        app.gemini_model_box = _FakeWidget()
        app.gemini_model_var = _FakeVar("gemini-2.5-flash")
        app.btn_hw_conv_on = _FakeWidget()
        app.btn_hw_conv_off = _FakeWidget()
        app.btn_pol_high = _FakeWidget()
        app.btn_pol_low = _FakeWidget()
        app.spd_slider = _FakeWidget()
        app.spd_lbl = _FakeWidget()
        app.sweep_hold_slider = _FakeWidget()
        app.sweep_hold_lbl = _FakeWidget()
        app.rej_ms_slider = _FakeWidget()
        app.rej_ms_lbl = _FakeWidget()
        app.s1_delay_lbl = _FakeWidget()
        app.s1_delay_slider = _FakeWidget()
        app.s2_delay_lbl = _FakeWidget()
        app.s2_delay_slider = _FakeWidget()
        app.s1_c = _FakeWidget()
        app.s1_o = _FakeWidget()
        app.s2_c = _FakeWidget()
        app.s2_o = _FakeWidget()
        app.debounce_lbl = _FakeWidget()
        app.debounce_slider = _FakeWidget()
        app.rfid_status_lbl = _FakeWidget()
        app.door_status_lbl = _FakeWidget()
        app.bin_badge = _FakeWidget()
        app._station_connected = False
        app._monitor_queues = [None, None]
        app._monitor_running = None
        app._q1 = app._q2 = "—"

        # Put rich event stream through _poll_ui
        app.ui_q.put(("esp_pill", ("Đã nối", "#34D399", True)))
        app.ui_q.put(("log", ("ai", "10:00:00  [AI] Toán 10 -> 1R")))
        app.ui_q.put(("log", ("ai", "10:00:01  [AI] Toán 10 -> 1R")))  # dedup branch
        app.ui_q.put(("ocr_device", ("CPU", "#38BDF8")))
        app.ui_q.put(("ai_pill", ("Hybrid", "#34D399")))
        app.ui_q.put(("gemini_detail", ("OK", "#34D399")))
        app.ui_q.put(("drive_detail", ("OK", "#34D399")))
        app.ui_q.put(("models_checked", {"ok": True, "available": ["gemini-flash-lite-latest"], "fastest": "gemini-flash-lite-latest"}))
        app.ui_q.put(("fifo", (1, 2)))
        app.ui_q.put(("conv", True))
        app.ui_q.put(("hw_status", {
            "pol": "LOW", "spd": 120, "sweep": 400, "rej": 2500,
            "sdly": [10, 20], "limits": [25, 125, 20, 85], "flt": 50,
            "rfid": {"ready": True, "enabled": True}, "door": {"open": True},
        }))
        app.ui_q.put(("rfid_scan", {"uid": "AABBCCDD"}))
        app.ui_q.put(("serial_closed", None))
        with patch.object(app, "_sync_external_changes", return_value=False), \
                patch.object(desktop_app.ldb, "get_db", side_effect=OSError("no db")):
            for _ in range(5):
                if app.ui_q.empty():
                    break
                app._poll_ui()
        self.assertTrue(app._station_connected)
        self.assertEqual(app.last_rfid_uid, "AABBCCDD")
        self.assertEqual(app.conveyor_speed, 120)

        # seed_cover_sample + _capture_bg_reference + _save_config
        with tempfile.TemporaryDirectory() as td:
            img = np.full((180, 140, 3), 220, dtype=np.uint8)
            fake_db = Mock()
            app.cover_bank = Mock()
            app.cover_bank.add_cover.return_value = True
            res = app.seed_cover_sample(img, "Toán 10", "1R", mode_key="mode1", db=fake_db, scans_dir=td)
            self.assertTrue(res["ok"])
            self.assertTrue(res["visual_added"])

            # _capture_bg_reference
            app._bg_ref_path = os.path.join(td, "bg.jpg")
            app._get_frame = lambda: (img, 1)
            app.roi_menu = _FakeWidget()
            app._capture_bg_reference()
            self.assertEqual(app.roi_mode, "bg_sub")
            self.assertTrue(os.path.isfile(app._bg_ref_path))

            # _save_config real path with temp config file
            real_save = types.MethodType(desktop_app.ModernBookSortApp._save_config, app)
            app._config_save_ctx = None
            app._read_config_mtime = lambda: 1.0
            with patch.object(desktop_app.core, "CONFIG_FILE", os.path.join(td, "cfg.json")), \
                    patch.object(desktop_app.gv, "save_app_config", return_value={"drive_sync_enabled": False, "drive_webhook_url": "", "drive_webhook_token": "", "drive_idle_delay_sec": 10.0, "drive_delete_local": True}):
                real_save()

        # _update_bin_button_labels across mode1/mode5/mode6
        app._update_bin_button_labels = types.MethodType(desktop_app.ModernBookSortApp._update_bin_button_labels, app)
        app.btn_1r = _FakeWidget()
        app.btn_2r = _FakeWidget()
        app.btn_pass = _FakeWidget()
        for mk in ("mode1", "mode5", "mode6"):
            app.active_mode = mk
            app._update_bin_button_labels()
            self.assertIn("1R", app.btn_1r._text)

        # _sync_external_changes picks up updated config.json
        with tempfile.TemporaryDirectory() as td:
            app._config_mtime = 0.0
            app._read_config_mtime = lambda: 2.0
            app._load_config = lambda: {
                "active_mode": "mode2",
                "ai_engine": "fast",
                "capture_delay_ms": 220,
                "stop_to_capture": False,
                "stop_settle_ms": 180,
                "cloud_provider": "openrouter",
                "conveyor_speed": 110,
                "custom_rules": {"bin1_name": "X", "bin1_desc": "", "bin2_name": "Y", "bin2_desc": "", "bin3_name": "Z", "bin3_desc": "", "extra_prompt": ""},
            }
            app.inventory = None
            app.store = None
            app._sync_external_changes()
            self.assertEqual(app.active_mode, "mode2")
            self.assertEqual(app.capture_delay_ms, 220)

    def test_audit_regressions_row3_clear_cover_and_inflight_clamp(self):
        # 1. SLiMS row=3 grid placement (never hides slims_year_lbl at row=2)
        app = _make_headless_app()
        slims_box = Mock()
        slims_cards = Mock()
        app.slims_19_box = slims_box
        app.slims_19_cards = slims_cards
        app.app_ui_mode = "classic"
        app._apply_app_ui_mode()
        self.assertEqual(slims_box.grid.call_args.kwargs.get("row"), 3)
        app.app_ui_mode = "refined"
        app._apply_app_ui_mode()
        self.assertEqual(slims_cards.grid.call_args.kwargs.get("row"), 3)

        # 2. StatisticsWindow._clear_cover clears underlying Tk _label image
        win = statistics_window.StatisticsWindow.__new__(statistics_window.StatisticsWindow)
        inner = Mock()
        lbl = Mock()
        lbl._label = inner
        win.cover_lbl = lbl
        win._cover_image = object()
        win._clear_cover("Trống")
        self.assertIsNone(win._cover_image)
        lbl.configure.assert_called_once()
        inner.configure.assert_called_once_with(image="")

        # 3. slims_ctrl submit failure clamps _slims_inflight at 0 (never negative)
        app2 = _make_headless_app()
        app2.log_ai = Mock()
        app2._slims_batch_lock = threading.Lock()
        app2._slims_inflight = 0
        app2._slims_batch_saved = 0
        app2._slims_errors = 0
        app2._slims_version = 0
        app2._slims_busy = False
        app2.slims_badge_lbl = _FakeWidget()
        app2.slims_queue_lbl = _FakeWidget()
        app2._slims_save_status = _FakeWidget()
        app2._slims_save_btn = _FakeWidget()
        app2._slims_jobs = Mock()
        app2._slims_jobs.submit.side_effect = RuntimeError("pool shut down")
        # Force inflight back to 0 right before submit error via a custom lock wrapper or direct check
        with patch.object(slims_ctrl, "ctk", _make_fake_ctk()):
            app2._run_slims_scan_async(object(), source_label="err", auto_save=False)
        self.assertGreaterEqual(app2._slims_inflight, 0)


if __name__ == "__main__":
    unittest.main()
