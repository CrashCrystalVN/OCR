"""Interaction regressions using isolated state and fake I/O."""
import time
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from booksort.ui import desktop_app as ui


class OperatorControls(unittest.TestCase):
    def setUp(self):
        a = self.app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        a.cam_lock = threading.Lock()
        a.latest_frame = np.ones((120, 180, 3), dtype=np.uint8)
        a.cam_run, a.frame_id, a.latest_frame_ts = True, 1, time.monotonic()
        a.root = Mock()
        a.ui_q = queue.Queue()
        a._active_page = "operate"
        a._station_connected, a.conveyor_running = True, False
        a._station_camera_state = "live"
        a._serial_connect_seq = 3
        a._review_pinned = False
        a._station_manual_buttons = [Mock()]
        a.ref_btn_scan, a.ref_btn_conv = Mock(), Mock()
        a._last_slims_info = {"title": "Toán 10"}
        a._run_slims_scan_async = Mock()
        a.send_cmd = Mock(return_value=True)
        a.log_esp = Mock()
        a._enqueue_trigger = Mock()
        a._bind_hotkeys()
        self.keys = {x.args[0]: x.args[1] for x in a.root.bind.call_args_list}
        self.event = SimpleNamespace(widget=None, keysym="1", state=0)

    @patch("booksort.ui.desktop_app.messagebox")
    def test_no_old_frames_in_slims(self, dialogs):
        a = self.app
        a._active_page = "slims"
        a.latest_frame_ts -= 60
        a._slims_scan_camera()
        a._slims_merge_camera()
        self.keys["<space>"](self.event)
        a._run_slims_scan_async.assert_not_called()

    @patch("booksort.ui.desktop_app.messagebox")
    def test_slims_one_job_per_camera_frame(self, dialogs):
        a = self.app
        a._slims_scan_camera()
        a._slims_scan_camera()
        self.assertEqual(a._run_slims_scan_async.call_count, 1)
        a.frame_id += 1
        a._slims_merge_camera()
        self.assertEqual(a._run_slims_scan_async.call_count, 2)
        self.assertTrue(a._run_slims_scan_async.call_args.kwargs["merge_with_last"])
        a.cam_run = False
        a.frame_id += 1
        a._slims_scan_camera()
        self.assertEqual(a._run_slims_scan_async.call_count, 2)

    def test_review_does_not_control_current_book(self):
        a = self.app
        a._review_pinned = True
        for key in ["1", "2", "p", "R", "<space>"]:
            self.keys[key](self.event)
        a.send_cmd.assert_not_called()
        a._enqueue_trigger.assert_not_called()

    def test_autorepeat_does_not_move_multiple_books(self):
        for _ in range(5):
            self.keys["1"](self.event)
        self.app.send_cmd.assert_called_once_with("M1R")
        self.keys["<KeyRelease>"](self.event)
        self.keys["1"](self.event)
        self.assertEqual(self.app.send_cmd.call_count, 2)

    def test_pending_start_and_stop(self):
        a = self.app
        a.toggle_conveyor()
        a.toggle_conveyor()
        a._ui_conv_on()
        a.send_cmd.assert_called_once_with("CONV_ON")
        a._ui_conv_off()
        self.assertEqual(a.send_cmd.call_args.args, ("CONV_OFF",))
        self.assertTrue(a._conveyor_user_stopped)
        self.assertFalse(a._manual_route("M1R"))

    def test_expiry_and_new_connection(self):
        a = self.app
        a._ui_conv_on()
        now = time.monotonic()
        a._accept_conveyor_status(True, now, 2)
        self.assertIsNotNone(a._operator_pending)
        a._expire_operator_request(now + 5)
        self.assertEqual(a.send_cmd.call_args.args, ("STATUS",))
        a._ui_conv_on()
        self.assertEqual(a.send_cmd.call_count, 2)
        self.assertFalse(a._manual_route("M1R"))
        a._accept_conveyor_status(False, now + 6, 3)
        self.assertIsNone(a._operator_pending)
        self.assertTrue(a._manual_route("M1R"))

    def test_unsent_start_does_not_change_user_stop(self):
        a = self.app
        a._conveyor_user_stopped = True
        a.send_cmd.return_value = False
        a._ui_conv_on()
        self.assertTrue(a._conveyor_user_stopped)
        self.assertIsNone(getattr(a, "_operator_pending", None))

    def _assert_failed_motion_holds_lock(self, starting, failure):
        a = self.app
        a._conveyor_user_stopped = True
        a.ser = Mock()
        if isinstance(failure, BaseException):
            a.send_cmd = Mock(side_effect=failure)
        else:
            a.send_cmd = Mock(return_value=failure)
        result = a._ui_conv_on() if starting else a._ui_conv_off()
        self.assertFalse(result)
        self.assertIsNone(a._operator_pending)
        self.assertTrue(a._operator_uncertain)
        command = "CONV_ON" if starting else "CONV_OFF"
        a.send_cmd.assert_called_once_with(command)
        self.assertTrue(a._conveyor_user_stopped)
        a.ser.write.assert_not_called()
        a.ser.flush.assert_not_called()
        check_after = a._operator_check_after
        a._accept_conveyor_status(starting, check_after - 10, 3)
        self.assertTrue(a._operator_uncertain)
        a._accept_conveyor_status(starting, check_after, 3)
        self.assertTrue(a._operator_uncertain)
        a._accept_conveyor_status(starting, check_after + 1, 2)
        self.assertTrue(a._operator_uncertain)
        a.send_cmd.reset_mock()
        self.assertFalse(a._ui_conv_on())
        a.send_cmd.assert_not_called()
        a._accept_conveyor_status(starting, check_after + 1, 3)
        self.assertFalse(a._operator_uncertain)
        self.assertIsNone(a._operator_pending)

    def test_failed_start_false_and_raised_keep_lock_until_fresh_status(self):
        for failure in (False, OSError("serial write failed")):
            with self.subTest(failure=failure):
                self.setUp()
                self._assert_failed_motion_holds_lock(True, failure)

    def test_failed_stop_false_and_raised_keep_lock_until_fresh_status(self):
        for failure in (False, OSError("serial write failed")):
            with self.subTest(failure=failure):
                self.setUp()
                self._assert_failed_motion_holds_lock(False, failure)

    def test_expiry_status_send_exception_keeps_uncertain_state(self):
        a = self.app
        self.assertTrue(a._ui_conv_on())
        now = time.monotonic()
        a.send_cmd = Mock(side_effect=OSError("serial write failed"))
        a._expire_operator_request(now + 5)
        a.send_cmd.assert_called_once_with("STATUS")
        self.assertIsNone(a._operator_pending)
        self.assertTrue(a._operator_uncertain)
        self.assertEqual(a._operator_check_after, now + 5)
        a._accept_conveyor_status(True, now + 5, 3)
        self.assertTrue(a._operator_uncertain)
        a._accept_conveyor_status(True, now + 6, 3)
        self.assertFalse(a._operator_uncertain)

    def test_reset_send_exception_keeps_uncertain_state(self):
        a = self.app
        a.ser = Mock()
        a.send_cmd = Mock(side_effect=OSError("serial write failed"))
        a._ui_reset_esp()
        a.send_cmd.assert_called_once_with("RESET")
        a.ser.write.assert_not_called()
        a.ser.flush.assert_not_called()
        self.assertTrue(a._conveyor_user_stopped)
        self.assertIsNone(a._operator_pending)
        self.assertTrue(a._operator_uncertain)
        check_after = a._operator_check_after
        a._accept_conveyor_status(False, check_after - 10, 3)
        self.assertTrue(a._operator_uncertain)
        a._accept_conveyor_status(False, check_after, 3)
        self.assertTrue(a._operator_uncertain)
        a._accept_conveyor_status(False, check_after + 1, 3)
        self.assertFalse(a._operator_uncertain)

    def test_manual_scan_when_camera_stalled(self):
        self.app.latest_frame_ts -= 60
        self.keys["<space>"](self.event)
        self.app._enqueue_trigger.assert_not_called()

    def test_slower_old_result_cannot_replace_latest_form(self):
        a = self.app
        del a._run_slims_scan_async
        a._slims_jobs = Mock()
        a._slims_inflight = a._slims_batch_saved = 0
        a._slims_batch_lock = threading.Lock()
        a._slims_save_btn, a.slims_badge_lbl = Mock(), Mock()
        a._render_slims_result = Mock()
        a._save_slims_info_to_db = Mock(return_value={"id": 8})
        a._debounce_ui = Mock()
        a.log_ai = Mock()
        a._update_slims_queue_label = Mock()

        def classify(img_bgr, on_partial, **_):
            title = str(img_bgr[0, 0, 0])
            on_partial({"title": title})
            return {"title": title}

        with patch("booksort.library.digitization.InvoiceBatchManager") as manager, \
                patch("booksort.library.digitization.digitize_book_image", side_effect=classify), \
                patch.object(ui.gv, "load_app_config", return_value={}):
            manager.return_value.get_state.return_value = {}
            for index in range(1, 3):
                a._run_slims_scan_async(a.latest_frame * index, str(index), auto_save=True)
            self.assertTrue(a._slims_busy)
            a._slims_save_last()
            self.assertFalse(a._save_slims_info_to_db.called)
            for submit in reversed(a._slims_jobs.submit.call_args_list):
                submit.args[0]()
            while not a.ui_q.empty():
                kind, callback = a.ui_q.get_nowait()
                if kind == "call":
                    callback()
        self.assertEqual(a._slims_batch_saved, 2)
        self.assertEqual(a._slims_inflight, 0)
        self.assertFalse(a._slims_busy)
        a._render_slims_result.assert_called_once()
        self.assertEqual(a._render_slims_result.call_args.args[0]["title"], "2")

    def test_file_loading_does_not_decode_images_on_tk_thread(self):
        a = self.app
        a.slims_batch_auto_switch = Mock()
        with patch.object(ui.filedialog, "askopenfilenames", return_value=("a.jpg", "b.jpg")), \
                patch.object(ui.np, "fromfile") as read:
            a._slims_scan_file()
            read.assert_not_called()
        self.assertEqual([call.args[0] for call in a._run_slims_scan_async.call_args_list], ["a.jpg", "b.jpg"])

    def test_report_does_not_overwrite_pending_slider_changes(self):
        a = self.app
        a._debounce_jobs = {"conveyor_speed": 1, "s2_delay_ms": 2}
        report = {"spd": 80, "sdly": [42, 32], "flt": 33}
        self.assertEqual(a._filter_hardware_report(report), {"flt": 33})
        a._debounce_jobs.clear()
        self.assertEqual(a._filter_hardware_report(report), report)

    def test_inventory_exceptions_skip_other_modes_and_confirmed(self):
        a = self.app
        a.scans_lock = threading.Lock()
        a._station_outcomes = {"a": ("failed", None), "b": ("done", 200)}
        a.history = [
            dict(id=1, bin="1R", mode_key="mode4", op_id="a", queued=True),
            dict(id=2, bin="1R", mode_key="mode4", op_id="b", queued=True),
            dict(id=3, bin="PASS", mode_key="mode4", queued=False),
            dict(id=4, bin="EMPTY", mode_key="mode4", queued=False),
            dict(id=5, bin="PASS", mode_key="mode1", queued=False),
        ]
        self.assertEqual([x["id"] for x in a._inventory_exceptions()], [3, 1])

    def test_concurrent_ui_conv_off_with_operator_state_is_thread_safe(self):
        a = self.app
        self.assertNotIn("_operator_state_lock", a.__dict__)
        errors = []
        barrier = threading.Barrier(3)

        def bg_off():
            try:
                barrier.wait(timeout=2.0)
                for _ in range(40):
                    a._ui_conv_off()
            except Exception as exc:
                errors.append(exc)

        def bg_status():
            try:
                barrier.wait(timeout=2.0)
                for i in range(40):
                    a._accept_conveyor_status(False, time.monotonic() + i, a._serial_connect_seq)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=bg_off)
        t2 = threading.Thread(target=bg_status)
        t1.start()
        t2.start()
        barrier.wait(timeout=2.0)
        for _ in range(40):
            a._ui_conv_on()
            a._expire_operator_request(time.monotonic() + 10.0)
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertIsInstance(a._operator_lock(), type(threading.RLock()))
        self.assertFalse(a._operator_lock()._is_owned() if hasattr(a._operator_lock(), "_is_owned") else False)
