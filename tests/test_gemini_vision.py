# -*- coding: utf-8 -*-
"""
Automated tests for BookSort AI Google Gemini Vision (Cloud) & Device Discovery.
Uses mocked Gemini Vision API responses and temporary config/inventory files.
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import requests

from booksort.ocr import core as core
from booksort.hardware import camera_utils as cu
from booksort.vision import gemini_vision as gv


def _make_book_frame(width=640, height=480):
    """Create a synthetic conveyor frame with a bright book cover in the center."""
    frame = np.full((height, width, 3), 25, dtype=np.uint8)
    cv2.rectangle(frame, (150, 70), (490, 410), (235, 235, 240), -1)
    cv2.putText(frame, "TOAN 10", (200, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (20, 20, 180), 3)
    return frame


def _mock_gemini_http_response(text_payload: str, status_code: int = 200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text_payload
    resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": text_payload}],
                },
                "finishReason": "STOP",
            }
        ]
    }
    return resp


class TestGeminiVisionCore(unittest.TestCase):
    def test_launch_isolation_files(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(base, "run_app.bat"), "r", encoding="utf-8") as f:
            local_bat = f.read()
        with open(os.path.join(base, "run_dashboard.bat"), "r", encoding="utf-8") as f:
            dash_bat = f.read()

        self.assertIn("booksort_launcher.py", local_bat)
        self.assertNotIn("ui_gemini.py", local_bat)
        self.assertIn("booksort.web.cli", dash_bat)
        self.assertFalse(os.path.exists(os.path.join(base, "ui_gemini.py")))
        self.assertFalse(os.path.exists(os.path.join(base, "run_gemini.bat")))

    def test_decision_model_env_override_and_strict(self):
        with patch.dict(os.environ, {"BOOKSORT_DECISION_MODEL": "google/gemini-decision-1"}, clear=True):
            cands = gv._decision_model_candidates("typesafe/jev-1.14")
            self.assertEqual(cands[0], "google/gemini-decision-1")
            self.assertIn("typesafe/jev-1.14", cands[1:])
        with patch.dict(
            os.environ,
            {"BOOKSORT_DECISION_MODEL": "google/gemini-decision-1", "BOOKSORT_STRICT_DECISION_MODEL": "1"},
            clear=True,
        ):
            cands_strict = gv._decision_model_candidates("typesafe/jev-1.14")
            self.assertEqual(cands_strict[0], "typesafe/jev-1.14")

    def test_roi_encoding_and_mocked_classification_1r_2r_pass(self):
        frame = _make_book_frame()
        captured_requests = []

        for expected_bin, json_body in [
            ("1R", '{"sach": "Toán 10", "the_loai": "Lớp 10", "mon_hoc": "Toán", "lop": "10", "ngan": "1R", "confidence": 0.96}'),
            ("2R", '```json\n{"sach": "Ngữ Văn 11", "the_loai": "Lớp 11", "mon_hoc": "Ngữ Văn", "lop": "11", "ngan": "2r", "confidence": 0.91}\n```'),
            ("PASS", '{"sach": "Doraemon Tập 1", "the_loai": "Truyện tranh", "mon_hoc": "", "lop": "", "ngan": "PASS", "confidence": 0.88}'),
        ]:
            def fake_post(url, headers=None, json=None, timeout=None, _body=json_body):
                captured_requests.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
                return _mock_gemini_http_response(_body)

            res = gv.classify_image_with_gemini(
                frame,
                api_key="AIzaFakeKeyForTest",
                mode_key="mode1",
                model_name="gemini-2.5-flash",
                timeout=7.5,
                roi_mode="auto",
                post_fn=fake_post,
            )

            self.assertTrue(res["ok"])
            self.assertEqual(res["bin"], expected_bin)
            self.assertGreater(res["confidence"], 0.8)

        self.assertEqual(len(captured_requests), 3)
        req0 = captured_requests[0]
        self.assertIn("gemini-2.5-flash:generateContent", req0["url"])
        self.assertEqual(req0["headers"]["x-goog-api-key"], "AIzaFakeKeyForTest")
        self.assertEqual(req0["timeout"], 7.5)

        parts = req0["json"]["contents"][0]["parts"]
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/jpeg")
        decoded_jpeg = base64.b64decode(parts[1]["inline_data"]["data"])
        self.assertTrue(decoded_jpeg.startswith(b"\xff\xd8"))
        arr = np.frombuffer(decoded_jpeg, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        self.assertIsNotNone(img)
        self.assertGreater(img.shape[0], 50)
        self.assertGreater(img.shape[1], 50)

    def test_custom_rules_mode3_injected_into_prompt(self):
        frame = _make_book_frame()
        seen_prompts = []
        custom_rules = {
            "bin1_name": "NXB Giáo Dục",
            "bin1_desc": "Sách của NXB GDVN",
            "bin2_name": "NXB Kim Đồng",
            "bin2_desc": "Truyện NXB Kim Đồng",
            "bin3_name": "NXB Khác",
            "bin3_desc": "Các NXB còn lại",
            "extra_prompt": "Ưu tiên logo nhà xuất bản ở góc dưới bìa.",
        }

        def fake_post(url, headers=None, json=None, timeout=None):
            seen_prompts.append(json["contents"][0]["parts"][0]["text"])
            return _mock_gemini_http_response(
                '{"sach": "Dế Mèn Phiêu Lưu Ký", "the_loai": "NXB Kim Đồng", "ngan": "2R", "confidence": 0.93}'
            )

        res = gv.classify_image_with_gemini(
            frame,
            api_key="AIzaCustomRuleKey",
            mode_key="mode3",
            custom_rules=custom_rules,
            post_fn=fake_post,
        )

        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "2R")
        self.assertIn("NXB Giáo Dục", seen_prompts[0])
        self.assertIn("NXB Kim Đồng", seen_prompts[0])
        self.assertIn("Ưu tiên logo nhà xuất bản ở góc dưới bìa.", seen_prompts[0])

    def test_error_and_timeout_handling_returns_clean_fallback(self):
        frame = _make_book_frame()

        # 1. Missing API key
        res_nokey = gv.classify_image_with_gemini(frame, api_key="  ", default_bin="PASS")
        self.assertFalse(res_nokey["ok"])
        self.assertEqual(res_nokey["bin"], "PASS")
        self.assertIn("API Key", res_nokey["error"])

        # 2. Empty frame
        res_noframe = gv.classify_image_with_gemini(None, api_key="AIzaKey", default_bin="PASS")
        self.assertFalse(res_noframe["ok"])
        self.assertEqual(res_noframe["bin"], "PASS")

        # 3. Timeout
        def raise_timeout(*args, **kwargs):
            raise requests.exceptions.Timeout("read timed out")

        res_to = gv.classify_image_with_gemini(
            frame, api_key="AIzaKey", timeout=2.0, default_bin="PASS", post_fn=raise_timeout
        )
        self.assertFalse(res_to["ok"])
        self.assertEqual(res_to["bin"], "PASS")
        self.assertEqual(res_to["via"], "Gemini Timeout")

        # 4. Network ConnectionError
        def raise_conn(*args, **kwargs):
            raise requests.exceptions.ConnectionError("network unreachable")

        res_net = gv.classify_image_with_gemini(
            frame, api_key="AIzaKey", default_bin="PASS", post_fn=raise_conn
        )
        self.assertFalse(res_net["ok"])
        self.assertEqual(res_net["bin"], "PASS")
        self.assertEqual(res_net["via"], "Gemini Lỗi mạng")

        # 5. HTTP 401 / 429 error payload
        def http_401(*args, **kwargs):
            r = MagicMock()
            r.status_code = 401
            r.text = "Unauthorized"
            r.json.return_value = {"error": {"message": "API key not valid."}}
            return r

        res_http = gv.classify_image_with_gemini(
            frame, api_key="AIzaBad", default_bin="PASS", post_fn=http_401
        )
        self.assertFalse(res_http["ok"])
        self.assertEqual(res_http["bin"], "PASS")
        self.assertIn("API key not valid", res_http["error"])

        # 6. Invalid / unparseable model output
        def bad_json(*args, **kwargs):
            return _mock_gemini_http_response("Xin lỗi tôi không biết")

        res_bad = gv.classify_image_with_gemini(
            frame, api_key="AIzaKey", default_bin="PASS", post_fn=bad_json
        )
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["bin"], "PASS")

        # 7. Safety blocked / empty candidates
        def blocked_resp(*args, **kwargs):
            r = MagicMock()
            r.status_code = 200
            r.text = "{}"
            r.json.return_value = {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}
            return r

        res_blocked = gv.classify_image_with_gemini(
            frame, api_key="AIzaKey", default_bin="PASS", post_fn=blocked_resp
        )
        self.assertFalse(res_blocked["ok"])
        self.assertEqual(res_blocked["bin"], "PASS")
        self.assertIn("SAFETY", res_blocked["error"])

        # 8. Malformed payloads
        for bad_payload in (
            {"candidates": [{"content": "unexpected_str"}]},
            {"candidates": [], "promptFeedback": "unexpected_str"},
            {"candidates": 123},
            {"candidates": [{"content": {"parts": "unexpected_str"}}]},
            {"error": "quota exceeded"},
            [1, 2, 3],
        ):
            def malformed_resp(_p=bad_payload, *args, **kwargs):
                r = MagicMock()
                r.status_code = 200
                r.text = "{}"
                r.json.return_value = _p
                return r

            res_mal = gv.classify_image_with_gemini(
                frame, api_key="AIzaKey", default_bin="PASS", post_fn=malformed_resp
            )
            self.assertFalse(res_mal["ok"])
            self.assertEqual(res_mal["bin"], "PASS")

        # 9. status_code=None & non-dict custom_rules
        def none_status_resp(*args, **kwargs):
            r = MagicMock()
            r.status_code = None
            r.text = "gateway error"
            r.json.side_effect = ValueError("not json")
            return r

        res_none_status = gv.classify_image_with_gemini(
            frame,
            api_key="AIzaKey",
            mode_key="mode3",
            custom_rules="not_a_dict",
            default_bin="PASS",
            post_fn=none_status_resp,
        )
        self.assertFalse(res_none_status["ok"])
        self.assertEqual(res_none_status["bin"], "PASS")
        self.assertEqual(res_none_status["via"], "Gemini HTTP 500")

    def test_large_frame_resize_and_mode2_mapping(self):
        large_frame = _make_book_frame(width=1920, height=1440)
        jpeg_bytes, _, _ = gv.extract_and_encode_roi(large_frame, roi_mode="full", max_dim=768)
        self.assertIsNotNone(jpeg_bytes)
        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        self.assertLessEqual(max(decoded.shape[:2]), 768)

        prompts = []

        def fake_post(url, headers=None, json=None, timeout=None):
            prompts.append(json["contents"][0]["parts"][0]["text"])
            return _mock_gemini_http_response(
                'Kết quả phân loại: {"sach": "Vật Lí 12", "the_loai": "Tự Nhiên", "ngan": "1R", "confidence": 0.92}'
            )

        res = gv.classify_image_with_gemini(
            large_frame, api_key="AIzaMode2", mode_key="mode2", roi_mode="center", post_fn=fake_post
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "1R")
        self.assertIn("Tự nhiên", prompts[0])

    def test_parse_gemini_response_edge_cases(self):
        self.assertIsNone(gv.parse_gemini_response("")["bin"])
        self.assertIsNone(gv.parse_gemini_response("[1, 2, 3]")["bin"])
        self.assertIsNone(gv.parse_gemini_response('{"sach": "Pass the IELTS Exam", "ngan": ""}')["bin"])
        self.assertIsNone(gv.parse_gemini_response('{"sach": "Toán 10", "ngan": "UNKNOWN"}')["bin"])
        self.assertIsNone(gv.parse_gemini_response("Không phân biệt được 1R hay 2R vì ảnh mờ")["bin"])
        self.assertEqual(gv.parse_gemini_response('{"sach": "Toán 10", "ngan": "Ngăn 1 (1R)"}')["bin"], "1R")
        self.assertEqual(
            gv.parse_gemini_response('Suy nghĩ {lỗi} -> {"sach": "Văn 11", "ngan": "2R", "confidence": 0.9}')["bin"],
            "2R",
        )
        p = gv.parse_gemini_response('{"ngan": "2R", "confidence": 1.8}')
        self.assertEqual(p["bin"], "2R")
        self.assertEqual(p["confidence"], 1.0)
        arr_pass_title = gv.parse_gemini_response('[{"sach": "Pass the IELTS", "ngan": ""}]')
        self.assertIsNone(arr_pass_title["bin"])
        self.assertEqual(arr_pass_title["title"], "Pass the IELTS")
        arr_valid = gv.parse_gemini_response('[{"sach": "Toán 10", "ngan": "1R", "confidence": 0.92}]')
        self.assertEqual(arr_valid["bin"], "1R")
        self.assertEqual(arr_valid["title"], "Toán 10")
        self.assertEqual(arr_valid["confidence"], 0.92)
        nan_conf = gv.parse_gemini_response('{"sach": null, "the_loai": null, "mon_hoc": null, "lop": null, "ngan": "1R", "confidence": "NaN"}')
        self.assertEqual(nan_conf["bin"], "1R")
        self.assertEqual(nan_conf["title"], "")
        self.assertEqual(nan_conf["category"], "")
        self.assertEqual(nan_conf["confidence"], 0.9)

    def test_thinking_parts_filtered_and_oob_custom_roi_fallback(self):
        frame = _make_book_frame()

        def fake_post(url, headers=None, json=None, timeout=None):
            r = MagicMock()
            r.status_code = 200
            r.text = "{}"
            r.json.return_value = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Có thể là 2R hoặc PASS nhưng nhìn kỹ thấy Lớp 10"},
                                {"text": '{"sach": "Toán 10", "the_loai": "Lớp 10", "ngan": "1R", "confidence": 0.95}'},
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ]
            }
            return r

        neg_jpeg, neg_crop, neg_box = gv.extract_and_encode_roi(
            frame, roi_mode="auto", custom_roi=(-500, -500, 100, 100)
        )
        self.assertIsNotNone(neg_jpeg)
        self.assertIsNotNone(neg_crop)
        self.assertNotEqual(neg_box, (-500, -500, 100, 100))

        res = gv.classify_image_with_gemini(
            frame,
            api_key="AIzaThinkingTest",
            mode_key="mode1",
            custom_roi=(5000, 5000, 200, 200),
            post_fn=fake_post,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "1R")
        self.assertEqual(res["title"], "Toán 10")

    def test_grayscale_frame_thought_only_rejection_and_model_prefix(self):
        gray = np.full((240, 320), 180, dtype=np.uint8)
        seen_urls = []

        def thought_only_post(url, headers=None, json=None, timeout=None):
            seen_urls.append(url)
            r = MagicMock()
            r.status_code = 200
            r.text = "{}"
            r.json.return_value = {
                "candidates": [
                    {
                        "content": {"parts": [{"thought": True, "text": "Only thinking 1R"}]},
                        "finishReason": "MAX_TOKENS",
                    }
                ]
            }
            return r

        res = gv.classify_image_with_gemini(
            gray,
            api_key="AIzaGrayTest",
            model_name="models/gemini-2.5-flash",
            default_bin="PASS",
            post_fn=thought_only_post,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["bin"], "PASS")
        self.assertIn("models/gemini-2.5-flash:generateContent", seen_urls[0])
        self.assertNotIn("models/models/", seen_urls[0])

    def test_local_core_pipeline_no_regression_and_no_easyocr_import(self):
        # CNN tests may have imported torch already. Measure the actual cold import.
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src_dir = os.path.join(root, "src")
        env = dict(os.environ)
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        check = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; from booksort.ocr import core; from booksort.vision import gemini_vision; "
             "core.fast_rule('Toan 10', 'mode1'); "
             "sys.exit(int(any(m in sys.modules for m in ('easyocr', 'torch'))))"],
            cwd=root,
            env=env,
            capture_output=True, timeout=30,
        )
        self.assertEqual(check.returncode, 0, check.stderr or b"Heavy model imported on startup")
        self.assertEqual(core.fast_rule("Sách giáo khoa Toán 10", "mode1")[0], "1R")
        self.assertEqual(core.fast_rule("Ngữ văn 11", "mode1")[0], "2R")
        self.assertEqual(core.fast_rule("Vật lí 12", "mode1")[0], "PASS")
        self.assertEqual(core.detect_subject_and_grade("Hóa học 11"), ("Hóa Học", "11"))


class TestGeminiConfigAndDeviceDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "port": "COM4",
                    "cam_idx": 1,
                    "active_mode": "mode1",
                    "ai_engine": "hybrid",
                    "custom_rules": dict(core.DEFAULT_CUSTOM_RULES),
                },
                f,
            )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_config_roundtrip_deprecated_upgrade_and_timeout_clamp(self):
        gv.save_app_config(
            self.cfg_path,
            {"gemini_api_key": "AIzaSyPersistTest999", "gemini_model": "gemini-2.5-flash", "gemini_timeout": 15.0},
        )
        reloaded = gv.load_app_config(self.cfg_path)
        self.assertEqual(reloaded["gemini_api_key"], "AIzaSyPersistTest999")
        self.assertEqual(reloaded["gemini_model"], gv.DEFAULT_GEMINI_MODEL)
        self.assertEqual(reloaded["gemini_timeout"], 15.0)
        self.assertEqual(reloaded["port"], "COM4")
        self.assertEqual(reloaded["ai_engine"], "hybrid")

        seen_timeouts = []

        def fake_post(url, headers=None, json=None, timeout=None):
            seen_timeouts.append(timeout)
            return _mock_gemini_http_response('{"sach":"Toán 10","ngan":"1R","confidence":0.9}')

        frame = _make_book_frame()
        gv.classify_image_with_gemini(frame, api_key="AIzaClamp", timeout=-5, post_fn=fake_post)
        gv.classify_image_with_gemini(frame, api_key="AIzaClamp", timeout=float("nan"), post_fn=fake_post)
        self.assertEqual(seen_timeouts, [1.0, gv.DEFAULT_GEMINI_TIMEOUT])

    def test_auto_check_available_models_and_camera_detection(self):
        def _mk_resp(status, data):
            r = MagicMock()
            r.status_code = status
            r.json.return_value = data
            return r

        def fake_get(url, headers=None, params=None, timeout=None):
            return _mk_resp(
                200,
                {
                    "models": [
                        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-flash-lite-latest", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.1-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.1-flash-image", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                    ]
                },
            )

        def fake_post(url, headers=None, json=None, timeout=None):
            if "gemini-2.5-flash:" in url:
                return _mk_resp(404, {"error": {"message": "no longer available"}})
            if "gemini-3.1-flash-lite:" in url:
                time.sleep(0.03)
                return _mk_resp(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
            return _mk_resp(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})

        res = gv.check_available_gemini_models(
            "AIzaFakeKey", timeout=5.0, max_workers=3, get_fn=fake_get, post_fn=fake_post
        )
        self.assertTrue(res["ok"])
        self.assertEqual(set(res["available"]), {"gemini-flash-lite-latest", "gemini-3.1-flash-lite"})
        self.assertEqual(res["fastest"], "gemini-flash-lite-latest")
        self.assertEqual([u["model"] for u in res["unavailable"]], ["gemini-2.5-flash"])

        self.assertEqual(cu.parse_camera_index("5: Camo"), 5)
        self.assertEqual(cu.parse_camera_index("0: HD Webcam"), 0)
        self.assertEqual(cu.parse_camera_index("²", default=0), 0)

        def fake_list():
            return [(0, "HD Webcam"), (5, "Camo"), (6, "OBS Virtual Camera")]

        opened_indices = []

        def fake_cap(idx):
            opened_indices.append(idx)
            cap = MagicMock()
            if idx == 6:
                cap.isOpened.return_value = True
                cap.read.return_value = (False, None)
            else:
                cap.isOpened.return_value = True
                cap.read.return_value = (True, np.zeros((480, 640, 3), dtype=np.uint8))
            return cap

        cams = cu.detect_available_cameras(active_idx=5, list_devices_fn=fake_list, video_capture_fn=fake_cap)
        self.assertEqual([c["index"] for c in cams], [0, 5])
        self.assertEqual([c["label"] for c in cams], ["0: HD Webcam", "5: Camo"])
        self.assertNotIn(5, opened_indices)

    def test_generic_label_guard_and_cloud_title_formatting(self):
        for lbl in ("", "sách", "Sách giáo khoa", "không xác định", "textbook"):
            self.assertTrue(gv.is_generic_book_label(lbl), msg=f"Expected generic: {lbl!r}")
        for lbl in ("Toán 11", "Vật Lí 10", "Doraemon"):
            self.assertFalse(gv.is_generic_book_label(lbl), msg=f"Expected specific: {lbl!r}")

        self.assertEqual(
            gv.format_cloud_display_title({"title": "Toán", "subject": "Toán", "grade": "11", "bin": "2R"}),
            "Toán 11",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "Lịch Sử", "subject": "Lịch Sử", "grade": "Lớp 11", "bin": "2R"}),
            "Lịch Sử 11",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "sách", "subject": "Ngữ Văn", "grade": "10", "bin": "1R"}),
            "Ngữ Văn 10",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "sách", "subject": "", "grade": "10", "bin": "1R"}),
            "Sách Lớp 10",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "Vật Lí 10", "subject": "Vật Lí", "grade": "10", "bin": "1R"}),
            "Vật Lí 10",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "blue object", "bin": "REJECT"}),
            "blue object",
        )

        prompt = gv.build_gemini_vision_prompt("mode1")
        self.assertIn("KHÔNG ghi chung chung", prompt)
        self.assertIn("số lớp", prompt)

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ui_path = os.path.join(root_dir, "src", "booksort", "ui", "desktop_app.py")
        cls_path = os.path.join(root_dir, "src", "booksort", "vision", "classification_mixin.py")
        with open(ui_path, "r", encoding="utf-8") as f:
            ui_src = f.read()
        with open(cls_path, "r", encoding="utf-8") as f:
            cls_src = f.read()
        combined_src = ui_src + "\n" + cls_src
        self.assertIn('roi_mode="full",', combined_src)
        self.assertIn("custom_roi=None,", combined_src)
        self.assertNotIn('roi_mode="full" if self.active_mode == "mode3" else self.roi_mode', combined_src)

    def test_mode3_prompt_ui_extra_prompt_and_cloud_refinement(self):
        import types
        from booksort.data import book_lookup as blookup
        from booksort.ui import desktop_app as uim

        m3_prompt = gv.build_gemini_vision_prompt("mode3", dict(core.DEFAULT_CUSTOM_RULES))
        self.assertIn("Nhà xuất bản", m3_prompt)
        self.assertIn("giá bìa", m3_prompt)
        self.assertIn("the_loai", m3_prompt)
        self.assertIn("KHÔNG ghi chung chung", m3_prompt)
        self.assertNotIn("số lớp", m3_prompt)
        self.assertNotIn("ghi tên môn vào", m3_prompt)

        self.assertEqual(
            gv.format_cloud_display_title({"title": "sách", "category": "NXB Kim Đồng", "bin": "2R"}),
            "NXB Kim Đồng",
        )
        self.assertEqual(
            gv.format_cloud_display_title({"title": "sách", "category": "", "bin": "2R"}, fallback="Dế Mèn Phiêu Lưu Ký"),
            "Dế Mèn Phiêu Lưu Ký",
        )

        seen_ppdvn_timeouts = []

        def fake_gb(*args, **kwargs):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"items": []}
            return r

        def fake_ppdvn(*args, **kwargs):
            seen_ppdvn_timeouts.append(kwargs.get("timeout"))
            r = MagicMock()
            r.status_code = 200
            r.text = ""
            return r

        blookup.lookup_book_metadata("Doraemon Tập 1", timeout=2.2, gb_get_fn=fake_gb, ppdvn_get_fn=fake_ppdvn)
        blookup.lookup_book_metadata("Doraemon Tập 1", timeout=6.0, gb_get_fn=fake_gb, ppdvn_get_fn=fake_ppdvn)
        self.assertEqual(seen_ppdvn_timeouts, [2.2, 7.0])

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ui_path = os.path.join(root_dir, "src", "booksort", "ui", "desktop_app.py")
        cls_path = os.path.join(root_dir, "src", "booksort", "vision", "classification_mixin.py")
        with open(ui_path, "r", encoding="utf-8") as f:
            ui_src = f.read()
        with open(cls_path, "r", encoding="utf-8") as f:
            cls_src = f.read()
        self.assertIn('("extra_prompt",', ui_src)
        self.assertGreaterEqual((ui_src + "\n" + cls_src).count("self._refine_mode3_cloud_result("), 2)

        logs = []
        cache = blookup.BookMetadataCache(path=os.path.join(self.tmpdir.name, "m3_cache.json"))
        cache.put(
            "Dế Mèn Phiêu Lưu Ký",
            {
                "found": True,
                "title": "Dế Mèn Phiêu Lưu Ký",
                "publisher": "NXB Kim Đồng",
                "partner": "",
                "authors": ["Tô Hoài"],
                "categories": ["Thiếu nhi"],
                "description": "",
                "ppdvn_verified": True,
            },
        )
        fake_app = types.SimpleNamespace(
            active_mode="mode3",
            default_bin="PASS",
            custom_rules={
                "bin1_name": "NXB Giáo Dục",
                "bin1_desc": "NXB Giáo Dục Việt Nam",
                "bin2_name": "NXB Kim Đồng",
                "bin2_desc": "Truyện tranh, NXB Kim Đồng",
                "bin3_name": "NXB Khác",
                "bin3_desc": "Các NXB khác",
                "extra_prompt": "",
            },
            config={"web_lookup": True},
            google_books_api_key="",
            book_cache=cache,
            log_ai=logs.append,
        )

        # 1. Cached Google Books/PPDVN rescue when Cloud returns PASS
        r1, n1, v1 = uim.ModernBookSortApp._refine_mode3_cloud_result(
            fake_app, "PASS", "Dế Mèn Phiêu Lưu Ký", "", 0.85, "OpenRouter"
        )
        self.assertEqual(r1, "2R")
        self.assertIn("NXB Kim Đồng", n1)
        self.assertIn("Tra cứu", v1)

        # 2. Cached lookup match (0 ms) when Cloud returns PASS (no fabricated VN_TEXTBOOK_CATALOG)
        cache.put("Toán 11", {
            "found": True,
            "title": "Toán 11",
            "publisher": "NXB Giáo Dục Việt Nam",
            "categories": ["Sách giáo khoa"],
            "ppdvn_verified": True,
        })
        r2, n2, v2 = uim.ModernBookSortApp._refine_mode3_cloud_result(
            fake_app, "PASS", "Toán 11", "", 0.80, "OpenRouter"
        )
        self.assertEqual(r2, "1R")
        self.assertIn("NXB Giáo Dục", n2)
        self.assertIn("Tra cứu", v2)

        # 3. Price rule check (0 ms)
        fake_app.custom_rules = {
            "bin1_name": "Sách rẻ",
            "bin1_desc": "Giá < 50.000đ",
            "bin2_name": "Sách cao",
            "bin2_desc": "Giá >= 50.000đ",
            "bin3_name": "Khác",
            "bin3_desc": "",
            "extra_prompt": "",
        }
        r3, n3, v3 = uim.ModernBookSortApp._refine_mode3_cloud_result(
            fake_app, "PASS", "Sách Mẫu", "Giá bìa 35.000đ", 0.90, "OpenRouter"
        )
        self.assertEqual(r3, "1R")
        self.assertIn("35,000đ", n3)
        self.assertIn("Luật giá", v3)

    def test_openrouter_gemma4_accuracy_first_provider_routing_and_404_retry(self):
        frame = _make_book_frame()
        payloads = []

        def _mk_or_resp(code, data):
            r = MagicMock()
            r.status_code = code
            r.json.return_value = data
            r.text = json.dumps(data, ensure_ascii=False)
            return r

        def fake_post_gemma4(url, headers=None, json=None, timeout=None):
            payloads.append(json)
            if len(payloads) == 1:
                return _mk_or_resp(404, {"error": {"message": "No endpoints found matching quantization"}})
            return _mk_or_resp(200, {
                "choices": [{"message": {"content": '{"la_sach":true,"sach":"Toán 10","ngan":"1R","confidence":0.95}'}}]
            })

        res = gv.classify_image_with_openrouter(
            frame,
            api_key="sk-or-v1-test",
            mode_key="mode1",
            model_name="google/gemma-4-26b-a4b-it",
            timeout=8.0,
            roi_mode="full",
            post_fn=fake_post_gemma4,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "1R")
        self.assertEqual(len(payloads), 2)
        p0 = payloads[0]
        self.assertEqual(p0["max_tokens"], 256)
        self.assertEqual(p0["provider"]["quantizations"], ["bf16", "fp8"])
        self.assertEqual(p0["provider"]["sort"], "latency")
        self.assertTrue(p0["provider"]["require_parameters"])
        self.assertNotIn("provider", payloads[1])
        self.assertEqual(payloads[1]["response_format"], {"type": "json_object"})

        # Gemini Flash Lite should NOT attach Gemma-specific quantizations
        gem_payloads = []

        def fake_post_gemini_or(url, headers=None, json=None, timeout=None):
            gem_payloads.append(json)
            return _mk_or_resp(200, {
                "choices": [{"message": {"content": '{"la_sach":true,"sach":"Văn 11","ngan":"2R","confidence":0.94}'}}]
            })

        res2 = gv.classify_image_with_openrouter(
            frame,
            api_key="sk-or-v1-test",
            mode_key="mode1",
            model_name="google/gemini-2.5-flash-lite",
            timeout=8.0,
            roi_mode="full",
            post_fn=fake_post_gemini_or,
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(gem_payloads[0]["provider"]["sort"], "latency")
        self.assertNotIn("quantizations", gem_payloads[0]["provider"])
        self.assertNotIn("detail", gem_payloads[0]["messages"][0]["content"][1]["image_url"])

    def test_openrouter_qwen4_uses_high_detail_896_and_bf16_fp8(self):
        large_frame = _make_book_frame(width=1200, height=900)
        qwen_payloads = []

        def _mk_ok_resp(data):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = data
            r.text = json.dumps(data, ensure_ascii=False)
            return r

        def fake_post_qwen4(url, headers=None, json=None, timeout=None):
            qwen_payloads.append(json)
            return _mk_ok_resp({
                "choices": [{"message": {"content": '{"la_sach":true,"sach":"Toán 12","ngan":"PASS","confidence":0.97}'}}]
            })

        res = gv.classify_image_with_openrouter(
            large_frame,
            api_key="sk-or-v1-test",
            mode_key="mode1",
            model_name="qwen/qwen4-35b-a3b",
            timeout=8.0,
            roi_mode="full",
            post_fn=fake_post_qwen4,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["bin"], "PASS")
        self.assertIn("qwen/qwen4-35b-a3b", gv.OPENROUTER_MODELS)
        self.assertIn("qwen/qwen4-35b-a3b", gv.OPENROUTER_FALLBACK_POOL)

        p0 = qwen_payloads[0]
        self.assertEqual(p0["max_tokens"], 128)
        self.assertEqual(p0["provider"]["quantizations"], ["fp8"])
        self.assertEqual(p0["provider"]["order"], ["primeintellect/fp8", "primeintellect/flex", "akashml/fp8"])
        self.assertEqual(len(p0["messages"]), 2)
        self.assertEqual(p0["messages"][0]["role"], "system")
        self.assertIn("chỉ xét cuốn ở phía dưới", p0["messages"][0]["content"])
        self.assertIn("Địa Lí", p0["messages"][0]["content"])
        self.assertEqual(p0["messages"][1]["role"], "user")
        img_url = p0["messages"][1]["content"][1]["image_url"]
        self.assertEqual(img_url.get("detail"), "high")
        b64_part = img_url["url"].split(",", 1)[1]
        decoded = cv2.imdecode(np.frombuffer(base64.b64decode(b64_part), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(decoded)
        self.assertEqual(max(decoded.shape[:2]), 896)

    def test_extract_and_encode_roi_upscales_small_crop_and_sharpens(self):
        small_frame = _make_book_frame(width=300, height=240)
        jpeg_bytes, _, _ = gv.extract_and_encode_roi(
            small_frame,
            roi_mode="full",
            max_dim=896,
            min_dim=512,
            sharpen=True,
            jpeg_quality=88,
        )
        self.assertIsNotNone(jpeg_bytes)
        decoded = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(decoded)
        self.assertEqual(max(decoded.shape[:2]), 512)

    def test_openrouter_decision_modes_and_fallback(self):
        frame = _make_book_frame(width=640, height=480)

        class _MockResp:
            def __init__(self, status_code, payload, text=""):
                self.status_code = status_code
                self._payload = payload
                self.text = text
            def json(self):
                return self._payload

        # 1. Mode 1 -> Grade 10 => 1R
        def _post_m1(url, headers=None, json=None, timeout=10.0):
            self.assertIn("/api/v1/decisions", url)
            # Cấu hình Decision-1 cũ được ưu tiên chạy Jev 1.14 (đè tem), Decision-1 làm fallback
            self.assertEqual(json["model"], gv.DEFAULT_DECISION_OPENROUTER_MODEL)
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.02},
                    "is_book": {"noul": 0.96},
                    "grade": {"choice": "10", "confidence": 0.98},
                    "subject": {"choice": "Tin Học", "confidence": 0.95},
                }
            })

        r1 = gv.classify_image_with_openrouter(frame, api_key="sk-or-test", mode_key="mode1", model_name="google/gemini-decision-1", post_fn=_post_m1)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["bin"], "1R")
        self.assertEqual(r1["grade"], "10")
        self.assertEqual(r1["subject"], "Tin Học")

        # Jev 1.14 cũng đi qua Decisions API nhưng giữ đúng model id
        jev_models = []
        def _post_jev(url, headers=None, json=None, timeout=10.0):
            jev_models.append((url, json.get("model")))
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.02},
                    "is_book": {"noul": 0.96},
                    "grade": {"choice": "10", "confidence": 0.95},
                    "subject": {"choice": "Toán", "confidence": 0.95},
                }
            })
        rjev = gv.classify_image_with_openrouter(frame, api_key="sk-or-test", mode_key="mode1", model_name="typesafe/jev-1.14", post_fn=_post_jev)
        self.assertTrue(rjev["ok"])
        self.assertEqual(rjev["bin"], "1R")
        self.assertEqual(jev_models[0][0], gv.OPENROUTER_DECISIONS_URL)
        self.assertEqual(jev_models[0][1], "typesafe/jev-1.14")

        # 2. Mode 3 -> luôn chuyển sang Gemma 4 (chat completions), không dùng Decision-1
        m3_calls = []
        def _post_m3(url, headers=None, json=None, timeout=10.0):
            m3_calls.append((url, json.get("model")))
            self.assertIn("/chat/completions", url)
            self.assertEqual(json.get("model"), gv.DEFAULT_MODE3_OPENROUTER_MODEL)
            return _MockResp(200, {
                "choices": [{"message": {"content": '{"bin":"2R","title":"Vật Lí 11","subject":"Vật Lí","grade":"11","confidence":0.91}'}}]
            })

        r3 = gv.classify_image_with_openrouter(frame, api_key="sk-or-test", mode_key="mode3", model_name="google/gemini-decision-1", post_fn=_post_m3)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["bin"], "2R")
        self.assertEqual(len(m3_calls), 1)

        # 3. Decision HTTP 429 ngắn mạch (không âm thầm gọi Qwen 4 fallback trả phí)
        calls = []

        def _post_fb(url, headers=None, json=None, timeout=10.0):
            calls.append((url, json.get("model")))
            if "/api/v1/decisions" in url:
                return _MockResp(429, {}, "rate limit")
            return _MockResp(200, {
                "choices": [{"message": {"content": '{"bin":"PASS","title":"Toán 12","subject":"Toán","grade":"12","confidence":0.95}'}}]
            })

        rfb = gv.classify_image_with_openrouter(frame, api_key="sk-or-test", mode_key="mode1", model_name="google/gemini-decision-1", post_fn=_post_fb)
        self.assertFalse(rfb["ok"])
        self.assertEqual(calls[0][1], "typesafe/jev-1.14")
        self.assertEqual(calls[1][1], "google/gemini-decision-1")
        self.assertEqual(len(calls), 2)

        # Chế độ strict giữ đúng model legacy Decision-1 (phục vụ tái lập báo cáo đã nộp)
        gv.reset_model_cooldowns()
        strict_calls = []
        def _post_strict(url, headers=None, json=None, timeout=10.0):
            strict_calls.append(json.get("model"))
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.01}, "is_book": {"noul": 0.97},
                    "grade": {"choice": "10", "confidence": 0.95},
                    "subject": {"choice": "Toán", "confidence": 0.94},
                }
            })
        with patch.dict(os.environ, {"BOOKSORT_STRICT_DECISION_MODEL": "1"}):
            rst = gv.classify_image_with_openrouter(frame, api_key="sk-or-test", mode_key="mode1", model_name="google/gemini-decision-1", post_fn=_post_strict)
        self.assertTrue(rst["ok"])
        self.assertEqual(strict_calls[0], "google/gemini-decision-1")

        # 4. Giữ nguyên thông tin Chuyên đề / SBT / Tập / Bộ sách từ Decision-1
        def _post_cd(url, headers=None, json=None, timeout=10.0):
            qs = json.get("questions") or {}
            self.assertIn("book_type", qs)
            self.assertIn("volume", qs)
            self.assertIn("series", qs)
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.01},
                    "is_book": {"noul": 0.96},
                    "grade": {"choice": "10", "confidence": 0.93},
                    "subject": {"choice": "Tin Học", "confidence": 0.94},
                    "book_type": {"choice": "chuyen_de", "confidence": 0.88},
                    "volume": {"choice": "tap1", "confidence": 0.82},
                    "series": {"choice": "kntt", "confidence": 0.85},
                }
            })

        rcd = gv.classify_image_with_openrouter_decision(frame, api_key="sk-or-test", mode_key="mode1", post_fn=_post_cd)
        self.assertTrue(rcd["ok"])
        self.assertEqual(rcd["bin"], "1R")
        self.assertEqual(rcd["title"], "Chuyên đề học tập Tin Học 10 - Tập 1 (Kết nối tri thức)")
        self.assertEqual(rcd["book_type"], "chuyen_de")

        # 5. Đủ metadata tra mạng (track, publisher_group, language, lookup_query, search_meta) & guard track theo môn
        def _post_full(url, headers=None, json=None, timeout=10.0):
            qs = json.get("questions") or {}
            self.assertIn("track", qs)
            self.assertIn("publisher_group", qs)
            self.assertIn("language", qs)
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.01},
                    "is_book": {"noul": 0.97},
                    "grade": {"choice": "10", "confidence": 0.95},
                    "subject": {"choice": "Tin Học", "confidence": 0.96},
                    "book_type": {"choice": "chuyen_de", "confidence": 0.91},
                    "volume": {"choice": "none", "confidence": 0.80},
                    "series": {"choice": "kntt", "confidence": 0.90},
                    "track": {"choice": "tin_ung_dung", "confidence": 0.89},
                    "publisher_group": {"choice": "nxbgd", "confidence": 0.92},
                    "language": {"choice": "vi", "confidence": 0.98},
                }
            })

        rfull = gv.classify_image_with_openrouter_decision(frame, api_key="sk-or-test", mode_key="mode1", post_fn=_post_full)
        self.assertEqual(rfull["title"], "Chuyên đề học tập Tin Học 10 - Định hướng Tin học ứng dụng (Kết nối tri thức)")
        self.assertEqual(rfull["publisher"], "NXB Giáo dục Việt Nam")
        self.assertIn("Định hướng Tin học ứng dụng", rfull["lookup_query"])
        self.assertIn("NXB Giáo dục Việt Nam", rfull["lookup_query"])
        self.assertEqual(rfull["search_meta"]["track"], "tin_ung_dung")
        self.assertFalse(rfull["search_meta"]["needs_title_ocr"])

        # Guard: Toán không được gắn track Tin học; Truyện bật needs_title_ocr=True
        def _post_guard(url, headers=None, json=None, timeout=10.0):
            return _MockResp(200, {
                "answers": {
                    "is_empty": {"noul": 0.01},
                    "is_book": {"noul": 0.95},
                    "grade": {"choice": "other", "confidence": 0.90},
                    "subject": {"choice": "Khác & Truyện", "confidence": 0.91},
                    "track": {"choice": "tin_ung_dung", "confidence": 0.88},
                    "publisher_group": {"choice": "nxb_tre_kd", "confidence": 0.85},
                    "language": {"choice": "vi", "confidence": 0.95},
                }
            })

        rguard = gv.classify_image_with_openrouter_decision(frame, api_key="sk-or-test", mode_key="mode1", post_fn=_post_guard)
        self.assertEqual(rguard["track"], "none")
        self.assertEqual(rguard["publisher"], "NXB Kim Đồng")
        self.assertTrue(rguard["search_meta"]["needs_title_ocr"])

    def test_stop_and_go_capture_sequence(self):
        import queue
        import threading
        import time
        from booksort.ui import desktop_app as ui_modern

        sent_cmds = []
        dummy_frame = _make_book_frame(width=320, height=240)

        class _StubApp:
            _last_trigger_ts = 0.0
            capture_delay_ms = 0
            stop_to_capture = True
            stop_settle_ms = 50
            conveyor_running = True
            _micro_stop_active = False
            _micro_stop_lock = threading.Lock()
            _pending_timers_lock = threading.Lock()
            _pending_timers = set()
            _closing = False
            _reject_block_until = 0.0
            latest_frame_ts = 0.0
            trigger_q = queue.Queue()

            def send_cmd(self, cmd):
                sent_cmds.append(cmd.split(":")[0])
                if cmd.startswith("CONV_PAUSE:"):
                    ui_modern.ModernBookSortApp._on_esp_line(self, "PAUSED:" + cmd.split(":")[1])

            def _get_frame(self):
                self.latest_frame_ts = time.monotonic()
                return dummy_frame, 1

        app = _StubApp()
        ui_modern.ModernBookSortApp._enqueue_trigger(app, t_trig=time.monotonic(), from_esp=True)
        item = app.trigger_q.get(timeout=2.0)
        self.assertIsNotNone(item[1])
        self.assertEqual(sent_cmds, ["CONV_PAUSE", "CONV_ON"])
        self.assertFalse(app._micro_stop_active)

        # Kiểm tra firmware có CONV_PAUSE, build_app có rapidocr_onnxruntime/pygrabber, run_dashboard an toàn localhost
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root_dir, "esp32_firmware", "esp32_firmware.ino"), "r", encoding="utf-8") as f_ino:
            self.assertIn('cmd == "CONV_PAUSE"', f_ino.read())
        with open(os.path.join(root_dir, "build_app.py"), "r", encoding="utf-8") as f_bld:
            bld_src = f_bld.read()
            self.assertIn("rapidocr_onnxruntime", bld_src)
            self.assertIn("pygrabber", bld_src)
        with open(os.path.join(root_dir, "run_dashboard.bat"), "r", encoding="utf-8") as f_bat:
            bat_src = f_bat.read()
            self.assertIn('cd /d "%~dp0"', bat_src)
            self.assertIn("127.0.0.1", bat_src)

        # Khi tắt stop_to_capture -> không gửi CONV_OFF/CONV_ON
        sent_cmds.clear()
        app.stop_to_capture = False
        app._last_trigger_ts = 0.0
        ui_modern.ModernBookSortApp._enqueue_trigger(app, t_trig=time.monotonic(), from_esp=True)
        item2 = app.trigger_q.get(timeout=2.0)
        self.assertIsNotNone(item2[1])
        self.assertEqual(sent_cmds, [])

    def test_24_mode3_gemma4_prewarm_roi_and_local_ocr_cleanup(self):
        import json
        from unittest.mock import patch
        import cv2
        from booksort.ocr import core as core
        from booksort.ui import desktop_app as ui_modern

        # 1. Mode 3 với model decision-1 mặc định tự chuyển sang google/gemma-4-26b-a4b-it (cả app lẫn API)
        app = ui_modern.ModernBookSortApp.__new__(ui_modern.ModernBookSortApp)
        app.active_mode = "mode3"
        app.openrouter_model = "google/gemini-decision-1"
        app.cloud_provider = "openrouter"
        app.openrouter_api_key = "or-test-key"
        self.assertEqual(ui_modern.ModernBookSortApp._effective_openrouter_model(app, "mode1"), "google/gemini-decision-1")
        self.assertEqual(ui_modern.ModernBookSortApp._effective_openrouter_model(app, "mode3"), "google/gemma-4-26b-a4b-it")
        self.assertIn("gemma-4-26b-a4b-it", ui_modern.ModernBookSortApp._active_cloud_label(app))

        seen_calls = []

        class _DummyResp:
            def __init__(self, payload_dict):
                self.status_code = 200
                self._payload = payload_dict
                self.text = json.dumps(payload_dict, ensure_ascii=False)

            def json(self):
                return self._payload

        def _fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            seen_calls.append((url, dict(json or {})))
            if gv.OPENROUTER_DECISIONS_URL in url:
                return _DummyResp({"answers": [{"answer": "Ngan 1", "confidence": 0.9}]})
            return _DummyResp({"choices": [{"message": {"content": '{"is_book": true, "title": "Toán 10", "subject": "Toán", "grade": "10", "category": "SGK Toán 10", "bin": "1R", "confidence": 0.95}'}}]})

        frame = np.full((240, 320, 3), 230, dtype=np.uint8)
        with patch.object(gv._GEMINI_SESSION, "head", return_value=_DummyResp({})), \
                patch.object(gv._GEMINI_SESSION, "post", side_effect=_fake_post):
            res_m3 = gv.classify_image_with_openrouter(
                frame,
                api_key="or-test-key",
                mode_key="mode3",
                custom_rules={"bin1_name": "Toán", "bin2_name": "Văn", "bin3_name": "Khác"},
                model_name="google/gemini-decision-1",
                roi_mode="full",
            )
            self.assertTrue(res_m3.get("ok"), res_m3)
            self.assertEqual(seen_calls[-1][0], gv.OPENROUTER_API_URL)
            self.assertEqual(seen_calls[-1][1].get("model"), "google/gemma-4-26b-a4b-it")

            # 2. Prewarm tự làm nóng đúng endpoint Decision-1 và Gemma 4 khi bật opt-in
            seen_calls.clear()
            with patch.object(gv, "load_app_config", return_value={"prewarm_cloud_on_startup": True}):
                gv.prewarm_openrouter_connection("or-test-key", "google/gemini-decision-1")
                gv.prewarm_openrouter_connection("or-test-key", "google/gemma-4-26b-a4b-it")
            self.assertEqual(len(seen_calls), 2)
            self.assertEqual(seen_calls[0][0], gv.OPENROUTER_DECISIONS_URL)
            self.assertEqual(seen_calls[0][1].get("model"), "typesafe/jev-1.14")
            self.assertEqual(seen_calls[1][0], gv.OPENROUTER_API_URL)
            self.assertEqual(seen_calls[1][1].get("model"), "google/gemma-4-26b-a4b-it")

        # 3. ROI thực tế bắt được sách trên nền thật và bỏ qua khung trống
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        img002 = os.path.join(root_dir, "scans", "20261208_084530_002.jpg")
        img003 = os.path.join(root_dir, "scans", "20261208_084540_003.jpg")
        img_empty = os.path.join(root_dir, "scans", "20261128_103218_099.jpg")
        if os.path.isfile(img002):
            f002 = cv2.imread(img002)
            b002 = core.find_book_roi(f002, scan_zone="bottom", zone_frac=0.62)
            self.assertIsNotNone(b002)
            self.assertGreaterEqual(b002[2], 140)
            self.assertGreaterEqual(b002[3], 180)
        if os.path.isfile(img003):
            f003 = cv2.imread(img003)
            b003 = core.find_book_roi(f003, scan_zone="bottom", zone_frac=0.62)
            self.assertIsNotNone(b003)
            self.assertGreaterEqual(b003[2], 140)
        if os.path.isfile(img_empty):
            fe = cv2.imread(img_empty)
            self.assertIsNone(core.find_book_roi(fe, scan_zone="bottom", zone_frac=0.62))

        # 4. Lọc nhiễu OCR cục bộ & poster tường bên
        ocr_items = [
            ([[149, 200], [320, 200], [320, 224], [149, 224]], "SAC HUONG", 0.14),
            ([[160, 230], [290, 230], [290, 250], [160, 250]], "THANG MUOI", 0.11),
            ([[540, 120], [760, 120], [760, 165], [540, 165]], "Tin học", 0.91),
            ([[620, 180], [690, 180], [690, 225], [620, 225]], "10", 0.95),
            ([[500, 310], [620, 310], [620, 326], [500, 326]], "ihang mud", 0.04),
        ]
        filtered = core._sort_ocr_reading_order(ocr_items)
        joined = " ".join(str(x.get("text", "") if isinstance(x, dict) else x) for x in filtered)
        self.assertIn("Tin học", joined)
        self.assertIn("10", joined)
        self.assertNotIn("ihang", joined)
        self.assertNotIn("SAC HUONG", joined)

        cleaned = core.clean_local_display_title("ihang mud sac hviing Tin học 10", conf=0.72, via="EasyOCR (ROI)")
        self.assertEqual(cleaned, "Tin Học 10")
        self.assertNotIn("ihang", cleaned.lower())
        self.assertNotIn("hviing", cleaned.lower())

    def test_locked_output_schema_and_enforcement(self):
        # 1. OpenRouter & Gemini schemas must require all LOCKED_BASIC_FIELDS
        self.assertEqual(gv.OPENROUTER_LOCKED_RESPONSE_FORMAT["type"], "json_schema")
        self.assertTrue(gv.OPENROUTER_LOCKED_RESPONSE_FORMAT["json_schema"]["strict"])
        or_req = gv.OPENROUTER_LOCKED_RESPONSE_FORMAT["json_schema"]["schema"]["required"]
        gm_req = gv.GEMINI_LOCKED_RESPONSE_SCHEMA["required"]
        for fld in gv.LOCKED_BASIC_FIELDS:
            self.assertIn(fld, or_req)
            self.assertIn(fld, gm_req)

        # 2. parse_gemini_response preserves Chuyên đề + Định hướng even if dropped from sach
        raw = json.dumps({
            "la_sach": True,
            "sach": "Tin Học 10",
            "loai_sach": "chuyen_de",
            "mon_hoc": "Tin Học",
            "lop": "10",
            "bo_sach": "kntt",
            "dinh_huong": "Định hướng Tin học ứng dụng",
            "tap": "none",
            "nha_xb": "NXB Giáo dục Việt Nam",
            "tac_gia": "",
            "ngon_ngu": "vi",
            "the_loai": "Chuyên đề học tập",
            "ngan": "1R",
            "confidence": 0.96,
        }, ensure_ascii=False)
        parsed = gv.parse_gemini_response(raw)
        self.assertTrue(parsed["output_locked"])
        self.assertEqual(parsed["book_type"], "chuyen_de")
        self.assertEqual(parsed["series"], "kntt")
        self.assertEqual(parsed["track"], "Định hướng Tin học ứng dụng")
        self.assertIn("Chuyên đề học tập", parsed["title"])
        self.assertIn("Định hướng Tin học ứng dụng", parsed["title"])
        self.assertIn("NXB Giáo dục Việt Nam", parsed["lookup_query"])

        # 3. classify_image_with_openrouter sends strict json_schema and returns locked metadata
        frame = _make_book_frame()
        captured_payloads = []

        def fake_or_post(url, headers=None, json=None, timeout=None):
            captured_payloads.append(json)
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"choices": [{"message": {"content": raw}}]}
            return r

        res = gv.classify_image_with_openrouter(
            frame, api_key="sk-or-test", model_name="qwen/qwen4-35b-a3b", post_fn=fake_or_post
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["output_locked"])
        self.assertEqual(captured_payloads[0]["response_format"]["type"], "json_schema")
        self.assertEqual(res["book_type"], "chuyen_de")
        self.assertEqual(res["series"], "kntt")

        # 4. Decision-1 rejects incomplete answers missing required basic fields (grade/subject)
        def fake_dec_missing(url, headers=None, json=None, timeout=None):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {
                "answers": {
                    "is_empty": {"noul": 0.01},
                    "is_book": {"noul": 0.98},
                    "grade": {"choice": "10", "confidence": 0.95},
                }
            }
            return r

        # Mode 2 bắt buộc subject -> thiếu subject phải báo thiếu trường
        dec_res = gv.classify_image_with_openrouter_decision(
            frame, api_key="sk-or-test", mode_key="mode2", post_fn=fake_dec_missing
        )
        self.assertFalse(dec_res["ok"])
        self.assertIn("Thiếu trường khóa đầu ra", dec_res["error"])

        # Mode 1 chỉ bắt buộc grade, subject có thể thiếu vẫn route theo lớp nếu đủ tự tin
        dec_m1_missing_subject = gv.classify_image_with_openrouter_decision(
            frame, api_key="sk-or-test", mode_key="mode1", post_fn=fake_dec_missing
        )
        self.assertTrue(dec_m1_missing_subject["ok"])
        self.assertEqual(dec_m1_missing_subject["bin"], "1R")

        # Confidence dưới ngưỡng -> từ chối để fallback model khác
        def fake_dec_low_conf(url, headers=None, json=None, timeout=None):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {
                "answers": {
                    "is_empty": {"noul": 0.01},
                    "is_book": {"noul": 0.98},
                    "grade": {"choice": "10", "confidence": 0.20},
                    "subject": {"choice": "Toán", "confidence": 0.90},
                }
            }
            return r
        dec_low = gv.classify_image_with_openrouter_decision(
            frame, api_key="sk-or-test", mode_key="mode1", post_fn=fake_dec_low_conf
        )
        self.assertFalse(dec_low["ok"])
        self.assertIn("confidence", dec_low["error"].lower())

        # 5. Model không hỗ trợ json_schema -> tự lùi về json_object (vẫn giữ prompt khóa 14 trường)
        retry_payloads = []

        def fake_schema_400(url, headers=None, json=None, timeout=None):
            retry_payloads.append(json)
            r = MagicMock()
            if len(retry_payloads) == 1:
                r.status_code = 400
                r.text = "json_schema structured output not supported"
                r.json.return_value = {"error": {"message": "json_schema structured output not supported"}}
                return r
            r.status_code = 200
            r.json.return_value = {"choices": [{"message": {"content": raw}}]}
            return r

        res_fb = gv.classify_image_with_openrouter(
            frame, api_key="sk-or-test", model_name="qwen/qwen4-35b-a3b", post_fn=fake_schema_400
        )
        self.assertTrue(res_fb["ok"])
        self.assertEqual(len(retry_payloads), 2)
        self.assertEqual(retry_payloads[0]["response_format"]["type"], "json_schema")
        self.assertEqual(retry_payloads[1]["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()
