# -*- coding: utf-8 -*-
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.ocr import core as core

_PREV_DISABLE_REAL_DB = None


def setUpModule():
    global _PREV_DISABLE_REAL_DB
    _PREV_DISABLE_REAL_DB = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
    os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"


def tearDownModule():
    if _PREV_DISABLE_REAL_DB is None:
        os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
    else:
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = _PREV_DISABLE_REAL_DB


class _FakeReader:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def readtext(self, img, detail=1, paragraph=False):
        idx = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[idx]


class TestRealWorldLessonsFixes(unittest.TestCase):
    def test_1_roi_rejects_small_inner_box_and_ocr_falls_back_to_full_frame(self):
        # Tạo ảnh 500x500 có 1 ô vuông nhỏ 15% diện tích ở giữa (190x190 -> ~14.4%)
        frame = np.full((500, 500, 3), 235, dtype=np.uint8)
        frame[155:345, 155:345] = 30
        box = core.find_book_roi(frame)
        self.assertIsNone(box, "Không được bắt nhầm ô minh họa nhỏ <30% khung hình thành khung sách")

        # Nếu ROI cắt nhỏ bị OCR rỗng nhưng full_frame đọc được tiêu đề -> tự fallback cứu được
        small_crop = frame[100:250, 100:250]  # < 90% full_frame
        reader = _FakeReader([
            [],  # crop 0° enh
            [],  # crop 0° raw
            [],  # crop 180°
            [],  # crop 270°
            [],  # crop 90°
            [([[0, 0], [100, 0], [100, 30], [0, 30]], "Toán 10 Tập 1", 0.91)],  # full_frame 0°
        ])
        res = core.ocr_book_crop(reader, small_crop, mode_key="mode1", full_frame=frame)
        self.assertTrue(res["used_full_fallback"])
        self.assertIn("toan 10", core.strip_accents(res["text"]).lower())
        self.assertEqual(res["debug_code"], "OK")

    def test_2_noise_single_char_high_conf_filtered_and_cannot_beat_real_words(self):
        self.assertFalse(core.is_meaningful_ocr_text("4", "mode1"))
        self.assertFalse(core.is_meaningful_ocr_text("8 !", "mode1"))
        self.assertFalse(core.is_meaningful_ocr_text("@", "mode1"))
        self.assertTrue(core.is_meaningful_ocr_text("Toán 10", "mode1"))
        self.assertTrue(core.is_meaningful_ocr_text("Vật Lí 10", "mode1"))
        self.assertTrue(core.is_meaningful_ocr_text("The Power House", "mode1"))

        crop = np.full((300, 300, 3), 200, dtype=np.uint8)
        # Góc 0° đọc ra '4' với độ tự tin ảo 92%, nhưng góc 180° đọc ra tên sách thật 68% -> phải chọn tên sách thật!
        reader_beat = _FakeReader([
            [([[0, 0], [10, 0], [10, 10], [0, 10]], "4", 0.92)],  # 0° enh (nhiễu)
            [([[0, 0], [10, 0], [10, 10], [0, 10]], "4", 0.90)],  # 0° raw (nhiễu)
            [([[0, 0], [100, 0], [100, 30], [0, 30]], "The Power House", 0.68)],  # 180° (chữ thật)
            [],
            [],
        ])
        res_beat = core.ocr_book_crop(reader_beat, crop, mode_key="mode1")
        self.assertIn("power house", res_beat["text"].lower())
        self.assertEqual(res_beat["angle_used"], 180)
        self.assertEqual(res_beat["debug_code"], "OK")

        # Nếu mọi góc đều chỉ ra nhiễu 1 ký tự -> lọc sạch ra rỗng với mã ERR_OCR_NOISE
        reader_noise = _FakeReader([[([[0, 0], [10, 0], [10, 10], [0, 10]], "@", 0.85)]])
        res_noise = core.ocr_book_crop(reader_noise, crop, mode_key="mode1")
        self.assertEqual(res_noise["text"], "")
        self.assertEqual(res_noise["conf"], 0.0)
        self.assertEqual(res_noise["debug_code"], "ERR_OCR_NOISE")

    def test_3_hybrid_mode_skips_gemini_when_strong_and_rescues_when_empty(self):
        # Import cục bộ để không ảnh hưởng kiểm tra cách ly easyocr trong test_gemini_vision
        from booksort.ui import desktop_app as ui_modern
        # Kiểm tra logic nhánh Hybrid bằng mock nhẹ không cần mở cửa sổ GUI
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.gemini_api_key = "fake-test-key"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.enable_phash_cache = True
        sent = []
        logs = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: logs.append(msg)
        app._append_scan_log = lambda scan, crop=None: None
        frame = np.zeros((320, 320, 3), dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)
        app._get_frame_after = lambda fid, t: (None, fid)

        # Ca A: EasyOCR đọc rõ "Toán 10 Tập 1" -> KHÔNG được gọi Gemini
        app._ocr_one = lambda fr, custom_roi=None: {"text": "Toán 10 Tập 1", "conf": 0.92, "crop": fr, "box": None}
        with patch.object(ui_modern.gv, "classify_image_with_gemini") as mock_gem:
            app._process_book()
            mock_gem.assert_not_called()
            self.assertEqual(sent[-1], "1R")

        # Ca B: EasyOCR ra rỗng -> Hybrid PHẢI tự cứu bằng Gemini (roi_mode="full")
        app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}
        with patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={
                "ok": True, "bin": "2R", "title": "Ngữ Văn 11 Tập 2",
                "category": "SGK Ngữ Văn 11", "confidence": 0.95, "crop": frame,
            },
        ) as mock_gem:
            app._process_book()
            mock_gem.assert_called_once()
            self.assertEqual(mock_gem.call_args.kwargs.get("roi_mode"), "full")
            self.assertEqual(sent[-1], "2R")
            self.assertIn("Hybrid→Gemini", app.last_scan["via"])

        # Ca C: EasyOCR conf thấp (0.36) nhưng ĐÃ khớp Fast-Rule ('fl lịch sử 11' -> 2R) -> KHÔNG được gọi Gemini
        app._ocr_one = lambda fr, custom_roi=None: {"text": "fl lịch sử 11", "conf": 0.36, "crop": fr, "box": None}
        with patch.object(ui_modern.gv, "classify_image_with_gemini") as mock_gem_fast:
            app._process_book()
            mock_gem_fast.assert_not_called()
            self.assertEqual(sent[-1], "2R")
            self.assertEqual(app.last_scan["via"], "Fast-Rule")

    def test_4_auto_offline_circuit_breaker_and_esp32_safety_alerts(self):
        from booksort.ui import desktop_app as ui_modern
        from booksort.web import server_app as dash

        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.gemini_api_key = "fake-key"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 5.0
        app.active_mode = "mode1"
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.conveyor_running = True
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app._gemini_fail_threshold = 2
        app._gemini_cooldown_sec = 60.0
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.send_cmd = lambda cmd: None
        logs = []
        app.log_ai = lambda msg: logs.append(msg)
        app.log_esp = lambda msg: logs.append(msg)
        app._append_scan_log = lambda scan, crop=None: None
        frame = np.zeros((320, 320, 3), dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)
        app._get_frame_after = lambda fid, t: (None, fid)
        app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}

        # 2 lần Gemini lỗi liên tiếp -> bật Circuit Breaker -> lần thứ 3 KHÔNG gọi mạng nữa
        with patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={"ok": False, "error": "Timeout", "bin": "PASS"},
        ) as mock_gem:
            app._process_book()
            app._process_book()
            self.assertTrue(app._is_gemini_circuit_open())
            app._process_book()
            self.assertEqual(mock_gem.call_count, 2, "Lần 3 phải tự bỏ qua Gemini để băng tải không khựng")

        # Kiểm tra ESP32 V2.1 cảnh báo FIFO timeout, kẹt cảm biến & ESTOP
        app._on_esp_line("WARN:FIFO_TIMEOUT_1R")
        app._on_esp_line("WARN:SENSOR_STUCK_2R")
        app._on_esp_line("STATE:ESTOP")
        self.assertFalse(app.conveyor_running)
        self.assertTrue(any("ERR_HW_FIFO_TIMEOUT" in m for m in logs))
        self.assertTrue(any("ERR_HW_SENSOR_JAM" in m for m in logs))

        # Kiểm tra Dashboard payload & CSV export (tuyệt đối không lộ API key)
        payload = dash.build_dashboard_payload()
        self.assertNotIn("gemini_api_key", payload["config"])
        self.assertIn("safety", payload)
        self.assertIn("cloud_saved_pct", payload["kpi"])
        inv_csv = dash.build_inventory_csv_bytes().decode("utf-8-sig")
        self.assertIn("TỔNG KHO THƯ VIỆN", inv_csv)
        scans_csv = dash.build_scans_csv_bytes().decode("utf-8-sig")
        self.assertIn("Nội dung OCR", scans_csv)

    def test_5_ocr_garbage_diacritics_latency_budget_and_structured_errors(self):
        import time
        from booksort.core import debug_logger as dbglog

        # 1. Loại bỏ ký tự rác (@, ~, ^) và khôi phục dấu tiếng Việt cho NXB/Tác giả/Tên sách
        cleaned = core.fix_ocr_typos("@ngu van 10 ~ nha xuat ban giao duc viet nam ^ tong chu bien")
        self.assertNotIn("@", cleaned)
        self.assertNotIn("~", cleaned)
        self.assertIn("ngữ văn 10", cleaned)
        self.assertIn("nhà xuất bản giáo dục việt nam", cleaned)
        self.assertIn("tổng chủ biên", cleaned)

        # 2. Ngân sách thời gian cứng max_sec ngăn chặn treo gần 9s timeout
        class SlowEmptyReader:
            def __init__(self):
                self.calls = 0

            def readtext(self, img, detail=1, paragraph=False):
                self.calls += 1
                time.sleep(0.35)
                return []

        slow_reader = SlowEmptyReader()
        dummy = np.full((300, 220, 3), 200, dtype=np.uint8)
        t0 = time.perf_counter()
        core.ocr_book_crop(slow_reader, dummy, mode_key="mode1", full_frame=dummy, max_sec=0.8)
        dt = time.perf_counter() - t0
        self.assertLess(dt, 2.0)
        self.assertLessEqual(slow_reader.calls, 4)

        # 3. Hàm báo lỗi Phần cứng & AI cụ thể (nguyên nhân + hướng khắc phục + phân loại HTTP Gemini)
        hw = dbglog.report_hardware_error("ERR_HW_SERIAL_PERMISSION", detail="COM3 access denied", persist_db=False)
        self.assertEqual(hw["component"], "ESP32 / Serial")
        self.assertIn("ERR_HW_SERIAL_PERMISSION", hw["formatted"])
        self.assertIn("Khắc phục:", hw["formatted"])

        ai = dbglog.report_ai_error("ERR_AI_GEMINI_QUOTA_429", detail="HTTP 429", persist_db=False)
        self.assertEqual(ai["component"], "AI Gemini Cloud")
        self.assertIn("429", ai["formatted"])
        self.assertEqual(dbglog.classify_gemini_http_error(401, "invalid api key"), "ERR_AI_GEMINI_AUTH_401")
        self.assertEqual(dbglog.classify_gemini_http_error(429, "quota"), "ERR_AI_GEMINI_QUOTA_429")
        self.assertEqual(dbglog.classify_gemini_http_error(408, "timed out"), "ERR_AI_GEMINI_TIMEOUT")

    def test_6_deskew_tilted_cover_mode3_subject_grade_and_gemini_cross_backend_fallback(self):
        import cv2
        from booksort.vision import gemini_vision as gv

        # 1. Tạo ảnh khung bìa sách nghiêng 25° có cạnh dài & dòng chữ -> estimate_skew_angle phải phát hiện và rotate_bound_bgr giữ nguyên
        canvas = np.full((360, 360, 3), 240, dtype=np.uint8)
        rect = np.full((220, 150, 3), 255, dtype=np.uint8)
        cv2.rectangle(rect, (4, 4), (145, 215), (20, 20, 20), 4)
        cv2.line(rect, (20, 60), (130, 60), (10, 10, 10), 4)
        cv2.line(rect, (20, 95), (130, 95), (10, 10, 10), 4)
        M = cv2.getRotationMatrix2D((180, 180), 25.0, 1.0)
        # Đặt khối chữ nhật lên giữa canvas rồi xoay 25°
        canvas[70:290, 105:255] = rect
        tilted = cv2.warpAffine(canvas, M, (360, 360), borderValue=(240, 240, 240))
        est = core.estimate_skew_angle(tilted)
        self.assertGreaterEqual(abs(est), 10.0)
        deskewed = core.rotate_bound_bgr(tilted, -est)
        self.assertGreaterEqual(deskewed.shape[0], 300)

        # 2. Luật mode3 cục bộ nhận diện SGK dù OCR chỉ đọc ra môn + lớp ('toán 10 a + d1 ica 0'), không nhầm NXB Kim Đồng
        prev_bins = dict(core.MODES["mode3"]["bins"])
        try:
            core.MODES["mode3"]["bins"] = {
                "1R": ("NXB Giáo Dục", "Sách của Nhà xuất bản Giáo dục Việt Nam (NXB GDVN, Giáo dục)"),
                "2R": ("NXB Kim Đồng & Trẻ", "Truyện tranh NXB Kim Đồng, NXB Trẻ"),
                "PASS": ("NXB Khác", "Các nhà xuất bản khác"),
            }
            self.assertEqual(core.fast_rule_2servo("toán 10 a + d1 ica 0", "mode3"), ("1R", "NXB Giáo Dục"))
            self.assertEqual(core.fast_rule_2servo("doraemon nxb kim dong", "mode3"), ("2R", "NXB Kim Đồng & Trẻ"))
        finally:
            core.MODES["mode3"]["bins"] = prev_bins

        # 3. Kiểm tra fallback khác họ backend khi gặp 503 + xoay vòng key khi gặp 429
        calls = []

        def fake_call(k, model, timeout_s):
            calls.append((k, model))
            if k == "key1" and model == "gemini-flash-lite-latest":
                return {"ok": False, "status": 429, "debug_code": "ERR_GEMINI_HTTP_429"}
            if k == "key2" and model == "gemini-flash-lite-latest":
                return {"ok": False, "status": 503, "debug_code": "ERR_GEMINI_HTTP_503"}
            if model == "gemini-3.1-flash-lite":
                return {"ok": True, "bin": "1R", "title": "Toán 10", "via": f"Gemini ({model})"}
            return {"ok": False, "status": 500, "debug_code": "ERR_GEMINI_HTTP_500"}

        res = gv._classify_with_fallback_impl(["key1", "key2"], "gemini-flash-lite-latest", 10.0, fake_call)
        self.assertTrue(res["ok"])
        self.assertIn("gemini-3.1-flash-lite", res["via"])
        self.assertIn(("key1", "gemini-flash-lite-latest"), calls)
        self.assertIn(("key2", "gemini-flash-lite-latest"), calls)

    def test_7_visual_phash_session_cache_and_undo_snapshot_integrity(self):
        import cv2
        from booksort.ui import desktop_app as ui_modern

        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.gemini_api_key = ""
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.roi_mode = "full"
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app._vision_cache = []
        app.enable_phash_cache = True
        app._vision_cache_max = 128
        app._vision_cache_ttl = 3600.0
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.enable_phash_cache = True
        sent = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: None
        app._append_scan_log = lambda scan, crop=None: None

        # Tạo ảnh bìa sách có họa tiết rõ nét (std >> 12) để pHash cache kích hoạt
        cover = np.full((320, 240, 3), 235, dtype=np.uint8)
        cv2.rectangle(cover, (20, 25), (220, 120), (30, 50, 140), -1)
        cv2.putText(cover, "TOAN 10", (40, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (15, 15, 15), 3)
        app._get_frame = lambda: (cover, 1)
        app._get_frame_after = lambda fid, t: (None, fid)

        ocr_calls = {"n": 0}

        def fake_ocr(fr, custom_roi=None):
            ocr_calls["n"] += 1
            return {"text": "Toán 10 Tập 1", "conf": 0.94, "crop": cover, "box": None}

        app._ocr_one = fake_ocr

        # Lượt 1: chạy OCR -> lưu cache
        app._process_book()
        self.assertEqual(ocr_calls["n"], 1)
        self.assertEqual(sent[-1], "1R")
        self.assertEqual(len(app._vision_cache), 1)

        # Lượt 2: ảnh giống hệt (hoặc nhiễu sáng rất nhẹ) -> trúng Cache pHash, KHÔNG gọi lại OCR
        app._process_book()
        self.assertEqual(ocr_calls["n"], 1, "Lượt 2 trùng pHash phải bỏ qua OCR")
        self.assertEqual(sent[-1], "1R")
        self.assertIn("Cache pHash", app.last_scan["via"])

        # Đổi mode -> cache không dùng nhầm mode cũ
        app.active_mode = "mode2"
        app._process_book()
        self.assertEqual(ocr_calls["n"], 2)

        # Kiểm tra công cụ Undo tồn tại; snapshot backup là dữ liệu local không commit (nếu có thì hợp lệ)
        snap_dir = os.path.join(ROOT, "backups", "snapshot_pre_opt_20261124")
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "src", "booksort", "runtime", "undo_restore.py")))
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "UNDO_RESTORE.bat")))
        if os.path.isdir(snap_dir):
            self.assertTrue(len(os.listdir(snap_dir)) > 0)

    def test_8_reading_order_small_tilt_portrait_roi_and_tracked_phash_cache(self):
        import cv2
        from booksort.ui import desktop_app as ui_modern

        # 1. Thứ tự đọc tự nhiên Y->X và sửa từ dính/nhầm trên bìa nghiêng nhẹ
        raw_res = [
            ([[220, 96], [280, 96], [280, 128], [220, 128]], "SỬ", 0.91),
            ([[300, 92], [350, 92], [350, 124], [300, 124]], "11", 0.94),
            ([[80, 108], [190, 108], [190, 140], [80, 140]], "LỊCH", 0.89),
        ]
        ordered = core._sort_ocr_reading_order(raw_res)
        self.assertEqual([it["text"] for it in ordered], ["LỊCH", "SỬ", "11"])
        self.assertEqual(
            core.fix_ocr_typos("hịch sử 11 nhaxuatbangiao"),
            "lịch sử 11 nhà xuất bản giáo dục",
        )

        # 2. find_book_roi bắt được bìa sách ~25% trên khung dọc 2K (640x1137) nhưng vẫn loại ô nhỏ <15%
        portrait = np.full((1137, 640, 3), (35, 80, 20), dtype=np.uint8)
        portrait[230:730, 100:460] = (230, 150, 60)  # ~25% diện tích
        p_box = core.find_book_roi(portrait)
        self.assertIsNotNone(p_box)
        small = np.full((500, 500, 3), 235, dtype=np.uint8)
        small[155:345, 155:345] = 30  # ~14.4% diện tích
        self.assertIsNone(core.find_book_roi(small))

        # 3. estimate_skew_angle phát hiện nghiêng nhẹ -7.5° (vùng 5°..10° trước đây bị bỏ qua)
        canvas = np.full((360, 360, 3), 240, dtype=np.uint8)
        rect = np.full((220, 150, 3), 255, dtype=np.uint8)
        cv2.rectangle(rect, (4, 4), (145, 215), (20, 20, 20), 4)
        cv2.line(rect, (20, 60), (130, 60), (10, 10, 10), 4)
        cv2.line(rect, (20, 95), (130, 95), (10, 10, 10), 4)
        canvas[70:290, 105:255] = rect
        M = cv2.getRotationMatrix2D((180, 180), -7.5, 1.0)
        tilted_small = cv2.warpAffine(canvas, M, (360, 360), borderValue=(240, 240, 240))
        est = core.estimate_skew_angle(tilted_small)
        self.assertGreaterEqual(abs(est), 5.0)

        # 4. Cache pHash trúng khi tracking_active=True & tracked_roi_full được bật (khớp padding lưu & tra cứu)
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.gemini_api_key = ""
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.roi_mode = "auto"
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = True
        app.tracked_roi_full = (100, 100, 180, 220)
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app._vision_cache = []
        app.enable_phash_cache = True
        app._vision_cache_max = 128
        app._vision_cache_ttl = 3600.0
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.send_cmd = lambda cmd: None
        app.log_ai = lambda msg: None
        app._append_scan_log = lambda scan, crop=None: None

        frame = np.full((480, 480, 3), (35, 80, 20), dtype=np.uint8)
        cv2.rectangle(frame, (90, 90), (290, 340), (235, 160, 60), -1)
        cv2.putText(frame, "LICH SU 11", (110, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (15, 15, 15), 2)
        app._get_frame = lambda: (frame, 1)
        app._get_frame_after = lambda fid, t: (None, fid)

        ocr_calls = {"n": 0}
        app._ocr_one = lambda fr, custom_roi=None: (
            ocr_calls.__setitem__("n", ocr_calls["n"] + 1)
            or {"text": "Lịch sử 11", "conf": 0.90, "crop": fr, "box": custom_roi}
        )

        app._process_book()
        self.assertEqual(ocr_calls["n"], 1)
        app._process_book()
        self.assertEqual(ocr_calls["n"], 1)
        self.assertIn("Cache pHash", app.last_scan["via"])

    def test_9_color_agnostic_green_book_roi_adaptive_orientation_and_phash_default_off(self):
        import cv2
        from booksort.ui import desktop_app as ui_modern

        # 1. Bắt được sách bìa xanh lá đặt trên băng tải cũng màu xanh lá (không xóa nền theo màu)
        gb = np.full((360, 640, 3), (32, 85, 22), dtype=np.uint8)
        cv2.rectangle(gb, (160, 70), (390, 240), (45, 115, 40), -1)
        cv2.rectangle(gb, (160, 70), (390, 240), (220, 225, 220), 3)
        cv2.putText(gb, "SINH HOC 11", (180, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (250, 250, 250), 3)
        g_box = core.find_book_roi(gb)
        self.assertIsNotNone(g_box, "Phải nhận diện được sách xanh lá trên băng tải xanh lá")

        # Băng tải xanh lá trống hoặc ô nhỏ < 15% phải trả về None
        empty_belt = np.full((360, 640, 3), (32, 85, 22), dtype=np.uint8)
        self.assertIsNone(core.find_book_roi(empty_belt))
        small = np.full((500, 500, 3), 235, dtype=np.uint8)
        small[155:345, 155:345] = 30
        self.assertIsNone(core.find_book_roi(small))

        # 2. Adaptive Orientation: khi preferred_angle=270, lượt đọc đầu thử thẳng góc 270° (1 lần gọi reader)
        crop = np.full((240, 360, 3), 235, dtype=np.uint8)
        cv2.putText(crop, "TOAN 11", (80, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
        reader_pref = _FakeReader([
            [([[10, 10], [180, 10], [180, 50], [10, 50]], "Toán 11 Tập 1", 0.92)],
        ])
        res_pref = core.ocr_book_crop(reader_pref, crop, mode_key="mode1", preferred_angle=270)
        self.assertEqual(reader_pref.calls, 1)
        self.assertEqual(res_pref["angle_used"], 270)
        self.assertEqual(res_pref["angles_tried"], [270])

        # Nếu góc 270° bị rỗng thì tự động rơi về góc 0° cứu được
        reader_fb = _FakeReader([
            [],  # 270° enh
            [],  # 270° raw
            [([[10, 10], [180, 10], [180, 50], [10, 50]], "Vật Lí 10", 0.91)],  # 0°
        ])
        res_fb = core.ocr_book_crop(reader_fb, crop, mode_key="mode1", preferred_angle=270)
        self.assertEqual(res_fb["angle_used"], 0)
        self.assertIn("vật lí 10", res_fb["text"].lower())

        # 3. Khi enable_phash_cache=False (mặc định production), _lookup_vision_cache phải trả về None để không nhầm bìa sách gần màu
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.enable_phash_cache = False
        app.active_mode = "mode1"
        app.roi_mode = "full"
        app._vision_cache = [{"phash": "0000000000000000", "mode_key": "mode1", "route": "1R", "text": "Ngữ Văn 10", "ts": 9999999999.0}]
        self.assertIsNone(app._lookup_vision_cache(gb))

    def test_10_latency_optimizations_768_minimal_thinking_and_persisted_angle(self):
        import base64
        import cv2
        from booksort.vision import gemini_vision as gv

        frame = np.full((1200, 1600, 3), 240, dtype=np.uint8)
        cv2.putText(frame, "LICH SU 11", (250, 600), cv2.FONT_HERSHEY_SIMPLEX, 2.5, (20, 20, 20), 4)

        # 1. gemini-flash-lite-latest dùng thinkingLevel=MINIMAL, maxOutputTokens<=256 và ảnh nén <= 576px
        seen_payloads = []

        def fake_post_lite(url, headers=None, json=None, timeout=None):
            seen_payloads.append(json)
            class R:
                status_code = 200
                text = "{}"
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": '{"sach":"Lịch Sử 11","ngan":"2R","confidence":0.96}'}]}, "finishReason": "STOP"}]}
            return R()

        res_lite = gv.classify_image_with_gemini(frame, api_key="AIzaTest", model_name="gemini-flash-lite-latest", post_fn=fake_post_lite)
        self.assertTrue(res_lite["ok"])
        gen_cfg = seen_payloads[0]["generationConfig"]
        self.assertEqual(gen_cfg.get("thinkingConfig"), {"thinkingLevel": "MINIMAL"})
        # Khóa đầu ra 14 trường cần dư token hơn so với JSON 6 trường trước đây (256 -> 384)
        self.assertLessEqual(gen_cfg.get("maxOutputTokens", 9999), 384)
        self.assertIn("responseSchema", gen_cfg)
        b64 = seen_payloads[0]["contents"][0]["parts"][1]["inline_data"]["data"]
        dec = cv2.imdecode(np.frombuffer(base64.b64decode(b64), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertLessEqual(max(dec.shape[:2]), 576)

        # Model 2.5 không truyền thinkingLevel=MINIMAL
        seen_25 = []
        gv.classify_image_with_gemini(
            frame, api_key="AIzaTest", model_name="gemini-2.5-flash",
            post_fn=lambda url, headers=None, json=None, timeout=None: (seen_25.append(json) or fake_post_lite(url, headers, json, timeout)),
        )
        self.assertNotIn("thinkingConfig", seen_25[0]["generationConfig"])

        # 2. Tự thử lại không dùng thinkingConfig nếu model trả HTTP 400 về thinkingConfig
        retry_payloads = []

        def fake_post_400_then_ok(url, headers=None, json=None, timeout=None):
            retry_payloads.append(json)
            if len(retry_payloads) == 1:
                class R400:
                    status_code = 400
                    text = "thinkingConfig is not supported"
                    def json(self):
                        return {"error": {"message": "thinkingConfig is not supported"}}
                return R400()
            return fake_post_lite(url, headers, json, timeout)

        res_retry = gv.classify_image_with_gemini(frame, api_key="AIzaTest", model_name="gemini-flash-lite-latest", post_fn=fake_post_400_then_ok)
        self.assertTrue(res_retry["ok"])
        self.assertEqual(len(retry_payloads), 2)
        self.assertNotIn("thinkingConfig", retry_payloads[1]["generationConfig"])

        # 3. ocr_book_crop tự thu nhỏ crop lớn xuống <= 768px trước khi đưa vào EasyOCR
        seen_shapes = []

        class ShapeCheckReader:
            def readtext(self, img, detail=1, paragraph=False, batch_size=8, mag_ratio=1.0, canvas_size=768):
                seen_shapes.append(img.shape[:2])
                return [([[10, 10], [200, 10], [200, 60], [10, 60]], "Toán 10", 0.92)]

        big_crop = np.full((1200, 1600, 3), 235, dtype=np.uint8)
        res_ocr = core.ocr_book_crop(ShapeCheckReader(), big_crop, mode_key="mode1")
        self.assertIn("toán 10", res_ocr["text"].lower())
        self.assertTrue(all(max(sh, sw) <= 768 for sh, sw in seen_shapes))

        # 4. _classify_with_fallback_impl không cộng dồn timeout quá deadline (ngăn vọt 9s)
        import time as _time
        fb_calls = []

        def slow_timeout_call(k, m, to):
            fb_calls.append((m, round(to, 2)))
            _time.sleep(0.55)
            return {"ok": False, "status": 0, "debug_code": "ERR_GEMINI_TIMEOUT"}

        r_lim = gv._classify_with_fallback_impl(["k1"], "gemini-flash-lite-latest", 1.5, slow_timeout_call)
        self.assertFalse(r_lim["ok"])
        self.assertEqual(len(fb_calls), 1, "Khi thời gian còn lại < 1.2s phải dừng ngay thay vì cộng dồn timeout backup")

    def test_11_order_preserving_fifo_lchsu77_and_gemini_timeout_cap(self):
        from booksort.ui import desktop_app as ui_modern

        # 1. Sửa lỗi OCR thực tế 'lchsử 77' -> 'lịch sử 11' -> Ngăn 2R (nhưng không sửa '77' khi không phải SGK)
        self.assertEqual(core.fix_ocr_typos("lchsử 77"), "lịch sử 11")
        self.assertEqual(core.fast_rule_2servo("lchsử 77", "mode1"), ("2R", "Lớp 11"))
        non_sgk = core.fix_ocr_typos("harry potter 77")
        self.assertIn("77", non_sgk)
        self.assertNotIn("11", non_sgk)

        # 2. Nhánh ai_engine='gemini' phải giới hạn timeout <= 4.5s thay vì chờ 10s gây lọt Cảm biến 1
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "gemini"
        app.gemini_api_key = "fake-test-key"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 10.0
        app.active_mode = "mode1"
        app.roi_mode = "full"
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.enable_phash_cache = False
        app._vision_cache = []
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.ui_q = core.queue.Queue()
        sent = []
        esp_logs = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: None
        app.log_esp = lambda msg: esp_logs.append(msg)
        app._append_scan_log = lambda scan, crop=None: None
        frame = np.full((320, 320, 3), 230, dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)

        with patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={
                "ok": True, "bin": "2R", "title": "Lịch Sử 11",
                "category": "SGK Lịch Sử 11", "confidence": 0.96, "crop": frame,
            },
        ) as mock_gem:
            app._process_book()
            self.assertLessEqual(mock_gem.call_args.kwargs.get("timeout", 99.0), 4.5)
            self.assertEqual(sent[-1], "2R")

        # 3. _on_esp_line xử lý PASS_S1:2R và PASS_S1:PASS từ Firmware V2.2
        app._on_esp_line("PASS_S1:2R")
        app._on_esp_line("PASS_S1:PASS")
        q_events = []
        while not app.ui_q.empty():
            q_events.append(app.ui_q.get_nowait())
        self.assertEqual([ev for ev in q_events if ev[0] == "sensor_flash"], [("sensor_flash", "s1"), ("sensor_flash", "s1")])
        self.assertTrue(any("Cảm biến 1 -> chờ gạt Ngăn 2" in m for m in esp_logs))
        self.assertTrue(any("Cảm biến 1 -> Ngăn 3" in m for m in esp_logs))

        # 4. Kiểm tra mã nguồn ESP32-S3 chứa kiến trúc FIFO theo thứ tự trạm S1 -> S2
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for token in (
            "struct StationQueue",
            "station1Queue",
            "station2Queue",
            "TGT_PASS",
            "TGT_1R",
            "TGT_2R",
            "PASS_REARM_COOL_MS",
            "PASS_S1:2R",
            "PASS_S1:PASS",
            "fto1_v2",
            "fto2_v2",
            "sw_ms_v2",
            "sweepHoldMs   = 380",
            "WARN:FIFO_TIMEOUT_PASS",
        ):
            self.assertIn(token, ino_src, f"Thiếu cấu trúc {token} trong esp32_firmware.ino")

    def test_12_station1_trigger_zone_blocks_previous_book_and_fixes_4ichsu71(self):
        import cv2
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        # 1. Sửa lỗi thực tế '4ichsù 71' (tấm 007 bị chói) -> 'lịch sử 11' -> Ngăn 2R
        self.assertEqual(core.fix_ocr_typos("4ichsù 71"), "lịch sử 11")
        self.assertEqual(core.fast_rule_2servo("4ichsù 71", "mode1"), ("2R", "Lớp 11"))

        # 2. Ảnh dọc 900x1600 chứa 2 cuốn: cuốn cũ k-1 ở nửa trên, cuốn mới k ở nửa dưới
        frame2 = np.full((1600, 900, 3), (32, 85, 22), dtype=np.uint8)
        cv2.rectangle(frame2, (180, 180), (680, 700), (205, 145, 45), -1)
        cv2.rectangle(frame2, (180, 180), (680, 700), (240, 240, 240), 4)
        cv2.rectangle(frame2, (190, 1140), (700, 1590), (65, 135, 235), -1)
        cv2.rectangle(frame2, (190, 1140), (700, 1590), (240, 240, 240), 4)

        b_zone = core.find_book_roi(frame2, scan_zone="bottom", zone_frac=0.52)
        self.assertIsNotNone(b_zone)
        self.assertGreaterEqual(b_zone[1], 1000, "Phải khóa đúng cuốn mới ở nửa dưới, bỏ qua cuốn cũ phía trên")

        # 3. Khi đuôi cuốn cũ thò qua mép trên vùng Trạm 1 (y=750..1020), vẫn phải bỏ qua đuôi này để chọn cuốn mới dưới cùng
        frame_tail = np.full((1600, 900, 3), (32, 85, 22), dtype=np.uint8)
        cv2.rectangle(frame_tail, (180, 260), (680, 1020), (205, 145, 45), -1)
        cv2.rectangle(frame_tail, (180, 260), (680, 1020), (240, 240, 240), 4)
        cv2.rectangle(frame_tail, (190, 1180), (700, 1590), (65, 135, 235), -1)
        cv2.rectangle(frame_tail, (190, 1180), (700, 1590), (240, 240, 240), 4)

        b_tail = core.find_book_roi(frame_tail, scan_zone="bottom", zone_frac=0.52)
        self.assertIsNotNone(b_tail)
        self.assertGreaterEqual(b_tail[1], 1100, "Phải bỏ qua đuôi cuốn cũ chạm cạnh thoát vùng Trạm 1")

        # 4. locate_book và extract_and_encode_roi (kể cả roi_mode='full') đều phải khóa trong nửa dưới
        _, rect_loc, crop_loc = core.locate_book(frame2, roi_mode="full", scan_zone="bottom", zone_frac=0.52)
        self.assertGreaterEqual(rect_loc[1], int(1600 * 0.48) - 2)
        self.assertLessEqual(crop_loc.shape[0], int(1600 * 0.52) + 2)

        jpeg_b, crop_gv, _ = gv.extract_and_encode_roi(frame2, roi_mode="full", scan_zone="bottom", zone_frac=0.52)
        self.assertIsNotNone(jpeg_b)
        self.assertLessEqual(crop_gv.shape[0], int(1600 * 0.52) + 2)

        # 5. _ocr_one và nhánh Hybrid Gemini phải truyền đúng vùng Trạm 1 (không gửi cuốn cũ lên Gemini/Fallback)
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.gemini_api_key = "fake-test-key"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.roi_mode = "auto"
        app.scan_zone = "bottom"
        app.scan_zone_frac = 0.52
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.enable_phash_cache = False
        app._vision_cache = []
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.enable_phash_cache = True
        sent = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: None
        app._append_scan_log = lambda scan, crop=None: None
        app.reader = _FakeReader([[]])
        app._get_frame = lambda: (frame2, 1)

        with patch.object(
            core,
            "ocr_book_crop",
            return_value={
                "text": "", "raw_text": "", "conf": 0.0, "angle_used": 0,
                "angles_tried": [0], "used_full_fallback": True,
                "layout": {}, "debug_code": "OK", "debug_msg": "",
            },
        ) as mock_ocr, patch.object(
            core,
            "rapidocr_fallback_read",
            return_value=None,
        ), patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={
                "ok": True, "bin": "2R", "title": "Lịch Sử 11",
                "category": "SGK Lịch Sử 11", "confidence": 0.95, "crop": crop_loc,
            },
        ) as mock_gem:
            app._process_book()
            self.assertLessEqual(mock_ocr.call_args.kwargs["full_frame"].shape[0], int(1600 * 0.52) + 2)
            self.assertEqual(mock_gem.call_args.kwargs.get("scan_zone"), "bottom")
            self.assertAlmostEqual(mock_gem.call_args.kwargs.get("zone_frac"), 0.52, places=2)
            self.assertEqual(sent[-1], "2R")

        # 6. Kiểm chứng trên chính ảnh thực tế 007 (Toán 11 ở trên + Lịch Sử 11 ở mép dưới) nếu file tồn tại
        p007 = os.path.join(ROOT, "scans", "20261125_212952_007.jpg")
        if os.path.exists(p007):
            img07 = cv2.imread(p007)
            b07 = core.find_book_roi(img07, scan_zone="bottom", zone_frac=0.52)
            self.assertIsNotNone(b07)
            self.assertGreaterEqual(b07[1], 1700, "Trên ảnh 007 phải bắt trúng Lịch Sử 11 (y>=1700), bỏ qua Toán 11 phía trên")

    def test_13_per_model_rpm_cooldown_and_multi_model_rotation(self):
        from booksort.vision import gemini_vision as gv

        gv.reset_model_cooldowns()
        try:
            # 1. Alias sharing: gemini-flash-lite-latest & gemini-3.5-flash-lite dùng chung bucket RPM
            self.assertEqual(
                gv._canonical_model_bucket("gemini-flash-lite-latest"),
                gv._canonical_model_bucket("gemini-3.5-flash-lite"),
            )

            # 2. Lần gọi 1: primary (flash-lite-latest) và backup 1 (3.1-flash-lite) bị 429 -> tự nhảy sang 3.6-flash thành công
            calls_1 = []

            def fn_rotate(k, model, to):
                calls_1.append((k, model))
                if model in ("gemini-flash-lite-latest", "gemini-3.1-flash-lite"):
                    return {"ok": False, "status": 429, "debug_code": "ERR_GEMINI_HTTP_429"}
                if model == "gemini-3.6-flash":
                    return {"ok": True, "bin": "2R", "title": "Lịch Sử 11", "via": f"Gemini ({model})"}
                return {"ok": False, "status": 500, "debug_code": "ERR_GEMINI_HTTP_500"}

            r1 = gv._classify_with_fallback_impl(["key_rot"], "gemini-flash-lite-latest", 10.0, fn_rotate)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["via"], "Gemini (gemini-3.6-flash)")
            self.assertEqual([m for _, m in calls_1], ["gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3.6-flash"])

            # 3. Lần gọi 2 ngay sau đó: phải NHẢY THẲNG sang gemini-3.6-flash (0 lần gọi lỗi 429 vào 2 model kia!)
            calls_2 = []

            def fn_second(k, model, to):
                calls_2.append((k, model))
                return {"ok": True, "bin": "1R", "title": "Toán 10", "via": f"Gemini ({model})"}

            r2 = gv._classify_with_fallback_impl(["key_rot"], "gemini-flash-lite-latest", 10.0, fn_second)
            self.assertTrue(r2["ok"])
            self.assertEqual([m for _, m in calls_2], ["gemini-3.6-flash"])

            # Verify alias gemini-3.5-flash-lite cũng đang trong cooldown giống gemini-flash-lite-latest
            self.assertGreater(gv._model_cooldown_remaining("key_rot", "gemini-3.5-flash-lite"), 0.0)

            # 4. Khi toàn bộ bể 6 model đều dính 429 -> lượt tiếp theo không gọi mạng (0 calls) và trả fallback 429 ngay
            gv.reset_model_cooldowns()

            def fn_all_429(k, model, to):
                return {"ok": False, "status": 429, "debug_code": "ERR_GEMINI_HTTP_429"}

            r_exhaust = gv._classify_with_fallback_impl(["key_all"], "gemini-flash-lite-latest", 20.0, fn_all_429)
            self.assertFalse(r_exhaust["ok"])

            zero_calls = []
            r_cached_cd = gv._classify_with_fallback_impl(
                ["key_all"],
                "gemini-flash-lite-latest",
                10.0,
                lambda k, m, t: zero_calls.append(m) or {"ok": True},
            )
            self.assertEqual(zero_calls, [])
            self.assertFalse(r_cached_cd["ok"])
            self.assertEqual(r_cached_cd["status"], 429)
        finally:
            gv.reset_model_cooldowns()

    def test_14_fix_vatli0_ncuvan10_and_503_cooldown_90s(self):
        from booksort.vision import gemini_vision as gv

        # 1. Khôi phục lỗi mất số '1' hoặc sai dấu chữ đầu: 'vật lí 0' -> 'vật lí 10', 'ncứvăn 10' -> 'ngữ văn 10'
        self.assertEqual(core.fix_ocr_typos("vật lí 0"), "vật lí 10")
        self.assertEqual(core.fast_rule_2servo("vật lí 0", "mode1"), ("1R", "Lớp 10"))
        self.assertEqual(core.fix_ocr_typos("ncứvăn 10"), "ngữ văn 10")
        self.assertEqual(core.fast_rule_2servo("ncứvăn 10", "mode1"), ("1R", "Lớp 10"))
        self.assertNotIn("10", core.fix_ocr_typos("harry potter 0"))
        self.assertIn("50.000", core.fix_ocr_typos("gia 50.000"))

        # 2. Khi timeout_s = 5.0s, mỗi lượt gọi Gemini chỉ giới hạn <= 2.5s và HTTP 503 khóa model > 60s (90s)
        gv.reset_model_cooldowns()
        try:
            seen_timeouts = []

            def fn_503(k, model, to):
                seen_timeouts.append((model, round(to, 2)))
                if model == "gemini-flash-lite-latest":
                    return {"ok": False, "status": 503, "debug_code": "ERR_GEMINI_HTTP_503"}
                return {"ok": True, "bin": "1R", "title": "Vật Lí 10", "via": f"Gemini ({model})"}

            res = gv._classify_with_fallback_impl(["key_503"], "gemini-flash-lite-latest", 5.0, fn_503)
            self.assertTrue(res["ok"])
            self.assertEqual(res["via"], "Gemini (gemini-3.1-flash-lite)")
            self.assertTrue(all(to <= 2.5 for _, to in seen_timeouts))
            self.assertGreater(gv._model_cooldown_remaining("key_503", "gemini-flash-lite-latest"), 60.0)
        finally:
            gv.reset_model_cooldowns()

    def test_15_roi_floor_separation_non_book_reject_reverse_and_esp32_v25(self):
        import cv2
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        # 1. ROI tách được bìa sách sáng màu khi nối dính dải sàn trắng mỏng (< 6%) ở mép dưới
        frame_bridge = np.full((800, 640, 3), (32, 85, 22), dtype=np.uint8)
        frame_bridge[778:800, 0:640] = (230, 230, 230)  # dải sàn trắng mỏng 22px ở mép dưới
        frame_bridge[440:782, 170:430] = (238, 240, 244)  # bìa sách sáng chạm dải sàn trắng
        cv2.putText(frame_bridge, "TOAN 11", (200, 590), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 40, 120), 3)
        b_bridge = core.find_book_roi(frame_bridge, scan_zone="bottom", zone_frac=0.52)
        self.assertIsNotNone(b_bridge, "Phải tách được bìa sách khỏi dải sàn trắng mép dưới")
        self.assertLess(b_bridge[2], int(640 * 0.75))

        # Kiểm chứng trên ảnh thực tế 021, 028 (sách thật) và 014 (băng tải trống) nếu tồn tại
        p021 = os.path.join(ROOT, "scans", "20261126_143528_021.jpg")
        p028 = os.path.join(ROOT, "scans", "20261126_143618_028.jpg")
        p014 = os.path.join(ROOT, "scans", "20261126_142236_014.jpg")
        if os.path.exists(p021):
            b21 = core.find_book_roi(cv2.imread(p021), scan_zone="bottom", zone_frac=0.52)
            self.assertIsNotNone(b21)
        if os.path.exists(p028):
            b28 = core.find_book_roi(cv2.imread(p028), scan_zone="bottom", zone_frac=0.52)
            self.assertIsNotNone(b28)
        if os.path.exists(p014):
            self.assertIsNone(core.find_book_roi(cv2.imread(p014), scan_zone="bottom", zone_frac=0.52))

        # 2. Parse Gemini Vision hỗ trợ REJECT (vật không phải sách) và EMPTY (băng tải trống)
        p_rej = gv.parse_gemini_response('{"la_sach":false,"sach":"Chai nước","the_loai":"Không phải sách","ngan":"REJECT","confidence":0.97}')
        self.assertEqual(p_rej["bin"], "REJECT")
        self.assertFalse(p_rej["is_book"])

        p_forced = gv.parse_gemini_response('{"la_sach":false,"sach":"Bàn tay","ngan":"PASS","confidence":0.95}')
        self.assertEqual(p_forced["bin"], "REJECT")
        self.assertFalse(p_forced["is_book"])

        p_emp = gv.parse_gemini_response('{"la_sach":false,"ngan":"EMPTY","confidence":0.99}')
        self.assertEqual(p_emp["bin"], "EMPTY")
        self.assertFalse(p_emp["is_book"])

        p_book = gv.parse_gemini_response('{"sach":"Toán 10","ngan":"1R","confidence":0.94}')
        self.assertEqual(p_book["bin"], "1R")
        self.assertTrue(p_book["is_book"])

        # 3. ui_modern._process_book gửi REJECT_REV cho vật lạ, không gửi gì cho EMPTY, và Offline CV nhận đúng ảnh tay 016
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "gemini"
        app.gemini_api_key = "fake-test-key"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.roi_mode = "full"
        app.scan_zone = "bottom"
        app.scan_zone_frac = 0.52
        app.auto_reject_non_book = True
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.enable_phash_cache = True
        app._vision_cache = []
        app.enable_phash_cache = True
        app._vision_cache_max = 128
        app._vision_cache_ttl = 3600.0
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.enable_phash_cache = True
        sent = []
        ai_logs = []
        esp_logs = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: ai_logs.append(msg)
        app.log_esp = lambda msg: esp_logs.append(msg)
        app._append_scan_log = lambda scan, crop=None: None
        frame = np.full((320, 320, 3), 120, dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)
        app._get_frame_after = lambda fid, t: (None, fid)

        with patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={
                "ok": True, "bin": "REJECT", "is_book": False,
                "title": "Bàn tay", "category": "Không phải sách", "confidence": 0.96, "crop": frame,
            },
        ):
            app._process_book()
            self.assertEqual(sent[-1], "REJECT_REV")
            self.assertEqual(len(app._vision_cache), 0)

        sent.clear()
        with patch.object(
            ui_modern.gv,
            "classify_image_with_gemini",
            return_value={
                "ok": True, "bin": "EMPTY", "is_book": False,
                "title": "", "category": "Băng tải trống", "confidence": 0.98, "crop": frame,
            },
        ):
            app._process_book()
            self.assertEqual(sent, [])

        # Offline CV trên ảnh bàn tay thật 016 -> REJECT_REV; trên ảnh sách thật 021 (giả sử OCR rỗng) -> KHÔNG từ chối nhầm (PASS)
        p016 = os.path.join(ROOT, "scans", "20261126_143116_016.jpg")
        if os.path.exists(p016):
            app.ai_engine = "fast"
            img16 = cv2.imread(p016)
            app._get_frame = lambda: (img16, 2)
            app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}
            sent.clear()
            app._process_book()
            self.assertEqual(sent[-1], "REJECT_REV")

        if os.path.exists(p021):
            app.ai_engine = "fast"
            img21 = cv2.imread(p021)
            app._get_frame = lambda: (img21, 3)
            box21 = core.find_book_roi(img21, scan_zone="bottom", zone_frac=0.52)
            app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": box21}
            sent.clear()
            app._process_book()
            self.assertEqual(sent[-1], "PASS")

        app._on_esp_line("REJECT_START")
        app._on_esp_line("DONE_REJECT")
        self.assertTrue(any("đảo ngược" in m.lower() for m in esp_logs))

        # 4. Firmware V2.5 chứa đầy đủ cơ chế REJECT_REV & khóa cảm biến khi đảo ngược
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for token in (
            "REJECT_REV",
            "REJECT_START",
            "DONE_REJECT",
            "REJECT_MS:",
            "rejectReversing",
            "driveConveyorRaw",
            "rej_ms",
            "REJECT_REARM_COOL_MS",
            "WARN:REJECT_WITH_QUEUE",
        ):
            self.assertIn(token, ino_src, f"Thiếu {token} trong esp32_firmware.ino")

    def test_16_ledc_safe_reverse_fast_eject_and_single_request_guard(self):
        import time as _time
        import cv2
        from booksort.ui import desktop_app as ui_modern

        # 1. Firmware V2.6 dùng setBtsOutputs (LEDC-safe), deadtime đổi chiều, tăng tốc lùi & chờ cảm biến trống
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for token in (
            "setBtsOutputs",
            "currentDriveDir",
            "rejectWaitTr1Clear",
            "REJECT_CLEAR_DEBOUNCE_MS",
            "max(conveyorSpeed + 80, 145)",
            "V2.6",
        ):
            self.assertIn(token, ino_src, f"Thiếu {token} trong esp32_firmware.ino")

        # 2. Ảnh cục pin xanh thực tế 008 -> Offline CV trả REJECT high_conf=True, bỏ qua Gemini (0 request)
        p008 = os.path.join(ROOT, "scans", "20261126_150828_008.jpg")
        if os.path.exists(p008):
            img08 = cv2.imread(p008)
            nb08 = core.assess_non_book_offline(img08, roi_box=None)
            self.assertEqual(nb08["status"], "REJECT")
            self.assertTrue(nb08["high_conf"])

            app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app.ai_engine = "hybrid"
            app.gemini_api_key = "fake-test-key"
            app.gemini_model = "gemini-flash-lite-latest"
            app.gemini_timeout = 8.0
            app.active_mode = "mode1"
            app.roi_mode = "auto"
            app.scan_zone = "full"
            app.scan_zone_frac = 0.52
            app.auto_reject_non_book = True
            app.reject_rev_ms = 3000
            app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
            app.config = {"web_lookup": False}
            app.tracking_active = False
            app.tracked_roi_full = None
            app.enable_phash_cache = False
            app._vision_cache = []
            app._gemini_fail_streak = 0
            app._gemini_cooldown_until = 0.0
            app._reject_block_until = 0.0
            app.scan_seq = 0
            app.last_scan = None
            app.history = []
            app.scans_lock = core.threading.Lock()
            app.models_ready = core.threading.Event()
            app.models_ready.set()
            app.ui_q = core.queue.Queue()
            app.trigger_q = core.queue.Queue()
            app.trigger_q.put(123.4)
            app.store = type("S", (), {"lookup": lambda self, t: None})()
            app.ml = type("M", (), {"predict": lambda self, t: None})()
            sent = []
            esp_logs = []
            app.send_cmd = lambda cmd: sent.append(cmd)
            app.log_ai = lambda msg: None
            app.log_esp = lambda msg: esp_logs.append(msg)
            app._append_scan_log = lambda scan, crop=None: None
            app._get_frame = lambda: (img08, 1)
            app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}

            with patch.object(ui_modern.gv, "classify_image_with_gemini") as mock_gem:
                app._process_book()
                mock_gem.assert_not_called()
                self.assertEqual(sent[-1], "REJECT_REV")
                self.assertGreater(app._reject_block_until, _time.monotonic())
                self.assertTrue(app.trigger_q.empty(), "Phải xả trigger dư trong lúc đang đảo ngược")

            # 3. _on_esp_line('S') trong lúc _reject_block_until còn hiệu lực phải bị bỏ qua, hết hạn mới nhận lại
            app._on_esp_line("S")
            self.assertTrue(app.trigger_q.empty())
            app._reject_block_until = 0.0
            app._on_esp_line("S")
            self.assertFalse(app.trigger_q.empty())

        # 4. Không một ảnh sách giáo khoa thật nào bị high_conf REJECT hoặc EMPTY
        book_files = (
            [f"20261126_1435{n}.jpg" for n in ("28_021", "33_022", "37_023", "43_024")]
            + [f"20261126_1436{n}.jpg" for n in ("05_025", "11_026", "15_027", "18_028", "22_029")]
            + ["20261126_150715_001.jpg", "20261126_150719_002.jpg", "20261126_150724_003.jpg",
               "20261126_150729_004.jpg", "20261126_150734_005.jpg", "20261126_150742_006.jpg",
               "20261126_150744_007.jpg", "20261126_150910_010.jpg", "20261126_151104_011.jpg"]
        )
        for fname in book_files:
            fp = os.path.join(ROOT, "scans", fname)
            if os.path.exists(fp):
                im = cv2.imread(fp)
                h, w = im.shape[:2]
                sc = 640.0 / w if w > 640 else 1.0
                proc = cv2.resize(im, (640, max(1, int(h * sc))), interpolation=cv2.INTER_AREA) if sc != 1.0 else im
                box = core._find_book_roi_core(proc, core._KERNEL_ROI_FULL, min_wh=60, entry_edge="bottom")
                nb = core.assess_non_book_offline(im, roi_box=box)
                if nb["status"] in ("REJECT", "EMPTY"):
                    self.assertFalse(nb["high_conf"], f"Ảnh sách thật {fname} không được high_conf={nb['status']}")

    def test_17_openrouter_qwen37_vision_fallback_and_key_masking(self):
        import base64
        import cv2
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        frame = np.full((640, 640, 3), 240, dtype=np.uint8)
        cv2.putText(frame, "TOAN 10", (120, 320), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (20, 20, 20), 4)

        # 1. OpenRouter Vision gửi đúng endpoint, Bearer key, reasoning=none, json_object, nén <= 576px và parse 1R/REJECT/EMPTY
        seen_reqs = []

        def fake_or_post(url, headers=None, json=None, timeout=None):
            seen_reqs.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
            class R:
                status_code = 200
                text = "{}"
                def json(self):
                    return {"choices": [{"message": {"content": '{"la_sach":true,"sach":"Toán 10","ngan":"1R","confidence":0.97}'}, "finish_reason": "stop"}]}
            return R()

        res = gv.classify_image_with_openrouter(
            frame, api_key="sk-or-test-key", model_name="qwen/qwen3.7-flash", post_fn=fake_or_post
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "1R")
        self.assertEqual(res["via"], "OpenRouter (qwen/qwen3.7-flash)")
        req0 = seen_reqs[0]
        self.assertEqual(req0["url"], gv.OPENROUTER_API_URL)
        self.assertEqual(req0["headers"]["Authorization"], "Bearer sk-or-test-key")
        self.assertEqual(req0["json"]["reasoning"], {"effort": "none"})
        # Khóa đầu ra: bắt buộc json_schema strict thay cho json_object
        self.assertEqual(req0["json"]["response_format"], gv.OPENROUTER_LOCKED_RESPONSE_FORMAT)
        self.assertTrue(req0["json"]["response_format"]["json_schema"]["strict"])
        img_url = req0["json"]["messages"][0]["content"][1]["image_url"]["url"]
        raw_jpg = base64.b64decode(img_url.split(",", 1)[1])
        dec = cv2.imdecode(np.frombuffer(raw_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertLessEqual(max(dec.shape[:2]), 576)

        # 2. Tự thử lại nếu model trả 400 về reasoning/response_format + xoay vòng pool khi 429
        retry_calls = []

        def fake_or_400(url, headers=None, json=None, timeout=None):
            retry_calls.append(json)
            if len(retry_calls) == 1:
                class R400:
                    status_code = 400
                    text = "reasoning not supported"
                    def json(self):
                        return {"error": {"message": "reasoning not supported"}}
                return R400()
            return fake_or_post(url, headers, json, timeout)

        r400 = gv.classify_image_with_openrouter(frame, api_key="sk-or-test-key", post_fn=fake_or_400)
        self.assertTrue(r400["ok"])
        self.assertEqual(len(retry_calls), 2)
        self.assertNotIn("reasoning", retry_calls[1])

        gv.reset_model_cooldowns()
        try:
            rot = gv._classify_with_fallback_impl(
                ["sk-rot"], "qwen/qwen3.7-flash", 10.0,
                lambda k, m, to: (
                    {"ok": False, "status": 429, "debug_code": "ERR_GEMINI_HTTP_429"}
                    if m == "qwen/qwen3.7-flash"
                    else {"ok": True, "bin": "2R", "title": "Ngữ Văn 11", "via": f"OpenRouter ({m})"}
                ),
                fallback_pool=gv.OPENROUTER_FALLBACK_POOL,
            )
            self.assertTrue(rot["ok"])
            self.assertEqual(rot["via"], "OpenRouter (google/gemini-2.5-flash-lite)")
        finally:
            gv.reset_model_cooldowns()

        # 3. ui_modern dùng OpenRouter làm Cloud chính trong Hybrid & tự fallback sang Gemini khi OpenRouter lỗi
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "hybrid"
        app.cloud_provider = "openrouter"
        app.openrouter_api_key = "sk-or-fake"
        app.openrouter_model = "qwen/qwen3.7-flash"
        app.gemini_api_key = "AIzaBackup"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode1"
        app.roi_mode = "full"
        app.scan_zone = "full"
        app.scan_zone_frac = 0.52
        app.auto_reject_non_book = False
        app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.enable_phash_cache = False
        app._vision_cache = []
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.store = type("S", (), {"lookup": lambda self, t: None})()
        app.ml = type("M", (), {"predict": lambda self, t: None})()
        app.enable_phash_cache = True
        sent = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: None
        app._append_scan_log = lambda scan, crop=None: None
        app._get_frame = lambda: (frame, 1)
        app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}

        with patch.object(
            ui_modern.gv, "classify_image_with_openrouter",
            return_value={"ok": False, "status": 429, "error": "rate limit", "bin": "PASS"},
        ) as m_or, patch.object(
            ui_modern.gv, "classify_image_with_gemini",
            return_value={"ok": True, "bin": "1R", "is_book": True, "title": "Toán 10", "category": "SGK", "confidence": 0.95, "crop": frame, "via": "Gemini (backup)"},
        ) as m_gem:
            app._process_book()
            m_or.assert_called_once()
            m_gem.assert_called_once()
            self.assertEqual(sent[-1], "1R")

        # 4. Dashboard tuyệt đối không lộ openrouter_api_key
        payload = dash.build_dashboard_payload()
        self.assertNotIn("openrouter_api_key", payload["config"])
        self.assertIn("has_openrouter_key", payload["config"])

    def test_18_gemini38_http400_rotation_openrouter_timeout_35s_and_err_labels(self):
        from booksort.core import debug_logger as dbglog
        from booksort.vision import gemini_vision as gv

        frame = np.full((320, 320, 3), 240, dtype=np.uint8)
        seen_38 = []

        def fake_post_38(url, headers=None, json=None, timeout=None):
            seen_38.append(json)
            class R:
                status_code = 200
                text = "{}"
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": '{"sach":"Toán 10","ngan":"1R","confidence":0.95}'}]}, "finishReason": "STOP"}]}
            return R()

        res38 = gv.classify_image_with_gemini(
            frame, api_key="AIza38", model_name="gemini-3.8-flash", post_fn=fake_post_38
        )
        self.assertTrue(res38["ok"])
        self.assertEqual(seen_38[0]["generationConfig"].get("thinkingConfig"), {"thinkingLevel": "LOW"})

        # HTTP 400 trên model đầu phải tự xoay sang model dự phòng + OpenRouter timeout cap 3.5s & cooldown <= 15s
        gv.reset_model_cooldowns()
        try:
            rot400 = gv._classify_with_fallback_impl(
                ["k400"], "gemini-3.8-flash", 6.5,
                lambda k, m, to: (
                    {"ok": False, "status": 400, "debug_code": "ERR_GEMINI_HTTP_400"}
                    if m == "gemini-3.8-flash"
                    else {"ok": True, "bin": "2R", "title": "Văn 11", "via": f"Gemini ({m})"}
                ),
            )
            self.assertTrue(rot400["ok"])
            self.assertEqual(rot400["via"], "Gemini (gemini-flash-lite-latest)")

            or_timeouts = []

            def fn_or_to(k, m, to):
                or_timeouts.append((m, round(to, 2)))
                if len(or_timeouts) == 1:
                    return {"ok": False, "status": 0, "debug_code": "ERR_GEMINI_TIMEOUT"}
                return {"ok": True, "bin": "PASS", "title": "Sinh 12", "via": f"OpenRouter ({m})"}

            r_or = gv._classify_with_fallback_impl(
                ["kor"], "qwen/qwen3.7-flash", 6.5, fn_or_to, fallback_pool=gv.OPENROUTER_FALLBACK_POOL
            )
            self.assertTrue(r_or["ok"])
            self.assertEqual(or_timeouts[0][1], 2.8)
            cd_rem = gv._model_cooldown_remaining("kor", "qwen/qwen3.7-flash")
            self.assertGreater(cd_rem, 0.0)
            self.assertLessEqual(cd_rem, 15.0)
        finally:
            gv.reset_model_cooldowns()

        self.assertEqual(
            dbglog.classify_gemini_http_error(400, "Thinking level MINIMAL is not supported for this model"),
            "ERR_AI_GEMINI_BAD_REQ_400",
        )
        self.assertEqual(dbglog.classify_gemini_http_error(402, "Insufficient credit"), "ERR_AI_OPENROUTER_CREDIT_402")

    def test_19_algorithm_loop_gui_precapture_and_esp32_v27_fixes(self):
        import queue
        import tempfile
        import threading
        import cv2
        from booksort.library import condition_compare as bcc
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        # 1. InventoryManager Mode 4: giữ nguyên lớp 'Khác' (không ép về '10'), chuẩn hóa tên môn
        with tempfile.TemporaryDirectory() as td:
            inv = core.InventoryManager(os.path.join(td, "inv.json"))
            inv.add("Vật lý", "10")
            inv.add("Hóa học", "Lớp 12")
            inv.add("Giáo dục quốc phòng và an ninh", "11")
            inv.add("Doraemon", "Khác")
            self.assertEqual(inv.data["Vật Lí"]["10"], 1)
            self.assertEqual(inv.data["Hóa Học"]["12"], 1)
            self.assertEqual(inv.data["GDQP & AN"]["11"], 1)
            self.assertEqual(inv.data["Khác & Truyện"]["Khác"], 1)
            self.assertEqual(inv.data["Khác & Truyện"]["10"], 0)

        # 2. fix_ocr_typos không biến 'I'll' thành '11', vẫn sửa 'Toan ll' -> 'toan 11'
        self.assertNotIn("11", core.fix_ocr_typos("I'll be back tomorrow"))
        self.assertEqual(core.fix_ocr_typos("Toan ll"), "toan 11")

        # 3. fast_rule Mode 3 bỏ từ dừng 'khac' và chấm điểm có trọng số
        old_mode3 = dict(core.MODES["mode3"])
        try:
            core.MODES["mode3"] = {
                **old_mode3,
                "bins": {
                    "1R": ("NXB Giáo Dục", "Sách của NXB Giáo dục"),
                    "2R": ("NXB Kim Đồng", "Truyện NXB Kim Đồng"),
                    "PASS": ("NXB Khác", "Sách của các NXB khác"),
                },
            }
            self.assertIsNone(core.fast_rule("Sách khác nhau", "mode3"))
            self.assertEqual(core.fast_rule("Truyện NXB Kim Đồng", "mode3")[0], "2R")
        finally:
            core.MODES["mode3"] = old_mode3

        # 4. compare_book_condition chỉ gọi _align_images 1 lần duy nhất
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "b1.jpg")
            p2 = os.path.join(td, "b2.jpg")
            im = np.full((320, 240, 3), 210, dtype=np.uint8)
            cv2.imwrite(p1, im)
            cv2.imwrite(p2, im)
            with patch.object(bcc, "_align_images", return_value=(cv2.resize(im, (520, 693)), False, None)) as m_align:
                res_cmp = bcc.compare_book_condition(p1, p2)
                self.assertTrue(res_cmp["ok"])
                self.assertEqual(m_align.call_count, 1)

        # 5. OpenRouter cooldown báo đúng 'OpenRouter tạm nghỉ RPM'
        gv.reset_model_cooldowns()
        try:
            for m in gv.OPENROUTER_FALLBACK_POOL:
                gv._mark_model_cooldown("k_or_cd", m, 60.0)
            r_cd = gv._classify_with_fallback_impl(
                ["k_or_cd"], "google/gemini-2.5-flash-lite", 6.5,
                lambda k, m, t: {"ok": True},
                fallback_pool=gv.OPENROUTER_FALLBACK_POOL,
            )
            self.assertIn("OpenRouter tạm nghỉ RPM", r_cd["via"])
        finally:
            gv.reset_model_cooldowns()

        # 6. Pre-capture _enqueue_trigger giữ đúng khung hình tại thời điểm kích, không bị stale khi API trước chậm
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app._closing = False
        app._last_trigger_ts = 0.0
        app._reject_block_until = 0.0
        app.capture_delay_ms = 0
        app._pending_timers = set()
        app._pending_timers_lock = threading.Lock()
        app.trigger_q = queue.Queue()
        f1 = np.full((64, 64, 3), 10, dtype=np.uint8)
        f2 = np.full((64, 64, 3), 200, dtype=np.uint8)
        cur = [f1, 1]
        app._get_frame = lambda: (cur[0], cur[1])
        app._enqueue_trigger(t_trig=100.0)
        item = app.trigger_q.get(timeout=2)
        cur[0], cur[1] = f2, 2
        self.assertIsInstance(item, tuple)
        self.assertIs(item[1], f1)
        self.assertEqual(item[2], 1)

        # 7. _store_vision_cache bỏ qua khi enable_phash_cache=False
        app.enable_phash_cache = False
        app._vision_cache = []
        app._store_vision_cache(f2, "1R", "Toán 10", "", 0.95)
        self.assertEqual(len(app._vision_cache), 0)

        # 8. Firmware ESP32 V2.7+: kiểm tra bảo vệ SPEED khi rejectReversing, giới hạn bộ đệm lệnh & chống tràn millis
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        self.assertIn("conveyorRunning && !rejectReversing", ino_src)
        self.assertTrue(
            "inputBuffer.length() < 128" in ino_src
            or ("char inputBuf[128]" in ino_src and "inputLen < sizeof(inputBuf) - 1" in ino_src)
        )
        self.assertIn("(long)(now - buzzerOffTime) >= 0", ino_src)

    def test_20_focus_lock_mode3_stop_stylized_covers_and_esp32_v262(self):
        from booksort.vision import gemini_vision as gv
        from booksort.hardware import phone_cam_server as pcs
        from booksort.ui import desktop_app as ui_modern

        # 1. Phone Cam Web UI có nút Khóa nét, Lấy nét lại, và thanh trượt focusDistance
        for tok in ("btn-focus", "btn-refocus", "rng-focus", "focusMode", "focusDistance", "toggleFocusLock"):
            self.assertIn(tok, pcs.PHONE_WEB_HTML)

        # 2. Gemini Vision nâng JPEG 82% & Mode 3 dùng 768px cho chữ cách điệu, prompt Mode 3 hỗ trợ STOP
        import inspect
        sig = inspect.signature(gv.extract_and_encode_roi)
        self.assertEqual(sig.parameters["max_dim"].default, 576)
        self.assertEqual(sig.parameters["jpeg_quality"].default, 82)

        m3_rules = {
            "bin1_name": "N1", "bin1_desc": "Lịch Sử 11",
            "bin2_name": "N2", "bin2_desc": "Địa Lý 10",
            "bin3_name": "N3", "bin3_desc": "Tiếng Anh 12",
            "extra_prompt": "Các Cuốn khác và các vật không phải là sách thì cho dừng băng tải",
        }
        p_m3 = gv.build_gemini_vision_prompt("mode3", m3_rules)
        self.assertIn("STOP", p_m3)
        self.assertIn("DỪNG BĂNG TẢI", p_m3)
        self.assertIn("cách điệu", p_m3)

        p_stop_book = gv.parse_gemini_response('{"la_sach":true,"sach":"Ngữ Văn 10","ngan":"STOP","confidence":0.95}')
        self.assertEqual(p_stop_book["bin"], "STOP")
        self.assertTrue(p_stop_book["is_book"])

        p_stop_obj = gv.parse_gemini_response('{"la_sach":false,"sach":"Chai nước","ngan":"STOP","confidence":0.96}')
        self.assertEqual(p_stop_obj["bin"], "STOP")
        self.assertFalse(p_stop_obj["is_book"])

        # 3. ui_modern Mode 3: sách ngoài 3 ngăn (dù trả STOP hay PASS) & vật lạ đều gửi CONV_OFF, không đẩy FIFO
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ai_engine = "gemini"
        app.cloud_provider = "openrouter"
        app.openrouter_api_key = "sk-or-test"
        app.openrouter_model = "google/gemini-2.5-flash-lite"
        app.gemini_api_key = ""
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_timeout = 8.0
        app.active_mode = "mode3"
        app.roi_mode = "full"
        app.scan_zone = "bottom"
        app.scan_zone_frac = 0.62
        app.auto_reject_non_book = True
        app.custom_rules = dict(m3_rules)
        old_mode3_bins = dict(core.MODES["mode3"]["bins"])
        old_mode3_extra = core.MODES["mode3"].get("extra_prompt", "")
        app._apply_custom_rules(m3_rules)
        app.config = {"web_lookup": False}
        app.tracking_active = False
        app.tracked_roi_full = None
        app.enable_phash_cache = False
        app._vision_cache = []
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        app.scan_seq = 0
        app.last_scan = None
        app.history = []
        app.scans_lock = core.threading.Lock()
        app.models_ready = core.threading.Event()
        app.models_ready.set()
        app.ui_q = core.queue.Queue()
        app.trigger_q = core.queue.Queue()
        app._pending_timers = set()
        app._pending_timers_lock = core.threading.Lock()
        sent = []
        app.send_cmd = lambda cmd: sent.append(cmd)
        app.log_ai = lambda msg: None
        app.log_esp = lambda msg: None
        app._append_scan_log = lambda scan, crop=None: None
        frame = np.full((320, 320, 3), 220, dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)

        # Case A: Cloud trả về PASS cho Ngữ Văn 10 dù N3 là Tiếng Anh 12 -> phải tự chặn và gửi CONV_OFF!
        with patch.object(
            ui_modern.gv, "classify_image_with_openrouter",
            return_value={"ok": True, "bin": "PASS", "is_book": True, "title": "Ngữ Văn 10", "category": "Sách giáo khoa", "confidence": 0.90, "via": "OpenRouter", "crop": frame},
        ):
            app._process_book()
            self.assertIn("CONV_OFF", sent)
            self.assertNotIn("PASS", sent)

        # Case B: Vật lạ trả về REJECT khi extra_prompt yêu cầu dừng -> nâng lên CONV_OFF (không REJECT_REV)
        sent.clear()
        with patch.object(
            ui_modern.gv, "classify_image_with_openrouter",
            return_value={"ok": True, "bin": "REJECT", "is_book": False, "title": "Bàn tay", "category": "Vật lạ", "confidence": 0.95, "via": "OpenRouter", "crop": frame},
        ):
            app._process_book()
            self.assertIn("CONV_OFF", sent)
            self.assertNotIn("REJECT_REV", sent)

        # Case C: Địa Lý 10 -> 2R, Tiếng Anh 12 -> PASS
        sent.clear()
        with patch.object(
            ui_modern.gv, "classify_image_with_openrouter",
            return_value={"ok": True, "bin": "2R", "is_book": True, "title": "Địa Lý 10", "category": "Địa Lý", "confidence": 0.95, "via": "OpenRouter", "crop": frame},
        ):
            app._process_book()
            self.assertEqual(sent, ["2R"])

        sent.clear()
        with patch.object(
            ui_modern.gv, "classify_image_with_openrouter",
            return_value={"ok": True, "bin": "PASS", "is_book": True, "title": "Tiếng Anh 12", "category": "Tiếng Anh", "confidence": 0.96, "via": "OpenRouter", "crop": frame},
        ):
            app._process_book()
            self.assertEqual(sent, ["PASS"])

        core.MODES["mode3"]["bins"] = old_mode3_bins
        core.MODES["mode3"]["extra_prompt"] = old_mode3_extra

        # 4. Firmware ESP32 V2.6.2 chống lọt sách & bù trễ AI (nâng cấp latch đếm hàng đợi s1LatchedCount/s2LatchedCount)
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in ("s1LatchedCount", "s2LatchedCount", "s1UnmatchedPasses", "RESCUE_S2_FROM_S1", "PASS_REARM_COOL_MS     = 550"):
            self.assertIn(tok, ino_src)

    def test_22_nonblocking_serial_camera_lazy_ocr_and_preview_dedup(self):
        import queue
        import threading
        import time
        import types
        from booksort.ui import desktop_app as ui_modern

        # 1. send_cmd không chặn Main Thread dù ser.write chậm hoặc SerialTimeoutException
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app._closing = False
        app.ser_lock = threading.Lock()
        app._serial_tx_q = queue.Queue()
        app._serial_tx_fail_streak = 0
        logs_esp = []
        app.log_esp = lambda m: logs_esp.append(m)

        class _SlowTimeoutSerial:
            def __init__(self):
                self.calls = 0

            def write(self, data):
                self.calls += 1
                time.sleep(0.22)
                if self.calls >= 2:
                    raise ui_modern.serial.SerialTimeoutException("Write timeout")

            def flush(self):
                pass

        fake_ser = _SlowTimeoutSerial()
        app.ser = fake_ser
        tx_th = threading.Thread(target=app._serial_tx_worker, daemon=True)
        tx_th.start()

        t0 = time.perf_counter()
        self.assertTrue(app.send_cmd("STATUS"))
        self.assertTrue(app.send_cmd("1R"))
        self.assertTrue(app.send_cmd("STATUS"))
        self.assertLess(time.perf_counter() - t0, 0.1, "send_cmd phải trả về ngay, không chặn UI thread")

        dl = time.time() + 1.5
        while fake_ser.calls < 2 and time.time() < dl:
            time.sleep(0.02)
        app._serial_tx_q.put(None)
        tx_th.join(timeout=1.0)
        self.assertGreaterEqual(fake_ser.calls, 2)

        # 2. connect_serial chạy nền (<0.1s) và truyền write_timeout > 0
        app2 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app2._closing = False
        app2.ser = None
        app2.ser_lock = threading.Lock()
        app2._serial_tx_q = queue.Queue()
        app2._serial_connecting = False
        app2._serial_connect_seq = 0
        app2._serial_tx_fail_streak = 0
        app2.ui_q = queue.Queue()
        app2.port_var = types.SimpleNamespace(get=lambda: "COM6")
        app2.log_esp = lambda m: None
        app2._serial_reader = lambda *a, **k: None
        seen_serial_kwargs = {}
        created_ports = []
        opened_ev = threading.Event()

        class _DummyPort:
            def __init__(self, **kw):
                self.is_open = False
                self.port = kw.get("port", "")
                self.baudrate = kw.get("baudrate", 115200)
                self.timeout = kw.get("timeout", 0.2)
                self.write_timeout = kw.get("write_timeout", 0.0)
                self.dtr = False
                self.rts = False

            def open(self):
                time.sleep(0.25)
                self.is_open = True
                opened_ev.set()

            def close(self):
                self.is_open = False

        def _slow_serial(*args, **kwargs):
            seen_serial_kwargs.update(kwargs)
            p = _DummyPort(**kwargs)
            created_ports.append(p)
            if args:
                p.open()
            return p

        with patch.object(ui_modern.serial, "Serial", side_effect=_slow_serial):
            t1 = time.perf_counter()
            app2.connect_serial()
            self.assertLess(time.perf_counter() - t1, 0.1, "connect_serial phải chạy ở background thread")
            self.assertTrue(opened_ev.wait(timeout=1.5))
            wt = float(getattr(created_ports[-1], "write_timeout", 0) or seen_serial_kwargs.get("write_timeout") or 0)
            self.assertGreater(wt, 0.0)
        app2._closing = True
        app2.disconnect_serial()

        # 3. open_camera chạy nền (<0.1s) và tự hủy gọn nếu close_camera được gọi trước khi mở xong
        app3 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app3._closing = False
        app3.cap = None
        app3.cam_run = False
        app3.cam_lock = threading.Lock()
        app3.current_cam_idx = None
        app3._cam_open_seq = 0
        app3._opening_cam_idx = None
        app3.available_cameras = []
        app3.cam_entry = types.SimpleNamespace(get=lambda: "0")
        app3._save_config = lambda: None
        app3.log_ai = lambda m: None
        released = threading.Event()
        cap_started = threading.Event()

        class _SlowCap:
            def isOpened(self): return True
            def set(self, *a): pass
            def release(self): released.set()

        def _slow_vc(*a, **kw):
            cap_started.set()
            time.sleep(0.25)
            return _SlowCap()

        with patch.object(ui_modern.cv2, "VideoCapture", side_effect=_slow_vc):
            t2 = time.perf_counter()
            app3.open_camera()
            self.assertLess(time.perf_counter() - t2, 0.1, "open_camera phải không chặn UI thread")
            self.assertTrue(cap_started.wait(timeout=1.0))
            app3.close_camera()
            self.assertTrue(released.wait(timeout=1.5), "Cap mở muộn sau close_camera phải tự release()")
            self.assertIsNone(app3.cap)

        # 4. _load_models ở chế độ 100% Cloud không nạp EasyOCR; chế độ fast thì có nạp
        app4 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app4.ai_engine = "gemini"
        app4.cloud_provider = "openrouter"
        app4.openrouter_api_key = "sk-or-test"
        app4.openrouter_model = "google/gemini-2.5-flash-lite"
        app4.gemini_api_key = ""
        app4.gemini_model = "gemini-flash-lite-latest"
        app4.models_ready = threading.Event()
        app4._ocr_load_lock = threading.Lock()
        app4._ocr_loading = False
        app4.ui_q = queue.Queue()
        app4.log_ai = lambda m: None
        load_sync_calls = {"n": 0}
        app4._load_ocr_models_sync = lambda: load_sync_calls.__setitem__("n", load_sync_calls["n"] + 1)
        with patch.object(ui_modern.gv, "prewarm_openrouter_connection"):
            app4._load_models()
        self.assertEqual(load_sync_calls["n"], 0, "Chế độ 100% Cloud không được nạp EasyOCR khi khởi động")
        app4.ai_engine = "fast"
        app4._load_models()
        self.assertEqual(load_sync_calls["n"], 1)

        # 5. _update_preview bỏ qua resize/CTkImage khi frame_id giữ nguyên
        app5 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app5._closing = False
        app5.cam_lock = threading.Lock()
        app5.latest_frame = np.full((120, 160, 3), 200, dtype=np.uint8)
        app5.frame_id = 7
        app5._last_preview_fid = -1
        app5._last_preview_zone_sig = None
        app5._last_fps_fid = 0
        app5.fps_last_time = time.monotonic()
        app5.live_fps = 30
        app5._active_page = "operate"
        app5.ai_engine = "gemini"
        app5.roi_mode = "auto"
        app5.scan_zone = "bottom"
        app5.scan_zone_frac = 0.62
        app5.capture_delay_ms = 200
        app5.smooth_box = None
        app5.tracking_active = False
        app5._last_prev_dims = None
        app5.cam_meta_lbl = types.SimpleNamespace(configure=lambda **kw: None)
        app5.cam_label = types.SimpleNamespace(configure=lambda **kw: None)
        app5.root = types.SimpleNamespace(after=lambda ms, fn: 1)

        with patch.object(ui_modern.cv2, "resize", wraps=ui_modern.cv2.resize) as m_resize, \
             patch.object(ui_modern.ctk, "CTkImage", return_value="img") as m_ctk:
            app5._update_preview()
            app5._update_preview()
            app5._update_preview()
            self.assertEqual(m_resize.call_count, 1, "frame_id không đổi thì chỉ vẽ preview 1 lần")
            self.assertEqual(m_ctk.call_count, 1)

    def test_21_option1a_closed_loop_reject_pc_alarm_and_mode3_fast_stop(self):
        import os
        import queue
        from booksort.ui import desktop_app as ui_modern
        from booksort.data import book_lookup as blookup

        # 1. Firmware V2.6.3 đóng vòng CB18 + dừng an toàn khi có sách phía trước / sát CB15
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in (
            "V2.6.",
            "REJECT_POST_CLEAR_MS",
            "rejectSawTr1Return",
            "s2EarlyPassMs",
            "REJECT_STOP_HOLD:QUEUE",
            "REJECT_STOP_HOLD:END",
            "WARN:REJECT_TOO_FAR",
        ):
            self.assertIn(tok, ino_src, f"Thiếu {tok} trong esp32_firmware.ino")

        # 2. Tổng hợp WAV còi cảnh báo & phát qua winsound (mocked để im lặng khi chạy test)
        w_siren = ui_modern._build_alarm_wav_bytes("siren")
        w_stop = ui_modern._build_alarm_wav_bytes("stop")
        self.assertTrue(w_siren.startswith(b"RIFF") and b"WAVE" in w_siren[:16])
        self.assertTrue(w_stop.startswith(b"RIFF") and b"WAVE" in w_stop[:16])
        self.assertGreater(len(w_siren), 4000)
        self.assertGreater(len(w_stop), 4000)

        with patch.dict(os.environ, {}, clear=False), \
             patch.object(ui_modern, "_ALARM_LAST_TS", {}), \
             patch.object(ui_modern.winsound, "PlaySound") as m_play:
            os.environ.pop("BOOKSORT_MUTE_ALARM", None)
            self.assertTrue(ui_modern.play_pc_alarm_sound("siren", blocking=True))
            m_play.assert_called_once()
            self.assertEqual(m_play.call_args[0][1], ui_modern.winsound.SND_MEMORY)

        # 3. _on_esp_line('REJECT_STOP_HOLD:QUEUE' / 'END') dừng băng tải, báo badge đỏ và hú còi loa PC
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ui_q = queue.Queue()
        app.conveyor_running = True
        app._reject_block_until = 0.0
        app._alarm_enabled = True
        logs = []
        sent = []
        alarms = []
        app.log_esp = lambda m: logs.append(m)
        app.send_cmd = lambda c: sent.append(c) or True
        app._play_pc_alarm = lambda kind="siren": alarms.append(kind) or True

        app._on_esp_line("REJECT_STOP_HOLD:QUEUE")
        self.assertFalse(app.conveyor_running)
        self.assertEqual(sent[-1], "STATUS")
        self.assertEqual(alarms, ["siren"])
        items = []
        while not app.ui_q.empty():
            items.append(app.ui_q.get_nowait())
        self.assertIn(("conv", False), items)
        self.assertTrue(any(k == "badge" and "NHẤC VẬT LẠ RA" in v[0] for k, v in items))

        app.conveyor_running = True
        app._on_esp_line("REJECT_STOP_HOLD:END")
        self.assertFalse(app.conveyor_running)
        self.assertEqual(alarms, ["siren", "siren"])
        self.assertTrue(any("CB15" in m for m in logs))

        # 4. Mode 3 luật môn/lớp + extra_prompt dừng băng tải: bỏ qua web lookup 2.2s cho Toán 12 -> STOP ngay
        old_mode3_bins = dict(core.MODES["mode3"]["bins"])
        old_mode3_extra = core.MODES["mode3"].get("extra_prompt", "")
        try:
            rules = {
                "bin1_name": "N1", "bin1_desc": "Lịch Sử 11",
                "bin2_name": "N2", "bin2_desc": "Địa Lý 10",
                "bin3_name": "N3", "bin3_desc": "Tiếng Anh 12",
                "extra_prompt": "Các Cuốn khác và các vật không phải là sách thì cho dừng băng tải",
            }
            core.MODES["mode3"]["bins"] = {
                "1R": ("N1", "Lịch Sử 11"),
                "2R": ("N2", "Địa Lý 10"),
                "PASS": ("N3", "Tiếng Anh 12"),
            }
            core.MODES["mode3"]["extra_prompt"] = rules["extra_prompt"]

            app3 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app3.active_mode = "mode3"
            app3.custom_rules = rules
            app3.config = {"web_lookup": True}
            app3.google_books_api_key = ""
            app3.book_cache = None
            app3.log_ai = lambda m: None

            with patch.object(blookup, "lookup_book_metadata") as m_web:
                r, n, v = app3._refine_mode3_cloud_result("PASS", "Toán 12", "", 0.96, "OpenRouter")
                m_web.assert_not_called()
                self.assertEqual(r, "STOP")
                self.assertIn("Mode 3 Stop", v)
        finally:
            core.MODES["mode3"]["bins"] = old_mode3_bins
            core.MODES["mode3"]["extra_prompt"] = old_mode3_extra

    def test_23_security_and_serial_reliability_hardening(self):
        import json
        import queue
        import tempfile
        import threading
        import cv2
        import requests
        from booksort.data import book_lookup as blookup
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.hardware import phone_cam_server as pcs
        from booksort.ui import desktop_app as ui_modern

        # 1. Serial TX queue: 70 lệnh STATUS không bao giờ làm rớt 1R/2R/PASS; Timeout gửi 1R tự retry & thành công
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app._closing = False
        app.ser_lock = threading.Lock()
        app._serial_tx_q = queue.Queue()
        app._serial_tx_fail_streak = 0
        app.ser = object()
        for i in range(70):
            app.send_cmd("STATUS")
            if i == 10:
                app.send_cmd("1R")
            elif i == 30:
                app.send_cmd("2R")
            elif i == 50:
                app.send_cmd("PASS")
        queued_cmds = []
        while not app._serial_tx_q.empty():
            queued_cmds.append(app._serial_tx_q.get_nowait())
        self.assertIn("1R", queued_cmds)
        self.assertIn("2R", queued_cmds)
        self.assertIn("PASS", queued_cmds)

        retry_logs = []
        app.log_esp = lambda m: retry_logs.append(m)

        class _RetryOnceSerial:
            def __init__(self):
                self.writes = []

            def write(self, data):
                self.writes.append(data.decode("utf-8"))
                if len(self.writes) == 1:
                    raise ui_modern.serial.SerialTimeoutException("Write timeout")

            def flush(self):
                pass

        rs = _RetryOnceSerial()
        app.ser = rs
        self.assertTrue(app._write_serial_cmd_sync("1R"))
        self.assertEqual(len(rs.writes), 2)
        self.assertTrue(any("tự thử lại" in m for m in retry_logs))

        # 2. Tách secret sang secrets.local.json: config.json sạch key, load_app_config vẫn trả đầy đủ
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            gv.save_app_config(
                cfg_p,
                {
                    "port": "COM6",
                    "gemini_api_key": "AIzaSecretTest123",
                    "openrouter_api_key": "sk-or-SecretTest456",
                    "admin_pin": "9876",
                },
            )
            with open(cfg_p, "r", encoding="utf-8") as f:
                raw_cfg = json.load(f)
            self.assertEqual(raw_cfg.get("gemini_api_key"), "")
            self.assertEqual(raw_cfg.get("openrouter_api_key"), "")
            self.assertNotIn("admin_pin", raw_cfg)
            sec_p = os.path.join(td, "secrets.local.json")
            self.assertTrue(os.path.isfile(sec_p))
            with open(sec_p, "r", encoding="utf-8") as sf:
                raw_sec = json.load(sf)
            self.assertEqual(raw_sec["gemini_api_key"], "AIzaSecretTest123")
            self.assertEqual(raw_sec["openrouter_api_key"], "sk-or-SecretTest456")
            self.assertEqual(raw_sec["admin_pin"], "9876")
            reloaded = gv.load_app_config(cfg_p)
            self.assertEqual(reloaded["gemini_api_key"], "AIzaSecretTest123")
            self.assertEqual(reloaded["openrouter_api_key"], "sk-or-SecretTest456")
            self.assertEqual(reloaded["admin_pin"], "9876")

            # 3. Dashboard: từ chối ?admin_pin= URL (401), khóa GET /api/export/*.csv & /api/db/backup/* khi có PIN
            db = ldb.LibraryDB(os.path.join(td, "lib.db"), base_dir=td)
            try:
                dapp = dash.create_app(db)
                client = dapp.test_client()
                self.assertEqual(client.get("/api/export/books.csv").status_code, 401)
                self.assertEqual(client.get("/api/db/backup/test.db?admin_pin=9876").status_code, 401)
                self.assertEqual(
                    client.post("/api/books?admin_pin=9876", json={"title": "Toán 10"}).status_code,
                    401,
                )
                self.assertEqual(
                    client.get("/api/export/books.csv", headers={"X-Admin-Pin": "9876"}).status_code,
                    200,
                )
            finally:
                db.close()

        with open(os.path.join(ROOT, "src", "booksort", "ui", "launcher.py"), "r", encoding="utf-8") as f:
            launcher_src = f.read()
        self.assertIn('"127.0.0.1"', launcher_src)
        self.assertNotIn('ensure_dashboard_running(host="0.0.0.0"', launcher_src)

        # 4. Phone Cam HTTPS chặn client LAN không token (401), mở khi có X-Cam-Token hoặc ?t=
        relay = pcs.FrameRelayBuffer()
        papp = pcs.create_phone_cam_app(relay, auth_token="cam-secret-tok")
        pclient = papp.test_client()
        ok_jpg, jbuf = cv2.imencode(".jpg", np.zeros((120, 160, 3), dtype=np.uint8))
        self.assertTrue(ok_jpg)
        jpg = jbuf.tobytes()
        lan_env = {"REMOTE_ADDR": "192.168.1.99"}

        self.assertEqual(pclient.post("/upload", data=jpg, environ_base=lan_env).status_code, 401)
        self.assertEqual(pclient.get("/snapshot.jpg", environ_base=lan_env).status_code, 401)
        self.assertEqual(pclient.get("/video", environ_base=lan_env).status_code, 401)
        r_token_page = pclient.get("/?t=cam-secret-tok", environ_base=lan_env)
        self.assertEqual(r_token_page.status_code, 302)
        self.assertEqual(r_token_page.headers.get("Location"), "/")
        self.assertEqual(r_token_page.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(pclient.get("/", environ_base=lan_env).status_code, 200)
        self.assertEqual(
            pclient.post("/upload", data=jpg, headers={"X-Cam-Token": "cam-secret-tok"}, environ_base=lan_env).status_code,
            200,
        )
        # Localhost (127.0.0.1:8444 / ADB USB) vẫn hoạt động không cần token
        self.assertEqual(
            pclient.get("/snapshot.jpg", environ_base={"REMOTE_ADDR": "127.0.0.1"}).status_code,
            200,
        )

        # 5. lookup_ppdvn không bao giờ gọi lại với verify=False khi gặp SSLError
        pp_calls = []

        def fake_ssl_err(*a, **kw):
            pp_calls.append(kw.get("verify"))
            raise requests.exceptions.SSLError("bad cert")

        r_ssl = blookup.lookup_ppdvn("Toán 10", get_fn=fake_ssl_err)
        self.assertFalse(r_ssl["ok"])
        self.assertEqual(pp_calls, [True])

        # 6. Không còn email cá nhân ghi cứng trong firebase_sync.py
        with open(os.path.join(ROOT, "src", "booksort", "data", "firebase_sync.py"), "r", encoding="utf-8") as f:
            self.assertNotIn("ccrystalvn2@gmail.com", f.read())

        # 7. Kiểm tra _validate_sql_ident & .gitignore
        self.assertEqual(ldb._validate_sql_ident("books_fts"), "books_fts")
        with self.assertRaises(ValueError):
            ldb._validate_sql_ident("books; DROP TABLE books--")
        gi_path = os.path.join(ROOT, ".gitignore")
        self.assertTrue(os.path.isfile(gi_path))
        with open(gi_path, "r", encoding="utf-8") as f:
            gi_txt = f.read()
        for pat in ("secrets.local.json", "config.json", "*.db", "*.log", "dist/"):
            self.assertIn(pat, gi_txt)

    def test_24_stale_cam_pending_fifo_falling_tr1_cache_and_parallel_cloud(self):
        from concurrent.futures import ThreadPoolExecutor
        import json
        import os
        import queue
        import tempfile
        import threading
        import time
        import types
        from booksort.data import book_lookup as blookup
        from booksort.ui import desktop_app as ui_modern

        # 1. Firmware V2.6.4 source tokens (AI pending FIFO + falling-edge Trạm 1)
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in (
            "V2.6.",
            "TR1_REARM_CLEAR_MS",
            "tr1ArmedForNext",
            "aiPendingCount",
            "INFO:S1_STRAY_PASS",
            'cmd == "PENDING"',
            'cmd == "CANCEL"',
        ):
            self.assertIn(tok, ino_src, f"Thiếu {tok} trong esp32_firmware.ino")

        # 2. Stale Camera guard (_process_book -> _handle_stale_camera)
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.cam_run = True
        app.conveyor_running = True
        app.latest_frame_ts = time.monotonic() - 2.5
        app.ui_q = queue.Queue()
        app.trigger_q = queue.Queue()
        app._pending_timers = set()
        app._pending_timers_lock = threading.Lock()
        app.ai_engine = "gemini"
        app.active_mode = "mode1"
        app.custom_rules = {}
        app.drive_uploader = None
        sent = []
        alarms = []
        ai_logs = []
        cloud_calls = {"n": 0}
        app.send_cmd = lambda c: sent.append(c) or True
        app.log_ai = lambda m: ai_logs.append(m)
        app._play_pc_alarm = lambda kind="siren": alarms.append(kind) or True
        app._classify_cloud_vision = lambda *a, **k: cloud_calls.__setitem__("n", cloud_calls["n"] + 1) or {}

        app._process_book(
            pre_frame=np.zeros((120, 160, 3), dtype=np.uint8),
            pre_fid=1,
            pre_frame_ts=app.latest_frame_ts,
            from_esp=True,
        )
        self.assertEqual(sent, ["CONV_OFF", "CANCEL"])
        self.assertFalse(app.conveyor_running)
        self.assertEqual(alarms, ["siren"])
        self.assertEqual(cloud_calls["n"], 0)
        ui_items = []
        while not app.ui_q.empty():
            ui_items.append(app.ui_q.get_nowait())
        self.assertIn(("conv", False), ui_items)
        self.assertTrue(any(k == "badge" and "MẤT CAMERA" in v[0] for k, v in ui_items))

        # 3. EMPTY gửi CANCEL chỉ khi from_esp=True
        for expected_cmds, is_esp in ((["CANCEL"], True), ([], False)):
            app_e = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app_e.scan_seq = 0
            app_e.scans_lock = threading.Lock()
            app_e.history = []
            app_e._history_max = ui_modern.MAX_HISTORY_ITEMS
            app_e._total_scans_count = 0
            app_e._total_cmd_ms_sum = 0
            app_e.ui_q = queue.Queue()
            sent_e = []
            app_e.send_cmd = lambda c, _s=sent_e: _s.append(c) or True
            app_e.log_ai = lambda m: None
            app_e._append_scan_log = lambda scan, crop: None
            app_e._finalize_non_book_or_empty("EMPTY", "", "", "Test", 0.0, 5, None, from_esp=is_esp)
            self.assertEqual(sent_e, expected_cmds)

        # 4. BookMetadataCache negative caching, max_entries eviction, TTL expiry & compact flush()
        with tempfile.TemporaryDirectory() as td:
            cache_path = os.path.join(td, "cache.json")
            cache = blookup.BookMetadataCache(
                path=cache_path,
                max_entries=16,
                negative_ttl_sec=900.0,
            )
            net_calls = {"n": 0}

            def _fake_429_get(*a, **kw):
                net_calls["n"] += 1
                return types.SimpleNamespace(status_code=429, text="", json=lambda: {})

            res1 = blookup.lookup_book_metadata(
                "Sach Khong Ton Tai 999",
                cache=cache,
                gb_get_fn=_fake_429_get,
                ppdvn_get_fn=_fake_429_get,
            )
            self.assertFalse(res1["found"])
            self.assertGreater(net_calls["n"], 0)
            calls_after_first = net_calls["n"]

            res2 = blookup.lookup_book_metadata(
                "Sach Khong Ton Tai 999",
                cache=cache,
                gb_get_fn=_fake_429_get,
                ppdvn_get_fn=_fake_429_get,
            )
            self.assertTrue(res2["from_cache"])
            self.assertFalse(res2["found"])
            self.assertEqual(net_calls["n"], calls_after_first)

            ckey = blookup._compact("Sach Khong Ton Tai 999")
            cache.data[ckey]["_cached_at"] -= 950.0
            self.assertIsNone(cache.get("Sach Khong Ton Tai 999"))

            for idx in range(20):
                cache.put(f"Cuon Sach Thu {idx}", {"found": True, "title": f"Book {idx}"})
            self.assertEqual(len(cache.data), 16)

            cache.flush()
            self.assertTrue(os.path.isfile(cache_path))
            with open(cache_path, "r", encoding="utf-8") as cf:
                cache_txt = cf.read()
            self.assertNotIn("\n  ", cache_txt)
            self.assertEqual(len(json.loads(cache_txt)), 16)

            # 5. LearnStore cảnh báo file hỏng + chỉ mục theo chữ số
            learn_path = os.path.join(td, "learn.json")
            with open(learn_path, "w", encoding="utf-8") as lf:
                lf.write("{bad json")
            warn_calls = []
            with patch.object(
                core.dbglog,
                "log_debug_error",
                side_effect=lambda code, msg, **kw: warn_calls.append(code) or code,
            ):
                ls = core.LearnStore(learn_path)
            self.assertTrue(os.path.isfile(learn_path + ".bak"))
            self.assertIn("ERR_LEARN_STORE_CORRUPT", warn_calls)
            self.assertTrue(ls.add("Toán 10 Kết nối tri thức", "1R", src="user"))
            hit = ls.lookup("Toan 10 Ket noi tri thuc")
            self.assertIsNotNone(hit)
            self.assertEqual(hit[0], "1R")
            self.assertGreaterEqual(hit[1], 0.9)

        # 6. Bounded history + O(1) counters (_record_scan_history)
        app_h = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_h.scans_lock = threading.Lock()
        app_h.history = []
        app_h._history_max = 500
        app_h._total_scans_count = 0
        app_h._total_cmd_ms_sum = 0
        for i in range(600):
            ui_modern.ModernBookSortApp._record_scan_history(app_h, {"id": i, "t_cmd": 100})
        self.assertEqual(len(app_h.history), 500)
        self.assertEqual(app_h.history[0]["id"], 100)
        self.assertEqual(app_h._total_scans_count, 600)
        self.assertEqual(app_h._total_cmd_ms_sum, 60000)

        # 7. Ordered Parallel Cloud Pipeline (_enqueue_trigger + _cloud_pool + _ai_worker)
        app_p = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_p.ai_engine = "gemini"
        app_p.cloud_provider = "gemini"
        app_p.enable_phash_cache = False
        app_p.cam_run = True
        app_p.active_mode = "mode1"
        app_p.custom_rules = {}
        app_p.capture_delay_ms = 0
        app_p.gemini_timeout = 4.5
        app_p.gemini_model = "gemini-2.5-flash"
        app_p.scan_zone = "full"
        app_p.scan_zone_frac = 0.52
        app_p.tracking_active = False
        app_p.tracked_roi_full = None
        app_p._closing = False
        app_p._gemini_fail_streak = 0
        app_p._gemini_cooldown_until = 0.0
        app_p._last_trigger_ts = 0.0
        app_p.scan_seq = 0
        app_p.scans_lock = threading.Lock()
        app_p.history = []
        app_p._history_max = 500
        app_p._total_scans_count = 0
        app_p._total_cmd_ms_sum = 0
        app_p.trigger_q = queue.Queue()
        app_p.ui_q = queue.Queue()
        app_p.learn = types.SimpleNamespace(lookup=lambda t: None, add=lambda *a, **k: False)
        app_p.ml = types.SimpleNamespace(predict=lambda t: None)
        app_p.inventory = types.SimpleNamespace(add=lambda *a, **k: None)
        app_p._vision_cache = []
        app_p._cloud_pool = ThreadPoolExecutor(max_workers=3)

        frame_seq = {"n": 0}

        def _fake_capture():
            frame_seq["n"] += 1
            val = 10 if frame_seq["n"] == 1 else 20
            return np.full((80, 80, 3), val, dtype=np.uint8), frame_seq["n"], time.monotonic()

        def _fake_cloud(frame, **kw):
            if int(frame[0, 0, 0]) == 10:
                time.sleep(0.30)
                return {"ok": True, "bin": "1R", "title": "Toán 10", "confidence": 0.95, "via": "MockCloud"}
            time.sleep(0.05)
            return {"ok": True, "bin": "2R", "title": "Vật lí 11", "confidence": 0.95, "via": "MockCloud"}

        p_sent = []
        app_p._capture_sharpest_frame_with_ts = _fake_capture
        app_p._classify_cloud_vision = _fake_cloud
        app_p.send_cmd = lambda c: p_sent.append(c) or True
        app_p.log_ai = lambda m: None
        app_p._append_scan_log = lambda scan, crop: None
        app_p._lookup_vision_cache = lambda f, custom_roi=None: None
        app_p._store_vision_cache = lambda *a, **k: None
        app_p._is_gemini_circuit_open = lambda: False
        app_p._record_gemini_outcome = lambda *a, **k: None

        worker = threading.Thread(target=app_p._ai_worker, daemon=True)
        worker.start()
        try:
            t_start = time.monotonic()
            app_p._enqueue_trigger(t_trig=100.0, from_esp=True)
            app_p._enqueue_trigger(t_trig=100.4, from_esp=True)
            app_p._capture_q.join()
            app_p.trigger_q.put(None)
            worker.join(timeout=3.0)
            elapsed = time.monotonic() - t_start
        finally:
            app_p._cloud_pool.shutdown(wait=True, cancel_futures=True)

        self.assertEqual(p_sent, ["1R", "2R"])
        self.assertLess(elapsed, 0.55)

    def test_25_post_send_guard_reject_behind_cancel_count_manual_cmds_and_mode2_tie(self):
        import os
        import queue
        import threading
        import time
        import types
        from booksort.ui import desktop_app as ui_modern

        def _make_worker_app():
            app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app.ai_engine = "gemini"
            app.cloud_provider = "gemini"
            app.enable_phash_cache = False
            app.cam_run = False
            app.active_mode = "mode1"
            app.custom_rules = {}
            app.capture_delay_ms = 0
            app.gemini_timeout = 4.5
            app.gemini_model = "gemini-2.5-flash"
            app.scan_zone = "full"
            app.scan_zone_frac = 0.52
            app.tracking_active = False
            app.tracked_roi_full = None
            app._closing = False
            app._gemini_fail_streak = 0
            app._gemini_cooldown_until = 0.0
            app._last_trigger_ts = 0.0
            app.scan_seq = 0
            app.scans_lock = threading.Lock()
            app.history = []
            app._history_max = 500
            app._total_scans_count = 0
            app._total_cmd_ms_sum = 0
            app.trigger_q = queue.Queue()
            app.ui_q = queue.Queue()
            app.learn = types.SimpleNamespace(lookup=lambda t: None, add=lambda *a, **k: False)
            app.ml = types.SimpleNamespace(predict=lambda t: None)
            app.inventory = types.SimpleNamespace(add=lambda *a, **k: None)
            app._vision_cache = []
            app._lookup_vision_cache = lambda f, custom_roi=None: None
            app._store_vision_cache = lambda *a, **k: None
            app._is_gemini_circuit_open = lambda: False
            app._record_gemini_outcome = lambda *a, **k: None
            app.log_ai = lambda m: None
            return app

        # 1a. Lỗi sau khi đã send_cmd(route) trong _process_book không được gửi thêm default_bin
        app1 = _make_worker_app()
        sent1 = []
        app1.send_cmd = lambda c: sent1.append(c) or True
        app1._get_frame = lambda: (np.full((60, 60, 3), 120, dtype=np.uint8), 1)
        app1._classify_cloud_vision = lambda *a, **k: {"ok": True, "bin": "1R", "title": "Toán 10", "confidence": 0.96, "via": "Mock"}
        app1._append_scan_log = lambda scan, crop: (_ for _ in ()).throw(RuntimeError("disk full"))
        app1.trigger_q.put((time.monotonic(), None, 0, 0.0, True, None))
        app1.trigger_q.put(None)
        t1 = threading.Thread(target=app1._ai_worker, daemon=True)
        t1.start()
        t1.join(timeout=2.0)
        self.assertEqual(sent1, ["1R"])

        # 1b. Lỗi TRƯỚC khi gửi lệnh vẫn phải gửi default_bin dự phòng
        app1b = _make_worker_app()
        sent1b = []
        app1b.send_cmd = lambda c: sent1b.append(c) or True
        app1b._get_frame = lambda: (_ for _ in ()).throw(RuntimeError("cam read error"))
        app1b._append_scan_log = lambda scan, crop: None
        app1b.trigger_q.put((time.monotonic(), None, 0, 0.0, True, None))
        app1b.trigger_q.put(None)
        t1b = threading.Thread(target=app1b._ai_worker, daemon=True)
        t1b.start()
        t1b.join(timeout=2.0)
        self.assertEqual(sent1b, ["PASS"])

        # 3. _clear_pending_triggers hủy timer + trigger_q, gửi đúng số CANCEL và báo số cuốn cần đặt lại
        app3 = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app3._pending_timers_lock = threading.Lock()
        app3._pending_timers = set()
        app3.trigger_q = queue.Queue()
        app3.ui_q = queue.Queue()
        app3.cam_run = False
        app3.capture_delay_ms = 250
        app3._last_trigger_ts = 0.0
        app3._closing = False
        app3._reject_block_until = 0.0
        sent3 = []
        logs3 = []
        app3._get_frame = lambda: (np.zeros((40, 40, 3), dtype=np.uint8), 1)
        app3.send_cmd = lambda c: sent3.append(c) or True
        app3.log_ai = lambda m: logs3.append(m)

        app3._enqueue_trigger(t_trig=10.0, from_esp=True)
        app3.trigger_q.put((11.0, None, 0, 0.0, True, None))
        app3.trigger_q.put((11.5, None, 0, 0.0, True, None))
        app3.trigger_q.put((12.0, None, 0, 0.0, False, None))
        app3.trigger_q.put(None)

        cleared = ui_modern.ModernBookSortApp._clear_pending_triggers(app3, send_cancel=True, reason="Test Dừng")
        self.assertEqual(cleared, 4)
        self.assertEqual(sent3, ["CANCEL", "CANCEL", "CANCEL"])
        self.assertIsNone(app3.trigger_q.get_nowait())
        self.assertTrue(app3.trigger_q.empty())
        self.assertTrue(any("4 cuốn cần đặt lại lên băng tải" in m for m in logs3))
        ui3 = []
        while not app3.ui_q.empty():
            ui3.append(app3.ui_q.get_nowait())
        self.assertTrue(any(k == "badge" and "4 cuốn cần đặt lại lên băng tải" in v[0] for k, v in ui3))
        time.sleep(0.32)
        self.assertTrue(app3.trigger_q.empty())
        self.assertEqual(sent3, ["CANCEL", "CANCEL", "CANCEL"])

        # 2 + 3. REJECT gửi REJECT_REV TRƯỚC khi _clear_pending_triggers xả CANCEL để ESP32 thấy aiPendingCount >= 2
        app2 = _make_worker_app()
        app2.auto_reject_non_book = True
        app2.reject_rev_ms = 3000
        app2._pending_timers_lock = threading.Lock()
        app2._pending_timers = set()
        app2.trigger_q.put((20.0, None, 0, 0.0, True, None))
        sent2 = []
        app2.send_cmd = lambda c: sent2.append(c) or True
        app2._append_scan_log = lambda scan, crop: None
        app2._finalize_non_book_or_empty("REJECT", "vật lạ", "vật lạ", "Test", 0.9, 10, None, from_esp=True)
        self.assertEqual(sent2, ["REJECT_REV", "CANCEL"])

        # 2 + 3 + 4. _on_esp_line xử lý REJECT_STOP_HOLD:BEHIND, hủy S trong reject_block, fallback UNKNOWN_CMD: M1R
        app_e = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_e.conveyor_running = True
        app_e._reject_block_until = 0.0
        app_e._alarm_enabled = True
        app_e.ui_q = queue.Queue()
        app_e.trigger_q = queue.Queue()
        sent_e = []
        alarms_e = []
        logs_e = []
        app_e.send_cmd = lambda c: sent_e.append(c) or True
        app_e._play_pc_alarm = lambda kind="siren": alarms_e.append(kind) or True
        app_e.log_esp = lambda m: logs_e.append(m)

        app_e._on_esp_line("REJECT_STOP_HOLD:BEHIND")
        self.assertFalse(app_e.conveyor_running)
        self.assertEqual(alarms_e, ["siren"])
        self.assertEqual(sent_e[-1], "STATUS")
        ui_e = []
        while not app_e.ui_q.empty():
            ui_e.append(app_e.ui_q.get_nowait())
        self.assertIn(("conv", False), ui_e)

        sent_e.clear()
        app_e._reject_block_until = time.monotonic() + 5.0
        app_e._on_esp_line("S")
        self.assertEqual(sent_e, ["CANCEL"])
        self.assertTrue(app_e.trigger_q.empty())

        sent_e.clear()
        app_e._on_esp_line("UNKNOWN_CMD: M1R")
        self.assertEqual(sent_e, ["1R"])

        # 4. Kiểm tra lệnh gạt tay tách biệt trong ui_modern & Firmware V2.6.5
        for mc in ("M1R", "M2R", "MPASS"):
            self.assertIn(mc, ui_modern._SERIAL_CRITICAL_CMDS)
        with open(os.path.join(ROOT, "src", "booksort", "ui", "desktop_app.py"), "r", encoding="utf-8") as f:
            ui_src = f.read()
        for mc in ('self.send_cmd("M1R")', 'self.send_cmd("M2R")', 'self.send_cmd("MPASS")'):
            self.assertIn(mc, ui_src)

        with open(os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino"), "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in (
            "V2.6.",
            "hasPendingBehind",
            "aiPendingCount >= 2",
            "REJECT_STOP_HOLD:BEHIND",
            "resetSensorLatches(false)",
            'cmd == "M1R"',
            'cmd == "M2R"',
            'cmd == "MPASS"',
            "emaS1ToS2Ms",
            "computeRescueWindowMs",
        ):
            self.assertIn(tok, ino_src, f"Thiếu {tok} trong esp32_firmware.ino")

        # 6. Luật Mode 2 trả None khi hòa điểm
        self.assertIsNone(core.fast_rule("Văn hóa", "mode2"))
        self.assertEqual(core.fast_rule("Hóa học 10", "mode2")[0], "1R")
        self.assertEqual(core.fast_rule("Ngữ văn 10", "mode2")[0], "2R")

        # Mức thấp 1. pick_consensus ưu tiên chuỗi sạch thay vì chuỗi dài nhiều nhiễu
        cands = [
            {"text": "Toán 10 ### @@@ %%% 99817263", "conf": 0.82},
            {"text": "Toán 10", "conf": 0.88},
            {"text": "Toán 10", "conf": 0.85},
        ]
        best_i, _ = core.pick_consensus(cands)
        self.assertIn(best_i, (1, 2))
        self.assertEqual(cands[best_i]["text"], "Toán 10")

    def test_26_full_security_thread_safety_xss_firebase_and_fw_v266(self):
        import inspect
        import io
        import json
        import queue
        import tempfile
        import threading
        import cv2
        from booksort.web import server_app as dash
        from booksort.data import firebase_sync as fbsync
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.hardware import phone_cam_server as pcs
        from booksort.ui import desktop_app as ui_modern

        # 1. _ocr_one lưu preferred_ocr_angle qua save_app_config -> không làm rò key/PIN vào config.json
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            gv.save_app_config(cfg_p, {
                "gemini_api_key": "AIzaTestLeakCheck123",
                "admin_pin": "4321",
                "preferred_ocr_angle": 0,
            })
            app_o = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app_o._config_lock = threading.Lock()
            app_o.config = gv.load_app_config(cfg_p)
            app_o._preferred_ocr_angle = 0
            app_o.active_mode = "mode1"
            app_o.scan_zone = "full"
            app_o.scan_zone_frac = 0.52
            app_o.roi_mode = "full"
            app_o.ai_engine = "fast"
            app_o.reader = None
            app_o.log_ai = lambda m: None
            app_o._extract_roi_crop = lambda f, custom_roi=None: (None, f.copy())
            with patch.object(core, "CONFIG_FILE", cfg_p), \
                 patch.object(core, "ocr_book_crop", return_value={
                     "text": "Toán 10", "conf": 0.92, "angle_used": 90,
                     "used_full_fallback": False, "debug_msg": "", "debug_code": "OK",
                 }):
                app_o._ocr_one(np.full((180, 180, 3), 240, dtype=np.uint8))
            with open(cfg_p, "r", encoding="utf-8") as cf:
                raw_cfg = json.load(cf)
            self.assertEqual(raw_cfg.get("preferred_ocr_angle"), 90)
            self.assertEqual(raw_cfg.get("gemini_api_key"), "")
            self.assertNotIn("admin_pin", raw_cfg)
            self.assertEqual(gv.load_app_config(cfg_p).get("gemini_api_key"), "AIzaTestLeakCheck123")

        # 2. Backup cũ đã sạch key và repo đã khởi tạo git
        snap_cfg = os.path.join(ROOT, "backups", "snapshot_pre_opt_20261124", "config.json")
        if os.path.isfile(snap_cfg):
            with open(snap_cfg, "r", encoding="utf-8") as sf:
                snap_d = json.load(sf)
            self.assertEqual(snap_d.get("gemini_api_key", ""), "")
            self.assertEqual(snap_d.get("openrouter_api_key", ""), "")
            self.assertNotIn("admin_pin", snap_d)
        self.assertTrue(os.path.isdir(os.path.join(ROOT, ".git")))

        # 3. Firebase Hosting không xuất admin_snapshot.json mặc định + xóa file cũ + deploy dùng shell=False
        with tempfile.TemporaryDirectory() as td:
            db_fb = ldb.LibraryDB(os.path.join(td, "fb.db"), base_dir=td)
            try:
                out_dir = os.path.join(td, "fb_out")
                os.makedirs(os.path.join(out_dir, "admin"), exist_ok=True)
                with open(os.path.join(out_dir, "admin_snapshot.json"), "w", encoding="utf-8") as af:
                    af.write("{}")
                with open(os.path.join(out_dir, "admin", "index.html"), "w", encoding="utf-8") as ah:
                    ah.write("old")
                res_b = fbsync.export_hosting_bundle(db_fb, out_dir=out_dir)
                self.assertTrue(res_b["ok"])
                self.assertTrue(os.path.isfile(os.path.join(out_dir, "index.html")))
                self.assertTrue(os.path.isfile(os.path.join(out_dir, "catalog_snapshot.json")))
                self.assertFalse(os.path.exists(os.path.join(out_dir, "admin_snapshot.json")))
                self.assertFalse(os.path.exists(os.path.join(out_dir, "admin")))
            finally:
                db_fb.close()
            self.assertFalse(fbsync.deploy_hosting("bad project!")["ok"])
            with patch.object(fbsync.subprocess, "run", return_value=type("P", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()) as m_run:
                r_dep = fbsync.deploy_hosting("ocr-book-15529")
                self.assertTrue(r_dep["ok"])
                self.assertFalse(m_run.call_args.kwargs.get("shell", True))

        # 4. Serial TX Lock giữ nguyên thứ tự lệnh critical khi xả STATUS + WARN:QUEUE_OVERFLOW
        app_s = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_s.ser_lock = threading.Lock()
        app_s._serial_tx_lock = threading.Lock()
        app_s._serial_tx_q = queue.Queue()
        app_s.ui_q = queue.Queue()
        app_s.ser = object()
        s_logs = []
        app_s.log_esp = lambda m: s_logs.append(m)
        for i in range(72):
            app_s.send_cmd("STATUS")
            if i == 5:
                app_s.send_cmd("1R")
            elif i == 25:
                app_s.send_cmd("2R")
            elif i == 45:
                app_s.send_cmd("PASS")
        q_cmds = []
        while not app_s._serial_tx_q.empty():
            q_cmds.append(app_s._serial_tx_q.get_nowait())
        crit_order = [c for c in q_cmds if c in ("1R", "2R", "PASS")]
        self.assertEqual(crit_order, ["1R", "2R", "PASS"])

        app_s._on_esp_line("WARN:QUEUE_OVERFLOW")
        self.assertTrue(any("FIFO" in m for m in s_logs))
        self.assertEqual(app_s.ui_q.get_nowait()[0], "badge")

        # 5. Web templates loại bỏ DOM XSS onclick chuỗi thoát nháy đơn & JSON.stringify
        for tpl_name in ("index.html", "public.html", "judge.html"):
            with open(os.path.join(ROOT, "web_templates", tpl_name), "r", encoding="utf-8") as tf:
                src = tf.read()
            self.assertNotIn("replace(/'/g", src, f"{tpl_name} vẫn còn inline replace quote trong onclick")
            self.assertNotIn("JSON.stringify(b)", src)
        with open(os.path.join(ROOT, "web_templates", "index.html"), "r", encoding="utf-8") as tf:
            idx_src = tf.read()
        for tok in ("data-subj=", "data-action=", "_BOOKS_BY_ID", "_LOANS_BY_ID"):
            self.assertIn(tok, idx_src)
        with open(os.path.join(ROOT, "web_templates", "public.html"), "r", encoding="utf-8") as pf:
            pub_src = pf.read()
        for tok in ("data-subject=", "data-title="):
            self.assertIn(tok, pub_src)

        # 6 & 7. Deduplicated _commit_book_scan + shutdown helpers
        self.assertTrue(hasattr(ui_modern.ModernBookSortApp, "_commit_book_scan"))
        self.assertTrue(callable(getattr(dash, "stop_dashboard_server", None)))
        self.assertTrue(callable(getattr(pcs, "stop_phone_cam_servers", None)))
        self.assertTrue(callable(getattr(ldb, "close_shared_db", None)))

        # 8. Web Admin PIN khóa cả /api/loans, /api/scans, rate-limit 429, validate ảnh trả, path confinement, CSV escape, Phone Cam limit
        with tempfile.TemporaryDirectory() as td:
            gv.save_app_config(os.path.join(td, "config.json"), {"admin_pin": "5678"})
            db_w = ldb.LibraryDB(os.path.join(td, "sec.db"), base_dir=td)
            try:
                scans_dir = os.path.join(td, "scans")
                os.makedirs(scans_dir, exist_ok=True)
                ok_jpg, jbuf = cv2.imencode(".jpg", np.zeros((100, 100, 3), dtype=np.uint8))
                self.assertTrue(ok_jpg)
                with open(os.path.join(scans_dir, "cover.jpg"), "wb") as bf:
                    bf.write(jbuf.tobytes())
                self.assertEqual(db_w._resolve_scan_image_abs(os.path.join(td, "secrets.local.json")), "")
                self.assertTrue(db_w._resolve_scan_image_abs("scans/cover.jpg").endswith("cover.jpg"))

                bk = db_w.create_book({"title": "=cmd|'/C calc'!A0", "cover_image": "scans/cover.jpg"})
                self.assertIn(b"'=cmd|'/C calc'!A0", db_w.export_books_csv())
                ln = db_w.create_loan({"book_id": bk["id"], "borrower_name": "Nguyen Van B"})

                wapp = dash.create_app(db_w)
                wc = wapp.test_client()
                for ep in ("/api/loans", "/api/scans", "/api/events", "/api/dashboard"):
                    self.assertEqual(wc.get(ep).status_code, 401, f"{ep} phải khóa PIN khi đã đặt admin_pin")
                    self.assertEqual(wc.get(ep, headers={"X-Admin-Pin": "5678"}).status_code, 200)

                bad_cmp = wc.post(
                    f"/api/loans/{ln['id']}/compare-return",
                    headers={"X-Admin-Pin": "5678"},
                    data={"image": (io.BytesIO(b"not-a-valid-image"), "evil.jpg")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(bad_cmp.status_code, 400)

                for _ in range(8):
                    self.assertEqual(wc.get("/api/loans", headers={"X-Admin-Pin": "0000"}).status_code, 401)
                self.assertEqual(wc.get("/api/loans", headers={"X-Admin-Pin": "0000"}).status_code, 429)
            finally:
                db_w.close()

        pc_app = pcs.create_phone_cam_app(pcs.FrameRelayBuffer())
        self.assertEqual(pc_app.config.get("MAX_CONTENT_LENGTH"), 6 * 1024 * 1024)
        self.assertIn("time.monotonic()", inspect.getsource(pcs.FrameRelayBuffer))
        with open(os.path.join(ROOT, "google_apps_script_drive_upload.gs"), "r", encoding="utf-8") as gf:
            self.assertIn("DAT_MA_BI_MAT_TAI_DAY", gf.read())
        with open(os.path.join(ROOT, "src", "booksort", "hardware", "servo_calibrator.py"), "r", encoding="utf-8") as scf:
            self.assertIn("save_app_config", scf.read())

        # 9. Firmware V2.6.6 không delay(35), dùng buffer tĩnh char inputBuf[128] & báo WARN:QUEUE_OVERFLOW
        with open(os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino"), "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in (
            "V2.6.6",
            "CONV_DIR_DEADTIME_MS",
            "updateConveyorDeadtime",
            "char inputBuf[128]",
            "WARN:QUEUE_OVERFLOW",
        ):
            self.assertIn(tok, ino_src, f"Thiếu {tok} trong esp32_firmware.ino")
        self.assertNotIn("delay(35)", ino_src)

    def test_27_ui_consistency_14_subjects_cloud_stats_scan_bins_and_pin_modal(self):
        import queue
        import re
        import sqlite3
        import tempfile
        import threading
        from booksort.ocr import core as core
        from booksort.web import server_app as dash
        from booksort.library import db as ldb
        from booksort.ui import desktop_app as ui_modern

        # 1. Đồng bộ 14 môn học giữa Desktop InventoryManager, SQLite DEFAULT_SUBJECTS, Admin HTML & Public HTML
        self.assertEqual(len(core.InventoryManager.SUBJECTS), 14)
        self.assertEqual(set(core.InventoryManager.SUBJECTS), set(ldb.DEFAULT_SUBJECTS))
        with open(os.path.join(ROOT, "web_templates", "index.html"), "r", encoding="utf-8") as fh:
            idx_html = fh.read()
        with open(os.path.join(ROOT, "web_templates", "public.html"), "r", encoding="utf-8") as fh:
            pub_html = fh.read()
        for subj in ("HĐTN &amp; HN", "GDQP &amp; AN"):
            self.assertIn(subj, idx_html)
        for subj in ("HĐTN & HN", "GDQP & AN"):
            self.assertIn(subj, pub_html)
        self.assertIn("--warn-soft", idx_html)
        self.assertIn('id="pin-modal"', idx_html)
        self.assertIn("resp.status === 401", idx_html)
        self.assertIn("BookSort Library", idx_html)
        self.assertIn("Bản Public cho User", idx_html)
        sb_nav = re.search(r'<nav class="sb-nav">(.*?)</nav>', idx_html, flags=re.S)
        self.assertIsNotNone(sb_nav)
        self.assertNotIn('href="/public"', sb_nav.group(1))

        # 2. LibraryDB Schema v4: migrate từ bảng scans v3 cũ + lưu REJECT/STOP/EMPTY không ép về PASS + tách khỏi Public/Loans
        with tempfile.TemporaryDirectory() as td:
            db_p = os.path.join(td, "v3_legacy.db")
            con = sqlite3.connect(db_p)
            con.executescript(
                """
                CREATE TABLE books (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    isbn TEXT UNIQUE, title TEXT NOT NULL, normalized_title TEXT NOT NULL,
                    author TEXT DEFAULT '', publisher TEXT DEFAULT '', publish_year INTEGER,
                    subject TEXT DEFAULT 'Khác & Truyện', grade TEXT DEFAULT 'Khác', category TEXT DEFAULT '',
                    price_vnd INTEGER, currency TEXT DEFAULT 'VND', default_bin TEXT DEFAULT 'PASS',
                    ppdvn_verified INTEGER DEFAULT 0, source TEXT DEFAULT 'manual',
                    total_copies INTEGER DEFAULT 1, available_copies INTEGER DEFAULT 1,
                    condition_summary TEXT DEFAULT 'Tốt', cover_image TEXT DEFAULT '', notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '2026-01-01 00:00:00',
                    updated_at TEXT NOT NULL DEFAULT '2026-01-01 00:00:00'
                );
                CREATE TABLE scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scan_uid TEXT UNIQUE, scanned_at TEXT NOT NULL,
                    book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
                    ocr_text TEXT DEFAULT '',
                    bin TEXT NOT NULL CHECK(bin IN ('1R', '2R', 'PASS')),
                    via TEXT DEFAULT '', ai_note TEXT DEFAULT '',
                    ocr_conf REAL DEFAULT 0.0, latency_ms INTEGER DEFAULT 0,
                    mode_key TEXT DEFAULT 'mode1', engine TEXT DEFAULT 'hybrid',
                    image_path TEXT DEFAULT '', verified INTEGER DEFAULT 0, expected_bin TEXT
                );
                INSERT INTO scans(scan_uid, scanned_at, ocr_text, bin, via)
                VALUES ('old-1', '2026-01-01 10:00:00', 'Toán 10 Tập 1', '1R', 'Fast-Rule');
                """
            )
            con.commit()
            con.close()

            db4 = ldb.LibraryDB(db_path=db_p, base_dir=td)
            try:
                old_list = db4.list_scans()["items"]
                self.assertEqual(len(old_list), 1)
                self.assertEqual(old_list[0]["ocr_text"], "Toán 10 Tập 1")

                db4.record_scan({"ocr_text": "Chai nước", "bin": "REJECT", "via": "OpenRouter (qwen/qwen3-vl-8b-instruct)", "ocr_conf": 0.91, "latency_ms": 950})
                db4.record_scan({"ocr_text": "Truyện Kiều", "bin": "STOP", "via": "OpenRouter (qwen/qwen3.7-flash)", "ocr_conf": 0.89, "latency_ms": 820})
                db4.record_scan({"ocr_text": "Băng tải trống", "bin": "EMPTY", "via": "Offline CV", "ocr_conf": 0.0, "latency_ms": 120})

                rej_only = db4.list_scans(bin_filter="REJECT")["items"]
                self.assertEqual(len(rej_only), 1)
                self.assertEqual(rej_only[0]["bin"], "REJECT")

                pub_cat = db4.get_public_catalog()
                pub_titles = [it["title"] for it in pub_cat["items"]]
                self.assertIn("Toán 10 Tập 1", pub_titles)
                self.assertNotIn("Chai nước", pub_titles)
                self.assertNotIn("Truyện Kiều", pub_titles)
                lend_titles = [it["title"] for it in db4.list_lendable_items()]
                self.assertNotIn("Chai nước", lend_titles)
                self.assertNotIn("Truyện Kiều", lend_titles)

                # 3. Dashboard đếm đúng OpenRouter/Cloud vào cloud_calls & xuất đủ bins REJECT/STOP/EMPTY
                payload = dash.build_dashboard_payload(db4)
                self.assertEqual(payload["kpi"]["cloud_calls"], 2)
                self.assertLess(payload["kpi"]["cloud_saved_pct"], 100.0)
                self.assertEqual(payload["bins"]["REJECT"], 1)
                self.assertEqual(payload["bins"]["STOP"], 1)
                self.assertEqual(payload["bins"]["EMPTY"], 1)

                # Reset inventory đồng bộ SQLite + inventory.json với 14 môn
                db4.set_inventory("HĐTN & HN", "10", delta=3)
                db4.reset_inventory()
                mat = db4.get_inventory_matrix()
                self.assertEqual(len(mat), 14)
                self.assertTrue(all(r["total"] == 0 for r in mat))
            finally:
                db4.close()

        # 4. Kiểm tra UI Desktop helpers: kpi_acc='--' khi chưa quét, nhãn nút ngắn gọn, STATUS parse đầy đủ
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.stats = {"ok": 0, "fix": 0}
        app.stats_lock = threading.Lock()
        app.scans_lock = threading.Lock()
        app.history = []
        app._total_scans_count = 0
        app._total_cmd_ms_sum = 0
        acc_texts = []

        class _FakeLbl:
            def __init__(self, sink=None):
                self.sink = sink

            def configure(self, **kw):
                if self.sink is not None and "text" in kw:
                    self.sink.append(kw["text"])

        app.kpi_total = _FakeLbl()
        app.kpi_acc = _FakeLbl(acc_texts)
        app.kpi_time = _FakeLbl()
        app._refresh_stats()
        self.assertEqual(acc_texts[-1], "--")

        btn_texts = {}
        app.btn_1r = _FakeLbl(btn_texts.setdefault("1R", []))
        app.btn_2r = _FakeLbl(btn_texts.setdefault("2R", []))
        app.btn_pass = _FakeLbl(btn_texts.setdefault("PASS", []))
        app.active_mode = "mode1"
        app._update_bin_button_labels()
        self.assertRegex(btn_texts["1R"][-1], r"^1R · .+ \[1\]$")
        self.assertRegex(btn_texts["2R"][-1], r"^2R · .+ \[2\]$")
        self.assertRegex(btn_texts["PASS"][-1], r"^PASS · .+ \[P\]$")
        self.assertLessEqual(len(btn_texts["PASS"][-1]), 25)

        app.ui_q = queue.Queue()
        app.log_esp = lambda *a, **k: None
        app._on_esp_line("SENSORS:0,0,0|POL:LOW|CONV:ON|SPD:120|SWEEP:420|Q:1,0|REJ:2800|LIMITS:25,125,20,85")
        q_items = []
        while not app.ui_q.empty():
            q_items.append(app.ui_q.get_nowait())
        hw_evts = [p for k, p in q_items if k == "hw_status"]
        self.assertEqual(len(hw_evts), 1)
        self.assertEqual(hw_evts[0]["pol"], "LOW")
        self.assertEqual(hw_evts[0]["spd"], 120)
        self.assertEqual(hw_evts[0]["sweep"], 420)
        self.assertEqual(hw_evts[0]["rej"], 2800)
        self.assertEqual(hw_evts[0]["limits"], [25, 125, 20, 85])

    def test_28_minimal_icons_app_and_reports(self):
        import re
        import threading
        import docx
        from booksort.ui import desktop_app as ui_modern

        deco_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u25A0-\u25FF\u2B00-\u2BFF\uFE0F\u200D]")
        text_targets = [
            "ui_modern.py",
            "phone_cam_server.py",
            "servo_calibrator.py",
            "app_gui_ocr.py",
            "gemini_vision.py",
            "drive_cache_sync.py",
            "book_lookup.py",
            "web_templates/index.html",
            "web_templates/public.html",
            "web_templates/judge.html",
            "firebase_hosting/index.html",
            "firebase_hosting_judge/index.html",
            "BAO_CAO_DU_AN_NHAP.md",
            "README.md",
        ]
        for rel in text_targets:
            p = os.path.join(ROOT, rel)
            if not os.path.isfile(p):
                continue
            with open(p, "r", encoding="utf-8") as f:
                lines = f.readlines()
            leftover = []
            for idx, ln in enumerate(lines, 1):
                for ch in deco_re.findall(ln):
                    if ch == "✕" and rel.endswith(".html"):
                        continue
                    if rel == "app_gui_ocr.py" and ch in ("★", "☆"):
                        continue
                    leftover.append((idx, ch))
            self.assertEqual(leftover, [], f"Còn icon trang trí trong {rel}: {leftover}")
            if rel.endswith(".html"):
                src = "".join(lines)
                self.assertNotIn("<svg", src.lower(), f"Còn thẻ <svg> trong {rel}")

        for fn in (
            "BAO_CAO_KET_QUA_DU_AN_CHINH_SUA_v6.docx",
            "BAO_CAO_KET_QUA_DU_AN_CHINH_SUA_v7_15TRANG.docx",
            "PHU_LUC_4_BAO_CAO_TOM_TAT.docx",
            "PHU_LUC_7_KHAI_BAO_AI.docx",
        ):
            fp = os.path.join(ROOT, fn)
            if not os.path.isfile(fp):
                continue
            d = docx.Document(fp)
            hits = []
            for pi, para in enumerate(d.paragraphs):
                if deco_re.search(para.text):
                    hits.append(f"P{pi}")
            for ti, tbl in enumerate(d.tables):
                for ri, row in enumerate(tbl.rows):
                    for ci, cell in enumerate(row.cells):
                        if deco_re.search(cell.text):
                            hits.append(f"T{ti}R{ri}C{ci}")
            for si, sec in enumerate(d.sections):
                for kind, hf in (("H", sec.header), ("F", sec.footer)):
                    for pi, para in enumerate(hf.paragraphs):
                        if deco_re.search(para.text):
                            hits.append(f"S{si}{kind}{pi}")
            self.assertEqual(hits, [], f"Còn icon trang trí trong {fn}: {hits}")

        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.models_ready = threading.Event()
        app.models_ready.set()
        app.cloud_provider = "gemini"
        app.gemini_model = "gemini-flash-lite-latest"
        app.gemini_api_key = ""
        app.openrouter_api_key = ""
        app.log_ai = lambda *a, **k: None
        app._sync_roi_menu_state = lambda *a, **k: None
        app._refresh_ai_pill = lambda *a, **k: None
        app._save_config = lambda *a, **k: None

        app._on_engine_changed("Hybrid")
        self.assertEqual(app.ai_engine, "hybrid")
        app._on_engine_changed("Cloud Vision")
        self.assertEqual(app.ai_engine, "gemini")
        app._on_engine_changed("Cục Bộ")
        self.assertEqual(app.ai_engine, "fast")

    def test_29_stale_cam_capture_time_and_camera_fps_defaults(self):
        import inspect
        import queue
        import threading
        import time
        from booksort.hardware import phone_cam_server as pcs
        from booksort.ui import desktop_app as ui_modern

        now = time.monotonic()

        # 1. Ảnh tươi (0.05s lúc chụp) nhưng nằm chờ trong trigger_q 2.55s -> KHÔNG báo giả ERR_HW_CAM_STALE
        app_ok = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_ok.cam_run = True
        app_ok.conveyor_running = True
        app_ok.ai_engine = "gemini"
        app_ok.active_mode = "mode1"
        app_ok.custom_rules = {}
        app_ok.gemini_model = "gemini-flash-lite-latest"
        app_ok.gemini_timeout = 10.0
        app_ok.drive_uploader = None
        app_ok.enable_phash_cache = False
        app_ok.tracking_active = False
        app_ok.scan_zone = "full"
        app_ok.scan_zone_frac = 0.52
        app_ok.scan_seq = 0
        app_ok.scans_lock = threading.Lock()
        app_ok.history = []
        app_ok._history_max = ui_modern.MAX_HISTORY_ITEMS
        app_ok._total_scans_count = 0
        app_ok._total_cmd_ms_sum = 0
        app_ok.ui_q = queue.Queue()
        app_ok.trigger_q = queue.Queue()
        app_ok._pending_timers = set()
        app_ok._pending_timers_lock = threading.Lock()

        sent_ok = []
        alarms_ok = []
        cloud_calls = {"n": 0}
        app_ok.send_cmd = lambda c: sent_ok.append(c) or True
        app_ok.log_ai = lambda m: None
        app_ok._play_pc_alarm = lambda kind="siren": alarms_ok.append(kind) or True
        app_ok._append_scan_log = lambda scan, crop: None
        app_ok._lookup_vision_cache = lambda *a, **k: None
        app_ok._is_gemini_circuit_open = lambda: False
        app_ok._record_gemini_outcome = lambda ok, err="": None
        app_ok._refine_mode3_cloud_result = lambda r, t, n, c, v: (r, n, v)

        def _fake_cloud(*a, **k):
            cloud_calls["n"] += 1
            return {
                "ok": True,
                "bin": "1R",
                "title": "Ngữ Văn 10",
                "category": "Lớp 10",
                "confidence": 0.96,
                "via": "MockCloud",
                "crop": None,
                "subject": "Ngữ Văn",
                "grade": "10",
            }

        app_ok._classify_cloud_vision = _fake_cloud
        app_ok._process_book(
            pre_frame=np.zeros((120, 160, 3), dtype=np.uint8),
            pre_fid=10,
            pre_frame_ts=now - 2.60,
            from_esp=True,
            pre_captured_at=now - 2.55,
        )
        self.assertEqual(cloud_calls["n"], 1)
        self.assertEqual(sent_ok, ["1R"])
        self.assertEqual(alarms_ok, [])
        self.assertTrue(app_ok.conveyor_running)

        # 2. Khung hình thực sự cũ lúc chụp (3.0s > STALE_FRAME_SEC) -> vẫn dừng băng tải và gửi CANCEL
        app_bad = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_bad.cam_run = True
        app_bad.conveyor_running = True
        app_bad.ai_engine = "gemini"
        app_bad.active_mode = "mode1"
        app_bad.custom_rules = {}
        app_bad.drive_uploader = None
        app_bad.ui_q = queue.Queue()
        app_bad.trigger_q = queue.Queue()
        app_bad._pending_timers = set()
        app_bad._pending_timers_lock = threading.Lock()
        sent_bad = []
        app_bad.send_cmd = lambda c: sent_bad.append(c) or True
        app_bad.log_ai = lambda m: None
        app_bad._play_pc_alarm = lambda kind="siren": True
        app_bad._process_book(
            pre_frame=np.zeros((120, 160, 3), dtype=np.uint8),
            pre_fid=11,
            pre_frame_ts=now - 5.0,
            from_esp=True,
            pre_captured_at=now - 2.0,
        )
        self.assertEqual(sent_bad, ["CONV_OFF", "CANCEL"])
        self.assertFalse(app_bad.conveyor_running)

        # 3. _enqueue_trigger ghi t_cap tại phần tử thứ 7 trong tuple đưa vào trigger_q
        app_enq = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_enq._closing = False
        app_enq._last_trigger_ts = 0.0
        app_enq._reject_block_until = 0.0
        app_enq.capture_delay_ms = 0
        app_enq._pending_timers = set()
        app_enq._pending_timers_lock = threading.Lock()
        app_enq.trigger_q = queue.Queue()
        app_enq.latest_frame_ts = now - 0.02
        app_enq.ai_engine = "fast"
        app_enq._get_frame = lambda: (np.zeros((64, 64, 3), dtype=np.uint8), 5)
        app_enq._enqueue_trigger(t_trig=100.0, from_esp=True)
        enq_item = app_enq.trigger_q.get(timeout=2)
        self.assertEqual(len(enq_item), 7)
        self.assertGreater(enq_item[6], 0.0)

        # 4. Phone Cam mặc định HD 1280x720 (giữ 2560x1440) và open_camera cấu hình MJPG + CAP_PROP_FPS
        self.assertIn('value="1280x720" selected', pcs.PHONE_WEB_HTML)
        self.assertIn("2560x1440", pcs.PHONE_WEB_HTML)
        open_cam_src = inspect.getsource(ui_modern.ModernBookSortApp.open_camera)
        self.assertIn("MJPG", open_cam_src)
        self.assertIn("CAP_PROP_FPS", open_cam_src)

    def test_30_mode3_semantic_reject_fast_and_web_desktop_sync(self):
        import json
        import queue
        import tempfile
        import threading
        import time
        from unittest.mock import MagicMock, patch
        from booksort.data import book_lookup as blookup
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.ui import desktop_app as ui_modern

        user_rules = {
            "bin1_name": "N1",
            "bin1_desc": "sách tự nhiên",
            "bin2_name": "N2",
            "bin2_desc": "sách xã hội",
            "bin3_name": "N3",
            "bin3_desc": "sách tiếng anh ngôn ngữ khác trừ ngữ văn",
            "extra_prompt": "truyện thì cho băng tải chạy ngược về",
        }

        # 1. Prompt Mode 3 hướng dẫn rõ REJECT khi có 'chạy ngược về' và giữ bất biến test cũ
        m3_prompt = gv.build_gemini_vision_prompt("mode3", user_rules)
        self.assertIn('ngan="REJECT"', m3_prompt)
        self.assertIn("Tự nhiên =", m3_prompt)
        self.assertNotIn("số lớp", m3_prompt)
        self.assertNotIn("ghi tên môn vào", m3_prompt)

        # 2. Luật cục bộ Mode 3 hiểu đúng nhóm môn Tự nhiên / Xã hội / Ngoại ngữ (trừ Ngữ văn)
        for nat_title in ("Toán 11", "Sách giáo khoa Toán 11", "HÓA HỌC", "Vật Lí 10", "Sách Khoa Học Tự Nhiên 6", "CÔNG NGHỆ 10"):
            res = core.fast_rule_2servo(nat_title, "mode3", custom_rules=user_rules)
            self.assertIsNotNone(res, f"Phải khớp N1 cho {nat_title}")
            self.assertEqual(res[0], "1R", f"Sai ngăn cho {nat_title}: {res}")

        for soc_title in ("Lịch Sử 11", "Địa Lí 10", "GIÁO DỤC QUỐC PHÒNG VÀ AN NINH 11", "GIÁO DỤC KINH TẾ VÀ PHÁP LUẬT 11", "Ngữ Văn 10"):
            res = core.fast_rule_2servo(soc_title, "mode3", custom_rules=user_rules)
            self.assertIsNotNone(res, f"Phải khớp N2 cho {soc_title}")
            self.assertEqual(res[0], "2R", f"Sai ngăn cho {soc_title}: {res}")

        self.assertEqual(core.fast_rule_2servo("Tiếng Anh 12", "mode3", custom_rules=user_rules)[0], "PASS")
        self.assertIsNone(core.fast_rule_2servo("Sách Tiếng Việt", "mode3", custom_rules=user_rules))

        # 3. _refine_mode3_cloud_result sửa các ca Cloud tự tin sai & kích hoạt REJECT cho truyện mà không gọi web_lookup
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.active_mode = "mode3"
        app.custom_rules = dict(user_rules)
        app.config = {"web_lookup": True}
        app.google_books_api_key = ""
        app.book_cache = None
        app.enable_phash_cache = False
        app.cam_run = False
        app.tracking_active = False
        app.scan_zone = "bottom"
        app.scan_zone_frac = 0.52
        app.roi_mode = "auto"
        app.auto_reject_non_book = True
        app.reject_rev_ms = 3000
        app.ai_engine = "gemini"
        app.cloud_provider = "openrouter"
        app.gemini_model = "gemini-flash-lite-latest"
        app.openrouter_model = "google/gemini-2.5-flash-lite"
        app.openrouter_api_key = "sk-or-test"
        app.gemini_api_key = ""
        app.gemini_timeout = 8.0
        app.models_ready = threading.Event()
        app.models_ready.set()
        app.ui_q = queue.Queue()
        app.trigger_q = queue.Queue()
        app._pending_timers = set()
        app._pending_timers_lock = threading.Lock()
        app.scans_lock = threading.Lock()
        app.history = []
        app._history_max = ui_modern.MAX_HISTORY_ITEMS
        app._total_scans_count = 0
        app._total_cmd_ms_sum = 0
        app.scan_seq = 0
        app.last_scan = None
        app.drive_uploader = None
        app._gemini_fail_streak = 0
        app._gemini_cooldown_until = 0.0
        sent_cmds = []
        app.send_cmd = lambda c: sent_cmds.append(c) or True
        app.log_ai = lambda m: None
        app._append_scan_log = lambda scan, crop=None: None

        with patch.object(blookup, "lookup_book_metadata") as m_web:
            # Cloud tự tin 0.95 bảo Lịch Sử 11 là 'sách tự nhiên' -> phải sửa thành 2R
            r1, _, v1 = app._refine_mode3_cloud_result("1R", "Lịch Sử 11", "sách tự nhiên", 0.95, "OpenRouter")
            self.assertEqual(r1, "2R")
            self.assertIn("Fast-Rule", v1)

            # Cloud bảo Toán 11 là 2R (conf=0.95) -> phải sửa thành 1R
            r2, _, _ = app._refine_mode3_cloud_result("2R", "Sách giáo khoa Toán 11", "Sách giáo khoa", 0.95, "OpenRouter")
            self.assertEqual(r2, "1R")

            # Cloud bảo Hóa Học là 2R (conf=0.90) -> phải sửa thành 1R
            r3, _, _ = app._refine_mode3_cloud_result("2R", "HÓA HỌC", "Sách giáo khoa Hóa học", 0.90, "OpenRouter")
            self.assertEqual(r3, "1R")

            # Truyện khi extra_prompt yêu cầu 'chạy ngược về' -> REJECT (kể cả khi Cloud cho 1R)
            r4, _, _ = app._refine_mode3_cloud_result("1R", "Cho tôi xin một vé đi tuổi thơ", "Nguyễn Nhật Ánh", 0.98, "OpenRouter")
            self.assertEqual(r4, "REJECT")
            r5, _, _ = app._refine_mode3_cloud_result("2R", "Tôi thấy hoa vàng trên cỏ xanh", "", 0.95, "OpenRouter")
            self.assertEqual(r5, "REJECT")
            m_web.assert_not_called()

        # _process_book gửi REJECT_REV khi _refine_mode3_cloud_result trả về REJECT
        frame = np.full((180, 180, 3), 180, dtype=np.uint8)
        app._get_frame = lambda: (frame, 1)
        sent_cmds.clear()
        with patch.object(
            ui_modern.gv,
            "classify_image_with_openrouter",
            return_value={"ok": True, "bin": "1R", "is_book": True, "title": "Cho tôi xin một vé đi tuổi thơ", "category": "Nguyễn Nhật Ánh", "confidence": 0.98, "via": "OpenRouter", "crop": frame},
        ):
            app._process_book()
        self.assertEqual(sent_cmds, ["REJECT_REV"])

        # Khi luật Mode 3 có từ khóa NXB/giá -> vẫn gọi web lookup với timeout ngắn 1.2s
        app.custom_rules = {"bin1_name": "Trẻ", "bin1_desc": "NXB Trẻ", "bin2_name": "Kim Đồng", "bin2_desc": "NXB Kim Đồng", "bin3_name": "Khác", "bin3_desc": "Còn lại", "extra_prompt": ""}
        with patch.object(blookup, "lookup_book_metadata", return_value={"found": True, "publisher": "NXB Trẻ", "title": "Trên Đường Băng"}) as m_web2:
            r_pub, _, _ = app._refine_mode3_cloud_result("PASS", "Trên Đường Băng", "", 0.90, "OpenRouter")
            self.assertEqual(m_web2.call_count, 1)
            self.assertLessEqual(float(m_web2.call_args.kwargs.get("timeout", 2.0)), 1.2)
            self.assertEqual(r_pub, "1R")

        # 4. Kiểm tra đồng bộ Web <-> App 2 chiều & LearnStore tách mode & Enrich OpenRouter & Phone Cam Return
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            with open(cfg_p, "w", encoding="utf-8") as cf:
                json.dump({
                    "active_mode": "mode1",
                    "ai_engine": "gemini",
                    "cloud_provider": "openrouter",
                    "openrouter_api_key": "sk-or-secret-xyz",
                    "openrouter_model": "google/gemini-2.5-flash-lite",
                    "cam_idx": "http://127.0.0.1:8444/video",
                    "custom_rules": dict(user_rules),
                }, cf, ensure_ascii=False)

            # Legacy CSV có REJECT/STOP/EMPTY phải giữ nguyên qua sync_legacy_files
            csv_p = os.path.join(td, "scan_log.csv")
            with open(csv_p, "w", encoding="utf-8-sig") as sf:
                sf.write("time,event,scan_id,ocr_text,bin,via,ai_note,ml_bin,ml_conf,llm_bin,agree,ocr_conf,ocr_frames,ocr_agree,t_ocr_ms,t_cls_ms,t_cmd_ms,ocr_bad,image\n")
                sf.write("2026-11-27 17:00:01,scan,s_rej,Chai nước,REJECT,OpenRouter,Vật lạ,,,,,0.9,1,1.0,500,0,500,0,\n")

            db_p = os.path.join(td, "library.db")
            db = ldb.LibraryDB(db_path=db_p, base_dir=td)
            try:
                db.sync_legacy_files()
                rej_scans = db.list_scans(bin_filter="REJECT")["items"]
                self.assertEqual(len(rej_scans), 1)

                db.record_scan({"ocr_text": "Lịch Sử 11", "bin": "2R", "mode_key": "mode3", "via": "OpenRouter"})
                db.record_scan({"ocr_text": "Toán 10", "bin": "1R", "mode_key": "mode1", "via": "Fast-Rule"})

                flask_app = dash.create_app(db)
                client = flask_app.test_client()

                # PUT /api/config/mode đồng bộ sang config.json và GET /api/dashboard trả đủ mode_info + custom_rules
                upd = client.put("/api/config/mode", json={
                    "active_mode": "mode3",
                    "ai_engine": "hybrid",
                    "custom_rules": {**user_rules, "bin1_name": "Khoa học TN"},
                })
                self.assertEqual(upd.status_code, 200)
                upd_cfg = upd.get_json()["config"]
                self.assertEqual(upd_cfg["active_mode"], "mode3")
                self.assertEqual(upd_cfg["mode_info"]["bins"]["1R"]["label"], "Khoa học TN")

                dash_data = client.get("/api/dashboard").get_json()
                self.assertEqual(dash_data["config"]["custom_rules"]["bin1_name"], "Khoa học TN")
                self.assertGreaterEqual(dash_data["active_mode_bins"]["2R"], 1)
                self.assertIn("mode3", dash_data["scans_by_mode"])

                # Lọc /api/scans?mode=mode3
                m3_items = client.get("/api/scans?mode=mode3").get_json()["items"]
                self.assertTrue(all(it["mode_key"] == "mode3" for it in m3_items))
                self.assertEqual(len(m3_items), 1)

                # Kệ công khai phản ánh Mode 3 động
                pub_items = db.get_public_catalog()["items"]
                math_it = next(it for it in pub_items if it["title"] == "Toán 10")
                self.assertIn("Khoa học TN", math_it["shelf_name"])

                # Verify trên Web lưu mode_key=mode3 & đồng bộ sang LearnStore (tách biệt với mode1!)
                m3_scan_id = m3_items[0]["id"]
                self.assertEqual(client.patch(f"/api/scans/{m3_scan_id}", json={"expected_bin": "2R", "teach": True}).status_code, 200)
                ls = core.LearnStore(os.path.join(td, "learned_books.json"))
                self.assertEqual(ls.lookup("Lịch Sử 11", mode_key="mode3")[0], "2R")
                self.assertIsNone(ls.lookup("Lịch Sử 11", mode_key="mode1"))
                ls.add("Toán 11", "2R", src="user", mode_key="mode1")
                self.assertIsNone(ls.lookup("Toán 11", mode_key="mode3"))

                # LearnStore & InventoryManager tự reload khi file thay đổi bên ngoài
                time.sleep(0.02)
                db.upsert_learned("Địa Lí 10", "2R", source="web", mode_key="mode3")
                ls.reload_if_changed()
                self.assertEqual(ls.lookup("Địa Lí 10", mode_key="mode3")[0], "2R")

                inv_mgr = core.InventoryManager(os.path.join(td, "inventory.json"))
                time.sleep(0.02)
                client.put("/api/inventory", json={"subject": "Toán", "grade": "Khác", "delta": 2})
                self.assertTrue(inv_mgr.reload_if_changed())
                self.assertEqual(inv_mgr.data["Toán"]["Khác"], 2)

                # Enrich hỗ trợ OpenRouter khi cloud_provider=openrouter
                or_calls = []

                def _fake_or_post(url, **kw):
                    or_calls.append((url, kw.get("json", {}).get("model")))
                    resp = MagicMock()
                    resp.status_code = 200
                    resp.json.return_value = {
                        "choices": [{"message": {"content": json.dumps({
                            "is_book": True,
                            "title": "Lịch Sử 11",
                            "authors": ["Vũ Minh Giang"],
                            "publisher": "NXB Giáo dục Việt Nam",
                            "subject": "Lịch Sử",
                            "grade": "11",
                            "summary": "Sách giáo khoa Lịch Sử lớp 11 trình bày lịch sử thế giới cận hiện đại và lịch sử Việt Nam.",
                        })}}]
                    }
                    return resp

                with patch.object(blookup, "lookup_book_metadata", return_value={"found": False, "sources": [], "ppdvn_verified": False}), \
                     patch.object(blookup.requests, "post", side_effect=_fake_or_post):
                    r_enr = client.post(f"/api/scans/{m3_scan_id}/enrich")
                    self.assertEqual(r_enr.status_code, 200)
                    self.assertEqual(len(or_calls), 1)
                    self.assertIn("openrouter.ai", or_calls[0][0])
                    self.assertIn("openrouter_vision", r_enr.get_json()["item"]["metadata"]["sources"])

                # capture-conveyor-camera dùng đúng URL Phone Cam (không ép về int 0)
                os.makedirs(os.path.join(td, "scans"), exist_ok=True)
                import cv2 as _cv2
                _cv2.imwrite(os.path.join(td, "scans", "b_cover.jpg"), np.full((64, 64, 3), 200, dtype=np.uint8))
                bk_res = db.create_book({"title": "Sách test trả", "cover_image": "scans/b_cover.jpg"})
                loan_res = db.create_loan({"book_id": bk_res["id"], "borrower_name": "Nguyễn Văn Test", "borrow_image": "scans/b_cover.jpg"})
                seen_vc_args = []

                class _FakeCap:
                    def isOpened(self): return False
                    def release(self): pass

                with patch("cv2.VideoCapture", side_effect=lambda *a: (seen_vc_args.append(a), _FakeCap())[1]):
                    client.post(f"/api/loans/{loan_res['id']}/capture-conveyor-camera")
                self.assertEqual(seen_vc_args[0][0], "http://127.0.0.1:8444/video")
            finally:
                db.close()

    def test_31_hybrid_zero_stall_fast_tier1_local_ocr_typos_and_mode3_reject(self):
        import queue
        import tempfile
        import threading
        import time
        import cv2
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        user_rules = {
            "bin1_name": "N1",
            "bin1_desc": "sách tự nhiên",
            "bin2_name": "N2",
            "bin2_desc": "sách xã hội",
            "bin3_name": "N3",
            "bin3_desc": "sách tiếng anh ngôn ngữ khác trừ ngữ văn",
            "extra_prompt": "truyện thì cho băng tải chạy ngược về",
        }

        def _make_app(engine="hybrid", mode="mode1", ready=True):
            app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app.ai_engine = engine
            app.cloud_provider = "openrouter"
            app.openrouter_api_key = "sk-or-test"
            app.openrouter_model = "google/gemini-2.5-flash-lite"
            app.gemini_api_key = ""
            app.gemini_model = "gemini-flash-lite-latest"
            app.gemini_timeout = 6.0
            app.active_mode = mode
            app.roi_mode = "full"
            app.scan_zone = "full"
            app.scan_zone_frac = 0.52
            app.auto_reject_non_book = True
            app.reject_rev_ms = 3000
            app.enable_phash_cache = False
            app.tracking_active = False
            app.tracked_roi_full = None
            app._preferred_ocr_angle = 0
            app.custom_rules = dict(user_rules)
            app.config = {"web_lookup": False}
            app._vision_cache = []
            app._gemini_fail_streak = 0
            app._gemini_cooldown_until = 0.0
            app.scan_seq = 0
            app.last_scan = None
            app.history = []
            app.scans_lock = threading.Lock()
            app._history_max = ui_modern.MAX_HISTORY_ITEMS
            app._total_scans_count = 0
            app._total_cmd_ms_sum = 0
            app.models_ready = threading.Event()
            if ready:
                app.models_ready.set()
            app.ui_q = queue.Queue()
            app.drive_uploader = None
            app.store = type("S", (), {"lookup": lambda self, t, mode_key="": None})()
            app.ml = type("M", (), {"predict": lambda self, t: None})()
            app.log_ai = lambda m: None
            app._append_scan_log = lambda scan, crop=None: None
            app._refine_mode3_cloud_result = lambda r, t, n, c, v: (r, n, v)
            return app

        # 1. Hybrid khi models_ready chua set -> KHONG cho 12s, goi thang Cloud (<0.5s) va kich nap nen
        frame_book = np.full((240, 240, 3), 235, dtype=np.uint8)
        cv2.putText(frame_book, "TOAN 10", (30, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 3)
        app_h = _make_app(engine="hybrid", mode="mode1", ready=False)
        app_h._get_frame = lambda: (frame_book, 1)
        sent_h = []
        app_h.send_cmd = lambda c: sent_h.append(c) or True
        ensure_calls = {"n": 0}
        app_h._ensure_ocr_loaded_async = lambda silent_pill=False: ensure_calls.__setitem__("n", ensure_calls["n"] + 1)
        with patch.object(
            app_h, "_classify_cloud_vision",
            return_value={"ok": True, "bin": "1R", "title": "Toán 10", "category": "Lớp 10", "confidence": 0.96, "via": "MockOR", "crop": None},
        ) as m_cloud:
            t0 = time.perf_counter()
            app_h._process_book()
            dt = time.perf_counter() - t0
            self.assertLess(dt, 0.5)
            self.assertEqual(ensure_calls["n"], 1)
            m_cloud.assert_called_once()
            self.assertEqual(sent_h, ["1R"])
            self.assertIn("MockOR", app_h.last_scan["via"])

        # 2. Fast khi models_ready timeout -> ghi log ERR_AI_OCR_NOT_READY & _commit_book_scan mac dinh
        app_f = _make_app(engine="fast", mode="mode1", ready=False)
        app_f.models_ready.wait = lambda timeout=None: False
        app_f._ensure_ocr_loaded_async = lambda silent_pill=False: None
        app_f._get_frame = lambda: (frame_book, 1)
        sent_f = []
        logs_f = []
        app_f.send_cmd = lambda c: sent_f.append(c) or True
        app_f.log_ai = lambda m: logs_f.append(m)
        app_f._process_book()
        self.assertEqual(sent_f, ["PASS"])
        self.assertEqual(app_f.last_scan["via"], "EasyOCR chưa sẵn sàng")
        self.assertTrue(any("ERR_AI_OCR_NOT_READY" in m for m in logs_f))

        # 3. Mode 3 REJECT_REV trong ca fast va hybrid (khong goi Cloud khi da khop Mode 3 Reject)
        for eng in ("fast", "hybrid"):
            app_m3 = _make_app(engine=eng, mode="mode3", ready=True)
            app_m3._get_frame = lambda: (frame_book, 1)
            app_m3._ocr_one = lambda fr, custom_roi=None: {"text": "Doraemon Tập 1", "conf": 0.90, "crop": fr, "box": None}
            sent_m3 = []
            app_m3.send_cmd = lambda c, _s=sent_m3: _s.append(c) or True
            app_m3.trigger_q = queue.Queue()
            app_m3._pending_timers = set()
            app_m3._pending_timers_lock = threading.Lock()
            with patch.object(app_m3, "_classify_cloud_vision") as m_cloud_m3:
                app_m3._process_book()
                m_cloud_m3.assert_not_called()
            self.assertEqual(sent_m3, ["REJECT_REV"])
            self.assertEqual(app_m3.last_scan["bin"], "REJECT")
            self.assertEqual(app_m3.last_scan["via"], "Mode 3 Reject")

        # 4. _ocr_one Hybrid: bo qua anh nhoe (0.5 < lap < 62) va dung single_pass_only=True khi anh net
        app_o = _make_app(engine="hybrid", mode="mode1", ready=True)
        app_o.reader = None
        app_o._extract_roi_crop = lambda fr, custom_roi=None: (None, fr.copy())
        blurred = cv2.GaussianBlur(frame_book, (7, 7), 1.5)
        with patch.object(core, "ocr_book_crop") as m_ocr_blur:
            res_blur = app_o._ocr_one(blurred)
            m_ocr_blur.assert_not_called()
            self.assertEqual(res_blur["debug_code"], "SKIP_BLUR_HYBRID")

        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            gv.save_app_config(cfg_p, {"active_mode": "mode1", "ai_engine": "hybrid", "preferred_ocr_angle": 0})
            app_o._config_lock = threading.Lock()
            app_o._config_mtime = os.path.getmtime(cfg_p)
            app_o.config = gv.load_app_config(cfg_p)
            with patch.object(core, "CONFIG_FILE", cfg_p), \
                 patch.object(core, "ocr_book_crop", return_value={"text": "Toán 10", "conf": 0.91, "angle_used": 180, "used_full_fallback": False, "debug_msg": "", "debug_code": "OK"}) as m_ocr_sharp:
                app_o._ocr_one(frame_book)
                self.assertTrue(m_ocr_sharp.call_args.kwargs.get("single_pass_only"))
                self.assertLessEqual(float(m_ocr_sharp.call_args.kwargs.get("max_sec", 9.0)), 0.5)
            # Da cap nhat _config_mtime -> _sync_external_changes() khong reload thua
            self.assertFalse(app_o._sync_external_changes())

        # 5. fix_ocr_typos thuc te & uu tien goc co tu khoa mon hoc trong ocr_book_crop
        self.assertIn("vật lí", core.fix_ocr_typos("vâtlí"))
        self.assertIn("vật lí", core.fix_ocr_typos("vậrlí"))
        self.assertEqual(core.fix_ocr_typos("hoáhoc"), "hóa học")
        self.assertEqual(core.fix_ocr_typos("hhoa hoc 11"), "hóa học 11")
        self.assertEqual(core.fix_ocr_typos("uchsu 71"), "lịch sử 11")
        self.assertEqual(core.fix_ocr_typos("conong 10"), "công nghệ 10")
        self.assertEqual(core.fix_ocr_typos("tlếng ank2"), "tiếng anh 12")
        self.assertIn("pháp luật", core.fix_ocr_typos("va phiapluat"))

        reader_orient = _FakeReader([
            [([[0, 0], [50, 0], [50, 20], [0, 20]], "NYOL", 0.82)],  # 0 deg enh (doc nguoc)
            [],                                                       # 0 deg raw
            [([[0, 0], [50, 0], [50, 20], [0, 20]], "TOÁN", 0.80)],  # 180 deg (dung chieu mon hoc)
            [],
            [],
        ])
        res_ori = core.ocr_book_crop(reader_orient, np.full((300, 300, 3), 220, dtype=np.uint8), mode_key="mode1")
        self.assertEqual(res_ori["angle_used"], 180)
        self.assertEqual(res_ori["text"], "toán")

    def test_32_full_local_ai_crnn_badge_visual_cover_bank_and_cloud_distillation(self):
        import queue
        import tempfile
        import threading
        import cv2
        from booksort.ui import desktop_app as ui_modern

        # 1. Direct CRNN recognize() tren huy hieu tron mau cam-vang (single_pass_only va full)
        badge_book = np.full((300, 220, 3), (220, 170, 90), dtype=np.uint8)
        cv2.circle(badge_book, (175, 110), 22, (70, 155, 245), -1)
        cv2.putText(badge_book, "12", (157, 118), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (80, 215, 250), 2)

        class _RecBadgeReader:
            def __init__(self):
                self.rec_calls = []

            def readtext(self, img, detail=1, paragraph=False, **kw):
                return [([[25, 85], [145, 85], [145, 130], [25, 130]], "TOÁN", 0.91)]

            def recognize(self, img, allowlist=None, detail=1):
                self.rec_calls.append((img.shape[:2], allowlist))
                return [([[0, 0], [90, 0], [90, 60], [0, 60]], "12", 0.89)]

        rr = _RecBadgeReader()
        res_b1 = core.ocr_book_crop(rr, badge_book, mode_key="mode1", single_pass_only=True)
        self.assertGreaterEqual(len(rr.rec_calls), 1)
        self.assertEqual(rr.rec_calls[0][1], "012")
        self.assertEqual(core.fast_rule_2servo(res_b1["text"], "mode1")[0], "PASS")
        res_b2 = core.ocr_book_crop(rr, badge_book, mode_key="mode1", single_pass_only=False)
        self.assertEqual(core.fast_rule_2servo(res_b2["text"], "mode1")[0], "PASS")

        # 2. VisualCoverBank: 8x10 LAB Grid + ORB RANSAC + Majority Vote + xoay 180 + 0% duong tinh gia
        def _make_cover(seed_val, top_bgr, bg_bgr):
            rng = np.random.RandomState(seed_val)
            im = np.full((300, 220, 3), bg_bgr, dtype=np.uint8)
            im[:115, :] = top_bgr
            for _ in range(28):
                x0, y0 = int(rng.randint(18, 175)), int(rng.randint(120, 255))
                w0, h0 = int(rng.randint(14, 42)), int(rng.randint(14, 42))
                col = tuple(int(c) for c in rng.randint(15, 245, size=3))
                cv2.rectangle(im, (x0, y0), (x0 + w0, y0 + h0), col, -1)
                cv2.rectangle(im, (x0, y0), (x0 + w0, y0 + h0), (15, 15, 15), 2)
            for _ in range(12):
                cx, cy = int(rng.randint(30, 185)), int(rng.randint(30, 260))
                cv2.circle(im, (cx, cy), int(rng.randint(6, 16)), (250, 250, 250), 2)
            return im

        cov_hist11 = _make_cover(42, (60, 130, 235), (215, 180, 120))
        cov_math10 = _make_cover(99, (210, 120, 40), (45, 55, 70))

        bank = core.VisualCoverBank()
        for idx in range(3):
            v = cov_hist11.copy()
            cv2.circle(v, (25 + idx * 5, 25), 4, (240, 240, 240), -1)
            self.assertTrue(bank.add_cover(v, "Lịch Sử 11", conf=0.98, scan_path=f"h11_{idx}.jpg"))
        # 1 mau gan nhan nhieu phai bi Majority Vote (3 vs 1) ap dao
        noisy_h10 = cov_hist11.copy()
        cv2.rectangle(noisy_h10, (170, 250), (195, 275), (30, 30, 30), -1)
        self.assertTrue(bank.add_cover(noisy_h10, "Lịch Sử 10", conf=0.94, scan_path="h10_noisy.jpg"))

        # Query bia cov_hist11 bi xoay 180 + che mot goc bang o den mo phong dau cam bien CB18
        q_occl = cv2.rotate(cov_hist11.copy(), cv2.ROTATE_180)
        cv2.rectangle(q_occl, (10, 185), (70, 235), (20, 20, 20), -1)
        hit_h11 = bank.match(q_occl)
        self.assertIsNotNone(hit_h11)
        self.assertEqual(hit_h11["title"], "Lịch Sử 11")
        self.assertTrue(hit_h11["rotated_180"])
        self.assertGreaterEqual(hit_h11["inliers"], 24)
        # Bia Toan 10 khac hoan toan khong duoc khop nham
        self.assertIsNone(bank.match(cov_math10))

        # 3. fuse_ocr_and_visual_cover + tu khoa Mode 2 / Mode 3
        m_txt, m_cf, m_used = core.fuse_ocr_and_visual_cover(
            "ourarhhh va 11", 0.25, {"title": "Giáo dục quốc phòng và an ninh", "conf": 0.90}, mode_key="mode1",
        )
        self.assertTrue(m_used)
        self.assertEqual(m_txt, "Giáo dục quốc phòng và an ninh 11")
        self.assertEqual(core.fast_rule_2servo(m_txt, "mode1")[0], "2R")
        self.assertEqual(core.fast_rule_2servo(m_txt, "mode2")[0], "2R")

        user_rules = {
            "bin1_name": "N1", "bin1_desc": "sách tự nhiên",
            "bin2_name": "N2", "bin2_desc": "sách xã hội",
            "bin3_name": "N3", "bin3_desc": "ngoại ngữ",
            "extra_prompt": "truyện thì cho băng tải chạy ngược về",
        }
        self.assertEqual(core.fast_rule_2servo("va pháp luật", "mode3", custom_rules=user_rules)[0], "2R")

        _, _, used_keep = core.fuse_ocr_and_visual_cover("Vật Lí 10", 0.92, {"title": "Lịch Sử 11", "conf": 0.95}, mode_key="mode1")
        self.assertFalse(used_keep)
        _, _, used_conf = core.fuse_ocr_and_visual_cover("Vật lí học", 0.70, {"title": "Lịch Sử 11", "conf": 0.95}, mode_key="mode1")
        self.assertFalse(used_conf)

        # 4. Auto-Distillation trong _commit_book_scan -> tu cuu cuc bo trong _process_book (0 API Cloud)
        with tempfile.TemporaryDirectory() as td:
            app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            app.ai_engine = "hybrid"
            app.cloud_provider = "openrouter"
            app.openrouter_api_key = "sk-or-test"
            app.gemini_api_key = ""
            app.gemini_model = "gemini-flash-lite-latest"
            app.gemini_timeout = 6.0
            app.active_mode = "mode1"
            app.roi_mode = "auto"
            app.scan_zone = "full"
            app.scan_zone_frac = 0.52
            app.auto_reject_non_book = True
            app.enable_phash_cache = False
            app.tracking_active = False
            app.tracked_roi_full = None
            app.custom_rules = dict(user_rules)
            app.config = {"web_lookup": False}
            app._vision_cache = []
            app._gemini_fail_streak = 0
            app._gemini_cooldown_until = 0.0
            app.scan_seq = 0
            app.last_scan = None
            app.history = []
            app.scans_lock = threading.Lock()
            app._history_max = ui_modern.MAX_HISTORY_ITEMS
            app._total_scans_count = 0
            app._total_cmd_ms_sum = 0
            app.models_ready = threading.Event()
            app.models_ready.set()
            app.ui_q = queue.Queue()
            app.drive_uploader = None
            app.inventory = core.InventoryManager(os.path.join(td, "inv.json"))
            app.store = core.LearnStore(os.path.join(td, "learn.json"))
            app.ml = core.MLClassifier()
            app.cover_bank = core.VisualCoverBank()
            sent = []
            app.send_cmd = lambda c: sent.append(c) or True
            app.log_ai = lambda m: None
            app._append_scan_log = lambda scan, crop=None: None

            # Quet lan 1 tu Cloud -> tu dong chung cat sang cover_bank + store (src='auto')
            app._commit_book_scan(
                "2R", "Lịch Sử 11", "OpenRouter (google/gemma-4-26b-a4b-it)", "SGK", 0.98, 950,
                log_msg="[Cloud] Lịch Sử 11 -> 2R", log_crop=cov_hist11, store_cache_crop=cov_hist11,
            )
            self.assertEqual(len(app.cover_bank), 1)
            self.assertEqual(len(app.store.samples(src="auto", mode_key="mode1")), 1)

            # Quet lan 2 voi bia xoay 180 va OCR rong -> ca fast & hybrid cuu bang Bia cuc bo (0 Cloud)
            app._get_frame = lambda: (cv2.rotate(cov_hist11, cv2.ROTATE_180), 2)
            app._get_frame_after = lambda fid, t: (None, fid)
            app._ocr_one = lambda fr, custom_roi=None: {"text": "", "conf": 0.0, "crop": fr, "box": None}
            for eng in ("fast", "hybrid"):
                app.ai_engine = eng
                sent.clear()
                with patch.object(app, "_classify_cloud_vision") as m_cloud:
                    app._process_book()
                    m_cloud.assert_not_called()
                self.assertEqual(sent[-1], "2R")
                self.assertIn("Bìa cục bộ+Fast-Rule", app.last_scan["via"])

    def test_33_groups_1_to_3_entry_gate_early_badge_artwork_bank_local_llm_and_seed_cover(self):
        import io
        import json
        import tempfile
        import time
        import cv2
        from booksort.data import book_lookup as blookup
        from booksort.web import server_app as dash
        from booksort.library import db as ldb
        from booksort.hardware import phone_cam_server as pcs
        from booksort.ui import desktop_app as ui_modern

        # 1. Nhóm 1A: classify_with_local_llm (Mode 3 + REJECT + Circuit Breaker + _classify/_process_book)
        m3_rules = {
            "bin1_name": "N1 Kinh doanh",
            "bin1_desc": "Sách kinh tế, quản trị, tài chính",
            "bin2_name": "N2 Kỹ năng",
            "bin2_desc": "Sách kỹ năng sống, tâm lý",
            "bin3_name": "N3 Khác",
            "bin3_desc": "Sách khác",
            "extra_prompt": "truyện thì cho băng tải chạy ngược về",
        }
        try:
            core._LOCAL_LLM_COOLDOWN_UNTIL = 0.0
            mock_resp_ok = type("R", (), {
                "status_code": 200,
                "json": staticmethod(lambda: {"response": json.dumps({"bin": "1R", "reason": "Kinh doanh & đàm phán"})}),
            })()
            hit_1a = core.classify_with_local_llm(
                "Nghệ thuật đàm phán hiện đại", mode_key="mode3", custom_rules=m3_rules, post_fn=lambda *a, **kw: mock_resp_ok
            )
            self.assertEqual(hit_1a[0], "1R")

            mock_resp_rej = type("R", (), {
                "status_code": 200,
                "json": staticmethod(lambda: {"response": json.dumps({"bin": "REJECT", "reason": "Truyện chạy ngược"})}),
            })()
            hit_rej = core.classify_with_local_llm(
                "Bí mật khu vườn đêm", mode_key="mode3", custom_rules=m3_rules, post_fn=lambda *a, **kw: mock_resp_rej
            )
            self.assertEqual(hit_rej[0], "REJECT")

            no_rej_rules = dict(m3_rules, extra_prompt="")
            self.assertIsNone(core.classify_with_local_llm(
                "Bí mật khu vườn đêm", mode_key="mode3", custom_rules=no_rej_rules, post_fn=lambda *a, **kw: mock_resp_rej
            ))

            # Mạch ngắt khi Ollama timeout -> lần gọi 2 trả None ngay (0 network call)
            with patch.object(core.requests, "post", side_effect=core.requests.exceptions.Timeout("slow")) as m_post:
                self.assertIsNone(core.classify_with_local_llm("Nghệ thuật đàm phán", mode_key="mode3", custom_rules=m3_rules, timeout=0.2))
                self.assertIsNone(core.classify_with_local_llm("Nghệ thuật đàm phán", mode_key="mode3", custom_rules=m3_rules, timeout=0.2))
                self.assertEqual(m_post.call_count, 1)
        finally:
            core._LOCAL_LLM_COOLDOWN_UNTIL = 0.0

        # Kiểm tra tích hợp _classify và trusted_local trong _process_book
        app_llm = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_llm.ai_engine = "hybrid"
        app_llm.active_mode = "mode3"
        app_llm.custom_rules = dict(m3_rules)
        app_llm.config = {"web_lookup": False}
        app_llm.google_books_api_key = ""
        app_llm.gemini_api_key = ""
        app_llm.openrouter_api_key = "sk-or-test"
        app_llm.cloud_provider = "openrouter"
        app_llm.openrouter_model = "google/gemini-2.5-flash-lite"
        app_llm.gemini_model = "gemini-flash-lite-latest"
        app_llm.book_cache = None
        app_llm.store = type("S", (), {"lookup": lambda self, t, mode_key="": None})()
        app_llm.ml = type("M", (), {"predict": lambda self, t: None})()
        app_llm.enable_local_llm = True
        app_llm.local_llm_model = "qwen2.5:0.5b"
        app_llm._gemini_cooldown_until = time.monotonic() + 30.0
        app_llm._gemini_fail_streak = 2
        with patch.object(core, "classify_with_local_llm", return_value=("1R", "Kinh doanh")):
            r_llm, via_llm, _ = app_llm._classify("Nghệ thuật đàm phán hiện đại")
        self.assertEqual(r_llm, "1R")
        self.assertIn("Local LLM", via_llm)

        # 2. Nhóm 1B: Offline Popular Books Catalog fallback & SEMANTIC_SYNONYMS & Seed Cover Desktop + Web
        def _fail_get(*a, **kw):
            raise RuntimeError("network offline")

        off_meta = blookup.lookup_book_metadata(
            "Cho tôi xin một vé đi tuổi thơ", gb_get_fn=_fail_get, ppdvn_get_fn=_fail_get
        )
        self.assertTrue(off_meta["found"])
        self.assertEqual(off_meta["publisher"], "NXB Trẻ")
        self.assertIn("offline_catalog", off_meta["sources"])
        miss_meta = blookup.lookup_book_metadata("Sach Khong Ton Tai 999", gb_get_fn=_fail_get, ppdvn_get_fn=_fail_get)
        self.assertFalse(miss_meta["found"])
        self.assertEqual(core.fast_rule_2servo("Nhà giả kim Paulo Coelho", "mode2")[0], "PASS")
        rules_vh = {"bin1_name": "Văn học", "bin1_desc": "Sách văn học", "bin2_name": "Kỹ năng", "bin2_desc": "Kỹ năng sống", "bin3_name": "Khác", "bin3_desc": "Khác", "extra_prompt": ""}
        self.assertEqual(core.fast_rule_2servo("Nhà giả kim", "mode3", custom_rules=rules_vh)[0], "1R")

        # Tạo 2 ảnh bìa giả lập dùng cho test 1B và 3B (cùng header giống hệt, khác hình minh họa trung tâm)
        def _make_series_cover(art_seed: int):
            im = np.full((300, 220, 3), (230, 215, 195), dtype=np.uint8)
            im[:100, :] = (205, 155, 85)
            for idx, y_off in enumerate((28, 52, 76)):
                cv2.rectangle(im, (24, y_off), (180, y_off + 12), (245, 245, 245), -1)
                cv2.rectangle(im, (24 + idx * 4, y_off + 2), (170 - idx * 3, y_off + 10), (20, 30, 45), 2)
            rng = np.random.RandomState(art_seed)
            for _ in range(34):
                x0, y0 = int(rng.randint(22, 175)), int(rng.randint(112, 260))
                w0, h0 = int(rng.randint(14, 38)), int(rng.randint(14, 38))
                col = tuple(int(c) for c in rng.randint(15, 245, size=3))
                cv2.rectangle(im, (x0, y0), (x0 + w0, y0 + h0), col, -1)
                cv2.rectangle(im, (x0, y0), (x0 + w0, y0 + h0), (15, 15, 15), 2)
            return im

        hist_10 = _make_series_cover(101)
        hist_11 = _make_series_cover(202)

        with tempfile.TemporaryDirectory() as td:
            scans_td = os.path.join(td, "scans")
            os.makedirs(scans_td, exist_ok=True)
            db = ldb.LibraryDB(os.path.join(td, "lib.db"), base_dir=td)
            try:
                # Desktop seed_cover_sample
                app_s = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                app_s.active_mode = "mode3"
                app_s.enable_phash_cache = False
                app_s.cover_bank = core.VisualCoverBank()
                app_s.store = core.LearnStore(os.path.join(td, "learned_books.json"))
                app_s.ml = None
                seed_res = app_s.seed_cover_sample(hist_11, "Lịch Sử 11 Kết nối", "2R", mode_key="mode3", db=db, scans_dir=scans_td)
                self.assertTrue(seed_res["ok"])
                self.assertTrue(seed_res["visual_added"])
                self.assertEqual(len(app_s.cover_bank), 1)
                self.assertEqual(app_s.store.lookup("Lịch Sử 11 Kết nối", mode_key="mode3")[0], "2R")

                # Web seed-cover + PUT /api/config/mode capture_delay_ms
                with open(os.path.join(td, "config.json"), "w", encoding="utf-8") as cf:
                    json.dump({"active_mode": "mode1", "ai_engine": "hybrid", "capture_delay_ms": 200}, cf)
                wapp = dash.create_app(db)
                wc = wapp.test_client()
                ok_jpg, jbuf = cv2.imencode(".jpg", hist_10)
                self.assertTrue(ok_jpg)
                r_bad = wc.post("/api/learned/seed-cover", data={"title": "Sách lỗi", "target_bin": "1R", "image": (io.BytesIO(b"bad"), "bad.jpg")}, content_type="multipart/form-data")
                self.assertEqual(r_bad.status_code, 400)
                r_ok = wc.post("/api/learned/seed-cover", data={"title": "Lịch Sử 10 Kết nối", "target_bin": "1R", "mode_key": "mode3", "image": (io.BytesIO(jbuf.tobytes()), "h10.jpg")}, content_type="multipart/form-data")
                self.assertEqual(r_ok.status_code, 201)
                self.assertTrue(any(it["display_text"] == "Lịch Sử 10 Kết nối" and it["mode_key"] == "mode3" for it in db.list_learned()))

                r_cfg = wc.put("/api/config/mode", json={"capture_delay_ms": 270})
                self.assertEqual(r_cfg.status_code, 200)
                self.assertEqual(r_cfg.get_json()["config"]["capture_delay_ms"], 270)

                app_sync = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                app_sync.active_mode = "mode1"
                app_sync.ai_engine = "hybrid"
                app_sync.capture_delay_ms = 200
                app_sync.custom_rules = {}
                app_sync.config = {}
                app_sync._config_mtime = 0.0
                app_sync.store = None
                app_sync.inventory = None
                with patch.object(core, "CONFIG_FILE", os.path.join(td, "config.json")):
                    self.assertTrue(app_sync._sync_external_changes())
                self.assertEqual(app_sync.capture_delay_ms, 270)
            finally:
                db.close()

        # 3. Nhóm 2A: Entry-Completeness Gate chống chụp non khi sách mới nhô góc ở mép dưới
        def _belt_frame(book_y0, book_y1):
            fr = np.full((480, 640, 3), (45, 145, 50), dtype=np.uint8)
            cv2.rectangle(fr, (180, book_y0), (440, book_y1), (225, 225, 230), -1)
            cv2.putText(fr, "VAT LI 11", (210, min(465, book_y0 + 35)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2)
            return fr

        f_partial = _belt_frame(415, 476)
        f_full = _belt_frame(250, 445)
        comp_p, prog_p = core.check_entry_completeness(f_partial, scan_zone="bottom", zone_frac=0.52)
        comp_f, prog_f = core.check_entry_completeness(f_full, scan_zone="bottom", zone_frac=0.52)
        self.assertFalse(comp_p)
        self.assertLess(prog_p, 0.42)
        self.assertTrue(comp_f)
        self.assertGreaterEqual(prog_f, 0.42)

        app_cap = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app_cap.cam_run = True
        app_cap.scan_zone = "bottom"
        app_cap.scan_zone_frac = 0.52
        app_cap.latest_frame_ts = time.monotonic()
        seq_frames = [(f_partial, 1), (f_partial, 2), (f_full, 3)]
        app_cap._get_frame = lambda: seq_frames[0]
        app_cap._get_frame_after = lambda oid, t: seq_frames[min(oid, len(seq_frames) - 1)]
        picked, picked_id, _ = app_cap._capture_sharpest_frame_with_ts(max_frames=2, step_wait_s=0.005)
        self.assertEqual(picked_id, 3)

        # 4. Nhóm 2B: Early _probe_grade_badge ngay lượt đầu trong ocr_book_crop (không tốn xoay 180/full fallback)
        badge_11 = np.full((300, 220, 3), (215, 165, 85), dtype=np.uint8)
        cv2.circle(badge_11, (175, 110), 22, (60, 150, 245), -1)

        class _CountingBadgeReader:
            def __init__(self):
                self.read_calls = 0

            def readtext(self, img, detail=1, paragraph=False, **kw):
                self.read_calls += 1
                if self.read_calls > 1:
                    raise AssertionError("Không được gọi readtext thêm sau khi early badge đã cứu đủ môn+lớp")
                return [([[25, 85], [145, 85], [145, 130], [25, 130]], "VẬT LÍ", 0.90)]

            def recognize(self, img, allowlist=None, detail=1):
                return [([[0, 0], [90, 0], [90, 60], [0, 60]], "11", 0.88)]

        cr = _CountingBadgeReader()
        res_early = core.ocr_book_crop(cr, badge_11, mode_key="mode1", max_sec=2.0, single_pass_only=False)
        self.assertEqual(cr.read_calls, 1)
        self.assertEqual(core.fast_rule_2servo(res_early["text"], "mode1")[0], "2R")

        # 5. Nhóm 2C: Phone Cam chống nhòe màn trập nhanh & EV
        for tok in ('id="btn-shutter"', 'id="rng-ev"', "exposureCompensation", "bs_fast_shutter", "bs_torch_on"):
            self.assertIn(tok, pcs.PHONE_WEB_HTML)

        # 6. Nhóm 3B: Artwork-Weighted VisualCoverBank phân biệt 2 lớp cùng bộ sách khi bị CB18 che số lớp
        bank_art = core.VisualCoverBank()
        self.assertTrue(bank_art.add_cover(hist_10, "Lịch Sử 10", conf=0.98, scan_path="h10.jpg"))
        q11_occl = hist_11.copy()
        # Che kín góc phải phía trên (vị trí vòng tròn số lớp dưới đầu cảm biến CB18)
        cv2.rectangle(q11_occl, (145, 70), (218, 120), (15, 15, 15), -1)
        # Khi chỉ có Lịch Sử 10 trong ngân hàng, Lịch Sử 11 cùng tiêu đề trên không được khớp nhầm sang Lịch Sử 10
        self.assertIsNone(bank_art.match(q11_occl))
        # Khi nạp thêm Lịch Sử 11 -> phải khớp chính xác 100% Lịch Sử 11 dù bị CB18 che góc số lớp
        self.assertTrue(bank_art.add_cover(hist_11, "Lịch Sử 11", conf=0.98, scan_path="h11.jpg"))
        hit_series = bank_art.match(q11_occl)
        self.assertIsNotNone(hit_series)
        self.assertEqual(hit_series["title"], "Lịch Sử 11")

    def test_34_mode5_by_subject_all_grades_local_cloud_and_web_sync(self):
        import io
        import json
        import tempfile
        import threading
        import cv2
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.ui import desktop_app as ui_modern

        orig_sr = dict(core.MODES["mode5"].get("subject_rules", core.DEFAULT_SUBJECT_RULES))
        try:
            # 1. Mặc định 3 môn: Vật Lí (10/11/12/SBT) -> 1R; Hóa Học -> 2R; Toán -> PASS; Môn khác & truyện -> REJECT
            self.assertIn("mode5", core.MODES)
            for t in ("Vật Lí 10", "Vật Lí 11", "Vật Lí 12", "Sách bài tập Vật Lí", "Vật lý Kết nối tri thức"):
                r = core.fast_rule_2servo(t, "mode5")
                self.assertIsNotNone(r, f"Phải nhận diện được {t}")
                self.assertEqual(r[0], "1R", f"Sai ở {t}: {r}")

            for t in ("Hóa Học 10", "Hoá học 11", "Hóa Học 12", "Chuyên đề học tập Hóa học"):
                r = core.fast_rule_2servo(t, "mode5")
                self.assertIsNotNone(r, f"Phải nhận diện được {t}")
                self.assertEqual(r[0], "2R", f"Sai ở {t}: {r}")

            for t in ("Toán 10", "Toán 11", "Toán 12", "Sách bài tập Toán 11"):
                r = core.fast_rule_2servo(t, "mode5")
                self.assertIsNotNone(r, f"Phải nhận diện được {t}")
                self.assertEqual(r[0], "PASS", f"Sai ở {t}: {r}")

            for t in ("Ngữ Văn 11", "Lịch Sử 12", "Sách học sinh Địa Lí 10", "Tôi thấy hoa vàng trên cỏ xanh"):
                r = core.fast_rule_2servo(t, "mode5")
                self.assertIsNotNone(r, f"Phải nhận diện được {t}")
                self.assertEqual(r[0], "REJECT", f"Phải đi lùi ở {t}: {r}")

            # Khi chọn Ngăn 3 = 'Các môn khác' -> giữ hành vi cho các môn khác đi thẳng
            sr_other = {"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": core.SUBJECT_MODE_PASS_OTHER}
            self.assertEqual(core.fast_rule_2servo("Toán 10", "mode5", subject_rules=sr_other)[0], "PASS")
            self.assertEqual(core.fast_rule_2servo("Lịch Sử 12", "mode5", subject_rules=sr_other)[0], "PASS")

            # 2. Đổi nhanh sang 3 môn mới (Toán -> 1R, Tiếng Anh -> 2R, Ngữ Văn -> PASS) và kiểm tra _classify ưu tiên 3 môn mới
            custom_sr = {"bin1_subject": "Toán", "bin2_subject": "Tiếng Anh", "bin3_subject": "Ngữ Văn"}
            self.assertEqual(core.fast_rule_2servo("Toán 12", "mode5", subject_rules=custom_sr)[0], "1R")
            self.assertEqual(core.fast_rule_2servo("Tiếng Anh 11", "mode5", subject_rules=custom_sr)[0], "2R")
            self.assertEqual(core.fast_rule_2servo("Ngữ Văn 10", "mode5", subject_rules=custom_sr)[0], "PASS")
            self.assertEqual(core.fast_rule_2servo("Vật Lí 11", "mode5", subject_rules=custom_sr)[0], "REJECT")

            with tempfile.TemporaryDirectory() as td:
                app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                app.active_mode = "mode5"
                app.ai_engine = "hybrid"
                app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                app.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                app.config = {"web_lookup": False}
                app.google_books_api_key = ""
                app.gemini_api_key = ""
                app.openrouter_api_key = ""
                app.enable_local_llm = False
                app.store = core.LearnStore(os.path.join(td, "learned.json"))
                app.ml = core.MLClassifier()
                app.train_lock = threading.Lock()
                app.log_ai = lambda m: None
                app._update_bin_button_labels = lambda: None
                app._save_config = lambda: None

                # Mẫu cũ trong LearnStore gắn nhãn PASS cho Vật Lí 11 khi trước đây chưa xếp Vật Lí
                app.store.add("Vật Lí 11", "PASS", src="user", mode_key="mode5")
                # Tên sách ngoại lệ không phải SGK chuẩn vẫn tra LearnStore bình thường
                app.store.add("Tuyển tập đề thi olympic", "1R", src="user", mode_key="mode5")
                self.assertEqual(app._classify("Vật Lí 11")[0], "1R")
                self.assertEqual(app._classify("Tuyển tập đề thi olympic")[0], "1R")

                # Chọn trùng môn trong _on_m5_subject_changed phải tự hoán đổi để 1R != 2R != PASS
                app._on_m5_subject_changed("bin1_subject", "Hóa Học")
                self.assertEqual(app.subject_rules["bin1_subject"], "Hóa Học")
                self.assertEqual(app.subject_rules["bin2_subject"], "Vật Lí")
                self.assertEqual(app.subject_rules["bin3_subject"], "Toán")
                self.assertEqual(app._classify("Hóa Học 12")[0], "1R")
                self.assertEqual(app._classify("Vật Lí 10")[0], "2R")
                self.assertEqual(app._classify("Toán 11")[0], "PASS")
                self.assertEqual(app._classify("Sinh Học 12")[0], "REJECT")

                # 3. Cloud Vision prompt + _refine_mode5_cloud_result tự sửa ca Cloud đoán nhầm PASS/REJECT
                prompt_m5 = gv.build_gemini_vision_prompt("mode5", subject_rules={"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
                self.assertIn("Vật Lí", prompt_m5)
                self.assertIn("Hóa Học", prompt_m5)
                self.assertIn("Toán", prompt_m5)
                self.assertIn("REJECT", prompt_m5)

                app._apply_subject_rules({"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": "Toán"})
                ref_r1, _, ref_v1 = app._refine_mode5_cloud_result("PASS", "Vật Lí 12", "Vật Lí", "SGK", "OpenRouter")
                self.assertEqual(ref_r1, "1R")
                self.assertIn("Mode 5 Rule", ref_v1)
                ref_r_rej, _, _ = app._refine_mode5_cloud_result("PASS", "Lịch Sử 11", "Lịch Sử", "SGK", "OpenRouter")
                self.assertEqual(ref_r_rej, "REJECT")
                ref_r_save, _, _ = app._refine_mode5_cloud_result("REJECT", "Toán 10", "Toán", "SGK", "OpenRouter", is_book=True)
                self.assertEqual(ref_r_save, "PASS")

                # 4. Đồng bộ DB + Web Dashboard + App Desktop cho Mode 5 (3 môn)
                cfg_p = os.path.join(td, "config.json")
                with open(cfg_p, "w", encoding="utf-8") as cf:
                    json.dump({"active_mode": "mode1", "ai_engine": "hybrid"}, cf)
                db = ldb.LibraryDB(os.path.join(td, "lib.db"), base_dir=td)
                scans_td = os.path.join(td, "scans")
                os.makedirs(scans_td, exist_ok=True)
                try:
                    wapp = dash.create_app(db)
                    wc = wapp.test_client()
                    r_put = wc.put("/api/config/mode", json={
                        "active_mode": "mode5",
                        "subject_rules": {"bin1_subject": "Toán", "bin2_subject": "Hóa Học", "bin3_subject": "Ngữ Văn"},
                    })
                    self.assertEqual(r_put.status_code, 200)
                    cfg_out = r_put.get_json()["config"]
                    self.assertEqual(cfg_out["active_mode"], "mode5")
                    self.assertEqual(cfg_out["subject_rules"], {"bin1_subject": "Toán", "bin2_subject": "Hóa Học", "bin3_subject": "Ngữ Văn"})
                    self.assertIn("Toán", cfg_out["mode_info"]["bins"]["1R"]["label"])
                    self.assertIn("Ngữ Văn", cfg_out["mode_info"]["bins"]["PASS"]["label"])

                    dash_out = wc.get("/api/dashboard").get_json()
                    self.assertTrue(any(m["key"] == "mode5" for m in dash_out["config"]["all_modes"]))

                    db.record_scan({"ocr_text": "Toán 12", "bin": "1R", "mode_key": "mode5", "via": "Fast-Rule"})
                    db.record_scan({"ocr_text": "Ngữ Văn 11", "bin": "PASS", "mode_key": "mode5", "via": "Fast-Rule"})
                    m5_scans = wc.get("/api/scans?mode=mode5").get_json()["items"]
                    self.assertEqual(len(m5_scans), 2)

                    cov_img = np.full((220, 160, 3), 210, dtype=np.uint8)
                    ok_j, jbuf = cv2.imencode(".jpg", cov_img)
                    self.assertTrue(ok_j)
                    r_seed = wc.post(
                        "/api/learned/seed-cover",
                        data={"title": "Hóa Học 12 Kết nối", "target_bin": "2R", "mode_key": "mode5", "image": (io.BytesIO(jbuf.tobytes()), "hoa12.jpg")},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(r_seed.status_code, 201)
                    self.assertEqual(db.list_learned("mode5")[0]["mode_key"], "mode5")

                    cat = db.get_public_catalog()
                    toan_items = [it for it in cat["items"] if "Toán 12" in it["title"]]
                    hoa_items = [it for it in cat["items"] if "Hóa Học 12" in it["title"]]
                    van_items = [it for it in cat["items"] if "Ngữ Văn 11" in it["title"]]
                    self.assertTrue(toan_items and hoa_items and van_items)
                    self.assertEqual(toan_items[0]["shelf_name"], "Kệ Ngăn 1 — Môn Toán (Lớp 10–12)")
                    self.assertEqual(hoa_items[0]["shelf_name"], "Kệ Ngăn 2 — Môn Hóa Học (Lớp 10–12)")
                    self.assertEqual(van_items[0]["shelf_name"], "Kệ Ngăn 3 — Môn Ngữ Văn (Lớp 10–12)")

                    # App Desktop tự đồng bộ thay đổi Mode 5 + 3 môn từ Web Dashboard
                    app_sync = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                    app_sync.active_mode = "mode1"
                    app_sync.ai_engine = "hybrid"
                    app_sync.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                    app_sync.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                    app_sync.config = {}
                    app_sync._config_mtime = 0.0
                    app_sync.store = None
                    app_sync.inventory = None
                    app_sync.ml = core.MLClassifier()
                    app_sync.train_lock = threading.Lock()
                    with patch.object(core, "CONFIG_FILE", cfg_p):
                        self.assertTrue(app_sync._sync_external_changes())
                    self.assertEqual(app_sync.active_mode, "mode5")
                    self.assertEqual(app_sync.subject_rules, {"bin1_subject": "Toán", "bin2_subject": "Hóa Học", "bin3_subject": "Ngữ Văn"})
                finally:
                    db.close()
        finally:
            core.apply_subject_rules_to_modes(orig_sr)

    def test_35_mode1_strict_reject_and_mode3_universal_prompts(self):
        import json
        import queue
        import tempfile
        import threading
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.ui import desktop_app as ui_modern

        orig_m3_bins = dict(core.MODES["mode3"]["bins"])
        orig_m3_extra = core.MODES["mode3"].get("extra_prompt", "")
        try:
            # 1. Mode 1 nghiêm ngặt: 10->1R, 11->2R, 12->PASS, lớp khác & truyện/Atlat->REJECT (đi lùi)
            self.assertEqual(core.fast_rule("Toán 10", "mode1")[0], "1R")
            self.assertEqual(core.fast_rule("Vật Lí 11", "mode1")[0], "2R")
            self.assertEqual(core.fast_rule("Hóa Học 12", "mode1")[0], "PASS")
            for out_book in ("Toán 9", "Ngữ Văn 8", "Sách lớp 5", "Atlat Địa lí Việt Nam", "Doraemon Tập 1", "Tôi thấy hoa vàng trên cỏ xanh"):
                res_out = core.fast_rule(out_book, "mode1")
                self.assertIsNotNone(res_out, f"Mode 1 phải phát hiện đi lùi cho {out_book}")
                self.assertEqual(res_out[0], "REJECT", f"Mode 1 phải REJECT {out_book}: {res_out}")
            # Giữ an toàn nếu đọc được đúng 'Toán 11 Tập 1' (Tập 1 không bị nhầm thành Lớp 1)
            self.assertEqual(core.fast_rule("Toán 11 Tập 1", "mode1")[0], "2R")

            # parse_gemini_response ánh xạ R1/R2/DI_THANG/DI_LUI chuẩn xác và giữ cờ la_sach
            p_lui = gv.parse_gemini_response('{"la_sach":true,"sach":"Toán 9","mon_hoc":"Toán","lop":"9","ngan":"DI_LUI","confidence":0.95}')
            self.assertEqual(p_lui["bin"], "REJECT")
            self.assertTrue(p_lui["is_book"])
            p_r1 = gv.parse_gemini_response('{"la_sach":true,"sach":"Vật Lí 10","ngan":"R1","confidence":0.95}')
            self.assertEqual(p_r1["bin"], "1R")

            with tempfile.TemporaryDirectory() as td:
                def _make_bare_app(mode_k, eng="hybrid"):
                    a = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                    a.active_mode = mode_k
                    a.ai_engine = eng
                    a.cloud_provider = "openrouter"
                    a.openrouter_api_key = ""
                    a.gemini_api_key = ""
                    a.openrouter_model = "google/gemma-4-26b-a4b-it"
                    a.gemini_model = "gemini-flash-lite-latest"
                    a.gemini_timeout = 8.0
                    a.roi_mode = "full"
                    a.scan_zone = "full"
                    a.scan_zone_frac = 0.52
                    a.auto_reject_non_book = True
                    a.reject_rev_ms = 3000
                    a.enable_phash_cache = False
                    a.tracking_active = False
                    a.tracked_roi_full = None
                    a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                    a.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                    a.config = {"web_lookup": False}
                    a.book_cache = None
                    a.enable_local_llm = False
                    a.store = core.LearnStore(os.path.join(td, f"l_{mode_k}.json"))
                    a.ml = core.MLClassifier()
                    a.train_lock = threading.Lock()
                    a._vision_cache = []
                    a._gemini_fail_streak = 0
                    a._gemini_cooldown_until = 0.0
                    a.scan_seq = 0
                    a.last_scan = None
                    a.history = []
                    a.scans_lock = threading.Lock()
                    a._history_max = ui_modern.MAX_HISTORY_ITEMS
                    a._total_scans_count = 0
                    a._total_cmd_ms_sum = 0
                    a.models_ready = threading.Event()
                    a.models_ready.set()
                    a.ui_q = queue.Queue()
                    a.trigger_q = queue.Queue()
                    a._pending_timers = set()
                    a._pending_timers_lock = threading.Lock()
                    a.drive_uploader = None
                    a.log_ai = lambda m: None
                    a._append_scan_log = lambda scan, crop=None: None
                    return a

                app1 = _make_bare_app("mode1", eng="fast")
                # _refine_mode1_cloud_result tự sửa Cloud trả PASS cho Toán 9 thành REJECT & cứu Vật Lí 11
                self.assertEqual(app1._refine_mode1_cloud_result("PASS", "Toán 9", "9", "SGK", "OpenRouter")[0], "REJECT")
                self.assertEqual(app1._refine_mode1_cloud_result("REJECT", "Vật Lí 11", "11", "SGK", "OpenRouter", is_book=True)[0], "2R")

                sent1 = []
                app1.send_cmd = lambda c: sent1.append(c) or True
                fr = np.full((240, 240, 3), 220, dtype=np.uint8)
                app1._get_frame = lambda: (fr, 1)
                app1._ocr_one = lambda f, custom_roi=None: {"text": "Toán 9", "conf": 0.92, "crop": f, "box": None}
                app1._process_book()
                self.assertEqual(sent1[-1], "REJECT_REV")

                # 2. Mode 3 hiểu mọi kiểu prompt:
                # 2a. Từ khóa 'đi lùi' ở cả 2 trật tự câu
                app3 = _make_bare_app("mode3", eng="fast")
                app3.custom_rules = {
                    "bin1_name": "Tự nhiên", "bin1_desc": "Toán, Vật lí, Hóa học",
                    "bin2_name": "Xã hội", "bin2_desc": "Ngữ văn, Lịch sử, Địa lí",
                    "bin3_name": "Ngoại ngữ", "bin3_desc": "Tiếng Anh",
                    "extra_prompt": "cho băng tải đi lùi nếu là truyện hoặc lớp 9",
                }
                self.assertEqual(app3._classify("Doraemon Tập 1")[0], "REJECT")
                self.assertEqual(app3._classify("Toán 9")[0], "REJECT")

                # 2b. Nhiều lớp trong 1 ngăn & đi lùi sách ngoài 3 ngăn (_should_mode3_reject_other)
                grade_rules = {
                    "bin1_name": "Ngăn 1", "bin1_desc": "Toán Lý Hóa lớp 10 và 11",
                    "bin2_name": "Ngăn 2", "bin2_desc": "Toán Lý Hóa lớp 12",
                    "bin3_name": "Ngăn 3", "bin3_desc": "Ngữ văn lớp 12",
                    "extra_prompt": "các lớp khác và vật lạ thì băng tải đi lùi",
                }
                self.assertEqual(core.fast_rule_2servo("Toán 10", "mode3", custom_rules=grade_rules)[0], "1R")
                self.assertEqual(core.fast_rule_2servo("Vật Lí 11", "mode3", custom_rules=grade_rules)[0], "1R")
                self.assertEqual(core.fast_rule_2servo("Toán 12", "mode3", custom_rules=grade_rules)[0], "2R")

                app3_g = _make_bare_app("mode3", eng="fast")
                app3_g.custom_rules = {
                    "bin1_name": "Lớp 10", "bin1_desc": "Sách lớp 10",
                    "bin2_name": "Lớp 11", "bin2_desc": "Sách lớp 11",
                    "bin3_name": "Lớp 12", "bin3_desc": "Sách lớp 12",
                    "extra_prompt": "các lớp khác và vật lạ thì băng tải đi lùi",
                }
                sent3 = []
                app3_g.send_cmd = lambda c: sent3.append(c) or True
                app3_g._get_frame = lambda: (fr, 2)
                app3_g._ocr_one = lambda f, custom_roi=None: {"text": "Toán 9", "conf": 0.90, "crop": f, "box": None}
                app3_g._process_book()
                self.assertEqual(sent3[-1], "REJECT_REV")

                # 2c. Prompt thị giác: analyze_mode3_prompt nhận biết & không bị VN_TEXTBOOK_CATALOG/Fast-Rule phá kết quả Cloud
                vis_rules = {
                    "bin1_name": "Bìa xanh", "bin1_desc": "Sách có bìa màu xanh dương",
                    "bin2_name": "Bìa đỏ", "bin2_desc": "Sách có bìa màu đỏ",
                    "bin3_name": "Màu khác", "bin3_desc": "Các màu bìa còn lại",
                    "extra_prompt": "",
                }
                self.assertTrue(core.analyze_mode3_prompt(vis_rules)["needs_semantic_ai"])
                app3_v = _make_bare_app("mode3", eng="hybrid")
                app3_v.openrouter_api_key = "sk-or-test"
                app3_v.custom_rules = dict(vis_rules)
                self.assertEqual(app3_v._refine_mode3_cloud_result("2R", "Vật Lí 11", "Bìa màu đỏ", 0.95, "OpenRouter")[0], "2R")

                sent_v = []
                app3_v.send_cmd = lambda c: sent_v.append(c) or True
                app3_v._get_frame = lambda: (fr, 3)
                with patch.object(
                    app3_v, "_classify_cloud_vision",
                    return_value={"ok": True, "bin": "2R", "is_book": True, "title": "Vật Lí 11", "category": "Bìa màu đỏ", "subject": "Vật Lí", "grade": "11", "confidence": 0.96, "via": "OpenRouter", "crop": fr},
                ) as m_vis_cloud:
                    app3_v._process_book()
                    m_vis_cloud.assert_called_once()
                    self.assertEqual(sent_v[-1], "2R")

                # 2d. Web PUT /api/config/mode lưu nguyên vẹn extra_prompt dài > 500 ký tự (không bị cắt 300)
                long_prompt = "Nếu là sách bộ Kết nối tri thức thuộc Toán hoặc Vật lí lớp 10 và 11 thì cho vào ngăn 1; sách tiếng Anh hoặc ngoại ngữ khác lớp 12 cho vào ngăn 2; các sách giáo khoa cũ rách nát, truyện tranh, tiểu thuyết ngôn tình hoặc sách tiểu học lớp 1 đến lớp 9 thì cho băng tải đi lùi để thu hồi lại ngay; trường hợp gặp vật lạ không phải sách như chai nước, hộp bút hay bàn tay trên băng tải thì lập tức dừng băng tải lại để xử lý an toàn. " + ("X" * 120)
                self.assertGreater(len(long_prompt), 500)
                with open(os.path.join(td, "config.json"), "w", encoding="utf-8") as cf:
                    json.dump({"active_mode": "mode1", "ai_engine": "hybrid"}, cf)
                db = ldb.LibraryDB(os.path.join(td, "lib3.db"), base_dir=td)
                try:
                    wc = dash.create_app(db).test_client()
                    r_lp = wc.put("/api/config/mode", json={"active_mode": "mode3", "custom_rules": {"extra_prompt": long_prompt}})
                    self.assertEqual(r_lp.status_code, 200)
                    saved_ep = r_lp.get_json()["config"]["custom_rules"]["extra_prompt"]
                    self.assertEqual(len(saved_ep), len(long_prompt))
                finally:
                    db.close()
        finally:
            core.MODES["mode3"]["bins"] = orig_m3_bins
            core.MODES["mode3"]["extra_prompt"] = orig_m3_extra

    def test_36_all_5_modes_presentation_ready_and_friendly_log(self):
        import queue
        import tempfile
        import threading
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        # 1. Mode 1 nghiêm ngặt thêm tiểu thuyết mới & sách phi SGK cục bộ -> REJECT
        self.assertEqual(core.fast_rule("Cây cam ngọt của tôi", "mode1")[0], "REJECT")
        self.assertEqual(core.fast_rule("Mắt biếc Nguyễn Nhật Ánh", "mode1")[0], "REJECT")

        # 2. Mode 2 chuẩn xác KHTN, GDQP&AN, HĐTN&HN, Di truyền & hậu kiểm Cloud
        self.assertEqual(core.fast_rule("Khoa học tự nhiên 7", "mode2")[0], "1R")
        self.assertEqual(core.fast_rule("Giáo dục quốc phòng và an ninh 11", "mode2")[0], "2R")
        self.assertEqual(core.fast_rule("Hoạt động trải nghiệm hướng nghiệp 10", "mode2")[0], "PASS")
        self.assertEqual(core.fast_rule("Cây cam ngọt của tôi", "mode2")[0], "PASS")
        self.assertEqual(core.fast_rule("Sinh học 12 Cơ chế di truyền và biến dị", "mode2")[0], "1R")
        p_m2 = gv.build_gemini_vision_prompt("mode2")
        self.assertIn("KHTN", p_m2)
        self.assertIn("GDQP&AN", p_m2)

        # 4. Mode 4: detect_subject_and_grade không nhận nhầm 'hoa vàng' -> Hóa Học / 'học sinh' -> Sinh Học
        self.assertEqual(core.detect_subject_and_grade("Tôi thấy hoa vàng trên cỏ xanh"), ("Khác & Truyện", "Khác"))
        self.assertEqual(core.detect_subject_and_grade("Bồi dưỡng học sinh"), ("Khác & Truyện", "Khác"))
        self.assertEqual(core.detect_subject_and_grade("Giáo dục kinh tế và ph"), ("GDKT & PL", "Khác"))
        self.assertIn("Kiểm kê TẤT CẢ sách", gv.build_gemini_vision_prompt("mode4"))

        with tempfile.TemporaryDirectory() as td:
            def _mk_app(mk: str):
                a = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                a.active_mode = mk
                a.ai_engine = "fast"
                a.roi_mode = "full"
                a.scan_zone = "full"
                a.scan_zone_frac = 0.52
                a.auto_reject_non_book = True
                a.reject_rev_ms = 3000
                a.enable_phash_cache = False
                a.tracking_active = False
                a.tracked_roi_full = None
                a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                a.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                a.config = {"web_lookup": False}
                a.book_cache = None
                a.enable_local_llm = False
                a.store = core.LearnStore(os.path.join(td, f"st_{mk}.json"))
                a.ml = core.MLClassifier()
                a.train_lock = threading.Lock()
                a.scans_lock = threading.Lock()
                a.inventory = core.InventoryManager(os.path.join(td, f"inv_{mk}.json"))
                a._vision_cache = []
                a._gemini_fail_streak = 0
                a._gemini_cooldown_until = 0.0
                a.scan_seq = 0
                a.last_scan = None
                a.history = []
                a._history_max = ui_modern.MAX_HISTORY_ITEMS
                a._total_scans_count = 0
                a._total_cmd_ms_sum = 0
                a.models_ready = threading.Event()
                a.models_ready.set()
                a.ui_q = queue.Queue()
                a.trigger_q = queue.Queue()
                a._pending_timers = set()
                a._pending_timers_lock = threading.Lock()
                a.drive_uploader = None
                a.log_ai = lambda m: None
                a._append_scan_log = lambda scan, crop=None: None
                a._update_bin_button_labels = lambda: None
                a._save_config = lambda: None
                return a

            fr = np.full((240, 240, 3), 220, dtype=np.uint8)

            # Mode 1 fallback sách phi SGK lạ -> REJECT_REV & đánh dấu is_book_rule=True
            app1 = _mk_app("mode1")
            sent1 = []
            app1.send_cmd = lambda c: sent1.append(c) or True
            app1._get_frame = lambda: (fr, 1)
            app1._ocr_one = lambda f, custom_roi=None: {"text": "Cẩm nang du lịch Đà Lạt", "conf": 0.90, "crop": f, "box": None}
            app1._process_book()
            self.assertEqual(sent1[-1], "REJECT_REV")
            self.assertTrue(app1.last_scan["is_book_rule"])

            # Mode 2 Cloud refine
            app2 = _mk_app("mode2")
            self.assertEqual(app2._refine_mode2_cloud_result("PASS", "Vật Lí 11", "Vật Lí", "", "OpenRouter")[0], "1R")
            self.assertEqual(app2._refine_mode2_cloud_result("REJECT", "Tôi thấy hoa vàng trên cỏ xanh", "", "", "OpenRouter", is_book=True)[0], "PASS")

            # Mode 3: _TextboxEntryAdapter + _apply_mode3_preset
            class _MockTB:
                def __init__(self):
                    self.val = ""
                    self._textbox = self

                def get(self, *_a):
                    return self.val

                def delete(self, f, l=None):
                    if str(f) == "1.0" and str(l) == "end":
                        self.val = ""

                def insert(self, idx, txt):
                    if str(idx) == "1.0":
                        self.val = str(txt)

            app3 = _mk_app("mode3")
            tb_adp = ui_modern._TextboxEntryAdapter(_MockTB())
            tb_adp.insert(0, "Dòng 1")
            self.assertEqual(tb_adp.get(), "Dòng 1")
            tb_adp.delete(0, "end")
            self.assertEqual(tb_adp.get(), "")
            app3.m3_entries = {"bin1_name": _MockTB(), "bin1_desc": _MockTB(), "bin2_name": _MockTB(), "bin2_desc": _MockTB(), "bin3_name": _MockTB(), "bin3_desc": _MockTB(), "extra_prompt": tb_adp}
            # Đảm bảo _MockTB khớp API 0/end của CTkEntry khi cần
            for k_m3 in ("bin1_name", "bin1_desc", "bin2_name", "bin2_desc", "bin3_name", "bin3_desc"):
                app3.m3_entries[k_m3] = ui_modern._TextboxEntryAdapter(_MockTB())
            app3._apply_mode3_preset({"bin1_name": "Bộ KNTT", "bin1_desc": "Kết nối tri thức", "bin2_name": "Bộ CTST", "bin2_desc": "Chân trời", "bin3_name": "Cánh diều", "bin3_desc": "Cánh diều", "extra_prompt": "lớp 1-9 đi lùi"}, "Mẫu 2")
            self.assertEqual(app3.custom_rules["bin1_name"], "Bộ KNTT")
            self.assertEqual(app3.m3_entries["extra_prompt"].get(), "lớp 1-9 đi lùi")

            # Mode 4: Cloud refine cứu REJECT -> PASS & _commit_book_scan cộng đúng môn/lớp
            app4 = _mk_app("mode4")
            app4.send_cmd = lambda c: True
            self.assertEqual(app4._refine_mode4_cloud_result("REJECT", "Doraemon Tập 1", "", "", "OpenRouter", is_book=True)[0], "PASS")
            self.assertEqual(app4._refine_mode4_cloud_result("PASS", "Toán 10", "10", "", "OpenRouter", is_book=True)[0], "1R")
            from booksort.library import db as _ldb_iso
            _iso_db4 = _ldb_iso.LibraryDB(os.path.join(td, "mode4_iso.db"), td)
            try:
                with patch("booksort.data.scan_log_mixin.ldb.get_db", return_value=_iso_db4), \
                        patch("booksort.hardware.route_tracker.ldb.get_db", return_value=_iso_db4):
                    app4._commit_book_scan("2R", "Vật Lí 11", "Hybrid", "Lớp 11", 0.95, 220, "ok", mode4_subj="", mode4_grade="", force_mode4=True)
                    self.assertEqual(app4.inventory.data["Vật Lí"]["11"], 1)
                    app4._commit_book_scan("1R", "Sách bí ẩn", "Cloud", "", 0.92, 300, "ok", mode4_subj="Hóa học", mode4_grade="10", force_mode4=True)
                    self.assertEqual(app4.inventory.data["Hóa Học"]["10"], 1)
            finally:
                _iso_db4.close()

            # Mode 5: khóa chặt sách lạ không khớp 3 môn cả Offline & Cloud refine
            app5 = _mk_app("mode5")
            self.assertEqual(app5._refine_mode5_cloud_result("PASS", "Từ điển Pháp Việt", "", "Tham khảo", "OpenRouter", is_book=True)[0], "REJECT")
            sent5 = []
            app5.send_cmd = lambda c: sent5.append(c) or True
            app5._get_frame = lambda: (fr, 2)
            app5._ocr_one = lambda f, custom_roi=None: {"text": "Từ điển Pháp Việt", "conf": 0.91, "crop": f, "box": None}
            app5._process_book()
            self.assertEqual(sent5[-1], "REJECT_REV")

            # Phân biệt REJECT_START cho sách ngoài quy tắc vs vật lạ
            esp_msgs = []
            app1.log_esp = lambda m: esp_msgs.append(m)
            app1._last_reject_is_book_rule = True
            app1._on_esp_line("REJECT_START")
            self.assertIn("trả lại sách ngoài quy tắc", esp_msgs[-1])
            app1._on_esp_line("DONE_REJECT")
            self.assertFalse(app1._last_reject_is_book_rule)
            app1._on_esp_line("REJECT_START")
            self.assertIn("vật không phải sách", esp_msgs[-1])

        # 6. Nhật ký hoạt động thân thiện format_friendly_log_entry
        e_scan = ui_modern.format_friendly_log_entry("ai", "05:40:12  OCR (95%): Toán 10  →  1R [Fast-Rule] (140ms)", bins_dict=core.MODES["mode1"]["bins"])
        self.assertTrue(e_scan["show_in_friendly"])
        self.assertEqual(e_scan["category"], "scan")
        self.assertEqual(e_scan["badge"], "[NGĂN 1]")
        self.assertIn("Toán 10", e_scan["title"])
        self.assertIn("AI Cục bộ", e_scan["detail"])

        e_diag = ui_modern.format_friendly_log_entry("ai", "05:40:12  [ERR_OCR_LOW_CONF] Độ rõ chữ OCR thấp")
        self.assertFalse(e_diag["show_in_friendly"])

        e_ack = ui_modern.format_friendly_log_entry("esp", "05:40:12  ACK: 1R (Hàng đợi 1R=1 | S1Q=1)")
        self.assertFalse(e_ack["show_in_friendly"])

        e_done = ui_modern.format_friendly_log_entry("esp", "05:40:12  [OK] Hoàn thành phân loại 2R")
        self.assertTrue(e_done["show_in_friendly"])
        self.assertEqual(e_done["badge"], "[HOÀN TẤT]")
        self.assertIn("Ngăn 2", e_done["title"])

        e_warn = ui_modern.format_friendly_log_entry("ai", "05:40:12  [ERR_NET_OFFLINE_FALLBACK] Gemini lỗi 2 lần liên tiếp -> Tự chuyển Offline | last_err=Timeout")
        self.assertTrue(e_warn["show_in_friendly"])
        self.assertEqual(e_warn["category"], "warn")
        self.assertNotIn("ERR_NET_", e_warn["title"])

        # 7. Nhật ký khởi động & cấu hình: lọc nhiễu kỹ thuật, không còn token kỹ thuật thô ở Dễ hiểu
        hidden_startup = [
            ("ai", "07:30:37  [Local AI] Đã kết nối mô hình ngữ nghĩa cục bộ qwen2.5:0.5b"),
            ("ai", "07:30:37  [Camera] Đang tự động dò danh sách camera đang khả dụng..."),
            ("ai", "07:30:37  [Camera] Tìm thấy 2 camera khả dụng: Cam 0, Cam 1"),
            ("ai", "07:30:41  [Local AI] Đã nạp 108 mẫu bìa vào Bộ nhớ Thị giác (ORB+RANSAC)"),
            ("ai", "07:30:47  Đang nạp EasyOCR (CPU)..."),
            ("ai", "07:30:48  [Mode 2 hiệu chỉnh] Sách 'X' không đảo ngược ở Mode 2 → PASS"),
        ]
        for src_h, msg_h in hidden_startup:
            ev_h = ui_modern.format_friendly_log_entry(src_h, msg_h)
            self.assertFalse(ev_h["show_in_friendly"], msg=f"Phải ẩn ở Dễ hiểu: {msg_h}")

        friendly_startup = [
            ("esp", "07:30:37  Đã kết nối COM6 @ 115200", "Băng tải"),
            ("ai", "07:30:37  [Cloud] Sẵn sàng chế độ 100% Cloud (OR: google/gemma-4-26b-a4b-it) — nạp sẵn EasyOCR trong nền sau 2.5s", "AI Sẵn sàng"),
            ("ai", "07:30:51  [OK] EasyOCR sẵn sàng (CPU)", "AI Sẵn sàng"),
            ("ai", "07:32:52  [Dashboard] Đã mở Live Dashboard tại http://127.0.0.1:8080", "Trang Web"),
            ("ai", "07:32:56  [Dashboard] Đã mở Màn hình Ban Giám Khảo (chỉ xem) tại http://127.0.0.1:8080/judge", "Màn hình BGK"),
        ]
        raw_jargon_tokens = ("115200", "gemma", "OR:", "CPU", "http://", "127.0.0.1", "EasyOCR", "1R")
        for src_f, msg_f, exp_pill in friendly_startup:
            ev_f = ui_modern.format_friendly_log_entry(src_f, msg_f)
            self.assertTrue(ev_f["show_in_friendly"])
            self.assertEqual(ev_f["pill_label"], exp_pill)
            self.assertNotIn("[", ev_f["pill_label"])
            self.assertNotIn("]", ev_f["pill_label"])
            combined = f"{ev_f['title']} {ev_f['detail']}"
            for tok in raw_jargon_tokens:
                self.assertNotIn(tok, combined, msg=f"Lọt token kỹ thuật '{tok}' vào Dễ hiểu: {combined}")

        ev_m5 = ui_modern.format_friendly_log_entry("ai", "07:33:01  [Mode 5] 1R: Toán | 2R: Vật Lí | PASS: Hóa Học | Khác: Đi lùi")
        self.assertIn("Ngăn 1", ev_m5["detail"])
        self.assertNotIn("1R", ev_m5["detail"])

        ev_learn = ui_modern.format_friendly_log_entry("ai", "07:33:05  [OK] Đã xác nhận 'Toán 10' -> 1R")
        self.assertIn("Ngăn 1", ev_learn["title"])
        self.assertNotIn("1R", ev_learn["title"])

    def test_37_judge_readonly_live_view_security_and_sync(self):
        import json
        import tempfile
        import cv2
        from booksort.web import server_app as dash
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb

        with tempfile.TemporaryDirectory() as td:
            gv.save_app_config(
                os.path.join(td, "config.json"),
                {
                    "active_mode": "mode5",
                    "ai_engine": "hybrid",
                    "gemini_api_key": "AIzaSecretJudgeKey",
                    "openrouter_api_key": "sk-or-secret-judge",
                    "admin_pin": "9876",
                    "subject_rules": {"bin1_subject": "Toán", "bin2_subject": "Vật Lí", "bin3_subject": "Hóa Học"},
                    "custom_rules": {"extra_prompt": "lớp 1-9 cho băng tải đi lùi"},
                },
            )
            scans_td = os.path.join(td, "scans")
            os.makedirs(scans_td, exist_ok=True)
            ok_j, jbuf = cv2.imencode(".jpg", np.zeros((90, 90, 3), dtype=np.uint8))
            self.assertTrue(ok_j)
            with open(os.path.join(scans_td, "judge_cover.jpg"), "wb") as bf:
                bf.write(jbuf.tobytes())

            db = ldb.LibraryDB(os.path.join(td, "judge.db"), base_dir=td)
            try:
                bk = db.create_book({"title": "Toán 10", "subject": "Toán", "grade": "10", "default_bin": "1R"})
                db.create_loan({"book_id": bk["id"], "borrower_name": "Nguyen Van SecretPII", "borrower_class": "10A1"})
                db.record_scan({
                    "ocr_text": "Toán 10",
                    "bin": "1R",
                    "via": "Fast-Rule",
                    "ai_note": "Môn Toán (Gộp 10–12)",
                    "ocr_conf": 0.94,
                    "latency_ms": 135,
                    "mode_key": "mode5",
                    "image_path": "scans/judge_cover.jpg",
                })
                db.record_scan({
                    "ocr_text": "Doraemon Tập 1",
                    "bin": "REJECT",
                    "via": "Fast-Rule",
                    "ai_note": "Ngoài 3 môn → Đi lùi",
                    "ocr_conf": 0.91,
                    "latency_ms": 110,
                    "mode_key": "mode5",
                })
                db.record_scan({
                    "ocr_text": "Chai nước",
                    "bin": "REJECT",
                    "via": "OpenRouter (qwen/qwen3-vl-8b-instruct)",
                    "ai_note": "Không phải sách",
                    "ocr_conf": 0.96,
                    "latency_ms": 580,
                    "mode_key": "mode5",
                })
                db.set_inventory("Toán", "10", delta=2)
                db.log_event("WARNING", "HARDWARE", "ERR_HW_SENSOR_JAM", "[ERR_HW_SENSOR_JAM] Cảm biến 2R bị che quá lâu | sensor=2R")
                db.log_event("ERROR", "HARDWARE", "ERR_HW_SERIAL_PERMISSION", "[ERR_HW_SERIAL_PERMISSION] ESP32 / Serial: Cổng COM bị từ chối truy cập (COM3 access denied)")
                db.log_event("WARNING", "HARDWARE", "ERR_HW_REJECT_HOLD_QUEUE", "[AN TOÀN FIFO] Vật lạ khi đang có sách phía trước -> ĐÃ DỪNG BĂNG TẢI")
                db.log_event("INFO", "DB", "INTERNAL_OK", "Sự kiện kỹ thuật nội bộ không hiện trên BGK")

                wc = dash.create_app(db).test_client()

                # 1. HTML /judge & /live phục vụ chuẩn, không SVG, chỉ xem, ẩn tab cảnh báo kỹ thuật
                for route_p in ("/judge", "/live"):
                    r_html = wc.get(route_p)
                    self.assertEqual(r_html.status_code, 200)
                    html = r_html.get_data(as_text=True)
                    self.assertIn("MÀN HÌNH GIÁM KHẢO • CHỈ XEM", html)
                    self.assertIn("Đã phân ngăn", html)
                    self.assertIn("Đi lùi / Dừng", html)
                    self.assertNotIn('data-filter="warn"', html)
                    self.assertNotIn("<svg", html.lower())

                # 2. /api/judge/live mở được ngay cả khi đã bật admin_pin, KHÔNG rò rỉ key/PIN/PII
                r_live = wc.get("/api/judge/live")
                self.assertEqual(r_live.status_code, 200)
                raw_json = r_live.get_data(as_text=True)
                for secret_s in ("AIzaSecretJudgeKey", "sk-or-secret-judge", "9876", "Nguyen Van SecretPII", "10A1"):
                    self.assertNotIn(secret_s, raw_json)

                # 3. Các phương thức ghi vào /api/judge/live bị chặn (401 khi có PIN hoặc 405)
                self.assertIn(wc.post("/api/judge/live", json={"x": 1}).status_code, (401, 405))
                self.assertEqual(wc.post("/api/judge/live", headers={"X-Admin-Pin": "9876"}, json={"x": 1}).status_code, 405)

                # 4. Kiểm tra nội dung đồng bộ Mode 5, nhãn thân thiện & phân biệt sách đi lùi vs vật lạ
                data = json.loads(raw_json)
                self.assertTrue(data["read_only"])
                self.assertEqual(data["active_mode"], "mode5")
                self.assertIn("Toán", data["mode_info"]["bins"]["1R"]["label"])
                self.assertEqual(data["kpi"]["total_scans"], 3)
                self.assertEqual(data["mode4_inventory"]["total"], 3)

                scans_by_title = {it["title"]: it for it in data["recent_scans"]}
                self.assertEqual(scans_by_title["Toán 10"]["via_friendly"], "AI Cục bộ")
                self.assertEqual(scans_by_title["Toán 10"]["image_url"], "/scans/judge_cover.jpg")
                self.assertTrue(scans_by_title["Doraemon Tập 1"]["is_book_rule"])
                self.assertFalse(scans_by_title["Chai nước"]["is_book_rule"])

                self.assertEqual(data["alerts"], [])
                self.assertEqual(data["safety"]["status"], "OK")
                self.assertEqual(data["safety"]["hw_alerts"], 0)
                self.assertEqual(data["safety"]["net_alerts"], 0)
                hidden_err_tokens = ("ERR_HW_", "Cảm biến 2R", "COM3 access denied", "AN TOÀN FIFO", "Sự kiện kỹ thuật nội bộ")
                for err_tok in hidden_err_tokens:
                    self.assertNotIn(err_tok, raw_json)

                # 5. Đóng gói Firebase Hosting Ban Giám Khảo & đẩy Cloud Firestore (0 PII/key, 0 lỗi kỹ thuật, ảnh JPEG gọn)
                from booksort.data import firebase_sync as fbsync

                fb_judge_dir = os.path.join(td, "fb_judge")
                res_jb = fbsync.export_judge_hosting_bundle(db, out_dir=fb_judge_dir)
                self.assertTrue(res_jb["ok"])
                j_html_p = os.path.join(fb_judge_dir, "index.html")
                j_snap_p = os.path.join(fb_judge_dir, "judge_snapshot.json")
                self.assertTrue(os.path.isfile(j_html_p))
                self.assertTrue(os.path.isfile(j_snap_p))
                with open(j_html_p, "r", encoding="utf-8") as hf:
                    j_html_src = hf.read()
                self.assertIn("library_meta/judge_live", j_html_src)
                self.assertNotIn('data-filter="warn"', j_html_src)
                self.assertNotIn("<svg", j_html_src.lower())
                with open(j_snap_p, "r", encoding="utf-8") as sf:
                    j_snap_raw = sf.read()
                for secret_s in ("AIzaSecretJudgeKey", "sk-or-secret-judge", "9876", "Nguyen Van SecretPII", "10A1", *hidden_err_tokens):
                    self.assertNotIn(secret_s, j_snap_raw)
                j_snap_d = json.loads(j_snap_raw)
                self.assertTrue(j_snap_d["read_only"])
                self.assertEqual(j_snap_d["alerts"], [])

                cloud_p = fbsync.build_cloud_judge_payload(db, embed_images=True)
                self.assertTrue(cloud_p["cloud_mode"])
                self.assertTrue(cloud_p["read_only"])
                self.assertEqual(cloud_p["alerts"], [])
                cloud_by_title = {it["title"]: it for it in cloud_p["recent_scans"]}
                self.assertTrue(cloud_by_title["Toán 10"]["image_url"].startswith("data:image/jpeg;base64,"))
                cloud_raw = json.dumps(cloud_p, ensure_ascii=False)
                for secret_s in ("AIzaSecretJudgeKey", "sk-or-secret-judge", "9876", "Nguyen Van SecretPII", "10A1", *hidden_err_tokens):
                    self.assertNotIn(secret_s, cloud_raw)

                with patch.object(fbsync, "_get_firebase_cli_access_token", return_value="fake_tok"):
                    with patch.object(fbsync.requests, "patch", return_value=type("R", (), {"status_code": 200, "text": "{}"})()) as m_patch:
                        r_push = fbsync.push_judge_live_to_firestore(db, allow_cli_refresh=False)
                        self.assertTrue(r_push["ok"])
                        self.assertTrue(m_patch.call_args.args[0].endswith("/library_meta/judge_live"))
                        sent_fields = m_patch.call_args.kwargs["json"]["fields"]
                        parsed_live = json.loads(sent_fields["payload_json"]["stringValue"])
                        self.assertTrue(parsed_live["read_only"])
                        self.assertEqual(parsed_live["active_mode"], "mode5")
            finally:
                db.close()

    def test_38_sensor1_sensor2_delay_firmware_ui_and_config(self):
        import queue
        import tempfile
        from booksort.vision import gemini_vision as gv
        from booksort.ui import desktop_app as ui_modern

        # 1. Firmware ESP32 phải hỗ trợ trễ không chặn CB1/CB2 + lưu NVS + báo SDLY
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        with open(ino_path, "r", encoding="utf-8") as f:
            ino_src = f.read()
        for tok in (
            "V2.6.6",
            "s1DelayMs",
            "s2DelayMs",
            "s1DelayPending",
            "s2DelayPending",
            "startServo1SweepNow",
            "startServo2SweepNow",
            "S1_DELAY:",
            "S2_DELAY:",
            "SET_DELAYS:",
            "|SDLY:",
            '"s1_dly"',
            '"s2_dly"',
        ):
            self.assertIn(tok, ino_src, f"Thiếu {tok} trong esp32_firmware.ino")
        self.assertNotIn("delay(35)", ino_src)

        # 2. Config mặc định & lưu vòng khép kín sensor1_delay_ms / sensor2_delay_ms
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            cfg0 = gv.load_app_config(cfg_p)
            self.assertEqual(cfg0["sensor1_delay_ms"], 0)
            self.assertEqual(cfg0["sensor2_delay_ms"], 0)
            cfg0["sensor1_delay_ms"] = 250
            cfg0["sensor2_delay_ms"] = 420
            gv.save_app_config(cfg_p, cfg0)
            cfg1 = gv.load_app_config(cfg_p)
            self.assertEqual(cfg1["sensor1_delay_ms"], 250)
            self.assertEqual(cfg1["sensor2_delay_ms"], 420)

        # 3. Critical serial commands + STATUS SDLY parsing + UNKNOWN_CMD warning + friendly log
        for c in ("S1_DELAY:250", "S2_DELAY:420", "SET_DELAYS:250,420"):
            self.assertTrue(ui_modern._is_critical_serial_cmd(c))

        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.ui_q = queue.Queue()
        esp_logs = []
        sent_cmds = []
        app.log_esp = lambda m: esp_logs.append(m)
        app.send_cmd = lambda c: sent_cmds.append(c) or True
        app._save_config = lambda: None
        app.config = {}
        app.sensor1_delay_ms = 250
        app.sensor2_delay_ms = 420
        app.sweep_hold_ms = 380

        class _MockVal:
            def __init__(self, v):
                self._v = v
            def get(self):
                return self._v

        app.s1_c = _MockVal(25)
        app.s1_o = _MockVal(125)
        app.s2_c = _MockVal(20)
        app.s2_o = _MockVal(85)

        app._save_sensor_delays()
        self.assertIn("SET_DELAYS:250,420", sent_cmds)
        app._save_servo_limits()
        self.assertEqual(sent_cmds.count("SET_DELAYS:250,420"), 2)

        app._on_esp_line("SENSORS:0,0,0|POL:HIGH|CONV:OFF|SPD:68|SWEEP:380|Q:0,0|REJ:3000|SDLY:250,420|LIMITS:25,125,20,85")
        hw_events = []
        while not app.ui_q.empty():
            hw_events.append(app.ui_q.get_nowait())
        hw_status = [p for k, p in hw_events if k == "hw_status"]
        self.assertTrue(hw_status)
        self.assertEqual(hw_status[-1]["sdly"], [250, 420])

        app._on_esp_line("UNKNOWN_CMD: S1_DELAY:250")
        self.assertTrue(any("firmware mới" in m for m in esp_logs))

        ev_dly = ui_modern.format_friendly_log_entry("esp", "07:58:00  [ESP] Đã lưu Flash trễ cảm biến: CB1=250ms, CB2=420ms")
        self.assertEqual(ev_dly["pill_label"], "Băng tải")
        self.assertIn("250 ms", ev_dly["detail"])
        self.assertIn("420 ms", ev_dly["detail"])


    def test_39_mode6_per_class_quota_routing_ui_web_and_judge(self):
        """Mode 6: chia sách theo từng lớp (10/1, 10/2, 10/3...), kiểm khối lớp, đủ định mức đi lùi, pHash/Cloud, Web & Judge View."""
        import copy
        import json
        import queue
        import re
        import tempfile
        import threading
        from booksort.ocr import core as core
        from booksort.vision import gemini_vision as gv
        from booksort.library import db as ldb
        from booksort.web import server_app as dash
        from booksort.data import firebase_sync as fbs
        from booksort.ui import desktop_app as ui_modern

        orig_env = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"
        try:
            # 1. Mặc định mẫu khởi tạo & parse khối lớp
            self.assertEqual(core.parse_class_grade("10/1"), "10")
            self.assertEqual(core.parse_class_grade("11A2"), "11")
            self.assertEqual(core.parse_class_grade("Lớp 12/3"), "12")
            cr = core.normalize_class_quota_rules(None)
            self.assertEqual(cr["active_class"], "10/1")
            self.assertTrue(cr["is_sample_template"])
            self.assertIn("10/1", cr["classes"])
            self.assertIn("10/2", cr["classes"])
            self.assertIn("10/3", cr["classes"])

            # 2. Fast-rule tự động chia vào 3 lớp / 3 ngăn (1R=10/1 -> 2R=10/2 -> PASS=10/3)
            self.assertEqual(cr["bin_classes"], {"1R": "10/1", "2R": "10/2", "PASS": "10/3"})
            self.assertEqual(core.fast_rule_2servo("Vật Lí 10", "mode6", class_rules=cr)[0], "1R")
            self.assertEqual(core.fast_rule_2servo("Hóa Học 10", "mode6", class_rules=cr)[0], "1R")
            self.assertEqual(core.fast_rule_2servo("Toán 10", "mode6", class_rules=cr)[0], "1R")
            rej_grade = core.fast_rule_2servo("Vật Lí 11", "mode6", class_rules=cr)
            self.assertEqual(rej_grade[0], "REJECT")
            self.assertIn("Sai khối lớp", rej_grade[1])
            rej_subj = core.fast_rule_2servo("Ngữ Văn 10", "mode6", class_rules=cr)
            self.assertEqual(rej_subj[0], "REJECT")
            self.assertIn("Ngoài định mức", rej_subj[1])

            # Tự động chuyển ngăn khi lớp trước đủ định mức (KHÔNG cần bấm chuyển lớp)
            cr_auto = copy.deepcopy(cr)
            cr_auto["done"]["10/1"]["Vật Lí"] = 3  # 10/1 đủ 3/3 -> tự sang 2R (10/2)
            r_b2 = core.fast_rule_2servo("Vật Lí 10", "mode6", class_rules=cr_auto)
            self.assertEqual(r_b2[0], "2R")
            self.assertIn("10/2", r_b2[1])
            cr_auto["done"]["10/2"]["Vật Lí"] = 4  # 10/2 đủ 4/4 -> tự sang PASS (10/3)
            r_b3 = core.fast_rule_2servo("Vật Lí 10", "mode6", class_rules=cr_auto)
            self.assertEqual(r_b3[0], "PASS")
            self.assertIn("10/3", r_b3[1])
            cr_auto["done"]["10/3"]["Vật Lí"] = 2  # Cả 3 lớp đều đủ -> REJECT
            rej_full = core.fast_rule_2servo("Vật Lí 10", "mode6", class_rules=cr_auto)
            self.assertEqual(rej_full[0], "REJECT")
            self.assertIn("đã đủ định mức", rej_full[1])

            # 3. Cloud prompt cho Mode 6
            prompt = gv.build_gemini_vision_prompt("mode6", class_rules=cr)
            self.assertIn("10/1", prompt)
            self.assertIn("Vật Lí", prompt)
            self.assertIn("REJECT", prompt)

            # 4. CSV export / import
            with tempfile.TemporaryDirectory() as tmp:
                csv_p = os.path.join(tmp, "alloc.csv")
                core.export_class_rules_csv(cr, csv_p)
                self.assertTrue(os.path.isfile(csv_p))
                with open(csv_p, "r", encoding="utf-8-sig") as f:
                    txt = f.read()
                self.assertIn("10/1", txt)
                imp = core.import_class_rules_csv(csv_p, existing_rules=cr)
                self.assertFalse(imp["is_sample_template"])
                self.assertEqual(imp["classes"]["10/1"]["bin3_target"], 6)

                # 5. UI headless: _commit_book_scan đếm tiến độ & _refine_mode6_cloud_result chặn vượt định mức
                cfg_p = os.path.join(tmp, "config.json")
                app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                app.active_mode = "mode6"
                app.ai_engine = "fast"
                app.config = {}
                app.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                app.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                cr_ui = copy.deepcopy(cr)
                cr_ui["classes"]["10/1"]["bin1_target"] = 2
                app.class_rules = cr_ui
                app.scans_lock = threading.Lock()
                app.history = []
                app.scan_seq = 0
                app._total_scans_count = 0
                app._total_cmd_ms_sum = 0
                app.ui_q = queue.Queue()
                sent_routes = []
                app.send_cmd = sent_routes.append
                app.log_ai = lambda *a, **kw: None
                app._append_scan_log = lambda *a, **kw: None
                app._store_vision_cache = lambda *a, **kw: None
                app._load_config = lambda: gv.load_app_config(cfg_p)
                app._save_config = lambda: None
                app.store = type("DummyStore", (), {"lookup": lambda *_a, **_k: ("1R", 0.99)})()
                app.ml = type("DummyML", (), {"predict": lambda *_a, **_k: None})()

                # Commit 2 cuốn Vật Lí 10 vào 10/1 (1R) -> done["10/1"]["Vật Lí"] = 2/2 -> tự chuyển sang 2R (10/2)
                ui_modern.ModernBookSortApp._commit_book_scan(
                    app, "1R", "Vật Lí 10", "OCR", "Lớp 10/1", 0.95, 25, "ok", mode4_subj="Vật Lí", mode4_grade="10"
                )
                self.assertEqual(app.class_rules["done"]["10/1"].get("Vật Lí", 0), 0)
                app._on_esp_line("OP_DONE:" + sent_routes[-1].split("@")[1])
                self.assertEqual(app.class_rules["done"]["10/1"]["Vật Lí"], 1)
                ui_modern.ModernBookSortApp._commit_book_scan(
                    app, "1R", "Vật Lí 10", "Cloud", "Lớp 10/1", 0.96, 30, "ok", mode4_subj="Vật Lí", mode4_grade="10"
                )
                self.assertEqual(app.class_rules["done"]["10/1"].get("Vật Lí", 0), 1)
                app._on_esp_line("OP_DONE:" + sent_routes[-1].split("@")[1])
                self.assertEqual(app.class_rules["done"]["10/1"]["Vật Lí"], 2)

                # Cuốn thứ 3 không cần chọn lại lớp: _refine_mode6_cloud_result tự chuyển sang 2R (10/2)
                r_ref, n_ref, _ = ui_modern.ModernBookSortApp._refine_mode6_cloud_result(
                    app, "1R", "Vật Lí 10", subject="Vật Lí", grade="10", is_book=True
                )
                self.assertEqual(r_ref, "2R")
                self.assertIn("10/2", n_ref)
                # Khi cả 10/2 và 10/3 cũng đủ Vật Lí -> REJECT
                app.class_rules["done"]["10/2"]["Vật Lí"] = 4
                app.class_rules["done"]["10/3"]["Vật Lí"] = 2
                c_cls = ui_modern.ModernBookSortApp._classify(app, "Vật Lí 10")
                self.assertEqual(c_cls[0], "REJECT")

                # 6. Web Dashboard API, Alloc CSV, Judge Live & Firebase Hosting Bundle
                db = ldb.LibraryDB(os.path.join(tmp, "test.db"), base_dir=tmp)
                try:
                    flask_app = dash.create_app(db=db)
                    client = flask_app.test_client()

                    new_cr = copy.deepcopy(cr)
                    new_cr["active_class"] = "11/2"
                    new_cr["is_sample_template"] = False
                    new_cr["classes"]["11/2"] = {
                        "grade": "11",
                        "bin1_subject": "Ngữ Văn", "bin1_target": 2,
                        "bin2_subject": "Tiếng Anh", "bin2_target": 3,
                        "bin3_subject": "Lịch Sử", "bin3_target": 4,
                    }
                    new_cr["done"]["11/2"] = {"Ngữ Văn": 1, "Tiếng Anh": 0, "Lịch Sử": 0}
                    resp_put = client.put("/api/config/mode", json={"active_mode": "mode6", "class_rules": new_cr})
                    self.assertEqual(resp_put.status_code, 200)
                    d_put = resp_put.get_json()
                    self.assertTrue(d_put.get("ok"))
                    self.assertEqual(d_put["config"]["active_mode"], "mode6")
                    self.assertEqual(d_put["config"]["class_rules"]["active_class"], "11/2")

                    resp_csv = client.get("/api/export/allocations.csv")
                    self.assertEqual(resp_csv.status_code, 200)
                    csv_txt = resp_csv.data.decode("utf-8-sig")
                    self.assertIn("11/2", csv_txt)
                    self.assertIn("Ngữ Văn", csv_txt)

                    resp_jl = client.get("/api/judge/live")
                    self.assertEqual(resp_jl.status_code, 200)
                    jl = resp_jl.get_json()
                    self.assertEqual(jl["active_mode"], "mode6")
                    self.assertEqual(jl["class_rules"]["active_class"], "11/2")
                    self.assertIn("10/1", jl["mode_info"]["bins"]["1R"]["label"])

                    resp_jh = client.get("/judge")
                    self.assertEqual(resp_jh.status_code, 200)
                    j_html = resp_jh.data.decode("utf-8")
                    self.assertIn("m6-alloc-panel", j_html)
                    self.assertNotIn("<svg", j_html.lower())

                    bad_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u25A0-\u25FF\u2B00-\u2BFF\uFE0F\u200D]")
                    out_bundle = os.path.join(tmp, "judge_hosting")
                    res_exp = fbs.export_judge_hosting_bundle(db=db, out_dir=out_bundle)
                    self.assertTrue(res_exp["ok"])
                    with open(os.path.join(out_bundle, "judge_snapshot.json"), "r", encoding="utf-8") as sf:
                        snap = json.load(sf)
                    self.assertEqual(snap["active_mode"], "mode6")
                    self.assertEqual(snap["class_rules"]["active_class"], "11/2")
                    with open(os.path.join(out_bundle, "index.html"), "r", encoding="utf-8") as hf:
                        b_html = hf.read()
                    self.assertIn("m6-alloc-panel", b_html)
                    self.assertFalse(bad_re.search(b_html))
                finally:
                    db.close()
        finally:
            core.apply_class_rules_to_modes(core.DEFAULT_CLASS_QUOTA_RULES)
            if orig_env is None:
                os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
            else:
                os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = orig_env

    def test_40_mode5_extra_subjects_khoahoc_boundary_badge_cross_check_and_fast_cascade_catchall_guard(self):
        import queue
        import threading
        import cv2
        from booksort.ui import desktop_app as ui_modern
        import training_easyocr.archive.train_5h_master as m5

        # 1. Không bắt nhầm 'hoahoc' bên trong 'khoahoc' & nhận diện môn liên môn/tiểu học ở Mode 5
        for ttl in ("Khoa học 4", "Khoa học tự nhiên 7", "Đạo đức 1", "Tự nhiên và Xã hội 1", "Lịch sử và Địa lí 6"):
            r5 = core.fast_rule_2servo(ttl, "mode5")
            self.assertIsNotNone(r5, ttl)
            self.assertEqual(r5[0], "REJECT", f"Mode 5 mặc định phải REJECT {ttl}, nhưng ra {r5}")
            r5_other = core.fast_rule_2servo(
                ttl, "mode5",
                subject_rules={"bin1_subject": "Vật Lí", "bin2_subject": "Hóa Học", "bin3_subject": core.SUBJECT_MODE_PASS_OTHER},
            )
            self.assertIsNotNone(r5_other, ttl)
            self.assertEqual(r5_other[0], "PASS")
        self.assertEqual(core.fast_rule_2servo("Sách giáo khoa Hóa học 11", "mode5")[0], "2R")
        self.assertEqual(core.fast_rule_2servo("hoahoc 12", "mode5")[0], "2R")
        self.assertIsNone(core.fast_rule_2servo("khoa hoco", "mode5"))
        # Mode 2: Khoa học 4/5 thuộc Khối Tự Nhiên (1R), còn Master & Margarita vào Khác & Truyện (PASS / Mode 1 REJECT)
        self.assertEqual(core.fast_rule_2servo("Khoa học 4", "mode2")[0], "1R")
        self.assertEqual(core.fast_rule_2servo("06 ie 12 mpn tne muster nd margarita ; bulgohov, mikhail", "mode1")[0], "REJECT")

        # 2. infer_subject_idx trong train_5h_master không ép nhầm môn khác về Vật Lí
        other_idx = len(m5.SUBJECT_LABELS) - 1
        for non_subj in ("Đạo đức 1", "Tự nhiên và Xã hội 1", "Lịch sử và Địa lí 4", "Khoa học tự nhiên 7"):
            self.assertEqual(m5.infer_subject_idx(non_subj), other_idx, non_subj)
        self.assertEqual(m5.SUBJECT_LABELS[m5.infer_subject_idx("Vật Lí 10")], "Vật Lí")

        # 3. _probe_grade_badge đối chiếu '0123456789' để chặn ảo giác 4/7 -> 11/12
        badge_7 = np.full((300, 220, 3), (220, 170, 90), dtype=np.uint8)
        cv2.circle(badge_7, (175, 110), 22, (70, 155, 245), -1)

        class _Fake7Reader:
            def readtext(self, img, detail=1, paragraph=False, **kw):
                return [([[25, 85], [145, 85], [145, 130], [25, 130]], "NGỮ VĂN", 0.90)]

            def recognize(self, img, allowlist=None, detail=1):
                if allowlist == "012":
                    return [([[0, 0], [90, 0], [90, 60], [0, 60]], "11", 0.75)]
                return [([[0, 0], [90, 0], [90, 60], [0, 60]], "7", 0.85)]

        res_b7 = core.ocr_book_crop(_Fake7Reader(), badge_7, mode_key="mode1", single_pass_only=True)
        self.assertNotIn("11", res_b7["text"])

        # 4. Fast-First Cascade: Catch-all CoverCNN không ngắt c_multi khi text rỗng, và c_multi thắng khi có Fast-Rule
        orig_env = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"
        try:
            def _mk_fast_app(mode_k):
                a = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                a.ai_engine = "fast"
                a.active_mode = mode_k
                a.reader = object()
                a.cover_bank = None
                a.enable_phash_cache = False
                a.enable_local_llm = False
                a.auto_reject_non_book = False
                a.scan_zone = "full"
                a.scan_zone_frac = 0.52
                a.roi_mode = "auto"
                a.gemini_api_key = ""
                a.openrouter_api_key = ""
                a.gemini_model = ""
                a.gemini_timeout = 5.0
                a.google_books_api_key = ""
                a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                a.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                a.class_rules = dict(core.DEFAULT_CLASS_QUOTA_RULES)
                a.config = {"web_lookup": False}
                a.book_cache = {}
                a.tracking_active = False
                a.tracked_roi_full = None
                a._preferred_ocr_angle = 0
                a._vision_cache = []
                a._gemini_fail_streak = 0
                a._gemini_cooldown_until = 0.0
                a.scan_seq = 0
                a.last_scan = None
                a.history = []
                a.scans_lock = threading.Lock()
                a._history_max = 100
                a._total_scans_count = 0
                a._total_cmd_ms_sum = 0
                a.models_ready = threading.Event()
                a.models_ready.set()
                a.ui_q = queue.Queue()
                a.trigger_q = queue.Queue()
                a._pending_timers = set()
                a._pending_timers_lock = threading.Lock()
                a.drive_uploader = None
                a.store = type("S", (), {"lookup": lambda self, t, mode_key="": None})()
                a.ml = type("M", (), {"predict": lambda self, t: None})()
                a.log_ai = lambda m: None
                a._append_scan_log = lambda scan, crop=None: None
                a._refine_mode3_cloud_result = lambda r, t, n, cf, v: (r, n, v)
                a.send_cmd = lambda cmd: True
                a._get_frame_after = lambda fid, to: (None, fid)
                return a

            fr = np.full((240, 320, 3), 220, dtype=np.uint8)
            a1 = _mk_fast_app("mode1")
            a1.cover_cnn = type(
                "CNN", (), {"predict": lambda self, img, mode_key="mode1", min_conf=0.85, subject_rules=None: {"bin": "REJECT", "label": "Ngoài 10–12", "conf": 0.96}}
            )()
            a1._get_frame = lambda: (fr, 1)
            a1._ocr_one = lambda f, custom_roi=None, fast_single_pass=False, budget_override=None: (
                {"text": "", "layout_title": "", "conf": 0.0, "crop": f, "box": None}
                if fast_single_pass
                else {"text": "Truyện Thúy Kiều", "layout_title": "Truyện Thúy Kiều", "conf": 0.88, "crop": f, "box": None}
            )
            a1._process_book()
            self.assertEqual(a1.last_scan["text"], "Truyện Thúy Kiều")
            self.assertEqual(a1.last_scan["bin"], "REJECT")

            a5 = _mk_fast_app("mode5")
            a5.cover_cnn = type("CNN5", (), {"predict": lambda *args, **kwargs: None})()
            a5._get_frame = lambda: (fr, 2)
            a5._ocr_one = lambda f, custom_roi=None, fast_single_pass=False, budget_override=None: (
                {"text": "8+8 hwn", "layout_title": "", "conf": 0.55, "crop": f, "box": None}
                if fast_single_pass
                else {"text": "nl toán 3", "layout_title": "", "conf": 0.42, "crop": f, "box": None}
            )
            a5._process_book()
            self.assertEqual(a5.last_scan["bin"], "PASS")
            self.assertIn("toán", a5.last_scan["text"].lower())
        finally:
            if orig_env is None:
                os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
            else:
                os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = orig_env

    def test_41_skip_angles_typos_nonbook_doc_offline_catalog_and_rapid_cascade(self):
        import queue
        import tempfile
        import threading
        import cv2
        from booksort.data import book_lookup as blookup
        from booksort.ui import desktop_app as ui_modern

        # 1. Typo 'Comowome'/'Comgnche' -> 'công nghệ', 'lap trinh' -> Mode 2 1R, 'Đơn xin phép' -> REJECT ở mode1/2/5/6
        self.assertIn("công nghệ", core.fix_ocr_typos("Comowome (10"))
        self.assertIn("công nghệ", core.fix_ocr_typos("Comgnche (10)"))
        self.assertEqual(core.fast_rule_2servo("Comowome (10", "mode1")[0], "1R")
        self.assertEqual(core.fast_rule_2servo("Comowome (10", "mode2")[0], "1R")
        self.assertIn("Công Nghệ", core.fast_rule_2servo("Comowome (10", "mode5")[1])
        self.assertEqual(
            core.fast_rule_2servo("Comowome (10", "mode5", subject_rules={"bin1_subject": "Công Nghệ", "bin2_subject": "Tin Học", "bin3_subject": "Toán"})[0],
            "1R",
        )
        self.assertEqual(core.fast_rule_2servo("Lập trình AI cho người mới bắt đầu", "mode2")[0], "1R")
        self.assertEqual(core.fix_ocr_typos("don xin piep"), "đơn xin phép")
        self.assertEqual(core.fast_rule_2servo("don xin piep", "mode2")[0], "REJECT")
        for mk_nb in ("mode1", "mode2", "mode5", "mode6"):
            r_nb = core.fast_rule_2servo("CỘNG HÒA XÃ HỘI ĐƠN XIN PHÉP", mk_nb)
            self.assertIsNotNone(r_nb, mk_nb)
            self.assertEqual(r_nb[0], "REJECT", mk_nb)

        # 2. skip_angles bỏ qua góc 0° và 180° thô đã thử & kích hoạt full_frame ở max_sec=0.85
        up_tmp = np.full((260, 260, 3), 230, dtype=np.uint8)
        cv2.putText(up_tmp, "TOAN 10 TAP 1", (20, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 3)
        cv2.putText(up_tmp, "SACH GIAO KHOA", (20, 155), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 3)
        vert_img = cv2.rotate(up_tmp, cv2.ROTATE_90_CLOCKWISE)[:180, :260].copy()

        class _SkipAngleReader:
            def __init__(self):
                self.shapes = []

            def readtext(self, img, detail=1, paragraph=False, **kw):
                h, w = img.shape[:2]
                self.shapes.append((h, w))
                if h > w:
                    return [([[10, 10], [100, 10], [100, 40], [10, 40]], "TOÁN 10", 0.90)]
                return []

        sr = _SkipAngleReader()
        res_sk = core.ocr_book_crop(sr, vert_img, mode_key="mode1", max_sec=1.2, single_pass_only=False, skip_angles=[0, 180])
        self.assertEqual(res_sk["angle_used"], 270)
        self.assertNotIn(0, res_sk["angles_tried"])
        self.assertEqual(sr.shapes[0][0] > sr.shapes[0][1], True)

        # Với ảnh ngang và skip_angles=[0, 180]: chỉ chạy enhance 0° (1 lượt) thay vì chạy lại raw 0° + enh 0° (2 lượt)
        horiz_calls = []

        class _HorizSkipReader:
            def readtext(self, img, detail=1, paragraph=False, **kw):
                horiz_calls.append(1)
                return [([[10, 10], [120, 10], [120, 40], [10, 40]], "Vật lí 12", 0.92)]

        res_hz = core.ocr_book_crop(_HorizSkipReader(), up_tmp, mode_key="mode1", max_sec=1.2, single_pass_only=False, skip_angles=[0, 180])
        self.assertEqual(len(horiz_calls), 1)
        self.assertIn("vật lí 12", res_hz["text"].lower())

        small_crop = np.full((120, 120, 3), 230, dtype=np.uint8)
        full_fr = np.full((640, 640, 3), 230, dtype=np.uint8)

        class _FullFbReader:
            def readtext(self, img, detail=1, paragraph=False, **kw):
                if max(img.shape[:2]) >= 600:
                    return [([[10, 10], [120, 10], [120, 40], [10, 40]], "Vật lí 11", 0.91)]
                return []

        res_fb = core.ocr_book_crop(_FullFbReader(), small_crop, mode_key="mode1", full_frame=full_fr, max_sec=0.85, single_pass_only=False, skip_angles=[0, 180])
        self.assertTrue(res_fb["used_full_fallback"])
        self.assertIn("vật lí 11", res_fb["text"].lower())

        # 3. lookup_offline_catalog đọc cả legacy 'offline_seed' không có 'found' và tích hợp vào _classify (0 gọi mạng)
        with tempfile.TemporaryDirectory() as td:
            cache = blookup.BookMetadataCache(os.path.join(td, "meta.json"))
            cache.put("Bí Ẩn Lượng Tử", {"title": "Khoa học Vật lí Lượng tử", "categories": ["Tự nhiên"], "source": "offline_seed"})
            off_seed = blookup.lookup_offline_catalog("Bí Ẩn Lượng Tử", cache=cache)
            self.assertTrue(off_seed["found"])
            off_pop = blookup.lookup_offline_catalog("Tôi thấy hoa vàng")
            self.assertTrue(off_pop["found"])
            self.assertEqual(off_pop["publisher"], "NXB Trẻ")

        # 4. Cascade: truyền skip_angles vào c_multi, không gắn 'SGK ' vào catch-all CoverCNN, và mở RapidOCR cho catch-all/garble
        orig_env = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"
        try:
            a = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
            a.ai_engine = "fast"
            a.active_mode = "mode1"
            a.reader = object()
            a.cover_bank = None
            a.cover_cnn = type(
                "CNN", (), {"predict": lambda self, img, mode_key="mode1", min_conf=0.85, subject_rules=None: {"bin": "REJECT", "label": "Ngoài 10–12", "conf": 0.87}}
            )()
            a.enable_phash_cache = False
            a.enable_local_llm = False
            a.auto_reject_non_book = False
            a.scan_zone = "full"
            a.scan_zone_frac = 0.52
            a.roi_mode = "auto"
            a.gemini_api_key = ""
            a.openrouter_api_key = ""
            a.gemini_model = ""
            a.gemini_timeout = 5.0
            a.google_books_api_key = ""
            a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
            a.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
            a.class_rules = dict(core.DEFAULT_CLASS_QUOTA_RULES)
            a.config = {"web_lookup": False}
            a.book_cache = None
            a.tracking_active = False
            a.tracked_roi_full = None
            a._preferred_ocr_angle = 0
            a._vision_cache = []
            a._gemini_fail_streak = 0
            a._gemini_cooldown_until = 0.0
            a.scan_seq = 0
            a.last_scan = None
            a.history = []
            a.scans_lock = threading.Lock()
            a._history_max = 100
            a._total_scans_count = 0
            a._total_cmd_ms_sum = 0
            a.models_ready = threading.Event()
            a.models_ready.set()
            a.ui_q = queue.Queue()
            a.trigger_q = queue.Queue()
            a._pending_timers = set()
            a._pending_timers_lock = threading.Lock()
            a.drive_uploader = None
            a.store = type("S", (), {"lookup": lambda self, t, mode_key="": None})()
            a.ml = type("M", (), {"predict": lambda self, t: None})()
            a.log_ai = lambda m: None
            a._append_scan_log = lambda scan, crop=None: None
            a._refine_mode3_cloud_result = lambda r, t, n, cf, v: (r, n, v)
            a.send_cmd = lambda cmd: True
            a._get_frame_after = lambda fid, to: (None, fid)

            # _classify dung lookup_offline_catalog
            a.active_mode = "mode2"
            r_cat, via_cat, _ = a._classify("Tôi thấy hoa vàng")
            self.assertEqual(r_cat, "PASS")
            self.assertIn("Fast-Rule", via_cat)
            with patch.object(blookup, "lookup_offline_catalog", return_value={"found": True, "title": "Vũ Trụ", "categories": ["Vật lí thiên văn"], "publisher": "NXB Trẻ"}):
                r_cat2, via_cat2, _ = a._classify("tựa sách bí ẩn")
                self.assertEqual(r_cat2, "1R")
                self.assertEqual(via_cat2, "Danh mục offline")

            fr = np.full((240, 320, 3), 220, dtype=np.uint8)
            a.active_mode = "mode1"
            a._get_frame = lambda: (fr, 1)
            seen_skips = []

            def _mock_ocr(f, custom_roi=None, fast_single_pass=None, budget_override=None, skip_angles=None):
                seen_skips.append(skip_angles)
                if fast_single_pass:
                    return {"text": "", "layout_title": "", "conf": 0.0, "crop": f, "box": None, "angle_used": 0, "angles_tried": [0, 180]}
                return {"text": "", "layout_title": "", "conf": 0.0, "crop": f, "box": None, "angle_used": 270, "angles_tried": [270, 90]}

            a._ocr_one = _mock_ocr
            with patch.object(core, "rapidocr_fallback_read", return_value=None) as m_rapid:
                a._process_book()
                self.assertEqual(seen_skips, [None, [0, 180]])
                m_rapid.assert_called_once()
            self.assertEqual(a.last_scan["bin"], "REJECT")
            self.assertEqual(a.last_scan["text"], "Ngoài 10–12")

            # Garble 'dujn ...' voi conf thap o mode2 -> RapidOCR cuu thanh DON XINPHEP -> REJECT
            a.active_mode = "mode2"
            a._ocr_one = lambda f, custom_roi=None, fast_single_pass=None, budget_override=None, skip_angles=None: (
                {"text": "dujn xin e fulr 4lnai crẩnighné", "layout_title": "", "conf": 0.11, "crop": f, "box": None, "angle_used": 0, "angles_tried": [0]}
                if fast_single_pass
                else {"text": "dujn xin e fulr 4lnai crẩnighné", "layout_title": "", "conf": 0.11, "crop": f, "box": None, "angle_used": 0, "angles_tried": [0]}
            )
            with patch.object(core, "rapidocr_fallback_read", return_value={"text": "DON XINPHEP", "conf": 0.85, "rule": ("REJECT", "Giấy tờ / Không phải sách → Đi lùi")}):
                a._process_book()
            self.assertEqual(a.last_scan["bin"], "REJECT")
            self.assertIn("RapidOCR+", a.last_scan["via"])

            # Khi catch-all CoverCNN da rat cao (>= 0.90) -> bo qua RapidOCR CPU de giu p95 thap
            a.active_mode = "mode1"
            a.cover_cnn = type(
                "CNN95", (), {"predict": lambda self, img, mode_key="mode1", min_conf=0.85, subject_rules=None: {"bin": "REJECT", "label": "Ngoài 10–12", "conf": 0.96}}
            )()
            a._ocr_one = _mock_ocr
            with patch.object(core, "rapidocr_fallback_read") as m_rapid_skip:
                a._process_book()
                m_rapid_skip.assert_not_called()
            self.assertEqual(a.last_scan["bin"], "REJECT")
            self.assertEqual(a.last_scan["text"], "Ngoài 10–12")
        finally:
            if orig_env is None:
                os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
            else:
                os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = orig_env

    def test_42_lazy_badge_probe_and_adaptive_fast_canvas(self):
        import cv2
        from booksort.ocr import core as core

        badge_im = np.full((300, 220, 3), (215, 165, 85), dtype=np.uint8)
        cv2.circle(badge_im, (175, 110), 22, (60, 150, 245), -1)

        class _SpyReader:
            def __init__(self, txt):
                self.txt = txt
                self.rec_calls = 0
                self.seen_canvas = []
                self.seen_batch = []

            def readtext(self, img, detail=1, paragraph=False, **kw):
                self.seen_canvas.append(kw.get("canvas_size"))
                self.seen_batch.append(kw.get("batch_size"))
                return [([[25, 85], [145, 85], [145, 130], [25, 130]], self.txt, 0.90)]

            def recognize(self, img, allowlist=None, detail=1):
                self.rec_calls += 1
                return [([[0, 0], [90, 0], [90, 60], [0, 60]], "11", 0.88)]

        # 1. Đã đọc đủ môn + lớp -> KHÔNG tốn gọi recognize() quét huy hiệu
        r_full = _SpyReader("VẬT LÍ 11")
        out_full = core.ocr_book_crop(r_full, badge_im, mode_key="mode1", max_sec=0.25, single_pass_only=True)
        self.assertEqual(r_full.rec_calls, 0)
        self.assertEqual(r_full.seen_canvas, [448])
        self.assertEqual(r_full.seen_batch, [16])
        self.assertEqual(core.fast_rule_2servo(out_full["text"], "mode1")[0], "2R")

        # 2. Đọc được môn nhưng thiếu số lớp -> vẫn gọi recognize() cứu huy hiệu lớp 11
        r_miss = _SpyReader("VẬT LÍ")
        out_miss = core.ocr_book_crop(r_miss, badge_im, mode_key="mode1", max_sec=0.48, single_pass_only=True)
        self.assertGreater(r_miss.rec_calls, 0)
        self.assertEqual(r_miss.seen_canvas, [512])
        self.assertEqual(core.fast_rule_2servo(out_miss["text"], "mode1")[0], "2R")

        # 3. Mode 3 luôn giữ canvas_size=768 để đọc chữ nhỏ (NXB, giá bìa)
        r_m3 = _SpyReader("NXB Trẻ 85.000đ")
        core.ocr_book_crop(r_m3, badge_im, mode_key="mode3", max_sec=0.48, single_pass_only=True)
        self.assertEqual(r_m3.seen_canvas, [768])

    def test_43_pre_ocr_fast_path_cover_bank_and_cnn_guards(self):
        import queue
        import threading
        from booksort.ui import desktop_app as ui_modern

        orig_env = os.environ.get("BOOKSORT_DISABLE_REAL_DB_LOG")
        os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = "1"
        try:
            def _mk_app(mode_key="mode1", ai_engine="fast"):
                a = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
                a.ai_engine = ai_engine
                a.active_mode = mode_key
                a.reader = object()
                a.cover_bank = None
                a.cover_cnn = None
                a.enable_phash_cache = False
                a.enable_local_llm = False
                a.auto_reject_non_book = False
                a.scan_zone = "full"
                a.scan_zone_frac = 0.52
                a.roi_mode = "auto"
                a.gemini_api_key = ""
                a.openrouter_api_key = ""
                a.gemini_model = ""
                a.gemini_timeout = 5.0
                a.google_books_api_key = ""
                a.custom_rules = dict(core.DEFAULT_CUSTOM_RULES)
                a.subject_rules = dict(core.DEFAULT_SUBJECT_RULES)
                a.class_rules = dict(core.DEFAULT_CLASS_QUOTA_RULES)
                a.config = {"web_lookup": False}
                a.book_cache = None
                a.tracking_active = False
                a.tracked_roi_full = None
                a._preferred_ocr_angle = 0
                a._vision_cache = []
                a._gemini_fail_streak = 0
                a._gemini_cooldown_until = 0.0
                a.scan_seq = 0
                a.last_scan = None
                a.history = []
                a.scans_lock = threading.Lock()
                a._history_max = 100
                a._total_scans_count = 0
                a._total_cmd_ms_sum = 0
                a.models_ready = threading.Event()
                a.models_ready.set()
                a.ui_q = queue.Queue()
                a.trigger_q = queue.Queue()
                a._pending_timers = set()
                a._pending_timers_lock = threading.Lock()
                a.drive_uploader = None
                a.store = type("S", (), {"lookup": lambda self, t, mode_key="": None})()
                a.ml = type("M", (), {"predict": lambda self, t: None})()
                a.log_ai = lambda m: None
                a._append_scan_log = lambda scan, crop=None: None
                a._refine_mode3_cloud_result = lambda r, t, n, cf, v: (r, n, v)
                a.send_cmd = lambda cmd: True
                a._get_frame_after = lambda fid, to: (None, fid)
                return a

            fr = np.full((240, 320, 3), 220, dtype=np.uint8)

            # 1. CoverCNN tin cậy >= 0.92 (non-catch-all) ở Mode 1 -> chốt ngay TRƯỚC EasyOCR (0 lượt _ocr_one)
            a1 = _mk_app("mode1", "fast")
            ocr_calls_1 = []
            a1._get_frame = lambda: (fr, 1)
            a1._ocr_one = lambda *args, **kwargs: (ocr_calls_1.append(1) or {"text": "", "conf": 0.0, "crop": fr, "box": None})
            a1.cover_cnn = type(
                "CNN95", (), {"predict": lambda self, img, mode_key="mode1", min_conf=0.85, subject_rules=None, pre_cropped=False: {"bin": "2R", "grade": "11", "label": "Lớp 11", "conf": 0.95}}
            )()
            a1._process_book()
            self.assertEqual(len(ocr_calls_1), 0)
            self.assertEqual(a1.last_scan["bin"], "2R")
            self.assertIn("CoverCNN", a1.last_scan["via"])

            # 2. CoverCNN dưới ngưỡng 0.92 (0.88) -> KHÔNG bỏ qua _ocr_one, và KHÔNG gọi predict lặp lại ở Tầng 1B
            a2 = _mk_app("mode1", "fast")
            ocr_calls_2 = []
            cnn_calls_2 = []
            a2._get_frame = lambda: (fr, 2)
            a2._ocr_one = lambda *args, **kwargs: (ocr_calls_2.append(1) or {"text": "", "conf": 0.0, "crop": fr, "box": None})
            def _pred_88(self, img, mode_key="mode1", min_conf=0.85, subject_rules=None, pre_cropped=False):
                cnn_calls_2.append(min_conf)
                return {"bin": "1R", "grade": "10", "label": "Lớp 10", "conf": 0.88}
            a2.cover_cnn = type("CNN88", (), {"predict": _pred_88})()
            a2._process_book()
            self.assertGreaterEqual(len(ocr_calls_2), 1)
            self.assertEqual(len(cnn_calls_2), 1)
            self.assertEqual(a2.last_scan["bin"], "1R")

            # 3. Mode 6: CoverCNN KHÔNG được tự chốt trước EasyOCR (vì Mode 6 cần cả môn học + khối lớp)
            a6 = _mk_app("mode6", "fast")
            ocr_calls_6 = []
            a6._get_frame = lambda: (fr, 3)
            a6._ocr_one = lambda *args, **kwargs: (ocr_calls_6.append(1) or {"text": "Toán 11", "conf": 0.92, "crop": fr, "box": None})
            a6.cover_cnn = type(
                "CNN96", (), {"predict": lambda self, img, mode_key="mode6", min_conf=0.85, subject_rules=None, pre_cropped=False: {"bin": "2R", "grade": "11", "label": "Lớp 11", "conf": 0.96}}
            )()
            a6._process_book()
            self.assertGreaterEqual(len(ocr_calls_6), 1)

            # 4. VisualCoverBank khớp mạnh (>= 24 inliers, conf >= 0.85) -> chốt ngay TRƯỚC EasyOCR
            av = _mk_app("mode1", "fast")
            ocr_calls_v = []
            av._get_frame = lambda: (fr, 4)
            av._ocr_one = lambda *args, **kwargs: (ocr_calls_v.append(1) or {"text": "", "conf": 0.0, "crop": fr, "box": None})
            class _FakeBank:
                def __len__(self): return 1
                def match(self, img): return {"title": "Vật Lí 11", "conf": 0.94, "inliers": 34}
            av.cover_bank = _FakeBank()
            with patch.object(core.VisualCoverBank, "extract_tight_book_crop", return_value=fr):
                av._process_book()
            self.assertEqual(len(ocr_calls_v), 0)
            self.assertEqual(av.last_scan["bin"], "2R")
            self.assertIn("Bìa cục bộ+", av.last_scan["via"])
        finally:
            if orig_env is None:
                os.environ.pop("BOOKSORT_DISABLE_REAL_DB_LOG", None)
            else:
                os.environ["BOOKSORT_DISABLE_REAL_DB_LOG"] = orig_env


if __name__ == "__main__":
    unittest.main()
