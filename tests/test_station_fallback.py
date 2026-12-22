"""High-confidence Mode 1 retry on a distinct book crop before slow OCR."""
import queue
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from booksort.ui import desktop_app as ui
from booksort.ocr import core as core


class OcrReached(Exception):
    pass


class StationFallback(unittest.TestCase):
    def setUp(self):
        a = self.app = ui.ModernBookSortApp.__new__(ui.ModernBookSortApp)
        a.ai_engine = "fast"
        a.active_mode = "mode1"
        a.config = {"web_lookup": False}
        a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        a.models_ready = threading.Event()
        a.models_ready.set()
        a.tracking_active = False
        a.reader = object()
        a.scan_zone = "bottom"
        a.scan_zone_frac = .5
        a.ui_q = queue.Queue()
        a.log_ai = Mock()
        a.send_cmd = Mock(return_value=True)
        a.scan_seq = 0
        a.last_scan = None
        a.history = []
        a.scans_lock = threading.Lock()
        a._append_scan_log = Mock()
        a.cover_cnn = Mock()
        a._ocr_one = Mock(side_effect=OcrReached)
        self.frame = np.zeros((640, 720, 3), np.uint8)
        self.roi = self.frame[380:590, 100:400]
        self.hit = dict(bin="2R", conf=.95, label="Toán 11")
        a._extract_roi_crop = Mock(return_value=(None, self.roi))
        for stub in [patch.object(core, "extract_non_green_book_crop", return_value=None),
                     patch.object(core, "assess_non_book_offline", return_value={})]:
            stub.start()
            self.addCleanup(stub.stop)

    def test_fast_decision_when_station_misses(self):
        a = self.app
        a.cover_cnn.predict.side_effect = [None, self.hit]
        a._process_book(pre_frame=self.frame)
        self.assertEqual(a.last_scan["bin"], "2R")
        self.assertIs(a.cover_cnn.predict.call_args.args[0], self.roi)
        a._ocr_one.assert_not_called()

    def test_no_second_inference_on_same_area(self):
        a = self.app
        a._extract_roi_crop.return_value = None, self.frame[320:]
        a.cover_cnn.predict.return_value = None
        with self.assertRaises(OcrReached):
            a._process_book(pre_frame=self.frame)
        self.assertEqual(a.cover_cnn.predict.call_count, 1)

    def test_weak_or_generic_result_still_uses_ocr(self):
        for candidate in [dict(self.hit, conf=.89), dict(self.hit, bin="REJECT")]:
            self.app.cover_cnn.predict.side_effect = [None, candidate]
            with self.assertRaises(OcrReached):
                self.app._process_book(pre_frame=self.frame)
        self.app.send_cmd.assert_not_called()


    def test_rapid_second_pass_respects_station(self):
        a = self.app
        a.cover_cnn.predict.return_value = None
        a.ocr_book_budget_s = 2
        a._classify = Mock(return_value=("PASS", "Không có chữ", ""))
        a.store = Mock()
        a.store.lookup.return_value = None
        a._ocr_one = Mock(return_value=dict(text="", conf=0, crop=self.roi, box=None, angles_tried=[]))
        self.frame[:320, :360] = 1
        self.frame[:320, 360:] = 2
        self.frame[320:, :360] = 3
        self.frame[320:, 360:] = 4
        for zone in ("bottom", "top", "left", "right", "full"):
            with self.subTest(zone=zone), patch.object(core, "rapidocr_fallback_read", side_effect=OcrReached) as rapid:
                a.scan_zone = zone
                x, y, w, h = core.get_scan_zone_rect(self.frame, zone, .5)
                expected = self.frame[y:y+h, x:x+w]
                a._ocr_one.return_value["crop"] = expected[:120, :140]
                with self.assertRaises(OcrReached):
                    a._process_book(pre_frame=self.frame)
                fallback = rapid.call_args.kwargs["full_frame"]
                self.assertEqual(fallback.shape, expected.shape)
                np.testing.assert_array_equal(fallback, expected)
        a.send_cmd.assert_not_called()

