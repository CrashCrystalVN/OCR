"""Offline station regressions. No COM port, camera or persistent library."""
import queue
import threading
import time
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

import numpy as np
from booksort.ui.desktop_app import ModernBookSortApp
from booksort.vision import classification_mixin as pipeline
from booksort.ui.station_monitor import station_summary, source_group


class StationReliability(unittest.TestCase):
    def setUp(self):
        a = self.app = ModernBookSortApp.__new__(ModernBookSortApp)
        a.ui_q, a._serial_tx_q = queue.Queue(), queue.Queue()
        a._station_pending, a._station_outcomes, a._station_early = {}, {}, {}
        a._station_events, a.history = [], []
        a._station_revision = a.scan_seq = a._station_reset_at = 0
        a._history_max = 500
        a._displayed_scan = None
        a.scans_lock, a.ser_lock, a.stats_lock = threading.Lock(), threading.Lock(), threading.Lock()
        a.ser = SimpleNamespace(is_open=True)
        a.stats = {"ok": 0, "fix": 0}
        a.active_mode = "mode1"
        a._append_scan_log = a.log_ai = a._refresh_stats = a.log_esp = lambda *args: None
        a._retrain_ml = lambda: None
        a.store = Mock()
        a.cover_bank = None

    def drain(self):
        a = self.app
        result = None
        while not a.ui_q.empty():
            kind, data = a.ui_q.get_nowait()
            if kind == "route_outcome":
                a._station_outcome(data)
            elif kind == "station_reset":
                a._expire_station_routes(data, reset=True)
            elif kind == "result":
                result = data
                a._track_station_scan(result)
        return result

    def scan(self, i):
        a = self.app
        route = ("1R", "2R", "PASS")[i % 3]
        entry = pipeline._push_job_ctx(a, pipeline._capture_mode_snapshot(a))
        entry[3] = True
        a._current_trigger_ts = time.monotonic() - .15
        try:
            a._commit_book_scan(route, "Toán 10", "EasyOCR", "", .9, 150, "")
        finally:
            pipeline._pop_job_ctx(entry)
        scan = self.drain()
        self.assertEqual(a._serial_tx_q.get_nowait(), route + "@" + scan["op_id"])
        self.assertTrue(scan["from_esp"])
        return scan["op_id"]

    def test_1000_loopback_delayed_duplicate_and_failure(self):
        a = self.app
        ids = []
        for i in range(1000):
            op = self.scan(i)
            ids.append(op)
            if i % 5 == 4:
                for j in reversed(range(i-4, i+1)):
                    ok = j % 10 != 0
                    a._on_esp_line(("OP_DONE:" if ok else "OP_FAIL:") + ids[j])
                    a._on_esp_line("OP_DONE:" + ids[j])
                    self.drain()
                    self.assertEqual(a._station_outcomes[ids[j]][0], "done" if ok else "failed")
        self.assertEqual(len(set(ids)), 1000)
        self.assertEqual(len(a.history), 500)
        self.assertLessEqual(len(a._station_outcomes), 500)
        self.assertFalse(a._station_pending)
        s = station_summary(a.history, a._station_outcomes)
        self.assertEqual(s["counts"], {"done": 90, "failed": 10})
        self.assertGreaterEqual(s["done"], 145)

    def test_disconnect_and_timeout_do_not_turn_into_success(self):
        a = self.app
        op = self.scan(1)
        a._reset_route_tracking("DISCONNECT_SERIAL")
        self.drain()
        op2 = self.scan(2)
        a._expire_station_routes(time.monotonic() + 10000)
        for which in (op, op2):
            a._on_esp_line("OP_DONE:" + which)
            self.drain()
            self.assertEqual(a._station_outcomes[which][0], "failed")

    def test_early_reply(self):
        a = self.app
        a._station_outcome(("x", True, 11))
        scan = dict(id=1, op_id="x", queued=True, trigger_at=10.8)
        a.history.append(scan)
        a._track_station_scan(scan)
        self.assertEqual(a._station_outcomes["x"], ("done", 200))

    def test_feedback_on_selected_scan_only(self):
        a = self.app
        a._displayed_scan = dict(id=5, bin="1R", text="Toán 10", mode_key="mode1")
        a.classification_sync_enabled = True
        a.active_mode = "mode5"
        a.last_scan = dict(id=6, bin="2R", text="Hóa 11")
        with patch("booksort.data.scan_log_mixin.ldb.get_db") as db:
            self.assertTrue(a.label_last(None))
            self.assertFalse(a.label_last("1R"))
            self.assertTrue(a.label_last("2R"))
            self.assertEqual(a.stats, {"ok": 0, "fix": 1})
            self.assertTrue(a.label_last("REJECT"))
            db.return_value.retract_user_pattern.assert_called_once_with("Toán 10", "2R", "mode1")
            self.assertEqual(db.return_value.upsert_learned.call_count, 2)
            self.assertTrue(a.label_last(None))
            self.assertEqual(a.stats, {"ok": 1, "fix": 0})
            self.assertNotIn("feedback", a.last_scan)
            a._displayed_scan = dict(id=7, bin="EMPTY")
            self.assertFalse(a.label_last(None))
            a._displayed_scan = None
            self.assertFalse(a.label_last(None))

    def test_crop_lifetime(self):
        a = self.app
        crop = np.ones((900, 450, 3), dtype=np.uint8)
        row = dict(id=1, bin="PASS")
        pipeline._publish_scan(a, row, crop)
        crop.fill(0)
        image = self.drain()["review_crop"]
        self.assertEqual(image.shape, (720, 360, 3))
        self.assertEqual(image.max(), 1)
        self.assertNotIn("review_crop", row)
        pipeline._publish_scan(a, dict(id=2, bin="EMPTY"), crop)
        self.assertIsNone(self.drain()["review_crop"])

    def test_motion_legacy_and_current(self):
        a = self.app
        for suffix, expected in [("", "UNKNOWN"), ("|MOTION:REVERSE", "REVERSE"), ("|MOTION:PAUSED", "PAUSED")]:
            a._on_esp_line("SENSORS:0,0,0|CONV:ON|Q:2,0" + suffix)
            kind, data = a.ui_q.get_nowait()
            self.assertEqual((kind, data[0], data[2]), ("station_motion", expected, True))
            self.drain()

    def test_summary_excludes_manual_empty_and_unsent(self):
        rows = [dict(bin="1R", from_esp=True, queued=True, t_cmd=500, ocr_ms=180, via="Fast-Rule"),
                dict(bin="EMPTY", t_cmd=20), dict(bin="REJECT", t_cmd=100),
                dict(bin="2R", from_esp=False, t_cmd=15),
                dict(bin="PASS", queued=False, t_cmd=9)]
        s = station_summary(rows)
        self.assertEqual((s["durations"], s["ocr"], s["under"]), ([500], 180, 0))
        self.assertEqual(s["sources"], {"RULE": 1})
        self.assertEqual(source_group("CoverCNN"), "COVER")
        self.assertEqual(source_group("pHash"), "T0_PHASH")
        self.assertEqual(source_group("Gemini"), "T2_CLOUD")

    def test_sqlite_retraction_and_legacy_import(self):
        import tempfile
        import json
        from pathlib import Path
        from booksort.library import db as library_db
        from booksort.ocr.core import LearnStore
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "learned_books.json")
            db = library_db.LibraryDB(str(Path(folder, "library.db")), folder)
            try:
                db.upsert_learned("Toán 10", "1R", mode_key="mode1")
                db.upsert_learned("Toán 10", "2R", mode_key="mode2")
                store = LearnStore(str(path))
                db.retract_user_pattern("Toán 10", "1R", "mode1")
                store.retract_user_pattern("Toán 10", "1R", "mode1")
                self.assertEqual(db.list_learned("mode1"), [])
                self.assertEqual(db.list_learned("mode2")[0]["target_bin"], "2R")
                data = json.loads(path.read_text(encoding="utf8"))
                self.assertEqual(len(data["known"]), 1)
                data["known"]["mode1::toan10"] = {"text": "Toán 10", "bin": "REJECT", "mode": "mode1"}
                path.write_text(json.dumps(data), encoding="utf8")
                db.sync_legacy_files(force=True)
                self.assertEqual(db.list_learned("mode1"), [])
            finally:
                db.close()

    def test_build_separate_output(self):
        import tempfile
        import build_app
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder, patch.object(build_app.subprocess, "run") as run:
            path = Path(folder, "cuda")
            build_app.build_exe(path)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("--distpath")+1], str(path / "dist"))
            with self.assertRaises(FileExistsError):
                build_app.build_exe(path)
