# -*- coding: utf-8 -*-
"""Regression tests for CodeQL security alerts (#1-#6, #22) and web/data hardening."""

from __future__ import annotations

import io
import logging
import os
import re
import socket
import sqlite3
import sys
import tempfile
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.core import debug_logger as dbglog
from booksort.data import firebase_sync as fbsync
from booksort.hardware import phone_cam_server as pcs
from booksort.library import db as ldb
from booksort.web import server_app as sa
from booksort.web.blueprints.inventory import _sanitize_log_text


def _encode_tiny_jpeg(w: int = 32, h: int = 32) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class TestCodeQLFixesAndSecurityHardening(unittest.TestCase):
    # ------------------------------------------------------------------
    # Alert #22: py/log-injection in inventory.py + debug_logger hardening
    # ------------------------------------------------------------------
    def test_sanitize_log_text_strips_crlf_and_control_chars(self):
        raw = "Toan 10\r\nWARNING Fake log\x00\x1b[31m"
        cleaned = _sanitize_log_text(raw)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertNotIn("\x1b", cleaned)
        self.assertLessEqual(len(_sanitize_log_text("A" * 500, limit=160)), 160)

    def test_inventory_seed_cover_log_injection_sanitized(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
            try:
                app = sa.create_app(db)
                client = app.test_client()
                injected_title = "Vat Li 10\r\nFAKE_LOG_LINE: admin_ok=true"
                img_bytes = _encode_tiny_jpeg()

                with patch.object(db, "ensure_seed_book", side_effect=sqlite3.OperationalError("bad\nrow")), \
                        self.assertLogs("booksort.web.blueprints.inventory", level=logging.WARNING) as cm:
                    resp = client.post(
                        "/api/learned/seed-cover",
                        data={
                            "title": injected_title,
                            "target_bin": "1R",
                            "image": (io.BytesIO(img_bytes), "cover.jpg"),
                        },
                        content_type="multipart/form-data",
                    )
                self.assertEqual(resp.status_code, 201)
                self.assertTrue(resp.get_json()["ok"])
                joined = "\n".join(rec.getMessage() for rec in cm.records)
                self.assertIn("Vat Li 10", joined)
                for rec in cm.records:
                    msg = rec.getMessage()
                    self.assertNotIn("\r", msg)
                    self.assertNotIn("\n", msg)
            finally:
                db.close()

    def test_debug_logger_format_debug_error_strips_crlf_from_all_fields(self):
        line = dbglog.format_debug_error(
            "ERR_TEST\r\nINJ",
            "Bad input\r\nsecond line",
            user="alice\r\nbob",
        )
        self.assertNotIn("\r", line)
        self.assertNotIn("\n", line)
        self.assertIn("ERR_TEST INJ", line)
        self.assertIn("user=alice bob", line)

    # ------------------------------------------------------------------
    # Alerts #1-#6: py/incomplete-url-substring-sanitization in tests
    # ------------------------------------------------------------------
    def test_url_substring_checks_replaced_with_urlsplit_in_test_files(self):
        from tests import test_security_cache_fixes as t_sec
        from tests import test_slims_6bugs_fixes as t_slims

        # Verify helper rejects spoofed query/path/subdomain lookalikes
        self.assertEqual(t_sec._url_parts("https://salt.tikicdn.com/cover.jpg"), ("salt.tikicdn.com", "/cover.jpg"))
        self.assertNotEqual(
            t_sec._url_parts("https://evil.example/?u=https://salt.tikicdn.com/cover.jpg")[0],
            "salt.tikicdn.com",
        )
        self.assertNotEqual(
            t_sec._url_parts("https://salt.tikicdn.com.evil.example/cover.jpg")[0],
            "salt.tikicdn.com",
        )

        self.assertTrue(t_slims._host_matches("https://generativelanguage.googleapis.com/v1beta/models", "googleapis.com"))
        self.assertFalse(t_slims._host_matches("https://evil.example/generativelanguage.googleapis.com", "googleapis.com"))
        self.assertFalse(t_slims._host_matches("https://googleapis.com.evil.example/books", "googleapis.com"))

        # Static guard: neither file should re-introduce raw `"<domain>" in url` checks
        bad_pattern = re.compile(r"""["'](?:generativelanguage\.googleapis\.com|googleapis\.com|salt\.tikicdn\.com|tiki\.vn|ppdvn\.gov\.vn|nxbkimdong\.com\.vn)["']\s+in\s+u(?:rl)?\b""")
        for fname in ("test_security_cache_fixes.py", "test_slims_6bugs_fixes.py"):
            fpath = os.path.join(ROOT, "tests", fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                src = fh.read()
            self.assertIsNone(bad_pattern.search(src), f"Found unsafe URL substring check in {fname}")

    # ------------------------------------------------------------------
    # Web blueprint security & reliability hardening
    # ------------------------------------------------------------------
    def test_spine_labels_pdf_sanitizes_source_header_and_clamps_limit(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
            try:
                app = sa.create_app(db)
                client = app.test_client()
                captured = {}

                def fake_pdf(dkcb_rows, school_name="", max_labels=80):
                    captured["max_labels"] = max_labels
                    return b"%PDF-1.4\n%%EOF\n"

                with patch("booksort.library.digitization.generate_spine_labels_pdf", side_effect=fake_pdf):
                    resp = client.get('/api/export/spine_labels.pdf?source=evil";filename="pwn.exe&limit=999999')
                self.assertEqual(resp.status_code, 200)
                cd = resp.headers.get("Content-Disposition", "")
                self.assertEqual(cd, 'attachment; filename="booksort_nhan_gay_invoice.pdf"')
                self.assertLessEqual(captured["max_labels"], 5000)

                with patch("booksort.library.digitization.generate_spine_labels_pdf", side_effect=fake_pdf):
                    resp_db = client.get("/api/export/spine_labels.pdf?source=db&limit=25")
                self.assertEqual(resp_db.status_code, 200)
                self.assertEqual(
                    resp_db.headers.get("Content-Disposition", ""),
                    'attachment; filename="booksort_nhan_gay_db.pdf"',
                )
                self.assertEqual(captured["max_labels"], 25)
            finally:
                db.close()

    def test_upload_endpoints_reject_over_20mp_images(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
            try:
                app = sa.create_app(db)
                client = app.test_client()
                fake_huge = SimpleNamespace(shape=(5000, 5000, 3), size=5000 * 5000 * 3)
                tiny_jpg = _encode_tiny_jpeg()

                with patch("cv2.imdecode", return_value=fake_huge):
                    r1 = client.post(
                        "/api/learned/seed-cover",
                        data={"title": "Toan 10", "target_bin": "1R", "image": (io.BytesIO(tiny_jpg), "big.jpg")},
                        content_type="multipart/form-data",
                    )
                    r2 = client.post(
                        "/api/loans/borrow-photo",
                        data={"image": (io.BytesIO(tiny_jpg), "big.jpg")},
                        content_type="multipart/form-data",
                    )
                    r3 = client.post(
                        "/api/digitize/scan_image",
                        data={"file": (io.BytesIO(tiny_jpg), "big.jpg")},
                        content_type="multipart/form-data",
                    )
                self.assertEqual(r1.status_code, 413)
                self.assertEqual(r2.status_code, 413)
                self.assertEqual(r3.status_code, 413)
            finally:
                db.close()

    def test_pagination_and_telemetry_limits_clamped(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
            try:
                app = sa.create_app(db)
                client = app.test_client()
                seen = {}

                orig_telem = db.get_telemetry_summary

                def spy_telem(limit=500):
                    seen["telemetry_limit"] = limit
                    return orig_telem(limit=limit)

                with patch.object(db, "get_telemetry_summary", side_effect=spy_telem):
                    r = client.get("/api/telemetry?limit=999999")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(seen["telemetry_limit"], 5000)

                r_books = client.get("/api/books?page=-5&per_page=9999")
                self.assertEqual(r_books.status_code, 200)
                self.assertEqual(r_books.get_json()["page"], 1)
                self.assertLessEqual(r_books.get_json()["per_page"], 200)

                r_scans = client.get("/api/scans?page=0&per_page=9999")
                self.assertEqual(r_scans.status_code, 200)
                self.assertEqual(r_scans.get_json()["page"], 1)
                self.assertLessEqual(r_scans.get_json()["per_page"], 200)
            finally:
                db.close()

    def test_online_cover_lookup_prioritizes_tiki_for_vietnamese_diacritics(self):
        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            calls.append(url)
            host = (urllib.parse.urlsplit(url).hostname or "").lower()
            if host == "tiki.vn" or host.endswith(".tiki.vn"):
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "data": [
                            {
                                "name": "Toán 10 Kết nối tri thức",
                                "thumbnail_url": "https://salt.tikicdn.com/ts/product/ok.jpg",
                            }
                        ]
                    },
                )
            return SimpleNamespace(status_code=200, json=lambda: {})

        fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("139.177.246.200", 0))]
        with tempfile.TemporaryDirectory() as td:
            sa._ONLINE_COVER_CACHE.clear()
            with patch("requests.get", side_effect=fake_get), \
                    patch("socket.getaddrinfo", return_value=fake_public):
                cover, cached = sa._lookup_official_cover_online(td, "Toán 10 Kết nối tri thức")
            self.assertFalse(cached)
            self.assertEqual(cover, "https://salt.tikicdn.com/ts/product/ok.jpg")
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0].startswith("https://tiki.vn/"))

    # ------------------------------------------------------------------
    # Data sync & hardware hardening
    # ------------------------------------------------------------------
    def test_firebase_sync_rejects_invalid_project_ids(self):
        dummy_db = SimpleNamespace()
        for bad_pid in ("../evil", "proj/../../x", "BAD_UPPER", "ab", "proj?x=1"):
            r1 = fbsync.sync_to_firestore(db=dummy_db, project_id=bad_pid)
            self.assertFalse(r1["ok"], bad_pid)
            r2 = fbsync.push_judge_live_to_firestore(db=dummy_db, project_id=bad_pid, allow_cli_refresh=False)
            self.assertFalse(r2["ok"], bad_pid)

    def test_phone_cam_get_lan_ips_fallback_on_oserror(self):
        with patch("socket.socket", side_effect=OSError("no net")), \
                patch("socket.getaddrinfo", side_effect=OSError("no dns")):
            self.assertEqual(pcs.get_lan_ips(), ["127.0.0.1"])


if __name__ == "__main__":
    unittest.main()
