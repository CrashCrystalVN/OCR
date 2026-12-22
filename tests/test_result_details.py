"""Read-only scan details and pinned results."""
from unittest import TestCase
from unittest.mock import Mock
import threading
from booksort.ui import desktop_app as ui


class ResultDetails(TestCase):
    def setUp(self):
        self.app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        self.app._station_outcomes = {}
        self.app._station_reasons = {}
        self.scan = dict(id=18, text="Vật lí 10 " + "nội dung dài " * 80 + "tập cuối",
                         bin="1R", via="EasyOCR", queued=True, op_id="xyz", conf=.92,
                         t_cmd=106, ocr_ms=53, feedback="2R")

    def test_raw_text_and_feedback_preserved(self):
        original = self.scan.copy()
        report = self.app._detail_text(self.scan)
        for part in ("tập cuối", "2R", "1R", "Chưa xác nhận", "53 ms", "106 ms"):
            self.assertIn(part, report)
        self.assertEqual(self.scan, original)

    def test_queued_failure_survives_cache_eviction(self):
        a = self.app
        a._displayed_scan = self.scan
        a._station_pending = {"xyz": 1}
        a.history = [self.scan.copy()]
        a.scans_lock = threading.Lock()
        a._station_events = []
        a._station_revision = 0
        a._display_result = Mock()
        a._station_outcome(("xyz", False, 2, "OP_FAIL"))
        a._station_outcomes.clear()
        a._station_reasons.clear()
        self.assertEqual(a._route_text(self.scan), "ESP báo lỗi")
        self.assertIn("ESP báo lỗi", a._detail_text(self.scan))

    def test_no_window_before_first_scan(self):
        self.app._displayed_scan = None
        self.app._open_result_detail()
        self.assertFalse(hasattr(self.app, "_detail_window"))
