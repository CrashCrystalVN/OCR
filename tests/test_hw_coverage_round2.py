# -*- coding: utf-8 -*-
"""Round 2 headless unit tests raising coverage on camera_mixin, serial_mixin, process_manager, station_stats, servo_calibrator."""

from __future__ import annotations

import json
import os
import queue
import socket
import sqlite3
import threading
import time
import types
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pytest
import serial

from booksort.data import station_events as se
from booksort.data import station_stats as ss
from booksort.hardware import camera_mixin as cm
from booksort.hardware import route_tracker as rt
from booksort.hardware import serial_mixin as sm
from booksort.hardware import servo_calibrator as sc
from booksort.runtime import process_manager as pm


# ---------------------------------------------------------------------------
# 1. CameraPreviewMixin headless tests (camera_mixin.py)
# ---------------------------------------------------------------------------
class _StubVar:
    def __init__(self, value=None):
        self._v = value

    def get(self):
        return self._v

    def set(self, value):
        self._v = value


class _StubWidget:
    def __init__(self):
        self.configs = []
        self.items = []

    def configure(self, **kwargs):
        self.configs.append(kwargs)

    def insert(self, *_args):
        self.items.append(_args)

    def see(self, *_args):
        pass

    def __setitem__(self, k, v):
        self.configs.append({k: v})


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
        self.available_cameras = [{"index": 0, "label": "0: USB Cam"}]
        self.ui_q = queue.Queue()
        self.logs = []
        self.cam_var = _StubVar("0")
        self.cam_entry = _StubVar("0")
        self.btn_refresh_cams = _StubWidget()
        self.cam_meta_lbl = _StubWidget()
        self.slims_cam_meta_lbl = _StubWidget()
        self.cam_label = _StubWidget()
        self.refined_cam_label = _StubWidget()
        self.slims_cam_label = _StubWidget()
        self.fps_last_time = 0.0
        self.live_fps = 0
        self.roi_mode = "auto"
        self.scan_zone = "bottom"
        self.scan_zone_frac = 0.52
        self.capture_delay_ms = 150
        self.ai_engine = "hybrid"
        self._active_page = "operate"
        self.app_ui_mode = "refined"
        self.smooth_box = None
        self.tracking_active = False
        self.tracked_roi_full = None
        self.lost_frames = 0
        self.root = types.SimpleNamespace(after=Mock(return_value="job1"))

    def _save_config(self):
        pass

    def log_ai(self, msg):
        self.logs.append(msg)


class TestCameraMixinRound2:
    def test_select_and_refresh_cameras(self):
        app = _DummyCamApp()
        opened = []
        app.open_camera = lambda: opened.append(app.cam_var.get())

        app._on_camera_selected("Không có camera")
        assert opened == []
        app._on_camera_selected("2: Camo")
        assert opened == ["2: Camo"]

        # refresh_cameras success + dedup guard
        with patch.object(cm.cam_utils, "detect_available_cameras", return_value=[{"index": 0}]):
            app.refresh_cameras(auto_open=True)
            # Second call while scanning is ignored
            app.refresh_cameras(auto_open=False)
            kind, payload = app.ui_q.get(timeout=2.0)
            assert kind == "cameras_found"
            assert payload == ([{"index": 0}], True)

        # refresh_cameras error path returns empty list
        app._scanning_cameras = False
        with patch.object(cm.cam_utils, "detect_available_cameras", side_effect=RuntimeError("no cam")):
            app.refresh_cameras()
            kind, payload = app.ui_q.get(timeout=2.0)
            assert kind == "cameras_found"
            assert payload == ([], False)

    def test_open_camera_phone_relay_url_and_error_paths(self):
        app = _DummyCamApp()
        # Closing blocks open_camera
        app._closing = True
        app.open_camera()
        assert app._cam_open_seq == 0
        app._closing = False

        # PhoneRelayCapture path
        app.cam_entry = _StubVar("http://127.0.0.1:8444/video")
        fake_relay_cap = MagicMock()
        fake_relay_cap.isOpened.return_value = True
        fake_relay_cap.read.return_value = (False, None)
        with patch.object(
            cm.phone_cam,
            "get_phone_cam_info",
            return_value={"stream_url": "http://127.0.0.1:8444/video", "relay": object()},
        ), patch.object(cm.phone_cam, "PhoneRelayCapture", return_value=fake_relay_cap), \
                patch.object(cm.time, "sleep"):
            app.open_camera()
            deadline = time.monotonic() + 2.0
            while app.cap is not fake_relay_cap and time.monotonic() < deadline:
                time.sleep(0.005)
            assert app.cap is fake_relay_cap
            app.close_camera()
            if app._cam_release_thread is not None:
                app._cam_release_thread.join(timeout=2.0)

        # Generic RTSP URL + exception during open releases cap
        app.cam_entry = _StubVar("rtsp://127.0.0.1:554/live")
        bad_cap = MagicMock()
        bad_cap.isOpened.side_effect = RuntimeError("broken stream")
        with patch.object(cm.phone_cam, "get_phone_cam_info", return_value=None), \
                patch.object(cm.cv2, "VideoCapture", return_value=bad_cap):
            app.open_camera()
            deadline = time.monotonic() + 2.0
            while not any("Không mở được" in m for m in app.logs) and time.monotonic() < deadline:
                time.sleep(0.005)
            bad_cap.release.assert_called_once()

    def test_cam_loop_frame_delivery_stall_reconnect_and_get_frame_after(self):
        app = _DummyCamApp()
        frame = np.full((60, 80, 3), 200, dtype=np.uint8)
        cap = MagicMock()
        # Deliver 1 good frame, then raise RuntimeError to exit loop
        cap.read.side_effect = [(True, frame), RuntimeError("usb unplugged")]
        app.cap = cap
        app.cam_run = True
        done = threading.Event()
        with patch.object(cm.dbglog, "log_debug_error") as mock_dbg:
            app._cam_loop(cap, loop_done=done)
        assert done.is_set()
        assert app.frame_id == 1
        mock_dbg.assert_called_once()

        # Stall triggers reconnect after 65 empty reads
        stall_cap = MagicMock()
        stall_cap.read.return_value = (False, None)
        app.cap = stall_cap
        app.cam_run = True
        done2 = threading.Event()
        with patch.object(cm.time, "sleep"), patch.object(cm.dbglog, "log_debug_error"):
            app._cam_loop(stall_cap, loop_done=done2)
        assert done2.is_set()
        kind, cb = app.ui_q.get_nowait()
        assert kind == "call"
        cb()
        app.root.after.assert_called()

        # _get_frame_after wakes when producer updates frame_id
        app.cam_run = True

        def producer():
            time.sleep(0.02)
            with app.cam_lock:
                app.latest_frame = frame
                app.latest_frame_ts = time.monotonic()
                app.frame_id += 1
                if getattr(app, "_frame_ready", None) is not None:
                    app._frame_ready.notify_all()

        t = threading.Thread(target=producer, daemon=True)
        t.start()
        got, fid = app._get_frame_after(1, timeout=1.0)
        t.join(timeout=1.0)
        assert got is not None and fid == 2

        # Timeout returns (None, old_id)
        miss, fid_miss = app._get_frame_after(2, timeout=0.02)
        assert miss is None and fid_miss == 2

    def test_update_preview_modes_roi_smoothing_and_slims(self):
        app = _DummyCamApp()
        frame = np.full((120, 160, 3), 180, dtype=np.uint8)
        with app.cam_lock:
            app.cam_run = True
            app.latest_frame = frame
            app.latest_frame_ts = time.monotonic()
            app.frame_id = 5

        fake_ctk_img = Mock(return_value="CTK_IMG")
        with patch.object(cm.ctk, "CTkImage", fake_ctk_img), \
                patch.object(cm.core, "find_book_roi_fast", return_value=(10, 10, 60, 80)):
            # Tick 1: initial box, refined UI
            app._update_preview()
            assert app.tracking_active is True
            assert app.tracked_roi_full is not None
            assert app.refined_cam_label.configs[-1]["image"] == "CTK_IMG"

            # Tick 2: high-IoU smoothing + classic UI
            app.app_ui_mode = "classic"
            app.frame_id = 6
            app._preview_tick = 2
            with patch.object(cm.core, "find_book_roi_fast", return_value=(12, 12, 60, 80)):
                app._update_preview()
            assert app.cam_label.configs[-1]["image"] == "CTK_IMG"

            # Tick 3: low-IoU snap
            app.frame_id = 7
            app._preview_tick = 2
            with patch.object(cm.core, "find_book_roi_fast", return_value=(200, 150, 40, 40)):
                app._update_preview()
            assert app.smooth_box == [200, 150, 40, 40]

            # Tick 4: bg_sub mode with _bg_ref_frame falling back to fast ROI, then lost_frames > 2 reset
            app.roi_mode = "bg_sub"
            app._bg_ref_frame = frame.copy()
            app.lost_frames = 2
            app.frame_id = 8
            app._preview_tick = 2
            with patch.object(cm.core, "find_book_roi_bg_sub", return_value=None), \
                    patch.object(cm.core, "find_book_roi_fast", return_value=None):
                app._update_preview()
            assert app.tracking_active is False
            assert app.smooth_box is None

            # Tick 5: roi_mode="center" with scan_zone="bottom" and scan_zone="full"
            app.roi_mode = "center"
            app.frame_id = 9
            app._update_preview()
            app.scan_zone = "full"
            app.frame_id = 10
            app._update_preview()

            # Tick 6: SLiMS page preview
            app._active_page = "slims"
            app.ai_engine = "gemini"
            app.fps_last_time = 0.0
            app.frame_id = 11
            app._update_preview()
            assert app.slims_cam_label.configs[-1]["image"] == "CTK_IMG"


# ---------------------------------------------------------------------------
# 2. SerialHardwareMixin headless tests (serial_mixin.py)
# ---------------------------------------------------------------------------
class _DummySerialApp(sm.SerialHardwareMixin):
    def __init__(self):
        self.ser = None
        self.ser_lock = threading.Lock()
        self._serial_tx_q = queue.Queue()
        self._serial_connect_seq = 0
        self._serial_connecting = False
        self._closing = False
        self._station_connected = True
        self._station_outcomes = {}
        self._station_pending = {}
        self.conveyor_running = False
        self.ui_q = queue.Queue()
        self.logs = []
        self.port_var = _StubVar("COM5")
        self.port_menu = _StubWidget()
        self.class_rules = {"classes": {"10A1": {"Toán": 2}}, "done": {}}

    def log_esp(self, m):
        self.logs.append(m)

    def _save_config(self):
        pass


class TestSerialMixinRound2:
    def test_refresh_ports_and_toggle_serial(self):
        app = _DummySerialApp()
        p_bt = types.SimpleNamespace(device="COM3", description="Standard Serial over Bluetooth link", hwid="BTHENUM\\1", vid=None)
        p_usb = types.SimpleNamespace(device="COM8", description="USB-SERIAL CH340", hwid="USB\\VID_1A86", vid=0x1A86)
        with patch.object(sm.serial.tools.list_ports, "comports", return_value=[p_bt, p_usb]):
            app.refresh_ports()
        assert app.port_var.get() == "COM8"
        assert "COM3" in app._bt_ports

        with patch.object(sm.serial.tools.list_ports, "comports", return_value=[]):
            app.refresh_ports()
        assert app.port_var.get() == "Không có cổng"

        # toggle_serial routes to connect/disconnect
        called = []
        app.connect_serial = lambda: called.append("connect")
        app.disconnect_serial = lambda: called.append("disconnect")
        app.toggle_serial()
        app._serial_connecting = True
        app.toggle_serial()
        assert called == ["connect", "disconnect"]

    def test_connect_disconnect_and_tx_drain(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        se.reset()
        app = _DummySerialApp()

        # Permission error sets ERR_HW_SERIAL_PERMISSION
        fake_ser_err = MagicMock()
        fake_ser_err.open.side_effect = serial.SerialException("PermissionError: Access is denied")
        with patch.object(sm.serial, "Serial", return_value=fake_ser_err), \
                patch.object(sm.core.dbglog, "report_hardware_error", return_value={"formatted": "ERR_PERM"}) as mock_rep:
            app.connect_serial()
            deadline = time.monotonic() + 2.0
            while not mock_rep.called and time.monotonic() < deadline:
                time.sleep(0.01)
            assert mock_rep.call_args.args[0] == "ERR_HW_SERIAL_PERMISSION"

        # Successful connect, then disconnect preserves None sentinel in tx_q
        fake_ser = MagicMock()
        fake_ser.is_open = True
        fake_ser.readline.side_effect = [b"PONG\n", serial.SerialException("closed")]
        with patch.object(sm.serial, "Serial", return_value=fake_ser), \
                patch.object(sm.time, "sleep"):
            app.connect_serial()
            deadline = time.monotonic() + 2.0
            while app.ser is not fake_ser and time.monotonic() < deadline:
                time.sleep(0.01)
            assert app.ser is fake_ser
            app._serial_tx_q.put("STATUS")
            app._serial_tx_q.put(None)
            app.disconnect_serial()
            if app._serial_close_thread is not None:
                app._serial_close_thread.join(timeout=2.0)
            assert app.ser is None
            assert app._serial_tx_q.get_nowait() is None
            fake_ser.cancel_read.assert_called_once()
            fake_ser.cancel_write.assert_called_once()
            fake_ser.close.assert_called_once()
        se.reset()

    def test_serial_reader_overflow_heartbeat_and_tx_worker(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        se.reset()
        app = _DummySerialApp()
        seen_lines = []
        app._on_esp_line = lambda line: seen_lines.append(line)

        # Partial chunk assembly + >4096 byte overflow line skipped cleanly
        fake_ser = MagicMock()
        fake_ser.is_open = True
        fake_ser.readline.side_effect = [
            b"",
            b"PAR",
            b"TIAL\n",
            b"X" * 5000 + b"\n",
            b"AFTER_OVERFLOW\n",
            serial.SerialException("eof"),
        ]
        app.ser = fake_ser
        with patch.object(app, "_serial_heartbeat"):
            app._serial_reader(fake_ser)
        assert seen_lines == ["PARTIAL", "AFTER_OVERFLOW"]

        # _serial_heartbeat sends PING and STATUS when uncertain, stops when closed
        hb_ser = MagicMock()
        hb_ser.is_open = True
        app.ser = hb_ser
        app._operator_uncertain = True
        sent_cmds = []

        def fake_send(c):
            sent_cmds.append(c)
            if c == "STATUS":
                hb_ser.is_open = False
            return True

        app.send_cmd = fake_send
        with patch.object(sm.time, "sleep"):
            app._serial_heartbeat(hb_ser)
        assert sent_cmds == ["PING", "STATUS"]

        # _serial_tx_worker routes failed routing command to _finish_route
        app2 = _DummySerialApp()
        finished = []
        app2._write_serial_cmd_sync = lambda c: False
        app2._finish_route = lambda op, ok, reason="": finished.append((op, ok, reason))
        app2._serial_tx_q.put("1R@opFail1")
        app2._serial_tx_q.put("M1R@manualOp")
        app2._serial_tx_q.put(None)
        app2._serial_tx_worker()
        assert finished == [("opFail1", False, "SERIAL_WRITE_FAIL")]
        se.reset()

    def test_finish_route_quota_mode4_timeout_streak_and_invalidate(self, monkeypatch):
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        se.reset()
        app = _DummySerialApp()
        tracker = rt.get_route_tracker(app)
        op_q = tracker.reserve_quota("10A1", "Toán", "1R", op_id="q1")
        with patch.object(sm.core, "apply_class_rules_to_modes"):
            app._finish_route(op_q, True)
        assert app.class_rules["done"]["10A1"]["Toán"] == 1

        # Missing class logs warning
        op_q2 = tracker.reserve_quota("12Z9", "Toán", "1R", op_id="q2")
        app._finish_route(op_q2, True)
        assert any("12Z9" in m for m in app.logs)

        # Cancelled quota + inventory logs both
        tracker.reserve_quota("10A1", "Toán", "2R", op_id="c1")
        tracker.reserve_inventory("Toán", "10", "2R", op_id="c1")
        assert app._cancel_oldest_pending_for_bin("2R", reason="DONE_2R_TIMEOUT") == 1
        assert any("[Mode 6]" in m for m in app.logs)
        assert any("[Mode 4]" in m for m in app.logs)

        # _invalidate_pending_captures cancels timers and signals events
        ev = threading.Event()
        pause_ev = threading.Event()
        tmr = Mock()
        app._pause_wait = ("id1", pause_ev)
        app._pending_timers_lock = threading.Lock()
        app._pending_timers = [tmr]
        app._pending_captures = {ev: True}
        app._invalidate_pending_captures()
        assert ev.is_set() and pause_ev.is_set()
        tmr.cancel.assert_called_once()
        assert app._pending_timers == []

        # _write_serial_cmd_sync timeout streak == 2 logs USB CDC hint and prunes STATUS
        app.ser = MagicMock()
        app.ser.write.side_effect = serial.SerialTimeoutException("write timeout")
        app._serial_tx_fail_streak = 1
        app._serial_tx_q.put("STATUS")
        app._serial_tx_q.put("SPEED:100")
        with patch.object(sm.time, "sleep"), \
                patch.object(sm.core.dbglog, "report_hardware_error", return_value={"formatted": "WRITE_FAIL"}):
            assert app._write_serial_cmd_sync("1R") is False
        assert app._serial_tx_fail_streak == 2
        assert any("USB CDC On Boot" in m for m in app.logs)
        assert app._serial_tx_q.get_nowait() == "SPEED:100"
        assert app._serial_tx_q.empty()

        # Sync send_cmd failure calls _finish_route for auto routing cmd, skips manual
        app_sync = _DummySerialApp()
        app_sync._serial_tx_q = None
        app_sync.ser = MagicMock()
        app_sync.ser.write.return_value = True  # bool -> ValueError -> fails
        fin_sync = []
        app_sync._finish_route = lambda op, ok, reason="": fin_sync.append((op, ok, reason))
        assert app_sync.send_cmd("1R@autoOp") is False
        assert app_sync.send_cmd("M1R@manOp") is False
        assert fin_sync == [("autoOp", False, "SEND_FAILED")]

        # toggle_conveyor triggers openrouter prewarm when starting
        app_or = _DummySerialApp()
        app_or.ser = MagicMock()
        app_or.cloud_provider = "openrouter"
        app_or.openrouter_api_key = "test-placeholder"
        app_or._effective_openrouter_model = lambda: "google/gemini-2.5-flash-lite"
        prewarm_done = threading.Event()
        with patch.object(sm.gv, "prewarm_openrouter_connection", side_effect=lambda *a: prewarm_done.set()):
            app_or.toggle_conveyor()
            assert prewarm_done.wait(timeout=2.0)
        se.reset()


# ---------------------------------------------------------------------------
# 3. DashboardProcessManager + station_stats + ServoCalibrator headless tests
# ---------------------------------------------------------------------------
class TestRuntimeStatsAndCalibratorRound2:
    def test_process_manager_worker_and_edge_paths(self, tmp_path, monkeypatch):
        from booksort.web import server_app as _dash

        # Closed ephemeral port -> _is_port_open returns False
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
        s.close()
        assert pm._is_port_open("127.0.0.1", closed_port, timeout=0.05) is False

        mgr = pm.DashboardProcessManager()
        # Already open port short-circuits without spawning
        with patch.object(pm, "_is_port_open", return_value=True):
            assert mgr.start(host="127.0.0.1", port=8080) == "http://127.0.0.1:8080"
            assert mgr.is_running() is False

        # in_process mode calls ensure_dashboard_running
        with patch.object(pm, "_is_port_open", return_value=False), \
                patch("booksort.web.server_app.ensure_dashboard_running") as mock_ens:
            assert mgr.start(host="127.0.0.1", port=8081, in_process=True) == "http://127.0.0.1:8081"
            mock_ens.assert_called_once_with(host="127.0.0.1", port=8081, open_browser=False)

        # stop() safely handles OSError from proc
        bad_proc = MagicMock()
        bad_proc.is_alive.side_effect = OSError("dead handle")
        mgr._proc = bad_proc
        mgr.stop()
        assert mgr._proc is None

        # Isolate global state mutated by _run_dashboard_worker (TEMPLATES_DIR, env, cwd)
        monkeypatch.setattr(_dash, "TEMPLATES_DIR", _dash.TEMPLATES_DIR)
        monkeypatch.setenv("BOOKSORT_DATA_DIR", str(tmp_path))
        monkeypatch.chdir(os.getcwd())

        # _run_dashboard_worker: LAN bind without PIN returns early
        tpl_dir = tmp_path / "tpl"
        tpl_dir.mkdir()
        with patch("booksort.web.server_app._is_loopback_host", return_value=False), \
                patch("booksort.web.server_app._required_admin_pin_for_dir", return_value=""), \
                patch("booksort.web.server_app.create_app") as mock_app:
            pm._run_dashboard_worker("0.0.0.0", 8080, str(tmp_path), str(tpl_dir))
            mock_app.assert_not_called()

        # _run_dashboard_worker: loopback invokes create_app + create_wsgi_server + run_server_forever
        with patch("booksort.web.server_app._is_loopback_host", return_value=True), \
                patch("booksort.web.server_app.create_app", return_value="APP"), \
                patch("booksort.web.server.create_wsgi_server", return_value=("SRV", "waitress")) as mock_srv, \
                patch("booksort.web.server.run_server_forever") as mock_run:
            pm._run_dashboard_worker("127.0.0.1", 8089, str(tmp_path), str(tpl_dir))
            mock_srv.assert_called_once_with("127.0.0.1", 8089, "APP", threads=8)
            mock_run.assert_called_once_with("SRV", "waitress")

    def test_station_stats_edge_branches(self):
        with pytest.raises(ValueError):
            ss.export_bytes(None, "csv")

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, subject TEXT, grade TEXT);
            CREATE TABLE scans (
                id INTEGER PRIMARY KEY, scan_uid TEXT, scanned_at TEXT, book_id INTEGER,
                ocr_text TEXT, bin TEXT, via TEXT, ai_note TEXT, latency_ms INTEGER,
                image_path TEXT, verified INTEGER, expected_bin TEXT, metadata_json TEXT
            );
            CREATE TABLE system_events (
                id INTEGER PRIMARY KEY, created_at TEXT, category TEXT, code TEXT, details_json TEXT
            );
            INSERT INTO scans VALUES (
                1, 'u1', '2026-05-02 10:00:00', NULL, 'Toán 10', '1R', 'Fast-Rule', '',
                100, '', 0, '', '{"subject": ["skip-list"], "mon": "Toán", "station_queued": 1}'
            );
            INSERT INTO system_events VALUES
                (1, 'bad-ts', 'STATION_STATS', 'MOTION_RUN', '{}'),
                (2, '2026-05-02 10:00:00', 'STATION_STATS', 'MOTION_RUN', '{}'),
                (3, '2026-05-02 10:00:00', 'STATION_STATS', 'MOTION_STOP', '{}');
            """
        )
        # Stub DB without .transaction() exercises _connect() branch + reversed start/end swap
        stub_db = types.SimpleNamespace(_connect=lambda: conn)
        rep = ss.report(stub_db, period="day", start="2026-05-03", end="2026-05-01")
        assert rep["total"] == 1
        assert rep["pending"] == 1
        assert rep["subjects"]["Toán"] == 1
        assert ss._count_in_intervals([{"scanned_at": "bad"}], [(ss._parse_dt("2026-05-02 09:00:00"), ss._parse_dt("2026-05-02 11:00:00"))]) == 0
        conn.close()

    def test_servo_calibrator_headless_methods(self, tmp_path, monkeypatch):
        app = sc.ServoCalibratorApp.__new__(sc.ServoCalibratorApp)
        app.ser = None
        app.ser_lock = threading.Lock()
        app.serial_q = queue.Queue()
        app.last_send_time = {"s1": 0.0, "s2": 0.0, "conv": 0.0}
        app.s1_live_angle = _StubVar(27)
        app.s1_close_angle = _StubVar(27)
        app.s1_open_angle = _StubVar(80)
        app.s2_live_angle = _StubVar(20)
        app.s2_close_angle = _StubVar(20)
        app.s2_open_angle = _StubVar(80)
        app.conv_running = _StubVar(False)
        app.conv_forward = _StubVar(True)
        app.conv_speed_var = _StubVar(0)
        app.conv_pct_text = _StubVar("")
        app.conv_dir_text = _StubVar("")
        app.active_hold_var = _StubVar(True)
        app.port_var = _StubVar("COM6")
        app.port_cb = _StubWidget()
        app.btn_connect = _StubWidget()
        app.lbl_hw_status = _StubWidget()
        app.lbl_conv_status = _StubWidget()
        app.txt_log = _StubWidget()
        app.root = types.SimpleNamespace(after=Mock(), destroy=Mock())

        # _load_config handles missing & corrupt JSON
        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(sc, "CONFIG_FILE", str(cfg_file))
        assert app._load_config()["servo1_close"] == 27
        cfg_file.write_text("{corrupt", encoding="utf-8")
        assert app._load_config()["servo2_close"] == 20
        cfg_file.write_text(json.dumps({"servo1_close": 33}), encoding="utf-8")
        app.config = app._load_config()
        assert app.config["servo1_close"] == 33

        # send_cmd when disconnected -> False, connected -> True, write error -> False
        assert app.send_cmd("STATUS") is False
        fake_ser = MagicMock()
        app.ser = fake_ser
        assert app.send_cmd("STATUS") is True
        fake_ser.write.side_effect = serial.SerialException("fail")
        assert app.send_cmd("STATUS") is False

        # Conveyor & servo helpers
        fake_ser.write.side_effect = None
        app.start_conveyor()
        assert app.conv_speed_var.get() == 200
        assert app.conv_running.get() is True
        app.stop_conveyor()
        assert app.conv_running.get() is False
        app.reverse_conveyor()
        app.set_speed_preset(160)
        assert app.conv_speed_var.get() == 160
        app._nudge_angle(1, app.s1_live_angle, 5)
        assert app.s1_live_angle.get() == 32
        app._toggle_active_hold()
        app.active_hold_var.set(False)
        app._toggle_active_hold()
        app.relax_both_servos()
        app.reset_both_servos()
        assert app.s1_live_angle.get() == 0

        # _handle_serial_data parses CONV/ACK/LIMITS and ignores malformed LIMITS
        app._handle_serial_data("CONV:ON")
        assert app.conv_running.get() is True
        app._handle_serial_data("ACK: CONV_REV Forward=FALSE")
        assert app.conv_forward.get() is False
        app._handle_serial_data("SENSORS:0,0,0|CONV:OFF|SPD:180|LIMITS:25,85,22,82")
        assert app.conv_speed_var.get() == 180
        assert app.s1_close_angle.get() == 25
        assert app.s2_open_angle.get() == 82
        app._handle_serial_data("LIMITS:bad,values")

        # _serial_reader_thread caps oversized buffer and enqueues valid lines
        r_ser = MagicMock()
        r_ser.in_waiting = 1
        r_ser.read.side_effect = [b"A" * 9000, b"CONV:ON\n", serial.SerialException("drop")]
        app.ser = r_ser
        app._serial_reader_thread(r_ser)
        items = []
        while not app.serial_q.empty():
            items.append(app.serial_q.get_nowait())
        assert ("data", "CONV:ON") in items
        assert any(k == "err" for k, _ in items)
        assert ("closed", r_ser) in items

        # disconnect_serial and on_close
        app.disconnect_serial()
        assert app.ser is None
        app.on_close()
        app.root.destroy.assert_called_once()


# ---------------------------------------------------------------------------
# 4. Round 4: servo_calibrator.py, route_tracker.py, station_events.py boost
# ---------------------------------------------------------------------------
class TestServoCalibratorAndRouteTrackerRound4:
    @staticmethod
    def _make_cal_app():
        app = sc.ServoCalibratorApp.__new__(sc.ServoCalibratorApp)
        app.ser = None
        app.ser_lock = threading.Lock()
        app.serial_q = queue.Queue()
        app.last_send_time = {"s1": 0.0, "s2": 0.0, "conv": 0.0}
        app.config = {"port": "COM6"}
        app.s1_live_angle = _StubVar(27)
        app.s1_close_angle = _StubVar(27)
        app.s1_open_angle = _StubVar(80)
        app.s2_live_angle = _StubVar(20)
        app.s2_close_angle = _StubVar(20)
        app.s2_open_angle = _StubVar(80)
        app.conv_running = _StubVar(False)
        app.conv_forward = _StubVar(True)
        app.conv_speed_var = _StubVar(180)
        app.conv_pct_text = _StubVar("")
        app.conv_dir_text = _StubVar("")
        app.active_hold_var = _StubVar(True)
        app.port_var = _StubVar("COM6")
        app.port_cb = _StubWidget()
        app.btn_connect = _StubWidget()
        app.lbl_hw_status = _StubWidget()
        app.lbl_conv_status = _StubWidget()
        app.txt_log = _StubWidget()
        app.root = types.SimpleNamespace(after=Mock(), destroy=Mock())
        return app

    def test_servo_calibrator_controls_save_and_serial_lifecycle(self, tmp_path, monkeypatch):
        app = self._make_cal_app()
        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(sc, "CONFIG_FILE", str(cfg_file))

        # _save_config success & failure
        with patch("booksort.vision.gemini_vision.save_app_config", return_value={"saved": True}) as mock_save:
            assert app._save_config() is True
            mock_save.assert_called_once()
        with patch("booksort.vision.gemini_vision.save_app_config", side_effect=OSError("disk full")):
            assert app._save_config() is False

        # save_and_apply_all both branches (ok / warn)
        with patch.object(app, "_save_config", return_value=True), \
                patch.object(sc.messagebox, "showinfo") as mock_info:
            app.save_and_apply_all()
            mock_info.assert_called_once()
        with patch.object(app, "_save_config", return_value=False), \
                patch.object(sc.messagebox, "showwarning") as mock_warn:
            app.save_and_apply_all()
            mock_warn.assert_called_once()

        # Slider, lock, target angle, and sweep cycle
        app._on_speed_slider_change("150")
        assert "58%" in app.conv_pct_text.get()
        app._on_slider_change(1, "45")
        app._lock_single_servo(1, 45)
        app.lock_both_servos()
        app._apply_target_angle(2, 250, app.s2_live_angle)
        assert app.s2_live_angle.get() == 180

        scheduled = []
        app.root.after = lambda delay, fn=None: scheduled.append(fn) if fn else None
        with patch.object(sc.time, "sleep"):
            app._test_sweep_cycle(1, 25, 85, app.s1_live_angle)
            deadline = time.monotonic() + 2.0
            while len(scheduled) < 4 and time.monotonic() < deadline:
                time.sleep(0.01)
        for fn in scheduled:
            fn()
        assert app.s1_live_angle.get() == 25

        # refresh_ports selection priority: ESP32 VID > saved USB > first USB > saved > first > empty
        p_esp = types.SimpleNamespace(device="COM9", description="USB JTAG", vid=0x303A)
        p_usb = types.SimpleNamespace(device="COM6", description="USB CH340", vid=0x1A86)
        p_bt = types.SimpleNamespace(device="COM3", description="Bluetooth Link", vid=None)
        for ports, saved_port, expected in (
            ([p_bt, p_usb, p_esp], "COM6", "COM9"),
            ([p_bt, p_usb], "COM6", "COM6"),
            ([p_bt, p_usb], "COM99", "COM6"),
            ([p_bt], "COM3", "COM3"),
            ([], "COM6", ""),
        ):
            app.config = {"port": saved_port}
            with patch.object(sc.serial.tools.list_ports, "comports", return_value=ports):
                app.refresh_ports()
            assert app.port_var.get() == expected

        # toggle_serial & connect_serial branches
        app.port_var.set("")
        app.connect_serial()
        assert app.ser is None

        app.port_var.set("COM9")
        fail_ser = MagicMock()
        fail_ser.open.side_effect = serial.SerialException("busy")
        with patch.object(sc.serial, "Serial", return_value=fail_ser):
            app.connect_serial()
        assert app.ser is None

        ok_ser = MagicMock()
        ok_ser.in_waiting = 0
        ok_ser.read.side_effect = serial.SerialException("eof")
        with patch.object(sc.serial, "Serial", return_value=ok_ser), \
                patch.object(sc.threading, "Thread") as mock_th:
            app.toggle_serial()
            assert app.ser is ok_ser
            assert mock_th.call_count == 2
            app.toggle_serial()
            assert app.ser is None

        # _heartbeat_thread sends PING then exits on write error
        hb_ser = MagicMock()
        hb_ser.write.side_effect = [None, serial.SerialException("lost")]
        app.ser = hb_ser
        with patch.object(sc.time, "sleep"):
            app._heartbeat_thread(hb_ser)
        assert hb_ser.write.call_count == 2

        # _poll_serial_q drains data, err, and closed messages
        app.ser = ok_ser
        app.serial_q.put(("data", "CONV:ON"))
        app.serial_q.put(("err", "lost link"))
        app.serial_q.put(("closed", ok_ser))
        app.root.after = Mock()
        app._poll_serial_q()
        assert app.ser is None
        assert app.conv_running.get() is True
        app.root.after.assert_called_once()

    def test_route_tracker_and_station_events_edge_branches(self, monkeypatch):
        # route_tracker edge branches
        clock = [100.0]
        tracker = rt.RouteTracker(ttl_s=10.0, clock=lambda: clock[0])
        tracker.reserve_quota("10A1", "Toán", "1R", op_id="old_q", now=10.0)
        # reserve_quota / reserve_inventory with ttl_s prunes expired entries
        tracker.reserve_quota("10A1", "Lý", "1R", op_id="new_q", now=100.0, ttl_s=10.0)
        assert "old_q" not in tracker.quota_pending
        tracker.reserve_inventory("Hóa", "11", "2R", op_id="inv1", now=100.0, ttl_s=10.0)
        # Malformed entries safely skipped
        tracker.quota_pending["bad"] = ("only_one",)
        tracker.inventory_pending["bad_inv"] = ("only_one",)
        assert tracker.active_quota_counts(now=100.0) == {"10A1": {"Lý": 1}}
        assert tracker.cancel_oldest_for_bin("PASS", reason="NO_MATCH") == []
        # OP_FAIL on inventory entry records last_op_fail_at
        _, inv_item = tracker.finish("inv1", False, reason="OP_FAIL", now=102.0)
        assert inv_item is not None
        assert tracker.recent_op_fail("2R", within_s=5.0, now=104.0) is True

        # resolve_app_route_ttl_s invalid override falls back to FIFO config
        app_bad_ttl = types.SimpleNamespace(route_pending_ttl_s="bad", fifo_to1_ms=5000, fifo_to2_ms=5000)
        assert rt.resolve_app_route_ttl_s(app_bad_ttl) == 25.0

        # _emit_route_log fallback chain
        called = []
        app_fb = types.SimpleNamespace(
            _log_route_event=Mock(side_effect=RuntimeError("nope")),
            log_esp=Mock(side_effect=RuntimeError("nope2")),
            log_ai=lambda m: called.append(m),
        )
        rt._emit_route_log(app_fb, "hello")
        assert called == ["hello"]

        # station_events edge branches
        monkeypatch.setenv(se.DISABLE_ENV, "1")
        bus = se.EventBus(maxsize=8, autostart=False)
        assert bus.flush(timeout=0.1) is True
        for i in range(se._SEEN_ROUTE_LIMIT + 5):
            assert bus._mark_seen(f"uid_{i}") is True
        assert "uid_0" not in bus._seen
        assert bus.note_servo(1) is True
        assert bus.note_servo(9) is False
        assert bus.note_servo("bad") is False
        assert bus.note_sensor("UNKNOWN") is False
        assert se._line_details("OTHER") == {}
        assert se.motion_from_line("SENSORS:0,0,0") is None
        bus.close()
        assert bus.flush(timeout=0.05) is False
