# -*- coding: utf-8 -*-
"""Kiểm thử kiến trúc Giai đoạn 3 (P2): CloudVisionClient, Flask Telemetry Blueprint & ESP32 hw_pins.h."""

import os
import socket
import tempfile
import unittest

from booksort.web import server_app as dash
from booksort.library import db as ldb
from booksort.core.circuit_breaker import CloudCircuitBreaker
from booksort.core.telemetry import infer_tier_hit
from booksort.vision.cloud_client import CloudVisionClient
from booksort.web.telemetry_bp import create_telemetry_blueprint

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestArchitectureP2(unittest.TestCase):
    def test_cloud_vision_client_with_circuit_breaker(self):
        now = [200.0]
        cb = CloudCircuitBreaker(failure_threshold=2, cooldown_sec=60.0, clock=lambda: now[0])
        calls = {"n": 0}

        def fake_classify(frame, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 2:
                return {"ok": False, "error": "timeout"}
            return {"ok": True, "bin": "1R", "title": "Toán 10"}

        client = CloudVisionClient(
            provider="openrouter",
            api_key="test-key",
            model="google/gemini-decision-1",
            circuit_breaker=cb,
            classify_fn=fake_classify,
        )

        # 2 lỗi liên tiếp -> OPEN
        r1 = client.classify(None)
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["tier_hit"], "T2_CLOUD")
        r2 = client.classify(None)
        self.assertFalse(r2["ok"])
        self.assertEqual(cb.snapshot()["state"], "OPEN")

        # Lần 3 bị chặn ngay tại circuit_open (không tăng calls["n"])
        r3 = client.classify(None)
        self.assertEqual(r3["error"], "circuit_open")
        self.assertEqual(calls["n"], 2)

        # Qua cooldown -> HALF_OPEN -> thành công -> CLOSED
        now[0] += 61.0
        r4 = client.classify(None)
        self.assertTrue(r4["ok"])
        self.assertEqual(r4["bin"], "1R")
        self.assertEqual(r4["tier_hit"], "T2_CLOUD")
        self.assertGreaterEqual(r4["t2_ms"], 0)
        self.assertEqual(client.status()["circuit"]["state"], "CLOSED")
        self.assertTrue(client.status()["has_key"])

    def test_telemetry_blueprint_standalone_and_in_dashboard_app(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "bp_p2.db"), base_dir=td)
            try:
                db.record_scan({"ocr_text": "Sinh Học 10", "bin": "1R", "via": "Cache pHash", "latency_ms": 4})

                # Kiểm tra Blueprint độc lập
                from flask import Flask
                mini = Flask(__name__)
                mini.register_blueprint(create_telemetry_blueprint(db))
                c_mini = mini.test_client()
                self.assertEqual(c_mini.get("/api/health").status_code, 200)
                t_resp = c_mini.get("/api/telemetry?limit=10")
                self.assertEqual(t_resp.status_code, 200)
                self.assertEqual(t_resp.get_json()["total_scans"], 1)

                # Kiểm tra tích hợp trong dashboard_server.create_app
                app = dash.create_app(db=db)
                c_app = app.test_client()
                h_resp = c_app.get("/api/health")
                self.assertEqual(h_resp.status_code, 200)
                self.assertEqual(h_resp.get_json()["schema_version"], 6)
                t2_resp = c_app.get("/api/telemetry")
                self.assertEqual(t2_resp.status_code, 200)
                self.assertEqual(t2_resp.get_json()["tier_counts"]["T0_PHASH"], 1)
            finally:
                db.close()

    def test_esp32_hw_pins_header_and_ino_include(self):
        h_path = os.path.join(ROOT, "esp32_firmware", "hw_pins.h")
        ino_path = os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino")
        self.assertTrue(os.path.isfile(h_path))
        with open(h_path, "r", encoding="utf-8") as fh:
            h_src = fh.read()
        for tok in (
            "#pragma once",
            "PIN_SERVO1",
            "PIN_SERVO2",
            "PIN_BTS_LPWM",
            "PIN_BTS_RPWM",
            "PIN_SENSOR_TR1",
            "PIN_SENSOR_1R",
            "PIN_SENSOR_2R",
            "angleToDuty",
        ):
            self.assertIn(tok, h_src)

        with open(ino_path, "r", encoding="utf-8") as fi:
            ino_src = fi.read()
        self.assertIn('#include "hw_pins.h"', ino_src)

    def test_telemetry_labels_and_dashboard_port_guard(self):
        self.assertEqual(infer_tier_hit("Không có chữ"), "T1_LOCAL")
        self.assertEqual(infer_tier_hit("Mặc định"), "RULE")

        # Mô phỏng cổng đã được tiến trình con lắng nghe sẵn
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        free_port = srv_sock.getsockname()[1]
        old_bg = dash._BG_SERVER
        dash._BG_SERVER = None
        try:
            url = dash.ensure_dashboard_running(host="127.0.0.1", port=free_port, open_browser=False)
            self.assertEqual(url, f"http://127.0.0.1:{free_port}")
            self.assertIsNone(dash._BG_SERVER)
        finally:
            dash._BG_SERVER = old_bg
            srv_sock.close()

    def test_modern_app_mixin_decomposition_and_export_bp(self):
        from booksort.ui import desktop_app as uim
        from booksort.data import ScanLoggingMixin
        from booksort.hardware import CameraPreviewMixin, SERIAL_CRITICAL_CMDS, SerialHardwareMixin
        from booksort.vision import ClassificationPipelineMixin

        self.assertTrue(issubclass(uim.ModernBookSortApp, SerialHardwareMixin))
        self.assertTrue(issubclass(uim.ModernBookSortApp, CameraPreviewMixin))
        self.assertTrue(issubclass(uim.ModernBookSortApp, ClassificationPipelineMixin))
        self.assertTrue(issubclass(uim.ModernBookSortApp, ScanLoggingMixin))
        self.assertIs(uim._SERIAL_CRITICAL_CMDS, SERIAL_CRITICAL_CMDS)

        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "exp_p2.db"), base_dir=td)
            try:
                app = dash.create_app(db=db)
                client = app.test_client()
                self.assertEqual(client.get("/api/export/books.csv").status_code, 200)
                self.assertEqual(client.get("/api/export/scans.csv").status_code, 200)
            finally:
                db.close()

    def test_save_app_config_protects_existing_secrets_from_empty_overwrite(self):
        import json
        from booksort.vision import gemini_vision as gv

        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            sec_p = os.path.join(td, "secrets.local.json")
            gv.save_app_config(cfg_p, {
                "gemini_api_key": "AIzaKeepMe123",
                "openrouter_api_key": "sk-or-keep-456",
                "roi_mode": "auto",
            })
            # Ghi cấu hình khác với giá trị key rỗng -> key cũ vẫn phải được giữ nguyên
            merged = gv.save_app_config(cfg_p, {
                "gemini_api_key": "",
                "openrouter_api_key": "",
                "roi_mode": "center",
            })
            self.assertEqual(merged["gemini_api_key"], "AIzaKeepMe123")
            self.assertEqual(merged["openrouter_api_key"], "sk-or-keep-456")
            with open(sec_p, "r", encoding="utf-8") as sf:
                sec = json.load(sf)
            self.assertEqual(sec["gemini_api_key"], "AIzaKeepMe123")
            self.assertEqual(sec["openrouter_api_key"], "sk-or-keep-456")

            # Chỉ khi allow_clear_secrets=True mới xóa
            gv.save_app_config(cfg_p, {"gemini_api_key": ""}, allow_clear_secrets=True)
            with open(sec_p, "r", encoding="utf-8") as sf:
                sec2 = json.load(sf)
            self.assertNotIn("gemini_api_key", sec2)

    def test_roi_ignores_bright_window_glare(self):
        import cv2
        import numpy as np
        from booksort.ocr import core as core

        img = np.full((360, 640, 3), (75, 78, 82), dtype=np.uint8)
        # Cửa sổ chói trắng bên phải
        cv2.rectangle(img, (485, 10), (635, 345), (252, 253, 254), -1)
        # Bìa sách có chữ ở giữa khung hình
        cv2.rectangle(img, (180, 70), (420, 350), (140, 95, 45), -1)
        cv2.putText(img, "TIN HOC 10", (205, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (240, 240, 240), 3)
        cv2.putText(img, "CHUYEN DE", (210, 145), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (230, 230, 230), 2)

        box = core.find_book_roi_fast(img, scan_zone="full")
        self.assertIsNotNone(box)
        bx, by, bw, bh = box
        cx = bx + bw * 0.5
        self.assertLess(cx, 460.0)
        self.assertGreater(cx, 150.0)

    def test_shelf_locator_and_api(self):
        from booksort.core.shelf_locator import resolve_shelf_location

        loc1 = resolve_shelf_location(title="Toán 10 - Kết nối tri thức")
        self.assertEqual(loc1["shelf"], "Kệ A1")
        self.assertEqual(loc1["floor"], "Tầng 1")
        self.assertIn("Ô 1", loc1["slot"])

        loc2 = resolve_shelf_location(title="Ngữ Văn 12")
        self.assertEqual(loc2["shelf"], "Kệ A2")
        self.assertEqual(loc2["floor"], "Tầng 3")

        loc3 = resolve_shelf_location(title="Dế Mèn Phiêu Lưu Ký", category="Thiếu nhi")
        self.assertEqual(loc3["shelf"], "Kệ B1")
        self.assertEqual(loc3["floor"], "Tầng 2")

        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "shelf.db"), base_dir=td)
            try:
                rec = db.record_scan({"ocr_text": "Tin Học 11", "bin": "2R", "via": "Fast-Rule"})
                self.assertIn("Kệ A3", rec["shelf_location"])
                self.assertIn("Tầng 2", rec["shelf_location"])

                app = dash.create_app(db=db)
                client = app.test_client()
                resp = client.get("/api/shelf_locate?title=To%C3%A1n+10")
                self.assertEqual(resp.status_code, 200)
                j = resp.get_json()
                self.assertEqual(j["shelf"], "Kệ A1")
                self.assertEqual(j["floor"], "Tầng 1")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
