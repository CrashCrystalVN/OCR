import csv
import json
import io
import queue
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from booksort.library import db as ldb
from booksort.ui import desktop_app as ui


class ConveyorRegression(unittest.TestCase):
    def setUp(self):
        a = self.app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        a.trigger_q = queue.Queue()
        a.ui_q = queue.Queue()
        a._pending_timers_lock = threading.Lock()
        a._pending_timers = set()
        a.send_cmd = Mock(return_value=True)
        a.log_ai = Mock()
        a.log_esp = Mock()
        a.conveyor_running = True

    def tearDown(self):
        if hasattr(self.app, "_capture_q"):
            self.app._capture_q.put(None)
            self.app._capture_thread.join(2)
            self.assertFalse(self.app._capture_thread.is_alive())

    def test_capture_waits_for_matching_ack(self):
        a = self.app
        a.stop_to_capture = True
        a.stop_settle_ms = 40
        sent = threading.Event()
        a.send_cmd.side_effect = lambda cmd: sent.set() or True
        a._capture_sharpest_frame_with_ts = Mock(side_effect=lambda: (object(), 1, time.monotonic()))
        a._enqueue_trigger(from_esp=True)
        self.assertTrue(sent.wait(1))
        pause = a.send_cmd.call_args.args[0]
        self.assertTrue(pause.startswith("CONV_PAUSE:"))
        a._on_esp_line("PAUSED:old")
        self.assertFalse(a._pause_wait[1].is_set())
        a._capture_sharpest_frame_with_ts.assert_not_called()
        a._on_esp_line("PAUSED:" + pause.split(":")[1])
        self.assertTrue(a.trigger_q.get(timeout=2)[4])
        a.send_cmd.assert_called_with("CONV_ON")

    def test_timeout_never_resumes(self):
        a = self.app
        a.stop_to_capture = True
        a._capture_sharpest_frame_with_ts = Mock()
        a._enqueue_trigger(from_esp=True)
        a._capture_q.join()
        a._capture_sharpest_frame_with_ts.assert_not_called()
        self.assertEqual([call.args[0].split(":")[0] for call in a.send_cmd.call_args_list],
                         ["CONV_PAUSE", "CONV_OFF"])

    def test_disconnect_cancels_inflight_ocr(self):
        a = self.app
        del a.send_cmd
        a._serial_tx_q = queue.Queue()
        a.ser_lock, a.ser = threading.Lock(), Mock()
        a._active_ai_session = a._capture_session_id = 0
        a.disconnect_serial()
        a._serial_close_thread.join(1)
        a.ser = Mock()
        a._commit_book_scan("1R", "Demo", "Test", "", .9, 90, "test")
        self.assertTrue(a._serial_tx_q.empty())

    def test_stop_preempts_backlog(self):
        a = self.app
        del a.send_cmd
        a._serial_tx_q = queue.Queue()
        a.ser_lock, a.ser = threading.Lock(), Mock()
        for cmd in ("CONV_PAUSE:old", "CONV_ON", "1R"):
            a.send_cmd(cmd)
        a._ui_conv_off()
        a._serial_tx_q.put(None)
        a._serial_tx_worker()
        self.assertEqual(a.ser.write.call_count, 1)
        self.assertTrue(a.ser.write.call_args.args[0].startswith(b"CONV_OFF*"))

    def test_quota_is_confirmed_exactly_once(self):
        from booksort.vision.classification_mixin import _effective_class_rules
        a = self.app
        a.scan_seq = 0
        a.active_mode = "mode6"
        a.class_rules = ui.core.normalize_class_quota_rules(ui.core.DEFAULT_CLASS_QUOTA_RULES)
        a._append_scan_log = Mock()
        def commit():
            a._commit_book_scan("1R", "Vật Lí 10", "Test", "", .9, 90, "test", mode4_subj="Vật Lí")
            return a.send_cmd.call_args.args[0].split("@")[1]
        key = commit()
        self.assertEqual(a.class_rules["done"]["10/1"]["Vật Lí"], 0)
        self.assertEqual(_effective_class_rules(a)["done"]["10/1"]["Vật Lí"], 1)
        a._on_esp_line("OP_FAIL:" + key)
        self.assertEqual(_effective_class_rules(a)["done"]["10/1"]["Vật Lí"], 0)
        key = commit()
        with patch.object(ui.core, "apply_class_rules_to_modes"):
            a._on_esp_line("OP_DONE:" + key)
            a._on_esp_line("OP_DONE:" + key)
        self.assertEqual(a.class_rules["done"]["10/1"]["Vật Lí"], 1)

    def test_status_and_micro_stop(self):
        a = self.app
        a._on_esp_line("CONV:OFF")
        self.assertFalse(a.conveyor_running)
        a._on_esp_line("CONV:ON")
        a._micro_stop_active = True
        a._on_esp_line("CONV:OFF")
        self.assertTrue(a.conveyor_running)
        self.assertEqual(list(a.ui_q.queue), [("conv", False), ("conv", True)])

    def test_serial_timeout_preserves_fragment(self):
        a = self.app
        a._serial_heartbeat = Mock()
        ser = Mock(is_open=True)
        ser.readline.side_effect = [b"CON", b"", b"V:OFF\r\n", OSError()]
        a._serial_reader(ser)
        self.assertFalse(a.conveyor_running)

    def test_fifo_despite_delay_change(self):
        a = self.app
        a._capture_sharpest_frame_with_ts = Mock(return_value=(object(), 1, 1))
        a.capture_delay_ms = 80
        a._enqueue_trigger(100, True)
        a.capture_delay_ms = 0
        a._enqueue_trigger(101, True)
        self.assertEqual([a.trigger_q.get(timeout=2)[0] for _ in range(2)], [100, 101])

    def test_reject_during_capture(self):
        a = self.app
        def acknowledge(cmd):
            if cmd.startswith("CONV_PAUSE:"):
                a._on_esp_line("PAUSED:" + cmd.split(":")[1])
            return True
        a.send_cmd.side_effect = acknowledge
        a.stop_to_capture = True
        a.stop_settle_ms = 40
        entered, release = threading.Event(), threading.Event()

        def capture():
            entered.set()
            release.wait(2)
            return None, 1, 1

        a._capture_sharpest_frame_with_ts = capture
        a._enqueue_trigger(from_esp=True)
        self.assertTrue(entered.wait(1))
        a._reject_block_until = time.monotonic() + 4
        self.assertEqual(a._clear_pending_triggers(), 1)
        release.set()
        a._capture_q.join()
        self.assertTrue(a.trigger_q.empty())
        self.assertEqual([c.args[0].split(":")[0] for c in a.send_cmd.call_args_list], ["CONV_PAUSE", "CANCEL"])

    def test_shutdown_stops_before_disconnect_and_drains_io(self):
        a = self.app
        a.root = Mock()
        callbacks = queue.Queue()
        a.root.after.side_effect = lambda _, fn: callbacks.put(fn)
        a.ser = Mock()
        a.ser_lock = threading.Lock()
        a._save_config = Mock()
        a.close_camera = Mock()
        order = []
        a.ser.write.side_effect = lambda packet: order.append(packet)
        a.disconnect_serial = lambda: order.append("disconnect")
        a._io_q = queue.Queue()
        a._write_scan_log_sync = lambda *args: order.append("scan")
        a._io_thread = threading.Thread(target=a._io_worker, daemon=True)
        a._io_thread.start()
        a._ai_thread = threading.Thread(target=lambda: (time.sleep(.05), a._io_q.put(({}, None, ""))))
        a._ai_thread.start()
        with patch("booksort.web.server_app.stop_dashboard_server"), patch.object(ui.phone_cam, "stop_phone_cam_servers"), \
                patch("booksort.vision.slims_bg_worker.get_slims_bg_pool"), \
                patch.object(ldb, "close_shared_db", side_effect=lambda: order.append("close")):
            a.on_close()
            deadline = time.monotonic() + 3
            while not a.root.destroy.called and time.monotonic() < deadline:
                time.sleep(.01)
                callbacks.get(timeout=1)()
        self.assertTrue(order[0].startswith(b"CONV_OFF*"))
        self.assertLess(order.index("disconnect"), order.index("close"))
        self.assertLess(order.index("scan"), order.index("close"))
        a.root.destroy.assert_called_once()


class LibraryRegression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dbs = [ldb.LibraryDB(str(Path(tmp.name) / "test.db"), tmp.name) for _ in range(2)]
        for db in self.dbs:
            self.addCleanup(db.close)
        self.db = self.dbs[0]

    def parallel(self, operation):
        barrier = threading.Barrier(2)
        def run(db):
            barrier.wait(timeout=3)
            return operation(db)
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, self.dbs))

    def test_repeated_seed_and_real_book(self):
        self.db.create_book({"title": "Sample"})
        rows = self.parallel(lambda db: db.ensure_seed_book({"title": "Sample"}))
        self.assertEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(self.db._connect().execute("SELECT COUNT(*) FROM books").fetchone()[0], 2)

    def test_same_scan_two_connections(self):
        row = self.db.record_scan({"text": "Sample"})
        books = self.parallel(lambda db: db.save_scan_as_book(row["id"]))
        self.assertEqual(books[0]["id"], books[1]["id"])
        self.assertEqual(self.db.get_book(books[0]["id"])["total_copies"], 1)

    def test_last_copy_and_metadata(self):
        book = self.db.create_book({"title": "Sample", "isbn": "9780306406157"})
        def loan(db):
            try:
                db.create_loan({"book_id": book["id"], "borrower_name": "Test"})
                return True
            except ValueError:
                return False
        self.assertEqual(sum(self.parallel(loan)), 1)
        result = self.db.update_book(book["id"], {"title": "Edited", "isbn": ""})
        self.assertFalse(result["isbn"])
        self.assertEqual(result["available_copies"], 0)
        self.assertEqual(result["edition_key"], "edited||")

    def test_return_once_across_connections(self):
        book = self.db.create_book({"title": "Sample", "total_copies": 2})
        loans = [self.db.create_loan({"book_id": book["id"], "borrower_name": "Test"}) for _ in range(2)]
        def do_return(db):
            try:
                db.return_loan(loans[0]["id"])
                return True
            except ValueError:
                return False
        self.assertEqual(sum(self.parallel(do_return)), 1)
        self.assertEqual(self.db.get_book(book["id"])["available_copies"], 1)

    def test_all_loans_exported(self):
        book = self.db.create_book({"title": "Sample", "total_copies": 202})
        for _ in range(202):
            self.db.create_loan({"book_id": book["id"], "borrower_name": "Test"})
        self.assertEqual(len(self.db.list_loans()), 200)
        rows = csv.reader(io.StringIO(self.db.export_loans_csv().decode("utf-8-sig")))
        self.assertEqual(len(list(rows)), 203)

    def test_nested_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.db.transaction(immediate=True):
                self.db.create_book({"title": "Rollback"})
                raise RuntimeError
        self.assertEqual(self.dbs[1]._connect().execute("SELECT COUNT(*) FROM books").fetchone()[0], 0)

    def test_slims_repeat_save(self):
        a = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        a._slims_batch_lock = threading.Lock()
        info = {"title": "Mathematics", "save_uid": "scan_test"}
        with patch.object(ldb, "get_db", return_value=self.db), patch.object(ui.core, "BASE_DIR", self.db.base_dir):
            first = a._save_slims_info_to_db(info)
            second = a._save_slims_info_to_db(dict(info))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["total_copies"], 1)

    def test_parallel_slims_same_uid(self):
        from booksort.library import digitization as ld
        rows = self.parallel(lambda db: ld.save_slims_book_to_db(db, {"title":"Test"}, save_uid="same"))
        self.assertEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(self.db._connect().execute("SELECT count(*) FROM books").fetchone()[0], 1)

    def test_parallel_copies_and_registry(self):
        from booksort.library import digitization as ld
        def save(db, code):
            return ld.save_slims_book_to_db(db, {"title":"Test", "isbn":"9780306406157"},
                                            {"dkcb_first":code}, save_uid=code)
        first = save(self.db, "GK00001")
        self.db.create_loan({"book_id":first["id"], "borrower_name":"Test"})
        self.parallel(lambda db: save(db, "GK00002" if db is self.db else "GK00003"))
        book = self.db.get_book(first["id"])
        self.assertEqual((book["total_copies"],book["available_copies"]), (3,2))
        linked = self.db._connect().execute("SELECT count(*) FROM dkcb_registry WHERE book_id=?", (book["id"],))
        self.assertEqual(linked.fetchone()[0], 3)
        with self.assertRaises(ValueError):
            ld.save_slims_book_to_db(self.db, {"title":"Other"}, {"dkcb_first":"GK00002"}, save_uid="other")
        self.assertIsNone(self.db.get_book_by_save_op("other"))

    def test_inventory_mirror_waits_for_commit(self):
        self.db._mirror_inventory_json()
        path = Path(self.db.base_dir) / "inventory.json"
        orig = path.read_bytes()
        data = {"title":"Book", "subject":ldb.DEFAULT_SUBJECTS[0], "grade":"10"}
        with self.assertRaises(RuntimeError):
            with self.db.transaction(immediate=True):
                self.db.create_book(data)
                raise RuntimeError
        self.assertEqual(path.read_bytes(), orig)
        with self.db.transaction(immediate=True):
            self.db.create_book(data)
        self.assertEqual(json.loads(path.read_text(encoding="utf8"))[data["subject"]]["10"], 1)

    def test_web_slims_repeat(self):
        from booksort.web import server_app as dashboard_server
        client = dashboard_server.create_app(self.db).test_client()
        body = {"slims_record":{"title":"Repeat"}, "save_uid":"request1"}
        rows = [client.post("/api/slims/save_record", json=body).get_json() for _ in range(2)]
        self.assertEqual(rows[0]["saved_book"]["id"], rows[1]["saved_book"]["id"])
        self.assertEqual(rows[0]["allocated"]["dkcb_first"], rows[1]["allocated"]["dkcb_first"])

    def test_late_isbn_and_resave(self):
        from booksort.library import digitization as ld
        a = ld.save_slims_book_to_db(self.db, {"title":"Sample"}, save_uid="a")
        b = ld.save_slims_book_to_db(self.db, {"title":"Sample", "isbn":"9780306406157"}, save_uid="a")
        self.assertEqual((a["id"], "9780306406157"), (b["id"], b["isbn"]))
        scan = self.db.record_scan({"text":"Other"})
        self.db.save_scan_as_book(scan["id"], {"author":"Author", "isbn":"9780140328721"})
        book = self.db.save_scan_as_book(scan["id"])
        self.assertEqual((book["author"], book["edition_key"]), ("Author", "9780140328721"))

    def test_existing_isbn_web_save_uses_request_uid(self):
        from booksort.web import server_app as dashboard_server
        client = dashboard_server.create_app(self.db).test_client()
        for idx, isbn in enumerate(["9780306406157", "9780140328721"]):
            book = self.db.create_book({"title":"Book", "isbn":isbn})
            key = f"update-{idx}"
            body = {"slims_record":{"title":"Edited"}, "isbn":isbn, "save_uid":key}
            response = client.post("/api/slims/save_record", json=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.db.get_book_by_save_op(key)["id"], book["id"])
