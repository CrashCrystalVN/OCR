# -*- coding: utf-8 -*-
"""Hardening, regression, thread-safety, and coverage tests for hardware/data/core/runtime/benchmarks."""

from __future__ import annotations

import gc
import io
import json
import math
import os
import queue
import socket
import sqlite3
import sys
import threading
import time
import types
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pytest

from booksort.core.circuit_breaker import CloudCircuitBreaker
from booksort.core.config import AppConfig, _safe_float, _safe_int, collect_app_config
from booksort.core import io_utils
from booksort.core import paths as core_paths
from booksort.core.shelf_locator import _load_custom_shelf_map, resolve_shelf_location
from booksort.core.telemetry import build_scan_telemetry, infer_tier_hit, summarize_telemetry
from booksort.data import scan_log_mixin as slm
from booksort.data import station_events as se
from booksort.data import station_exports as sx
from booksort.data import station_stats as ss
from booksort.hardware import camera_mixin as cm
from booksort.hardware import camera_utils as cu
from booksort.hardware import esp32_protocol as ep
from booksort.hardware import route_tracker as rt
from booksort.hardware import serial_mixin as sm
from booksort.runtime import process_manager as pm
from booksort.runtime import undo_restore as ur


# ---------------------------------------------------------------------------
# 1. Core utilities: circuit_breaker, config, io_utils, paths, shelf_locator, telemetry
# ---------------------------------------------------------------------------
class TestCoreHardening:
    def test_circuit_breaker_half_open_failure_and_reset(self):
        t = [10.0]
        cb = CloudCircuitBreaker(failure_threshold=2, cooldown_sec=5.0, clock=lambda: t[0])
        assert cb.remaining_cooldown() == 0.0
        assert cb.record_failure("e1") is False
        assert cb.record_failure("e2") is True
        assert cb.snapshot()["state"] == "OPEN"
        # Extra failure while already OPEN does not re-trigger transition
        assert cb.record_failure("e3") is False

        t[0] = 16.0
        assert cb.allow_request() is True
        assert cb.snapshot()["state"] == "HALF_OPEN"
        # Concurrent second probe blocked
        assert cb.allow_request() is False
        # Probe failure immediately re-opens circuit
        assert cb.record_failure("probe_fail") is True
        assert cb.snapshot()["state"] == "OPEN"
        assert cb.remaining_cooldown() == pytest.approx(5.0)

        cb.reset()
        snap = cb.snapshot()
        assert snap["state"] == "CLOSED"
        assert snap["failures"] == 0
        assert snap["last_reason"] == ""
        assert cb.allow_request() is True

    def test_config_safe_coercion_and_widget_collection(self):
        assert _safe_int("42", 0) == 42
        assert _safe_int("bad", 7) == 7
        assert _safe_float("3.5", 1.0) == 3.5
        assert _safe_float("nan", 2.0) == 2.0
        assert _safe_float(float("inf"), 2.0) == 2.0
        assert _safe_float(float("-inf"), 2.0) == 2.0
        assert _safe_float("bad", 2.0) == 2.0

        class _Var:
            def __init__(self, v):
                self._v = v

            def get(self):
                return self._v

        app = types.SimpleNamespace(
            config={"existing": 1},
            port_var=_Var("COM7"),
            cam_entry=_Var("2: Camo"),
            web_switch=_Var(True),
            api_key_entry=_Var(" gem-k "),
            gemini_model_var=_Var(" gemini-2.5-flash "),
            or_key_entry=_Var(" or-k "),
            or_model_var=_Var(" google/gemini-2.5-flash-lite "),
            gemini_timeout_entry=_Var("120.0"),
            gbooks_key_entry=_Var(" gb-k "),
            drive_sync_switch=_Var(True),
            drive_url_entry=_Var(" https://example.test/hook "),
            drive_token_entry=_Var(" tok "),
            drive_delay_entry=_Var("15"),
            class_rules={"classes": {"10A1": {"Toán": 2}}},
            web_ui_mode="classic",
            app_ui_mode="classic",
        )
        core_stub = types.SimpleNamespace(DEFAULT_SUBJECT_RULES={"bin1_subject": "Toán", "bin2_subject": "Lý"})
        gv_stub = types.SimpleNamespace(DEFAULT_OPENROUTER_MODEL="m-or", DEFAULT_GEMINI_MODEL="m-g")
        dsync_stub = types.SimpleNamespace(clamp_idle_delay=lambda raw, default: float(raw))

        cfg = collect_app_config(app, core_stub, gv_stub, cu, dsync_stub)
        assert cfg["port"] == "COM7"
        assert cfg["cam_idx"] == 2
        assert cfg["web_lookup"] is True
        assert cfg["gemini_api_key"] == "gem-k"
        assert cfg["gemini_model"] == "gemini-2.5-flash"
        assert cfg["openrouter_api_key"] == "or-k"
        assert cfg["gemini_timeout"] == 60.0  # clamped
        assert cfg["google_books_api_key"] == "gb-k"
        assert cfg["drive_sync_enabled"] is True
        assert cfg["drive_idle_delay_sec"] == 15.0
        assert cfg["web_ui_mode"] == "classic"
        assert cfg["app_ui_mode"] == "classic"
        assert cfg["class_rules"] == {"classes": {"10A1": {"Toán": 2}}}

        # Invalid timeout entry falls back safely
        app.gemini_timeout_entry = _Var("not-a-number")
        app.gemini_timeout = 8.0
        cfg2 = collect_app_config(app, core_stub, gv_stub, cu, dsync_stub)
        assert cfg2["gemini_timeout"] == 8.0
        assert isinstance(AppConfig(), AppConfig)

    def test_io_utils_reentrant_lock_weakref_and_atomic_write_errors(self, tmp_path):
        target = tmp_path / "state.json"
        # Re-entrant locking on same thread must succeed without deadlocking
        with io_utils.file_lock(str(target), timeout=1.0), io_utils.file_lock(str(target), timeout=1.0):
            assert io_utils.atomic_write_json(
                str(target),
                {"k": "v"},
                indent=2,
                separators=(",", ": "),
            ) is True
        assert json.loads(target.read_text(encoding="utf-8")) == {"k": "v"}

        # WeakValueDictionary releases unused lock entries after GC
        ephemeral = str(tmp_path / "ephemeral.json")
        with io_utils.file_lock(ephemeral, timeout=1.0):
            assert os.path.abspath(ephemeral) in io_utils._THREAD_LOCKS
        gc.collect()
        assert os.path.abspath(ephemeral) not in io_utils._THREAD_LOCKS

        # Non-serializable payload returns False and cleans tmp file
        assert io_utils.atomic_write_json(str(target), {"bad": object()}) is False
        assert not list(tmp_path.glob("*.tmp"))

        # Retry succeeds after transient PermissionError
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("busy")
            return real_replace(src, dst)

        with patch.object(io_utils.os, "replace", side_effect=flaky_replace), \
                patch.object(io_utils.time, "sleep"):
            assert io_utils.atomic_write_json(str(target), {"ok": 2}, retries=3) is True
        assert calls["n"] == 2
        assert json.loads(target.read_text(encoding="utf-8")) == {"ok": 2}

    def test_paths_resolution_env_and_frozen(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BOOKSORT_DATA_DIR", str(tmp_path))
        assert core_paths.resolve_data_dir() == os.path.abspath(str(tmp_path))
        assert os.path.basename(core_paths.templates_dir()) == "web_templates"

        monkeypatch.delenv("BOOKSORT_DATA_DIR", raising=False)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.json").write_text("{}", encoding="utf-8")
        assert core_paths.resolve_data_dir() == str(tmp_path.resolve())

        fake_exe = tmp_path / "dist" / "app" / "booksort.exe"
        fake_exe.parent.mkdir(parents=True)
        fake_exe.write_text("", encoding="utf-8")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(fake_exe))
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
        assert core_paths.project_root() == str(tmp_path.resolve())
        assert core_paths.resolve_bundle_dir() == str(tmp_path / "meipass")

    def test_shelf_locator_ilearn_fix_custom_map_and_categories(self, tmp_path, monkeypatch):
        # Regression: "i-learn" previously failed to match because _norm turns '-' into ' '
        loc = resolve_shelf_location(title="Tiếng Anh I-Learn Smart World 10", custom_map={})
        assert loc["bbk_group"] == "SGK 10"
        assert loc["shelf"] == "Kệ A3"
        assert loc["floor"] == "Tầng 1"

        # Without "Tiếng Anh" prefix, "I-Learn" alone must now resolve to Tiếng Anh!
        loc_ilearn_only = resolve_shelf_location(title="I-Learn Smart World 11", custom_map={})
        assert loc_ilearn_only["bbk_group"] == "SGK 11"
        assert loc_ilearn_only["shelf"] == "Kệ A3"
        assert loc_ilearn_only["floor"] == "Tầng 2"

        # Custom shelf_map.json loading (valid, invalid JSON, non-dict JSON)
        monkeypatch.setenv("BOOKSORT_DATA_DIR", str(tmp_path))
        assert _load_custom_shelf_map() == {}
        sm_file = tmp_path / "shelf_map.json"
        sm_file.write_text("{bad json", encoding="utf-8")
        assert _load_custom_shelf_map() == {}
        sm_file.write_text("[1, 2, 3]", encoding="utf-8")
        assert _load_custom_shelf_map() == {}
        sm_file.write_text(
            json.dumps({"Toán::10": {"zone": "Khu Z", "shelf": "Kệ Z9", "floor": "Tầng 2", "slot": "Ô 8"}}),
            encoding="utf-8",
        )
        custom_loc = resolve_shelf_location(title="Toán 10")
        assert custom_loc["zone"] == "Khu Z"
        assert custom_loc["shelf"] == "Kệ Z9"

        # Khu B categories
        assert resolve_shelf_location(title="Truyện tranh Doraemon", custom_map={})["bbk_group"] == "Thiếu nhi / Văn học"
        assert resolve_shelf_location(title="Tiểu thuyết Số Đỏ", custom_map={})["bbk_group"] == "Văn học"
        assert resolve_shelf_location(title="Kỹ năng quản lý tài chính", custom_map={})["bbk_group"] == "Kỹ năng / Kinh tế"
        assert resolve_shelf_location(title="Lập trình Python cơ bản", custom_map={})["bbk_group"] == "KHTN / Công nghệ"
        assert resolve_shelf_location(title="Từ điển Oxford IELTS", custom_map={})["bbk_group"] == "Ngoại ngữ / Từ điển"
        assert resolve_shelf_location(title="Triết học chính trị", custom_map={})["bbk_group"] == "Lịch sử / Xã hội"
        assert resolve_shelf_location(title="Ngữ văn chuyên sâu", custom_map={})["bbk_group"] == "Tham khảo Ngữ Văn"
        assert resolve_shelf_location(title="", custom_map={})["bbk_group"] == "Tổng hợp"

    def test_telemetry_tiers_and_summary(self):
        assert infer_tier_hit("") == "UNKNOWN"
        assert infer_tier_hit("Nhớ nhanh pHash") == "T0_PHASH"
        assert infer_tier_hit("OpenRouter Vision") == "T2_CLOUD"
        assert infer_tier_hit("Fast-Rule SGK") == "T1_LOCAL"
        assert infer_tier_hit("Mode 1 mặc định") == "RULE"
        assert infer_tier_hit("something-else") == "UNKNOWN"

        t0 = build_scan_telemetry({"via": "pHash", "latency_ms": 15})
        assert t0 == {"tier_hit": "T0_PHASH", "t0_ms": 15, "t1_ms": 0, "t2_ms": 0}
        t1 = build_scan_telemetry({"via": "EasyOCR", "t_cmd": "120"})
        assert t1 == {"tier_hit": "T1_LOCAL", "t0_ms": 0, "t1_ms": 120, "t2_ms": 0}
        t2 = build_scan_telemetry({"tier_hit": "T2_CLOUD", "latency_ms": 950})
        assert t2 == {"tier_hit": "T2_CLOUD", "t0_ms": 0, "t1_ms": 0, "t2_ms": 950}
        bad = build_scan_telemetry({"via": "rule", "latency_ms": "bad"})
        assert bad["t0_ms"] == 0

        summary = summarize_telemetry([
            {"via": "pHash", "latency_ms": 10},
            {"via": "Fast-Rule", "latency_ms": 40},
            {"via": "Gemini Cloud", "t2_ms": 500},
        ])
        assert summary["total_scans"] == 3
        assert summary["tier_counts"]["T0_PHASH"] == 1
        assert summary["tier_counts"]["T1_LOCAL"] == 1
        assert summary["tier_counts"]["T2_CLOUD"] == 1
        assert summary["p50_latency_ms"] == 40.0
        assert summary["p95_latency_ms"] == 500.0
        assert summary["estimated_books_per_min"] > 0
        assert summarize_telemetry([])["total_scans"] == 0


# ---------------------------------------------------------------------------
# 2. Hardware: esp32_protocol, camera_utils, camera_mixin, route_tracker, serial_mixin
# ---------------------------------------------------------------------------
class TestHardwareHardening:
    def test_esp32_protocol_edge_cases(self):
        assert ep.make_routing_op_cmd("STATUS", "op1") == "STATUS"
        assert ep.make_routing_op_cmd("1R", "op1") == "1R@op1"
        assert ep.split_routing_op_id("1R@op1") == ("1R", "op1")
        assert ep.split_routing_op_id("STATUS@op1") == ("STATUS@op1", "")

        assert ep.parse_esp_status_line("RFID_STATUS:READY=1|EN=0|MODE=AUTO|BADPART") == {
            "ready": True,
            "en": False,
            "mode": "AUTO",
        }
        parsed = ep.parse_esp_status_line(
            "SENSORS:1,0,1|NO_COLON|RFID:BAD|DOOR:OPEN,x,y|DOOR2:SHORT|SDLY:10,bad|SPD:notint"
        )
        assert parsed["rfid"] == "BAD"
        assert parsed["door"] == "OPEN,x,y"
        assert parsed["sdly"] == ["10", "bad"]
        assert parsed["spd"] == "notint"

        assert ep.classify_esp_line_event("SWEEP_2R") == ("sweep", {"bin": "2R"})
        assert ep.classify_esp_line_event("PASS_S1:PASS") == ("pass_s1", {"next": "PASS"})
        assert ep.classify_esp_line_event("DONE_REJECT") == ("done_reject", {})
        assert ep.classify_esp_line_event("REJECT_STOP_HOLD:QUEUE") == ("reject_hold", {"reason": "QUEUE"})
        assert ep.classify_esp_line_event("STATE:ESTOP") == ("state", {"state": "ESTOP"})
        assert ep.classify_esp_line_event("UNKNOWN_CMD: FOO") == ("unknown_cmd", {"cmd": "FOO"})
        assert ep.classify_esp_line_event("RANDOM_LINE") == ("other", {"raw": "RANDOM_LINE"})

        encoded = ep.encode_serial_cmd("CONV_ON")
        assert ep.decode_serial_cmd(encoded) == (True, "CONV_ON")
        assert ep.decode_serial_cmd("NO_STAR") == (False, "NO_STAR")
        assert ep.decode_serial_cmd("CONV_ON*ZZ") == (False, "CONV_ON")
        assert ep.decode_serial_cmd("CONV_ON*00") == (False, "CONV_ON")
        assert ep.decode_serial_cmd("*00") == (False, "")

    def test_camera_utils_parsing_and_phone_cam_connected_priority(self, monkeypatch):
        assert cu.parse_camera_source(None, default=3) == 3
        assert cu.parse_camera_source(True, default=3) == 3
        assert cu.parse_camera_source(5, default=0) == 5
        assert cu.parse_camera_source(150, default=0) == 0
        assert cu.parse_camera_source("   ", default=1) == 1
        assert cu.parse_camera_source("Phone Cam: http://127.0.0.1:8444/video") == "http://127.0.0.1:8444/video"
        assert cu.parse_camera_source("rtsp://192.168.1.5:554/stream") == "rtsp://192.168.1.5:554/stream"
        assert cu.parse_camera_source("5: Camo Studio") == 5
        assert cu.parse_camera_index("bad", default=2) == 2
        assert cu.parse_camera_index(True, default=2) == 2
        assert cu.parse_camera_index(99, default=0) == 99
        assert cu.parse_camera_index(100, default=0) == 0
        assert cu.format_camera_label(0, "") == "0: Camera 0"
        assert cu.format_camera_label(2, "Logitech C920") == "2: Logitech C920"

        # Verify probe_phone_cam_stream includes "connected" flag (bug fix!)
        from booksort.hardware import phone_cam_server as pcs

        fake_relay = types.SimpleNamespace(
            stats=lambda: {"width": 1280, "height": 720, "connected": True}
        )
        monkeypatch.setattr(
            pcs,
            "get_phone_cam_info",
            lambda: {"relay": fake_relay, "stream_url": "http://127.0.0.1:8444/video"},
        )
        probed = cu.probe_phone_cam_stream()
        assert probed is not None
        assert probed["connected"] is True
        assert probed["width"] == 1280

        # HTTP fallback also sets "connected"
        monkeypatch.setattr(pcs, "get_phone_cam_info", lambda: None)
        payload = json.dumps({
            "service": "booksort-phone-cam", "width": 640, "height": 480, "connected": True
        }).encode("utf-8")

        class _FakeResp:
            status = 200

            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch.object(cu.urllib.request, "urlopen", return_value=_FakeResp()):
            http_probed = cu.probe_phone_cam_stream()
        assert http_probed is not None
        assert http_probed["connected"] is True

        # Verify connected Phone Cam is prioritized to index 0 by detect_available_cameras
        class _Cap0:
            def isOpened(self):
                return True

            def read(self):
                return True, np.zeros((100, 120, 3), dtype=np.uint8)

            def release(self):
                pass

        with patch.object(cu, "list_directshow_devices", return_value=[(0, "USB Cam")]), \
                patch.object(cu.cv2, "VideoCapture", return_value=_Cap0()), \
                patch.object(cu, "probe_phone_cam_stream", return_value=http_probed):
            prioritized = cu.detect_available_cameras()
        assert prioritized[0]["index"] == "http://127.0.0.1:8444/video"
        assert prioritized[1]["index"] == 0

        # detect_available_cameras releases caps even on read errors
        released = []

        class _FakeCap:
            def __init__(self, idx):
                self.idx = idx

            def isOpened(self):
                return self.idx != 2

            def read(self):
                if self.idx == 1:
                    raise RuntimeError("cam glitch")
                return True, np.zeros((100, 160, 3), dtype=np.uint8)

            def release(self):
                released.append(self.idx)

        found = cu.detect_available_cameras(
            max_probe=3,
            active_idx=0,
            probe_frames=True,
            list_devices_fn=lambda: [(0, "Active"), (1, "Broken"), (2, "Closed"), (3, "Good")],
            video_capture_fn=lambda i: _FakeCap(i),
        )
        assert [c["index"] for c in found] == [0, 3]
        assert found[1]["width"] == 160
        assert set(released) == {1, 2, 3}

        no_probe = cu.detect_available_cameras(
            probe_frames=False,
            list_devices_fn=lambda: [(0, "CamA")],
            video_capture_fn=lambda i: None,
        )
        assert len(no_probe) == 1

    def test_camera_mixin_release_on_dshow_fallback_and_frame_sampling(self):
        class _DummyCamApp(cm.CameraPreviewMixin):
            def __init__(self):
                self.cam_lock = threading.Lock()
                self.cap = None
                self.cam_run = False
                self.current_cam_idx = None
                self.latest_frame = None
                self.latest_frame_ts = 0.0
                self.frame_id = 0
                self._cam_open_seq = 0
                self._closing = False
                self._scanning_cameras = False
                self.ui_q = queue.Queue()
                self.logs = []
                self.cam_entry = types.SimpleNamespace(get=lambda: "0")

            def _save_config(self):
                pass

            def log_ai(self, msg):
                self.logs.append(msg)

        app = _DummyCamApp()
        # Sampling & _fresh_slims_frame
        frame, err = app._fresh_slims_frame()
        assert frame is None and err

        img = np.full((20, 30, 3), 123, dtype=np.uint8)
        with app.cam_lock:
            app.cam_run = True
            app.latest_frame = img
            app.latest_frame_ts = time.monotonic()
            app.frame_id = 1
        snap, err = app._fresh_slims_frame()
        assert snap is not None and err == ""
        # Same frame key rejected on second call
        dup, err2 = app._fresh_slims_frame()
        assert dup is None and err2

        # _camera_sample timestamp_only & after_id
        px, fid, ts = app._camera_sample(timestamp_only=True)
        assert px is None and fid == 1 and ts > 0
        px2, fid2 = app._get_frame()
        assert px2 is not None and fid2 == 1

        # Verify DSHOW unopened cap IS released before fallback cv2.VideoCapture(src)
        dshow_cap = MagicMock()
        dshow_cap.isOpened.return_value = False
        fallback_cap = MagicMock()
        fallback_cap.isOpened.return_value = True
        fallback_cap.read.side_effect = [(False, None)] * 70  # exits loop cleanly

        created = [dshow_cap, fallback_cap]

        def fake_vc(*args):
            return created.pop(0)

        with patch.object(cm.cv2, "VideoCapture", side_effect=fake_vc):
            app.open_camera()
            deadline = time.monotonic() + 2.0
            while app.cap is not fallback_cap and time.monotonic() < deadline:
                time.sleep(0.01)
            assert app.cap is fallback_cap
            assert app._cam_loop_done is not None
            dshow_cap.release.assert_called_once()
            app.close_camera()
            if app._cam_release_thread is not None:
                app._cam_release_thread.join(timeout=2.0)
            fallback_cap.release.assert_called_once()

    def test_route_tracker_concurrent_init_and_lifecycle(self):
        app = types.SimpleNamespace(config={"fifoTimeout1": 10000, "fifoTimeout2": 15000})
        assert rt.compute_ttl_s(10000, 15000, 5.0) == 30.0
        assert rt.resolve_app_route_ttl_s(app) == 40.0

        results = []

        def worker():
            results.append(rt.get_route_tracker(app))

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len({id(x) for x in results}) == 1
        tracker = results[0]

        op1 = tracker.reserve_quota("10A1", "Toán", "1R", op_id="op1", now=100.0)
        op2 = tracker.reserve_inventory("Toán", "10", "1R", op_id="op2", now=105.0)
        assert tracker.active_quota_counts(now=110.0) == {"10A1": {"Toán": 1}}

        q_item, inv_item = tracker.finish(op1, False, reason="OP_FAIL", now=112.0)
        assert q_item[0] == "10A1" and inv_item is None
        assert tracker.recent_op_fail("1R", within_s=2.0, now=113.0) is True
        assert tracker.recent_op_fail("2R", within_s=2.0, now=113.0) is False
        assert tracker.recent_op_fail(2.0, now=113.0) is True

        cancelled = tracker.cancel_oldest_for_bin("1R", reason="DONE_1R_TIMEOUT")
        assert len(cancelled) == 1 and cancelled[0][0] == op2

        tracker.reserve_quota("10A2", "Lý", "2R", op_id="exp1", now=10.0)
        tracker.reserve_inventory("Hóa", "11", "PASS", op_id="exp2", now=10.0)
        app.log_esp = Mock()
        pruned = rt.prune_app_route_pending(app, now=200.0)
        assert pruned == 2
        assert app.log_esp.call_count == 2

        # commit_mode4_inventory tolerates DB errors safely
        inv_mock = Mock()
        app.inventory = inv_mock
        app.classification_sync_enabled = True
        app.ui_q = queue.Queue()
        with patch.object(rt.ldb, "get_db", side_effect=sqlite3.OperationalError("locked")):
            rt.commit_mode4_inventory(app, "Toán", "10")
        inv_mock.add.assert_called_once_with("Toán", "10")
        assert app.ui_q.get_nowait() == ("refresh_inv", None)

    def test_serial_mixin_stale_reader_does_not_disconnect_new_session(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        bus = se.reset()
        collected = []
        bus._sink = lambda code, details: collected.append(code)
        try:
            class _App(sm.SerialHardwareMixin):
                def __init__(self):
                    self.ser_lock = threading.Lock()
                    self.ser = None
                    self.ui_q = queue.Queue()
                    self.logs = []

                def log_esp(self, m):
                    self.logs.append(m)

            app = _App()
            old_ser = Mock(is_open=False)
            new_ser = Mock(is_open=True)
            app.ser = new_ser
            se.note_connected()

            done = threading.Event()
            # Old reader exits while app.ser already points to new_ser
            app._serial_reader(old_ser, reader_done=done)
            assert done.is_set()
            assert se.flush() is True
            assert se.DISCONNECT not in collected

            # Spontaneous drop on active new_ser DOES emit DISCONNECT
            new_ser.is_open = False
            done2 = threading.Event()
            app._serial_reader(new_ser, reader_done=done2)
            assert se.flush() is True
            assert collected == [se.DISCONNECT]
        finally:
            se.reset()

    def test_serial_mixin_operator_machine_and_queue_priority(self):
        assert sm._is_esp_reboot_line("BOOKSORT V2.8 READY") is True
        assert sm._is_esp_reboot_line("READY") is True
        assert sm._is_esp_reboot_line("BOOT:OK") is True
        assert sm._is_esp_reboot_line("ACK: READY") is False
        assert sm._is_esp_reboot_line("") is False

        class _OpApp(sm.SerialHardwareMixin):
            def __init__(self):
                self.ser_lock = threading.Lock()
                self.ser = Mock()
                self._serial_tx_q = queue.Queue()
                self._serial_connect_seq = 1
                self._station_connected = True
                self.conveyor_running = False
                self.ui_q = queue.Queue()
                self.logs = []

            def log_esp(self, m):
                self.logs.append(m)

        app = _OpApp()
        assert app.send_cmd("1R@opA") is True
        assert app.send_cmd("SPEED:120") is True
        # CONV_OFF clears old route commands ahead of it, preserves SPEED setting
        assert app.send_cmd("CONV_OFF") is True
        queued = []
        while not app._serial_tx_q.empty():
            queued.append(str(app._serial_tx_q.get_nowait()))
        assert queued == ["CONV_OFF", "SPEED:120"]

        # Operator state machine: start -> expire -> uncertain -> accepted status clears
        assert app._ui_conv_on() is True
        assert app._operator_locked() is True
        app._expire_operator_request(time.monotonic() + 5.0)
        assert app._operator_uncertain is True
        app._accept_conveyor_status(True, time.monotonic() + 10.0, 1)
        assert app._operator_uncertain is False

        # _ui_reset_esp marks user stopped and uncertain
        app._ui_reset_esp()
        assert app._conveyor_user_stopped is True
        assert app._operator_uncertain is True

    def test_serial_mixin_on_esp_line_comprehensive(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        se.reset()

        class _LineApp(sm.SerialHardwareMixin):
            def __init__(self):
                self.ser_lock = threading.Lock()
                self.ser = Mock()
                self._serial_tx_q = queue.Queue()
                self._serial_connect_seq = 1
                self._station_outcomes = {}
                self._station_pending = {}
                self._alarm_enabled = False
                self._active_page = "operate"
                self.conveyor_running = True
                self.ui_q = queue.Queue()
                self.logs = []
                self.triggered = []

            def log_esp(self, m):
                self.logs.append(m)

            def _enqueue_trigger(self, from_esp=False):
                self.triggered.append(from_esp)

        app = _LineApp()
        for line in (
            "ACK: CLEAR_QUEUE",
            "ERR:QUEUE_FULL",
            "CONV:ON",
            "CONV:OFF",
            "S",
            "SWEEP_1R",
            "SWEEP_2R",
            "PASS_S1:2R",
            "PASS_S1:PASS",
            "DONE_1R",
            "DONE_1R_TIMEOUT",
            "REJECT_START",
            "DONE_REJECT",
            "REJECT_STOP_HOLD:QUEUE",
            "REJECT_STOP_HOLD:BEHIND",
            "REJECT_STOP_HOLD:END",
            "WARN:REJECT_TOO_FAR",
            "WARN:REJECT_WITH_QUEUE",
            "WARN:REJECT_WITH_PENDING",
            "WARN:S1_EARLY_PASS",
            "INFO:S1_STRAY_PASS",
            "WARN:LATE_ROUTE_MISSED_S2",
            "WARN:LATE_1R_MISSED_S1",
            "RESCUE_S2_FROM_S1",
            "WARN:QUEUE_OVERFLOW",
            "WARN:FIFO_TIMEOUT_PASS",
            "WARN:SENSOR_STUCK_1R",
            "DOOR:OPEN",
            "DOOR:CLOSED",
            "STATE:SAFETY_STOP:JAM_TR1",
            "ERR:BAD_CHECKSUM",
            "ERR:ESTOP_ACTIVE",
            "STATE:ESTOP",
            "SENSORS:1,1,1|POL:HIGH|CONV:ON|SPD:120|SWEEP:350|REJ:2000|SDLY:10,20|LIMITS:10,80,15,85|FLT:20|RFID:1,0|DOOR:CLOSED,0,90|Q:1,2",
            "UNKNOWN_CMD: M1R",
            "UNKNOWN_CMD: S1_DELAY:10",
            "Hàng đợi 1R=2 | Hàng đợi 2R=1",
        ):
            with patch.object(sm.ldb, "get_db", side_effect=sqlite3.OperationalError("mock")):
                app._on_esp_line(line)

        assert app.triggered == [True]
        assert app._door_is_open is False
        assert any("TRÀN FIFO" in str(x) for x in app.logs) or len(app.logs) > 10
        se.reset()


# ---------------------------------------------------------------------------
# 3. Data: station_events, station_stats, station_exports, scan_log_mixin
# ---------------------------------------------------------------------------
class TestDataHardening:
    def test_station_events_close_on_full_queue_and_error_isolation(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        seen = []

        def flaky_sink(code, details):
            seen.append(code)
            if code == se.SENSOR_TR1:
                raise RuntimeError("sink boom")

        def flaky_persist(code, details):
            if code == se.SENSOR_1R:
                raise sqlite3.OperationalError("db busy")

        bus = se.EventBus(maxsize=4, sink=flaky_sink, persist=flaky_persist)
        try:
            assert bus.emit(se.SENSOR_TR1) is True
            assert bus.emit(se.SENSOR_1R) is True
            assert bus.emit(se.SENSOR_2R) is True
            assert bus.flush(timeout=2.0) is True
            assert seen == [se.SENSOR_TR1, se.SENSOR_1R, se.SENSOR_2R]
        finally:
            bus.close(timeout=1.0)

        # Closing when queue is completely full must not block for full timeout
        gate = threading.Event()

        def slow_persist(code, details):
            gate.wait(timeout=0.05)

        full_bus = se.EventBus(maxsize=2, persist=slow_persist, autostart=True)
        for _ in range(10):
            full_bus.emit(se.MOTION_RUN)
        t0 = time.monotonic()
        full_bus.close(timeout=1.5)
        assert (time.monotonic() - t0) < 1.0

    def test_station_stats_invalid_time_bound_and_edge_cases(self):
        assert ss._parse_bound("2026-05-01 12:30:45", False) == "2026-05-01 12:30:45"
        with pytest.raises(ValueError):
            ss._parse_bound("2026-05-01 99:99:99", False)
        with pytest.raises(ValueError):
            ss._parse_bound("2026-05-01 24:00:00", True)
        with pytest.raises(ValueError):
            ss._parse_bound("2026-02-30", False)

        assert ss._to_int("12.9") == 12
        assert ss._to_int("bad", -1) == -1
        assert ss._clean_bin("1l") == "1R"
        assert ss._clean_bin("unknown") == ""
        assert ss._norm_paging("bad", "bad") == (1, 30)
        assert ss._norm_paging(0, 999) == (1, 200)
        assert ss._meta_bool({"Flag": "yes"}, "flag") is True
        assert ss._meta_bool({"Flag": "off"}, "flag") is False
        assert ss._meta_bool({"Flag": "maybe"}, "flag") is None
        assert ss._details_uid("not-json") == ""
        assert ss._details_uid("[1,2]") == ""
        assert ss._load_meta("not-json") == {}
        assert ss._subject_from_value("Sách Vật Lý 11") == "Vật Lí"
        assert ss._grade_from_value("Toán lớp 10") == "10"
        assert ss._classify_via("unknown_source") == "unknown"
        assert ss._bucket_key("2026-05-01 09:15:00", "hour") == "2026-05-01T09"
        assert ss._bucket_key("2026-05-01 09:15:00", "month") == "2026-05"
        assert ss._bucket_key("invalid", "day") is None

    def test_station_exports_non_finite_numbers_and_formula_safety(self):
        # Non-finite numbers MUST NOT bypass formula injection protection
        assert sx._is_number("12.5") is True
        assert sx._is_number("+inf") is False
        assert sx._is_number("-inf") is False
        assert sx._is_number("nan") is False
        assert sx._safe("+inf") == "'+inf"
        assert sx._safe("-inf") == "'-inf"
        assert sx._num(float("nan"), 1) == sx._EMPTY
        assert sx._num(float("inf"), 1) == sx._EMPTY
        assert sx._num(None) == sx._EMPTY
        assert sx._num(True) == "Có"
        assert sx._dist_items([{"label": "A", "count": 3}, ("B", 2)]) == [("A", 3), ("B", 2)]
        assert sx._dist_items(123) == []

        # Render all 3 formats with empty rows and non-finite metric values
        data = {
            "total": 0,
            "avg_ms": float("nan"),
            "p95_ms": float("inf"),
            "rows": [],
            "bins": {},
        }
        for fmt in sx.FORMATS:
            raw = sx.render(data, fmt)
            assert isinstance(raw, bytes) and len(raw) > 10

    def test_scan_log_mixin_io_worker_task_done_and_none_fields(self, tmp_path):
        db = slm.ldb.LibraryDB(str(tmp_path / "lib.db"), str(tmp_path))
        try:
            app = slm.ScanLoggingMixin()
            app.csv_lock = threading.Lock()
            app._disable_slims_bg = True
            app.classification_sync_enabled = True
            app._io_q = queue.Queue()

            with patch.object(slm.ldb, "get_db", return_value=db), \
                    patch.object(slm.core, "SCAN_LOG_FILE", str(tmp_path / "log.csv")), \
                    patch.object(slm.core, "SCANS_DIR", str(tmp_path / "scans")), \
                    patch.object(slm.core.dbglog, "log_debug_error"), \
                    patch("booksort.data.firebase_sync.schedule_judge_live_push"):
                worker = threading.Thread(target=app._io_worker, daemon=True)
                worker.start()
                # Scan with None numeric fields must NOT crash
                app._append_scan_log({
                    "id": 1,
                    "text": "Hóa học 11",
                    "bin": "2R",
                    "conf": None,
                    "t_ocr": None,
                    "t_cmd": None,
                    "t_cmd_send_ms": None,
                })
                app._io_q.put(None)
                app._io_q.join()
                worker.join(timeout=2.0)
                assert not worker.is_alive()

            rows = db._connect().execute("SELECT ocr_text, bin, ocr_conf, latency_ms FROM scans").fetchall()
            assert len(rows) == 1
            assert rows[0]["ocr_text"] == "Hóa học 11"
            assert rows[0]["ocr_conf"] == 0.0
            assert rows[0]["latency_ms"] == 0
        finally:
            db.close()

        # _station_metadata JSON string handling
        meta_json = slm._station_metadata({"t_ocr": "150", "op_id": "abc", "queued": True}, '{"a": 1}')
        parsed = json.loads(meta_json)
        assert parsed["a"] == 1
        assert parsed["station_ocr_ms"] == 150
        assert parsed["station_queued"] is True
        assert slm._station_metadata({"t_ocr": "bad"}, "not-json") == "not-json"
        assert slm._csv_safe("=HYPERLINK()") == "'=HYPERLINK()"


# ---------------------------------------------------------------------------
# 4. Runtime: process_manager, undo_restore & Benchmarks: evaluate_conveyor_experiment
# ---------------------------------------------------------------------------
class TestRuntimeAndBenchmarks:
    def test_process_manager_port_probe_lan_guard_and_concurrent_start(self):
        # Bind an ephemeral port to test _is_port_open True and False
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        open_port = srv.getsockname()[1]
        try:
            assert pm._is_port_open("127.0.0.1", open_port, timeout=0.2) is True
        finally:
            srv.close()

        mgr = pm.DashboardProcessManager()
        # LAN bind rejected when admin PIN is missing
        with patch("booksort.web.server_app._required_admin_pin_for_dir", return_value=""), pytest.raises(ValueError):
            mgr.start(host="0.0.0.0", port=8080, data_dir="")

        # Concurrent start() spawns only ONE child process
        created = []

        class _FakeProc:
            def __init__(self, target, args, daemon, name):
                self._alive = False
                self.terminated = False
                self.killed = False
                self.closed = False
                created.append(self)

            def start(self):
                self._alive = True

            def is_alive(self):
                return self._alive

            def terminate(self):
                self.terminated = True

            def join(self, timeout=None):
                if self.killed:
                    self._alive = False

            def kill(self):
                self.killed = True
                self._alive = False

            def close(self):
                self.closed = True

        fake_ctx = types.SimpleNamespace(Process=_FakeProc)
        with patch.object(pm, "_is_port_open", return_value=False), \
                patch.object(pm.multiprocessing, "get_context", return_value=fake_ctx), \
                patch.object(pm.atexit, "register"):
            barrier = threading.Barrier(6)
            urls = []

            def caller():
                barrier.wait()
                urls.append(mgr.start(host="127.0.0.1", port=18080))

            ts = [threading.Thread(target=caller) for _ in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()

        assert len(created) == 1
        assert len(urls) == 6
        assert mgr.is_running() is True
        mgr.stop(timeout=0.05)
        assert mgr.is_running() is False
        assert created[0].terminated is True
        assert created[0].killed is True
        assert created[0].closed is True

    def test_undo_restore_snapshot_copies_nested_files(self, tmp_path, monkeypatch):
        base = tmp_path / "proj"
        snap = base / "backups" / "snap"
        (snap / "sub").mkdir(parents=True)
        (snap / "root.txt").write_text("root-data", encoding="utf-8")
        (snap / "sub" / "nested.txt").write_text("nested-data", encoding="utf-8")

        monkeypatch.setattr(ur, "BASE_DIR", str(base))
        monkeypatch.setattr(ur, "SNAP_DIR", str(tmp_path / "missing"))
        with pytest.raises(FileNotFoundError):
            ur.restore_snapshot(rebuild_exe=False)

        monkeypatch.setattr(ur, "SNAP_DIR", str(snap))
        with patch.object(ur.subprocess, "run") as mock_run:
            info = ur.restore_snapshot(rebuild_exe=False)
        assert info["ok"] is True
        assert info["restored_count"] == 2
        assert info["files"] == ["root.txt", "sub/nested.txt"]
        assert (base / "root.txt").read_text(encoding="utf-8") == "root-data"
        assert (base / "sub" / "nested.txt").read_text(encoding="utf-8") == "nested-data"
        if os.name == "nt":
            mock_run.assert_called_once()

    def test_evaluate_conveyor_experiment_edge_cases(self):
        import importlib.util

        bench_path = os.path.join(core_paths.project_root(), "benchmarks", "evaluate_conveyor_experiment.py")
        spec = importlib.util.spec_from_file_location("eval_conv_exp", bench_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        rows = [
            {"expected_bin": "1R", "pred_bin": "1R", "mechanical_ok": "yes", "t_cmd_ms": "120"},
            {"expected_bin": "2R", "pred_bin": "REJECT", "mechanical_ok": "", "t_cmd_ms": "bad"},
            {"expected_bin": "INVALID", "pred_bin": "1R"},
        ]
        res = mod.evaluate_rows(rows)
        assert res["total"] == 2
        assert res["invalid_rows"] == 1
        assert res["classified"] == 1
        assert res["rejected"] == 1
        assert res["ai_accuracy"] == 50.0
        assert res["mech_verified"] == 1
        assert res["lat_avg_ms"] == 120
        assert mod.format_optional_percent(None) == "chưa xác minh"
        assert mod.format_optional_percent(95.5) == "95.5%"

        assert mod.evaluate_realtime_constraint([], distance_cm=100.0) == {}
        assert mod.evaluate_realtime_constraint([10.0, 12.0], distance_cm=0.0) == {}
        rt_res = mod.evaluate_realtime_constraint([10.0, 10.5], distance_cm=100.0, lat_p95_ms=200)
        assert rt_res["trials"] == 2
        assert rt_res["s1_margin_ok"] is True


# ---------------------------------------------------------------------------
# 5. 3-Reviewer deep-audit regressions (#77 / #79)
# ---------------------------------------------------------------------------
class TestThreeReviewerAuditRegressions:
    def test_estop_preserves_shutdown_sentinel_none(self):
        class _App(sm.SerialHardwareMixin):
            def __init__(self):
                self.ser_lock = threading.Lock()
                self.ser = Mock()
                self._serial_tx_q = queue.Queue()
                self.ui_q = queue.Queue()

            def log_esp(self, _m):
                pass

        app = _App()
        app._serial_tx_q.put("1R@op1")
        app._serial_tx_q.put("SPEED:120")
        app._serial_tx_q.put(None)
        assert app.send_cmd("ESTOP") is True
        items = []
        while not app._serial_tx_q.empty():
            items.append(app._serial_tx_q.get_nowait())
        assert items == ["ESTOP", None]

    def test_book_lookup_pinned_host_header_and_redirect_close(self):
        from booksort.data import book_lookup as bl

        captured = {}

        class _FakeSession:
            def __init__(self):
                self.trust_env = True
                self.mounts = {}

            def mount(self, prefix, adapter):
                self.mounts[prefix] = adapter

            def get(self, url, headers=None, timeout=None, allow_redirects=None):
                captured["url"] = url
                captured["headers"] = dict(headers or {})
                captured["trust_env"] = self.trust_env
                return types.SimpleNamespace(status_code=200, headers={}, close=lambda: None)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch.object(bl.requests, "Session", return_value=_FakeSession()):
            resp = bl._pinned_requests_get("https://example.org/cover.jpg", ["93.184.216.34"], headers={"User-Agent": "UA"})
        assert resp.status_code == 200
        assert captured["headers"]["Host"] == "example.org"
        assert captured["headers"]["User-Agent"] == "UA"
        assert captured["trust_env"] is False

        closed = []
        redirect_resp = types.SimpleNamespace(
            status_code=302,
            headers={"Location": "https://example.org/final.jpg"},
            close=lambda: closed.append("302"),
        )
        final_resp = types.SimpleNamespace(status_code=200, headers={}, close=lambda: closed.append("200"))
        responses = [redirect_resp, final_resp]

        def fake_get(url, **_kw):
            return responses.pop(0)

        with patch.object(bl, "_resolve_and_validate_url", return_value=(True, ["93.184.216.34"])):
            out = bl._safe_http_get(fake_get, "https://example.org/start.jpg")
        assert out is final_resp
        assert closed == ["302"]

    def test_servo_calibrator_reset_buffer_failure_and_closing_guard(self):
        from booksort.hardware import servo_calibrator as sc
        import serial as _serial

        app = sc.ServoCalibratorApp.__new__(sc.ServoCalibratorApp)
        app.ser = None
        app.ser_lock = threading.Lock()
        app.serial_q = queue.Queue()
        app._closing = False
        app._poll_job = "job-1"
        app.port_var = types.SimpleNamespace(get=lambda: "COM9")
        app.txt_log = types.SimpleNamespace(insert=lambda *a: None, see=lambda *a: None)
        app.btn_connect = types.SimpleNamespace(configure=lambda **kw: None)
        app.lbl_hw_status = types.SimpleNamespace(configure=lambda **kw: None)
        app.root = MagicMock()

        broken_ser = MagicMock()
        broken_ser.reset_input_buffer.side_effect = _serial.SerialException("unplugged")
        with patch.object(sc.serial, "Serial", return_value=broken_ser):
            app.connect_serial()
        broken_ser.close.assert_called_once()
        assert app.ser is None

        app.on_close()
        app.root.after_cancel.assert_called_once_with("job-1")
        app.root.after.reset_mock()
        app._poll_serial_q()
        app.root.after.assert_not_called()

    def test_station_events_emit_and_flush_after_close(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        bus = se.EventBus(maxsize=4, autostart=False)
        assert bus.emit(se.MOTION_RUN) is True
        bus.close()
        assert bus.emit(se.MOTION_STOP) is False
        assert bus.flush(timeout=0.5) is False

    def test_debug_logger_replaces_handler_for_new_log_path(self, tmp_path):
        from booksort.core import debug_logger as dbg

        p1 = str(tmp_path / "dbg1.log")
        p2 = str(tmp_path / "dbg2.log")
        try:
            lg1 = dbg.get_debug_logger(log_path=p1)
            lg1.info("hello-one")
            lg2 = dbg.get_debug_logger(log_path=p2)
            lg2.info("hello-two")
            assert os.path.isfile(p2)
            with open(p2, encoding="utf-8") as fh:
                assert "hello-two" in fh.read()
        finally:
            lg = dbg.get_debug_logger()
            for h in list(lg.handlers):
                h.close()
                lg.removeHandler(h)
            dbg._LOGGER = None
