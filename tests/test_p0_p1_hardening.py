# -*- coding: utf-8 -*-
"""Hồi quy cho nhóm P0/P1: normalized_title, config/cache, ảnh upload, state/ĐKCB, Firebase, firmware."""

import inspect
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.web import server_app as dash
from booksort.data import firebase_sync as fbsync
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.library import digitization as ld


def _jpeg_with_exif_and_trailer() -> bytes:
    img = np.full((120, 90, 3), (180, 160, 140), dtype=np.uint8)
    cv2.rectangle(img, (10, 10), (80, 50), (30, 60, 140), -1)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    jpeg = buf.tobytes()
    payload = b"Exif\x00\x00SECRET_EXIF_MARKER_123"
    app1 = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return jpeg[:2] + app1 + jpeg[2:] + b"TRAILING_SECRET_PAYLOAD"


class TestP0P1Hardening(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.td.name, "test_library.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.td.name)
        self.app = dash.create_app(self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.close()
        self.td.cleanup()

    def test_slims_save_record_and_digitize_update_normalized_title(self):
        # Nhánh api_slims_save_record
        r1 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999002",
            "slims_record": {"Nhan đề (Tên sách)": "Toán 10 tập cũ", "Số bản": 1},
        })
        self.assertEqual(r1.status_code, 200)
        book_id = r1.get_json()["saved_book"]["id"]
        self.assertEqual(self.db.get_book(book_id)["normalized_title"], ldb.normalize_text("Toán 10 tập cũ"))

        r2 = self.client.post("/api/slims/save_record", json={
            "isbn": "9786040999002",
            "slims_record": {"Nhan đề (Tên sách)": "Vật lí 11 mới", "Số bản": 1},
        })
        self.assertEqual(r2.status_code, 200)
        book = self.db.get_book(book_id)
        self.assertEqual(book["title"], "Vật lí 11 mới")
        self.assertEqual(book["normalized_title"], ldb.normalize_text("Vật lí 11 mới"))
        self.assertGreaterEqual(self.client.get("/api/books?q=vat+li+11+moi").get_json()["total"], 1)

        # Nhánh _save_slims_book trong api_digitize_scan_image
        old = self.db.create_book({
            "title": "Tên cũ cần cập nhật",
            "isbn": "9786040312341",
            "total_copies": 1,
            "available_copies": 1,
        })
        fake_info = {
            "title": "Vật lí 12 nâng cao",
            "isbn": "9786040312341",
            "author": "Tác giả mới",
            "publisher": "NXB Giáo dục",
            "publish_year": "2026",
            "price_vnd": "25000",
            "page_count": "160",
            "slims_record": {"Số bản": 1, "Mã ĐKCB": "GK00001", "Mã Đoạn": "(00001)"},
        }
        with patch.object(ld, "digitize_book_image", return_value=fake_info):
            r3 = self.client.post("/api/digitize/scan_image", json={"ocr_text": "Vật lí 12 nâng cao", "save_to_db": True})
        self.assertEqual(r3.status_code, 200)
        saved = r3.get_json()["saved_book"]
        self.assertEqual(saved["id"], old["id"])
        self.assertEqual(saved["title"], "Vật lí 12 nâng cao")
        self.assertEqual(saved["normalized_title"], ldb.normalize_text("Vật lí 12 nâng cao"))
        self.assertEqual(self.db.get_book(old["id"])["normalized_title"], ldb.normalize_text("Vật lí 12 nâng cao"))

    def test_digitize_scan_image_uses_target_db_config_and_cache(self):
        cfg_seen = []
        cache_seen = []

        def fake_load(path=None):
            cfg_seen.append(path)
            return {"google_books_api_key": "local-key"}

        class FakeCache:
            def __init__(self, path=None, *args, **kwargs):
                cache_seen.append(path)

        with patch.object(gv, "load_app_config", side_effect=fake_load), \
             patch("booksort.data.book_lookup.BookMetadataCache", FakeCache), \
             patch("booksort.data.book_lookup.get_default_cache", side_effect=AssertionError("Không được dùng cache toàn cục")), \
             patch.object(ld, "digitize_book_image", return_value={"title": "Sách kiểm thử", "isbn": ""}):
            r = self.client.post("/api/digitize/scan_image", json={"ocr_text": "Sách kiểm thử"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(os.path.abspath(cfg_seen[-1]), os.path.abspath(os.path.join(self.td.name, "config.json")))
        self.assertTrue(any(os.path.abspath(p) == os.path.abspath(os.path.join(self.td.name, "book_metadata_cache.json")) for p in cache_seen if p))

    def test_borrow_photo_reencodes_and_strips_metadata(self):
        raw = _jpeg_with_exif_and_trailer()
        self.assertIn(b"SECRET_EXIF_MARKER_123", raw)
        r = self.client.post(
            "/api/loans/borrow-photo",
            data={"image": (io.BytesIO(raw), "cover.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 200)
        payload = r.get_json()
        self.assertTrue(payload["image_path"].startswith("scans/borrow_upload_"))
        stored = os.path.join(self.td.name, payload["image_path"])
        with open(stored, "rb") as fh:
            data = fh.read()
        self.assertNotIn(b"SECRET_EXIF_MARKER_123", data)
        self.assertNotIn(b"TRAILING_SECRET_PAYLOAD", data)
        decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.shape[:2], (120, 90))

    def test_compare_return_reencodes_upload_and_hides_camera_errors(self):
        scans = os.path.join(self.td.name, "scans")
        os.makedirs(scans, exist_ok=True)
        before_abs = os.path.join(scans, "before.jpg")
        cv2.imwrite(before_abs, np.full((120, 90, 3), (200, 180, 160), dtype=np.uint8))
        book = self.db.create_book({
            "title": "Sách so sánh bìa",
            "total_copies": 1,
            "available_copies": 1,
            "cover_image": "scans/before.jpg",
        })
        loan = self.db.create_loan({"book_id": book["id"], "borrower_name": "Học sinh A"})

        raw = _jpeg_with_exif_and_trailer()
        fake_cmp = {"ok": True, "damage_score": 0.0, "regions": [], "fog_warning": False, "compare_saved": False}
        with patch("booksort.library.condition_compare.compare_book_condition", return_value=fake_cmp):
            r = self.client.post(
                f"/api/loans/{loan['id']}/compare-return",
                data={"image": (io.BytesIO(raw), "return.jpg")},
                content_type="multipart/form-data",
            )
        self.assertEqual(r.status_code, 200)
        ret_url = r.get_json()["comparison"]["return_image_url"]
        ret_name = ret_url.rsplit("/", 1)[-1]
        stored = os.path.join(scans, ret_name)
        with open(stored, "rb") as fh:
            data = fh.read()
        self.assertNotIn(b"SECRET_EXIF_MARKER_123", data)
        self.assertNotIn(b"TRAILING_SECRET_PAYLOAD", data)
        self.assertIsNotNone(cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR))

        # 2 nhánh lỗi camera phải che chi tiết nội bộ qua _client_error
        with patch("cv2.VideoCapture", side_effect=RuntimeError("SENSITIVE_CAMERA_DETAIL")):
            rb = self.client.post("/api/loans/borrow-photo", json={"source": "camera"})
            rc = self.client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera")
        for resp, fallback in ((rb, "Lỗi chụp ảnh lúc mượn"), (rc, "Lỗi chụp từ camera băng tải")):
            self.assertEqual(resp.status_code, 500)
            err = resp.get_json().get("error", "")
            self.assertNotIn("SENSITIVE_CAMERA_DETAIL", err)
            self.assertIn(fallback, err)

    def test_batch_state_atomic_lock_and_dkcb_settings_sync(self):
        mgr = ld.InvoiceBatchManager(self.td.name)
        st = mgr.update_settings(dkcb_prefix="TK", next_dkcb_seq=101)
        self.assertEqual(st["next_dkcb_seq"], 101)

        alloc1 = mgr.allocate_dkcb_range(2)
        self.assertEqual(alloc1["start_seq"], 101)
        self.assertEqual(alloc1["dkcb_first"], "TK00101")
        self.assertEqual(alloc1["next_dkcb_seq"], 103)
        lock_double = mgr.state_path + ".lock.lock"
        self.assertFalse(os.path.exists(lock_double))
        self.assertTrue(os.path.exists(mgr.state_path + ".lock"))

        # Hạ next_dkcb_seq phải đồng bộ xuống SQLite, không bị max(db_seq, state_seq) kéo lên lại
        st_low = mgr.update_settings(next_dkcb_seq=5)
        self.assertEqual(st_low["next_dkcb_seq"], 5)
        conn = sqlite3.connect(os.path.join(self.td.name, "dkcb_sequence.sqlite"))
        try:
            row = conn.execute("SELECT next_seq FROM dkcb_seq WHERE name = 'dkcb'").fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], 5)
        alloc2 = mgr.allocate_dkcb_range(1)
        self.assertEqual(alloc2["start_seq"], 5)
        self.assertEqual(alloc2["dkcb_first"], "TK00005")
        self.assertEqual(ld.InvoiceBatchManager(self.td.name).get_state()["next_dkcb_seq"], 6)
        leftovers = [fn for fn in os.listdir(self.td.name) if fn.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_config_fallback_is_atomic_and_strips_secrets(self):
        cfg_path = os.path.join(self.td.name, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "active_mode": "mode1",
                "web_ui_mode": "refined",
                "gemini_api_key": "SECRET_GEMINI_123",
                "openrouter_api_key": "SECRET_OR_456",
                "admin_pin": "9999",
                "serper_api_key": "SECRET_SERPER_789",
            }, f)
        auth_headers = {"X-Admin-Pin": "9999"}
        with patch.object(gv, "save_app_config", side_effect=RuntimeError("forced fallback")), \
             patch.object(fbsync, "schedule_judge_live_push", return_value=None):
            r1 = self.client.put("/api/config/mode", json={"active_mode": "mode2"}, headers=auth_headers)
            r2 = self.client.put("/api/web-ui-mode", json={"mode": "classic"}, headers=auth_headers)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        with open(cfg_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw.get("active_mode"), "mode2")
        self.assertEqual(raw.get("web_ui_mode"), "classic")
        self.assertNotIn("admin_pin", raw)
        self.assertEqual(raw.get("gemini_api_key", ""), "")
        self.assertEqual(raw.get("openrouter_api_key", ""), "")
        self.assertEqual(raw.get("serper_api_key", ""), "")
        self.assertFalse(any(fn.startswith("config.json.tmp") for fn in os.listdir(self.td.name)))

    def test_firebase_rewrites_and_firmware_labels_match_defaults(self):
        with open(os.path.join(ROOT, "firebase.json"), "r", encoding="utf-8") as f:
            fb = json.load(f)
        sources = [rw.get("source") for rw in fb["hosting"][0].get("rewrites", [])]
        self.assertNotIn("/admin", sources)
        self.assertNotIn("/admin/**", sources)
        sig = inspect.signature(fbsync.export_hosting_bundle)
        self.assertIs(sig.parameters["include_admin"].default, False)

        with open(os.path.join(ROOT, "esp32_firmware", "hw_pins.h"), "r", encoding="utf-8") as f:
            pins = f.read()
        self.assertIn("PIN_SENSOR_2R     = 15", pins)
        with open(os.path.join(ROOT, "esp32_firmware", "esp32_firmware.ino"), "r", encoding="utf-8-sig") as f:
            fw = f.read()
        self.assertNotIn("CB16", fw)
        self.assertNotIn("Cảm biến 16", fw)
        self.assertNotIn("cảm biến 16", fw)
        self.assertIn("CB15", fw)


if __name__ == "__main__":
    unittest.main()
