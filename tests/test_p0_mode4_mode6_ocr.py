# -*- coding: utf-8 -*-
"""Kiểm thử hồi quy P0/P1: Mode 4 pending inventory, Mode 6 TTL/reboot, Mode Snapshot khi OCR, và OCR budget_s."""

import copy
import os
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from booksort.ocr import core as core
from booksort.library import db as ldb
from booksort.ui import desktop_app as ui
from booksort.hardware.serial_mixin import ROUTE_PENDING_TTL_S
from booksort.vision.classification_mixin import _effective_class_rules


def _make_minimal_app(mode="mode1", ai_engine="fast"):
    app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
    app.active_mode = mode
    app.ai_engine = ai_engine
    app.roi_mode = "full"
    app.scan_zone = "full"
    app.scan_zone_frac = 0.52
    app.auto_reject_non_book = False
    app.reject_rev_ms = 3000
    app.enable_phash_cache = False
    app.enable_local_llm = False
    app.tracking_active = False
    app.tracked_roi_full = None
    app._preferred_ocr_angle = 0
    app._vision_cache = []
    app._gemini_fail_streak = 0
    app._gemini_cooldown_until = 0.0
    app.gemini_api_key = ""
    app.openrouter_api_key = ""
    app.gemini_model = "gemini-flash-lite-latest"
    app.gemini_timeout = 5.0
    app.google_books_api_key = ""
    app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
    app.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
    app.class_rules = core.normalize_class_quota_rules(core.DEFAULT_CLASS_QUOTA_RULES)
    app.config = {"web_lookup": False, "classification_sync_enabled": True}
    app.book_cache = None
    app.reader = object()
    app.cover_bank = None
    app.cover_cnn = None
    app.drive_uploader = None
    app.store = type("S", (), {"lookup": lambda self, t, mode_key="": None, "add": lambda *a, **k: None})()
    app.ml = type("M", (), {"predict": lambda self, t: None})()
    app.scan_seq = 0
    app.last_scan = None
    app.history = []
    app._history_max = 100
    app._total_scans_count = 0
    app._total_cmd_ms_sum = 0
    app.scans_lock = threading.Lock()
    app.csv_lock = threading.Lock()
    app.ser_lock = threading.Lock()
    app.ser = None
    app.models_ready = threading.Event()
    app.models_ready.set()
    app.ui_q = queue.Queue()
    app.trigger_q = queue.Queue()
    app._pending_timers = set()
    app._pending_timers_lock = threading.Lock()
    app.logs_ai = []
    app.logs_esp = []
    app.log_ai = lambda m: app.logs_ai.append(str(m))
    app.log_esp = lambda m: app.logs_esp.append(str(m))
    app._append_scan_log = lambda scan, crop=None: None
    app._save_config = lambda: None
    app._get_frame_after = lambda fid, to: (None, fid)
    app.send_cmd = Mock(return_value=True)
    return app


class TestP0Mode4Mode6AndOcrBudget(unittest.TestCase):
    def setUp(self):
        self._prev_disable_db = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"

    def tearDown(self):
        if self._prev_disable_db is None:
            os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
        else:
            os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = self._prev_disable_db

    # ---------- 1. [P0] Mode 4 Pending Inventory ----------
    def test_1_mode4_inventory_waits_for_op_done_and_cancels_on_failures(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_minimal_app(mode="mode4")
            app.inventory = core.InventoryManager(os.path.join(td, "inv.json"))
            app.ser = Mock(is_open=True)
            mock_db = Mock()

            with patch.object(ldb, "get_db", return_value=mock_db):
                # 1a. Enqueue thành công nhưng chưa có OP_DONE -> KHÔNG cộng tồn kho
                app._commit_book_scan(
                    "1R", "Toán 10", "Fast-Rule", "Lớp 10", 0.95, 50, "ok",
                    mode4_subj="Toán", mode4_grade="10",
                )
                cmd1 = app.send_cmd.call_args.args[0]
                self.assertTrue(cmd1.startswith("1R@"))
                op1 = cmd1.split("@", 1)[1]
                self.assertEqual(app.inventory.data["Toán"]["10"], 0)
                mock_db.set_inventory.assert_not_called()

                # 1b. OP_DONE:<op1> -> cộng đúng +1 (gọi lần 2 không cộng đúp)
                app._on_esp_line(f"OP_DONE:{op1}")
                app._on_esp_line(f"OP_DONE:{op1}")
                self.assertEqual(app.inventory.data["Toán"]["10"], 1)
                mock_db.set_inventory.assert_called_once_with("Toán", "10", delta=1)

                # 1c. OP_FAIL:<op2> -> hủy sạch, không cộng
                app._commit_book_scan(
                    "2R", "Vật Lí 11", "Fast-Rule", "Lớp 11", 0.95, 50, "ok",
                    mode4_subj="Vật Lí", mode4_grade="11",
                )
                op2 = app.send_cmd.call_args.args[0].split("@", 1)[1]
                app._on_esp_line(f"OP_FAIL:{op2}")
                self.assertEqual(app.inventory.data["Vật Lí"]["11"], 0)
                self.assertFalse(getattr(app, "_inventory_pending", {}))
                self.assertTrue(any("Hủy cộng tồn kho" in m for m in app.logs_esp))

                # 1d. RESET / CLEAR_QUEUE trong _serial_tx_q -> hủy toàn bộ pending
                del app.send_cmd
                app._serial_tx_q = queue.Queue()
                app._capture_session_id = 0
                app._active_ai_session = 0
                app._commit_book_scan(
                    "PASS", "Ngữ Văn 12", "Fast-Rule", "Lớp 12", 0.95, 50, "ok",
                    mode4_subj="Ngữ Văn", mode4_grade="12",
                )
                self.assertEqual(len(app._inventory_pending), 1)
                app.send_cmd("RESET")
                self.assertEqual(app.inventory.data["Ngữ Văn"]["12"], 0)
                self.assertEqual(len(app._inventory_pending), 0)

                # 1e. Lỗi ghi Serial ở _serial_tx_worker -> hủy pending
                app.ser.write.side_effect = OSError("COM port disconnected")
                app._commit_book_scan(
                    "1R", "Hóa Học 10", "Fast-Rule", "Lớp 10", 0.95, 50, "ok",
                    mode4_subj="Hóa Học", mode4_grade="10",
                )
                self.assertEqual(len(app._inventory_pending), 1)
                app._serial_tx_q.put(None)
                app._serial_tx_worker()
                self.assertEqual(app.inventory.data["Hóa Học"]["10"], 0)
                self.assertEqual(len(app._inventory_pending), 0)

                # 1f. cmd_ok == False -> tuyệt đối không cộng tồn kho (kể cả khi ser=None)
                app.ser = None
                app.send_cmd = Mock(return_value=False)
                app._commit_book_scan(
                    "1R", "Sinh Học 10", "Fast-Rule", "Lớp 10", 0.95, 50, "ok",
                    mode4_subj="Sinh Học", mode4_grade="10",
                )
                self.assertEqual(app.inventory.data["Sinh Học"]["10"], 0)

    # ---------- 2. [P1] Mode 6 TTL Expiration & ESP32 Reboot ----------
    def test_2_mode6_quota_pending_ttl_expiry_and_esp_reboot_cleanup(self):
        app = _make_minimal_app(mode="mode6")
        self.assertGreaterEqual(ROUTE_PENDING_TTL_S, 40.0)

        # Đặt TTL ngắn để test hết hạn
        app.route_pending_ttl_s = 0.05
        app._commit_book_scan("1R", "Vật Lí 10", "Fast-Rule", "", 0.95, 50, "ok", mode4_subj="Vật Lí")
        self.assertEqual(len(app._quota_pending), 1)
        self.assertEqual(_effective_class_rules(app)["done"]["10/1"]["Vật Lí"], 1)

        time.sleep(0.08)
        eff_after = _effective_class_rules(app)
        self.assertEqual(eff_after["done"]["10/1"]["Vật Lí"], 0)
        self.assertEqual(len(app._quota_pending), 0)
        self.assertTrue(any("quá hạn TTL" in m for m in app.logs_esp))

        # Test ESP32 reboot banner xóa sạch pending bị mồ côi, nhưng RFID_STATUS:READY thì KHÔNG xóa
        app.route_pending_ttl_s = 45.0
        app._commit_book_scan("1R", "Vật Lí 10", "Fast-Rule", "", 0.95, 50, "ok", mode4_subj="Vật Lí")
        self.assertEqual(len(app._quota_pending), 1)

        app._on_esp_line("RFID_STATUS:READY=1|EN=1")
        self.assertEqual(len(app._quota_pending), 1, "RFID_STATUS:READY không được xóa pending")

        app._on_esp_line("ESP32-S3 BOOK SORTING V2.8.0 READY (SAFETY-LOCK + ESTOP-GPIO13 + HEARTBEAT-5S + CHECKSUM)")
        self.assertEqual(len(app._quota_pending), 0)
        self.assertEqual(_effective_class_rules(app)["done"]["10/1"]["Vật Lí"], 0)

        # Test DONE_1R_TIMEOUT khi mất gói OP_FAIL vẫn tự dọn pending
        app._commit_book_scan("1R", "Vật Lí 10", "Fast-Rule", "", 0.95, 50, "ok", mode4_subj="Vật Lí")
        self.assertEqual(len(app._quota_pending), 1)
        app._on_esp_line("DONE_1R_TIMEOUT")
        self.assertEqual(len(app._quota_pending), 0)

    # ---------- 3. [P1] Mode Snapshot Isolation During OCR ----------
    def test_3_mode_switch_during_ocr_keeps_inflight_book_on_original_mode(self):
        with tempfile.TemporaryDirectory() as td:
            old_scan_file = core.SCAN_LOG_FILE
            old_scans_dir = core.SCANS_DIR
            core.SCAN_LOG_FILE = os.path.join(td, "scan_log.csv")
            core.SCANS_DIR = os.path.join(td, "scans")
            try:
                app = _make_minimal_app(mode="mode1", ai_engine="fast")
                fr = np.full((240, 240, 3), 220, dtype=np.uint8)
                app._get_frame = lambda: (fr, 1)

                recorded_db_scans = []
                mock_db = Mock()
                mock_db.record_scan.side_effect = lambda payload: recorded_db_scans.append(dict(payload)) or {"id": len(recorded_db_scans)}

                # Khôi phục _append_scan_log thật để kiểm tra scan["mode_key"] qua _write_scan_log_sync
                app._append_scan_log = lambda scan, crop=None: ui.ModernBookSortApp._write_scan_log_sync(app, scan, crop, "")

                # Cuốn 1 bắt đầu ở Mode 1 ("Truyện Thúy Kiều" -> Mode 1 REJECT; nếu bị đổi sang Mode 2 sẽ thành PASS!)
                def ocr_and_flip_mode(*args, **kwargs):
                    app.active_mode = "mode2"
                    return {"text": "Truyện Thúy Kiều", "layout_title": "", "conf": 0.92, "crop": fr, "box": None}

                app._ocr_one = ocr_and_flip_mode
                with patch.object(ldb, "get_db", return_value=mock_db):
                    app._process_book()

                self.assertEqual(app.last_scan["bin"], "REJECT", "Cuốn đang OCR ở Mode 1 phải REJECT, không bị nhảy sang PASS của Mode 2")
                self.assertEqual(app.last_scan["mode_key"], "mode1")
                self.assertEqual(recorded_db_scans[-1]["mode_key"], "mode1")
                self.assertEqual(app.send_cmd.call_args.args[0], "REJECT_REV")

                # Cuốn 2 chạy sau khi đã đổi sang Mode 2 -> phải dùng Mode 2 (PASS)
                app._ocr_one = lambda *a, **k: {"text": "Truyện Thúy Kiều", "layout_title": "", "conf": 0.92, "crop": fr, "box": None}
                with patch.object(ldb, "get_db", return_value=mock_db):
                    app._process_book()

                self.assertEqual(app.last_scan["bin"], "PASS")
                self.assertEqual(app.last_scan["mode_key"], "mode2")
                self.assertEqual(recorded_db_scans[-1]["mode_key"], "mode2")
                self.assertEqual(app.send_cmd.call_args.args[0], "PASS")
            finally:
                core.SCAN_LOG_FILE = old_scan_file
                core.SCANS_DIR = old_scans_dir

    # ---------- 4. [P1] OCR Time Budget Guard ----------
    def test_4_ocr_book_crop_and_process_book_respect_budget(self):
        class _SlowReader:
            def __init__(self, delay_s=0.35):
                self.delay_s = delay_s
                self.calls = 0

            def readtext(self, img, detail=1, paragraph=False, **kw):
                self.calls += 1
                time.sleep(self.delay_s)
                return []

        crop = np.full((260, 200, 3), 210, dtype=np.uint8)
        full = np.full((600, 600, 3), 210, dtype=np.uint8)

        # Pass 1 tốn 0.35s với max_sec=0.55s -> còn ~0.20s < max(0.18, 0.35*0.65=0.2275) -> KHÔNG mở pass 2
        r1 = _SlowReader(0.35)
        t0 = time.perf_counter()
        core.ocr_book_crop(r1, crop, mode_key="mode1", full_frame=full, max_sec=0.55)
        dt1 = time.perf_counter() - t0
        self.assertEqual(r1.calls, 1)
        self.assertLess(dt1, 0.55)

        # Với max_sec=0.80s: pass 1 (0.35s) + pass 2 (0.35s) = 0.70s -> còn ~0.10s -> dừng đúng 2 pass, không vượt 0.85s
        r2 = _SlowReader(0.35)
        t1 = time.perf_counter()
        core.ocr_book_crop(r2, crop, mode_key="mode1", full_frame=None, max_sec=0.80)
        dt2 = time.perf_counter() - t1
        self.assertEqual(r2.calls, 2)
        self.assertLess(dt2, 0.85)

        # _process_book tổng ngân sách ocr_book_budget_s=0.40s: c_first tốn 0.36s -> bỏ qua c_multi & rapidocr_fallback_read
        app = _make_minimal_app(mode="mode1", ai_engine="fast")
        app.ocr_book_budget_s = 0.40
        app.cover_cnn = type("DummyCNN", (), {"predict": lambda *a, **k: None})()
        fr = np.full((240, 320, 3), 220, dtype=np.uint8)
        app._get_frame = lambda: (fr, 1)
        ocr_calls = []

        def slow_first_ocr(f, custom_roi=None, fast_single_pass=None, budget_override=None, skip_angles=None):
            ocr_calls.append(fast_single_pass)
            if fast_single_pass:
                time.sleep(0.36)
            return {"text": "", "layout_title": "", "conf": 0.0, "crop": f, "box": None, "angle_used": 0, "angles_tried": [0]}

        app._ocr_one = slow_first_ocr
        with patch.object(core, "rapidocr_fallback_read") as mock_rapid:
            app._process_book()
            mock_rapid.assert_not_called()
        self.assertEqual(ocr_calls, [True], "Khi sắp hết book_deadline phải bỏ qua c_multi và rapidocr")

    # ---------- 5. WARN:FIFO_TIMEOUT_PASS giải phóng pending PASS Mode 4 & Mode 6 ----------
    def test_5_warn_fifo_timeout_pass_cancels_oldest_pending_mode4_and_mode6(self):
        with tempfile.TemporaryDirectory() as td:
            mock_db = Mock()
            with patch.object(ldb, "get_db", return_value=mock_db):
                # Mode 4
                app4 = _make_minimal_app(mode="mode4")
                app4.inventory = core.InventoryManager(os.path.join(td, "inv.json"))
                app4.ser = Mock(is_open=True)
                app4._commit_book_scan(
                    "PASS", "Ngữ Văn 12", "Fast-Rule", "Lớp 12", 0.95, 50, "ok",
                    mode4_subj="Ngữ Văn", mode4_grade="12",
                )
                app4._commit_book_scan(
                    "PASS", "Toán 12", "Fast-Rule", "Lớp 12", 0.95, 50, "ok",
                    mode4_subj="Toán", mode4_grade="12",
                )
                self.assertEqual(len(app4._inventory_pending), 2)
                app4._on_esp_line("WARN:FIFO_TIMEOUT_PASS")
                self.assertEqual(len(app4._inventory_pending), 1)
                self.assertEqual(app4.inventory.data["Ngữ Văn"]["12"], 0)
                self.assertTrue(any("WARN:FIFO_TIMEOUT_PASS" in m for m in app4.logs_esp))

                # Mode 6
                app6 = _make_minimal_app(mode="mode6")
                app6._commit_book_scan("PASS", "Toán 10", "Fast-Rule", "", 0.95, 50, "ok", mode4_subj="Toán")
                self.assertEqual(len(app6._quota_pending), 1)
                self.assertEqual(_effective_class_rules(app6)["done"]["10/3"]["Toán"], 1)
                app6._on_esp_line("WARN:FIFO_TIMEOUT_PASS")
                self.assertEqual(len(app6._quota_pending), 0)
                self.assertEqual(_effective_class_rules(app6)["done"]["10/3"]["Toán"], 0)

    # ---------- 6. RouteTracker TTL động > fifoTimeout1 + fifoTimeout2 (80s mặc định) ----------
    def test_6_route_tracker_dynamic_ttl_does_not_expire_at_45s(self):
        from booksort.hardware.route_tracker import DEFAULT_ROUTE_PENDING_TTL_S, RouteTracker, compute_ttl_s

        self.assertEqual(DEFAULT_ROUTE_PENDING_TTL_S, 80.0)
        self.assertGreater(DEFAULT_ROUTE_PENDING_TTL_S, 65.0)
        self.assertEqual(compute_ttl_s(30000, 35000, margin_s=15.0), 80.0)
        self.assertEqual(ROUTE_PENDING_TTL_S, 80.0)

        now = [100.0]
        tracker = RouteTracker(ttl_s=compute_ttl_s(30000, 35000, margin_s=15.0), clock=lambda: now[0])
        op_q = tracker.reserve_quota("10/1", "Vật Lí", "1R", now=now[0])
        op_inv = tracker.reserve_inventory("Toán", "10", "PASS", now=now[0])

        # Ở 45s và 70s (> 45s cũ) tuyệt đối không bị hủy sớm
        now[0] = 145.0
        exp_q, exp_inv = tracker.prune_expired(now=now[0])
        self.assertEqual((exp_q, exp_inv), ([], []))
        self.assertEqual(tracker.active_quota_counts(now=now[0]), {"10/1": {"Vật Lí": 1}})

        now[0] = 170.0
        exp_q, exp_inv = tracker.prune_expired(now=now[0])
        self.assertEqual((exp_q, exp_inv), ([], []))
        self.assertIn(op_q, tracker.quota_pending)
        self.assertIn(op_inv, tracker.inventory_pending)

        # Chỉ hủy khi vượt 80s
        now[0] = 180.1
        exp_q, exp_inv = tracker.prune_expired(now=now[0])
        self.assertEqual(len(exp_q), 1)
        self.assertEqual(len(exp_inv), 1)
        self.assertEqual(tracker.active_quota_counts(now=now[0]), {})

    # ---------- 7. label_last dùng last_scan['mode_key'] dù active_mode đã đổi ----------
    def test_7_label_last_uses_last_scan_mode_key_after_mode_switch(self):
        app = _make_minimal_app(mode="mode2")
        app.stats = {"ok": 0, "fix": 0}
        app.stats_lock = threading.Lock()
        app._retrain_ml = lambda: None
        app._refresh_stats = lambda: None
        app.last_scan = {"id": 1, "text": "Toán 10", "bin": "1R", "mode_key": "mode1"}

        store_calls = []
        app.store = type("S", (), {"add": lambda self, t, b, src="user", mode_key="": store_calls.append((t, b, src, mode_key))})()
        mock_db = Mock()

        with patch.object(ldb, "get_db", return_value=mock_db):
            app.label_last("1R")

        self.assertEqual(store_calls, [("Toán 10", "1R", "user", "mode1")])
        mock_db.upsert_learned.assert_called_once_with("Toán 10", "1R", source="user", mode_key="mode1")

    # ---------- 8. Stress đa luồng: _finish_route + InventoryManager._load + UI class_rules ----------
    def test_8_concurrent_finish_route_inventory_load_and_class_rules_stress(self):
        from contextlib import nullcontext
        from booksort.hardware.route_tracker import get_route_tracker

        with tempfile.TemporaryDirectory() as td:
            inv_path = os.path.join(td, "inv.json")
            app = _make_minimal_app(mode="mode6")
            app.inventory = core.InventoryManager(inv_path)
            app.ser = Mock(is_open=True)
            tracker = get_route_tracker(app)
            mock_db = Mock()
            errors = []

            # Pre-seed quota target lớn để không bị hết trong vòng lặp
            cr = copy.deepcopy(app.class_rules)
            cr["classes"]["10/1"]["bin1_target"] = 500
            app.class_rules = cr

            def serial_worker():
                try:
                    for i in range(60):
                        op_q = tracker.reserve_quota("10/1", "Vật Lí", "1R")
                        op_i = tracker.reserve_inventory("Toán", "10", "1R")
                        app._finish_route(op_q, True)
                        app._finish_route(op_i, True)
                except Exception as exc:
                    errors.append(("serial", exc))

            def inv_reader_worker():
                try:
                    for _ in range(80):
                        app.inventory._load()
                        snap = app.inventory.snapshot()
                        _ = sum(sum(c.values()) for c in snap.values())
                except Exception as exc:
                    errors.append(("inv", exc))

            def ui_class_rules_worker():
                try:
                    for i in range(80):
                        with getattr(app, "_quota_lock", nullcontext()):
                            cur = core.normalize_class_quota_rules(getattr(app, "class_rules", None))
                            cur["strict_grade"] = bool(i % 2 == 0)
                            app.class_rules = copy.deepcopy(cur)
                except Exception as exc:
                    errors.append(("ui", exc))

            with patch.object(ldb, "get_db", return_value=mock_db):
                threads = [
                    threading.Thread(target=serial_worker),
                    threading.Thread(target=inv_reader_worker),
                    threading.Thread(target=ui_class_rules_worker),
                ]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=10.0)
                    self.assertFalse(th.is_alive())

            self.assertEqual(errors, [])
            self.assertEqual(app.class_rules["done"]["10/1"]["Vật Lí"], 60)

    # ---------- 9. book_deadline áp dụng cả khi Gemini fallback & truyền max_sec cho RapidOCR ----------
    def test_9_book_deadline_applies_on_gemini_fallback_and_passes_max_sec_to_rapidocr(self):
        fr = np.full((240, 320, 3), 220, dtype=np.uint8)

        # 9a. Gemini timeout ngốn hết book_deadline -> fallback không chạy thêm OCR 2.6s
        app_to = _make_minimal_app(mode="mode1", ai_engine="gemini")
        app_to.gemini_api_key = "fake-key"
        app_to.ocr_book_budget_s = 0.30
        app_to._get_frame = lambda: (fr, 1)

        def slow_cloud_fail(*args, **kwargs):
            time.sleep(0.32)
            return {"ok": False, "status": 504, "error": "timeout", "via": "Cloud Error"}

        app_to._classify_cloud_vision = slow_cloud_fail
        ocr_mock = Mock()
        app_to._ocr_one = ocr_mock
        with patch.object(core, "rapidocr_fallback_read") as mock_rapid:
            app_to._process_book()
            ocr_mock.assert_not_called()
            mock_rapid.assert_not_called()

        # 9b. Gemini lỗi nhanh -> truyền phần max_sec còn lại của book_deadline cho rapidocr_fallback_read
        app_fb = _make_minimal_app(mode="mode1", ai_engine="gemini")
        app_fb.gemini_api_key = "fake-key"
        app_fb.ocr_book_budget_s = 0.70
        app_fb.cover_cnn = None
        app_fb._get_frame = lambda: (fr, 1)
        app_fb._classify_cloud_vision = lambda *a, **k: {"ok": False, "status": 503, "error": "unavailable", "via": "Cloud Error"}
        app_fb._ocr_one = lambda f, **k: {
            "text": "", "layout_title": "", "conf": 0.0, "crop": f, "box": None, "angle_used": 0, "angles_tried": [0],
        }
        seen_max_sec = []

        def fake_rapid(*args, **kwargs):
            seen_max_sec.append(kwargs.get("max_sec"))
            return None

        with patch.object(core, "rapidocr_fallback_read", side_effect=fake_rapid):
            app_fb._process_book()

        self.assertEqual(len(seen_max_sec), 1)
        self.assertIsNotNone(seen_max_sec[0])
        self.assertGreater(seen_max_sec[0], 0.0)
        self.assertLessEqual(seen_max_sec[0], 0.70)

        # 9c. rapidocr_fallback_read tự ngắt ngay khi max_sec quá nhỏ
        self.assertIsNone(core.rapidocr_fallback_read(fr, mode_key="mode1", max_sec=0.01))


if __name__ == "__main__":
    unittest.main()
