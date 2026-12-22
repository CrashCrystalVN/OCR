"""Camera synchronization and Stop & Go capture tests without any hardware."""
import queue
import threading
import time
import unittest
from unittest.mock import Mock

import numpy as np
from booksort.ui import desktop_app as ui


class CameraSampleTests(unittest.TestCase):
    def setUp(self):
        a = self.app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        a.cam_lock = threading.Lock()
        a.cam_run = True
        a._cam_open_seq = 1
        a.cap = None
        a.latest_frame = np.ones((32, 48, 3), np.uint8)
        a.latest_frame_ts = time.monotonic() - 1
        a.frame_id = 1
        a.ui_q = queue.Queue()
        a.trigger_q = queue.Queue()
        a.log_esp = a.log_ai = Mock()
        a.stop_to_capture = True
        a.stop_settle_ms = 40
        a.conveyor_running = True

        def ack(cmd):
            if cmd.startswith("CONV_PAUSE:"):
                a._on_esp_line("PAUSED:" + cmd.split(":")[1])
            return True

        a.send_cmd = Mock(side_effect=ack)

    def tearDown(self):
        a = self.app
        if hasattr(a, "_capture_q"):
            a._capture_q.put(None)
            a._capture_thread.join(2)
            self.assertFalse(a._capture_thread.is_alive())

    def test_frame_and_clock_are_one_snapshot(self):
        a = self.app
        frame, fid, timestamp = a._capture_sharpest_frame_with_ts(max_frames=1)
        self.assertEqual((fid, timestamp), (1, a.latest_frame_ts))
        frame[0] = 0
        self.assertTrue(a.latest_frame.all())

    def test_timeout_does_not_recycle_old_frame(self):
        self.assertEqual(self.app._get_frame_after(1, 0.005), (None, 1))

    def test_wakes_on_new_camera_frame(self):
        a = self.app
        a._camera_sample()
        output = queue.Queue()
        listener = threading.Thread(target=lambda: output.put(a._camera_sample(1, 1)))
        listener.start()
        cap = a.cap = Mock()
        def read():
            if a.frame_id == 1:
                return True, np.full_like(a.latest_frame, 2)
            a.cam_run = False
            return False, None
        cap.read.side_effect = read
        a._cam_loop(cap)
        listener.join(2)
        frame, fid, timestamp = output.get_nowait()
        self.assertEqual((fid, timestamp), (2, a.latest_frame_ts))
        self.assertEqual(frame.min(), 2)

    def test_capture_does_not_cross_reopen(self):
        a = self.app
        def swap(_):
            a._cam_open_seq += 1
            return 55
        a._frame_sharpness_score = swap
        a.scan_zone = "full"
        self.assertIsNone(a._capture_sharpest_frame_with_ts(step_wait_s=.001)[0])

    def test_pre_stop_image_does_not_restart_conveyor(self):
        a = self.app
        a.ref_btn_conv = Mock()
        a._update_station_conveyor = Mock()
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        self.assertEqual([c.args[0].split(":")[0] for c in a.send_cmd.call_args_list],
                         ["CONV_PAUSE", "CONV_OFF"])
        self.assertTrue(a.trigger_q.empty())
        self.assertFalse(a._micro_stop_active)
        a._update_station_conveyor.assert_not_called()
        callbacks = [cb for kind, cb in list(a.ui_q.queue) if kind == "call"]
        self.assertTrue(callbacks)
        callbacks[-1]()
        a._update_station_conveyor.assert_called_once()

    def test_failed_capture_after_ack_does_not_resume(self):
        a = self.app
        a._camera_sample = Mock(side_effect=RuntimeError("camera disconnected"))
        with self.assertLogs("booksort.vision.classification_mixin", level="ERROR"):
            a._enqueue_trigger(from_esp=True)
            a._capture_q.join()
        self.assertNotIn("CONV_ON", [c.args[0] for c in a.send_cmd.call_args_list])
        self.assertTrue(a.trigger_q.empty())
        self.assertFalse(a._micro_stop_active)

    def test_changed_camera_between_trigger_and_capture(self):
        a = self.app
        a.stop_to_capture = False
        def changed():
            a._cam_open_seq += 1
            return a.latest_frame, 2, time.monotonic()
        a._capture_sharpest_frame_with_ts = changed
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        a.send_cmd.assert_called_once_with("CONV_OFF")
        self.assertTrue(a.trigger_q.empty())

    def test_missing_frame_cannot_be_replaced_by_later_book(self):
        a = self.app
        a.stop_to_capture = False
        a.latest_frame = None
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        a.send_cmd.assert_called_once_with("CONV_OFF")


    def test_failed_resume_never_enqueues_route(self):
        a = self.app
        def send(cmd):
            if cmd.startswith("CONV_PAUSE:"):
                a._on_esp_line("PAUSED:" + cmd.split(":")[1])
            return cmd != "CONV_ON"
        a.send_cmd.side_effect = send
        a._camera_sample = lambda **kw: (None, 2, time.monotonic())
        a._capture_sharpest_frame_with_ts = lambda: (a.latest_frame, 2, time.monotonic())
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        self.assertEqual([c.args[0].split(":")[0] for c in a.send_cmd.call_args_list],
                         ["CONV_PAUSE", "CONV_ON", "CONV_OFF"])
        self.assertTrue(a._conveyor_user_stopped)
        self.assertFalse(a._micro_stop_active)

    def test_delayed_trigger_retains_original_mode_and_rules(self):
        a = self.app
        a.stop_to_capture = False
        a.active_mode = "mode1"
        a.custom_rules = {"a": ["original"]}
        def capture():
            a.active_mode = "mode2"
            a.custom_rules["a"].append("new")
            return a.latest_frame, 3, time.monotonic()
        a._capture_sharpest_frame_with_ts = capture
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        item = a.trigger_q.get_nowait()
        snap = a._trigger_mode_snaps[(item[0], item[6], item[2])]
        self.assertEqual(snap.active_mode, "mode1")
        self.assertEqual(snap.custom_rules, {"a": ["original"]})

    def test_non_stop_and_go_capture_exception_requests_conv_off(self):
        a = self.app
        a.stop_to_capture = False
        a._capture_sharpest_frame_with_ts = Mock(side_effect=RuntimeError("camera failed"))
        lock_states = []
        original = a._ui_conv_off

        def checked_conv_off():
            lock_states.append(a._pending_timers_lock.locked())
            return original()

        a._ui_conv_off = checked_conv_off
        with self.assertLogs("booksort.vision.classification_mixin", level="ERROR"):
            a._enqueue_trigger(from_esp=True)
            a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        self.assertEqual([c.args[0] for c in a.send_cmd.call_args_list], ["CONV_OFF"])
        self.assertEqual(lock_states, [False])
        self.assertFalse(getattr(a, "_micro_stop_active", False))
        self.assertFalse(a._pending_timers_lock.locked())
        badges = [p[0] for kind, p in list(a.ui_q.queue) if kind == "badge"]
        self.assertTrue(any("Lỗi chụp ảnh" in text for text in badges))

    def test_manual_capture_exception_keeps_manual_behavior(self):
        a = self.app
        a.stop_to_capture = False
        a._capture_sharpest_frame_with_ts = Mock(side_effect=RuntimeError("camera failed"))
        with self.assertLogs("booksort.vision.classification_mixin", level="ERROR"):
            a._enqueue_trigger()
            a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        a.send_cmd.assert_not_called()
        badges = [p[0] for kind, p in list(a.ui_q.queue) if kind == "badge"]
        self.assertFalse(badges)

    def test_stale_capture_exception_never_stops_new_session(self):
        a = self.app
        a.stop_to_capture = False

        def fail_stale():
            a._capture_session_id = int(getattr(a, "_capture_session_id", 0) or 0) + 1
            raise RuntimeError("stale failure")

        a._capture_sharpest_frame_with_ts = fail_stale
        with self.assertLogs("booksort.vision.classification_mixin", level="ERROR"):
            a._enqueue_trigger(from_esp=True)
            a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        a.send_cmd.assert_not_called()
        badges = [p[0] for kind, p in list(a.ui_q.queue) if kind == "badge"]
        self.assertFalse(badges)

    def test_conv_on_exception_requests_conv_off_and_releases_locks(self):
        a = self.app
        a._micro_stop_lock = threading.Lock()

        def send(cmd):
            if cmd.startswith("CONV_PAUSE:"):
                a._on_esp_line("PAUSED:" + cmd.split(":")[1])
                return True
            if cmd == "CONV_ON":
                raise RuntimeError("serial write failed")
            return True

        a.send_cmd.side_effect = send
        a._camera_sample = lambda **kw: (None, 2, time.monotonic())
        a._capture_sharpest_frame_with_ts = lambda: (a.latest_frame, 2, time.monotonic())
        lock_states = []
        original = a._ui_conv_off

        def checked_conv_off():
            lock_states.append(a._pending_timers_lock.locked())
            return original()

        a._ui_conv_off = checked_conv_off
        with self.assertLogs("booksort.vision.classification_mixin", level="ERROR"):
            a._enqueue_trigger(from_esp=True)
            a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        self.assertEqual([c.args[0].split(":")[0] for c in a.send_cmd.call_args_list],
                         ["CONV_PAUSE", "CONV_ON", "CONV_OFF"])
        self.assertEqual(lock_states, [False])
        self.assertTrue(a._conveyor_user_stopped)
        self.assertFalse(a._micro_stop_active)
        self.assertFalse(a._micro_stop_lock.locked())
        self.assertFalse(a._pending_timers_lock.locked())
        badges = [p[0] for kind, p in list(a.ui_q.queue) if kind == "badge"]
        self.assertTrue(any("chạy lại" in text for text in badges))

