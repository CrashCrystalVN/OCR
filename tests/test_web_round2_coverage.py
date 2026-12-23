# -*- coding: utf-8 -*-
"""Round 2 coverage & hardening tests for web CLI and admin/loans/slims blueprints."""

from __future__ import annotations

import io
import json
import os
import runpy
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.library import db as ldb
from booksort.web import cli as web_cli
from booksort.web import server_app as sa


def _tiny_jpeg_bytes(w: int = 40, h: int = 40, color: tuple[int, int, int] = (120, 160, 200)) -> bytes:
    img = np.full((h, w, 3), color, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class _FakeVideoCapture:
    def __init__(self, opened: bool = True, frame=None, release_exc: Exception | None = None):
        self._opened = opened
        self._frame = frame
        self._release_exc = release_exc
        self.released = False

    def isOpened(self) -> bool:
        return self._opened

    def read(self):
        if self._frame is None:
            return False, None
        return True, self._frame

    def release(self) -> None:
        self.released = True
        if self._release_exc is not None:
            raise self._release_exc


class TestWebCliModule(unittest.TestCase):
    def test_web_cli_exports_and_main_invocation(self):
        self.assertIs(web_cli.main, sa.main)
        self.assertEqual(web_cli.__all__, ["main"])
        with patch.object(sa, "main") as mock_main:
            runpy.run_path(web_cli.__file__, run_name="__main__")
        mock_main.assert_called_once_with()


class TestAdminBlueprintCoverage(unittest.TestCase):
    def _make_app(self, td: str):
        db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
        app = sa.create_app(db)
        return db, app, app.test_client()

    def test_statistics_api_and_exports_paths(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                scans_dir = os.path.join(td, "scans")
                os.makedirs(scans_dir, exist_ok=True)
                with open(os.path.join(scans_dir, "cover1.jpg"), "wb") as fh:
                    fh.write(_tiny_jpeg_bytes())

                fake_report = {
                    "summary": {"total": 3},
                    "rows": [
                        {"id": 1, "image_path": "scans/cover1.jpg"},
                        {"id": 2, "image_path": "", "drive_file_id": "DRV_99", "drive_url": "https://drive.google.com/x"},
                        {"id": 3, "image_path": "scans/missing.jpg"},
                        "non-dict-row",
                    ],
                }
                with patch.object(sa.station_stats, "report", return_value=fake_report):
                    r = client.get("/api/statistics?period=week&page=2&per_page=10&q=toan&bin=1R")
                self.assertEqual(r.status_code, 200)
                rows = r.get_json()["report"]["rows"]
                self.assertEqual(rows[0]["image_url"], "/scans/cover1.jpg")
                self.assertIn("DRV_99", rows[1]["image_url"])
                self.assertNotIn("drive_url", rows[1])
                self.assertEqual(rows[2]["image_url"], "")
                self.assertEqual(rows[3], {})

                # Error handling: ValueError -> 400, RuntimeError -> 500
                with patch.object(sa.station_stats, "report", side_effect=ValueError("ngay khong hop le")):
                    r_val = client.get("/api/statistics")
                self.assertEqual(r_val.status_code, 400)

                with patch.object(sa.station_stats, "report", side_effect=RuntimeError("db error")):
                    r_err = client.get("/api/statistics")
                self.assertEqual(r_err.status_code, 500)

                # Export formats: invalid -> 400, ValueError -> 400, RuntimeError -> 500, non-bytes -> 500, csv/xlsx/pdf -> 200
                self.assertEqual(client.get("/api/export/statistics.txt").status_code, 400)
                with patch.object(sa.station_stats, "export_bytes", side_effect=ValueError("bad range")):
                    self.assertEqual(client.get("/api/export/statistics.csv").status_code, 400)
                with patch.object(sa.station_stats, "export_bytes", side_effect=RuntimeError("boom")):
                    self.assertEqual(client.get("/api/export/statistics.csv").status_code, 500)
                with patch.object(sa.station_stats, "export_bytes", return_value="not-bytes"):
                    self.assertEqual(client.get("/api/export/statistics.csv").status_code, 500)
                for fmt, ctype in (
                    ("csv", "text/csv"),
                    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                    ("pdf", "application/pdf"),
                ):
                    with patch.object(sa.station_stats, "export_bytes", return_value=b"DATA"):
                        rx = client.get(f"/api/export/statistics.{fmt}")
                    self.assertEqual(rx.status_code, 200)
                    self.assertIn(ctype, rx.content_type)

                # Missing station_stats module -> 503
                with patch.object(sa, "station_stats", None):
                    self.assertEqual(client.get("/api/statistics").status_code, 503)
                    self.assertEqual(client.get("/api/export/statistics.csv").status_code, 503)
            finally:
                db.close()

    def test_config_mode_validation_mutations_and_sync_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                # Validation 400 cases
                for bad_payload in (
                    {"active_mode": "mode99"},
                    {"ai_engine": "unknown"},
                    {"capture_delay_ms": "abc"},
                    {"stop_settle_ms": "bad"},
                    {"conveyor_speed": "bad"},
                    {"cloud_provider": "invalid"},
                ):
                    r = client.put("/api/config/mode", json=bad_payload)
                    self.assertEqual(r.status_code, 400, bad_payload)

                # Valid full update including custom_rules, subject_rules, class_rules, reset_class_done, delete_class
                payload = {
                    "active_mode": "mode6",
                    "ai_engine": "hybrid",
                    "capture_delay_ms": 200,
                    "stop_to_capture": True,
                    "stop_settle_ms": 150,
                    "conveyor_speed": 80,
                    "cloud_provider": "openrouter",
                    "custom_rules": {"bin1_name": "Ngan 1", "extra_prompt": "Test prompt"},
                    "subject_rules": {"bin1_subject": "Toán", "bin2_subject": "Vật Lí", "bin3_subject": "Hóa Học"},
                    "class_rules": {
                        "active_class": "10/1",
                        "classes": {
                            "10/1": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 3, "bin2_subject": "Hóa Học", "bin2_target": 4, "bin3_subject": "Toán", "bin3_target": 5},
                            "10/2": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 2, "bin2_subject": "Hóa Học", "bin2_target": 2, "bin3_subject": "Toán", "bin3_target": 2},
                        },
                        "done": {"10/1": {"Vật Lí": 2, "Hóa Học": 1, "Toán": 1}},
                    },
                }
                with patch.object(sa.fbsync, "schedule_judge_live_push", side_effect=RuntimeError("skip push")):
                    r_ok = client.put("/api/config/mode", json=payload)
                self.assertEqual(r_ok.status_code, 200)
                self.assertTrue(r_ok.get_json()["ok"])

                # Reset single class done, reset __all__, delete active class
                self.assertEqual(client.put("/api/config/mode", json={"reset_class_done": "10/1"}).status_code, 200)
                self.assertEqual(client.put("/api/config/mode", json={"reset_class_done": "__all__"}).status_code, 200)
                self.assertEqual(client.put("/api/config/mode", json={"delete_class": "10/1"}).status_code, 200)

                # Save failure -> 500
                with patch("booksort.vision.gemini_vision.save_app_config", side_effect=OSError("disk full")), \
                        patch.object(sa, "_write_config_atomic_fallback", return_value=False):
                    r_fail = client.put("/api/config/mode", json={"active_mode": "mode1"})
                self.assertEqual(r_fail.status_code, 500)

                # Allocations CSV export
                r_csv = client.get("/api/export/allocations.csv")
                self.assertEqual(r_csv.status_code, 200)
                self.assertIn("Ngan_1_Mon", r_csv.get_data(as_text=True))

                # DB sync, Firebase sync (ok & error), backup download 404/400
                r_sync = client.post("/api/db/sync")
                self.assertEqual(r_sync.status_code, 200)
                self.assertTrue(r_sync.get_json()["ok"])

                with patch.object(sa.fbsync, "sync_all_to_firebase", return_value={"ok": True}):
                    self.assertEqual(client.post("/api/firebase/sync", json={"deploy_web": False}).status_code, 200)
                with patch.object(sa.fbsync, "sync_all_to_firebase", return_value={"ok": False, "error": "no token"}):
                    self.assertEqual(client.post("/api/firebase/sync", json={"deploy_web": False}).status_code, 500)

                self.assertEqual(client.get("/api/db/backup/not_a_db.txt").status_code, 400)
                self.assertEqual(client.get("/api/db/backup/nonexistent.db").status_code, 404)
            finally:
                db.close()


class TestLoansBlueprintCoverage(unittest.TestCase):
    def _make_app(self, td: str):
        db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
        app = sa.create_app(db)
        return db, app, app.test_client()

    def test_loans_list_limit_corrupt_regions_and_create_return_errors(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                book = db.create_book({"title": "Toan 10", "total_copies": 2, "available_copies": 2})
                loan = db.create_loan({"book_id": book["id"], "borrower_name": "Nguyen Van A"})
                with db.transaction() as conn:
                    conn.execute("UPDATE loans SET damage_regions_json = ? WHERE id = ?", ("{corrupt", loan["id"]))

                r_list = client.get("/api/loans?limit=5")
                self.assertEqual(r_list.status_code, 200)
                self.assertEqual(r_list.get_json()["items"][0]["damage_regions"], [])

                # Create loan LookupError -> 404
                r_404 = client.post("/api/loans", json={"book_id": 999999, "borrower_name": "A"})
                self.assertEqual(r_404.status_code, 404)

                # Return loan 404 and already-returned 400
                self.assertEqual(client.post("/api/loans/999999/return", json={}).status_code, 404)
                self.assertEqual(client.post(f"/api/loans/{loan['id']}/return", json={}).status_code, 200)
                self.assertEqual(client.post(f"/api/loans/{loan['id']}/return", json={}).status_code, 400)
            finally:
                db.close()

    def test_borrow_photo_and_compare_return_and_conveyor_camera(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                # Bad file extension and invalid image bytes
                r_ext = client.post(
                    "/api/loans/borrow-photo",
                    data={"image": (io.BytesIO(b"hello"), "doc.txt")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(r_ext.status_code, 400)
                r_bad = client.post(
                    "/api/loans/borrow-photo",
                    data={"image": (io.BytesIO(b"not-a-jpeg"), "bad.jpg")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(r_bad.status_code, 400)

                # latest_scan when none -> 404; then record a scan with file -> 200
                self.assertEqual(client.post("/api/loans/borrow-photo", json={"source": "latest_scan"}).status_code, 404)
                scans_dir = os.path.join(td, "scans")
                os.makedirs(scans_dir, exist_ok=True)
                scan_file = os.path.join(scans_dir, "scan_a.jpg")
                with open(scan_file, "wb") as fh:
                    fh.write(_tiny_jpeg_bytes())
                sc = db.record_scan({"ocr_text": "Vat Li 10", "bin": "1R", "image_path": "scans/scan_a.jpg"})
                r_ls = client.post("/api/loans/borrow-photo", json={"source": "latest_scan"})
                self.assertEqual(r_ls.status_code, 200)
                self.assertEqual(r_ls.get_json()["scan_id"], sc["id"])

                # Camera busy, no frame, and success paths on borrow-photo
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=False)):
                    self.assertEqual(client.post("/api/loans/borrow-photo", json={"source": "camera"}).status_code, 409)
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=True, frame=None)):
                    self.assertEqual(client.post("/api/loans/borrow-photo", json={"source": "camera"}).status_code, 409)
                good_frame = np.full((40, 40, 3), 180, dtype=np.uint8)
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=True, frame=good_frame, release_exc=OSError("rel"))):
                    r_cam = client.post("/api/loans/borrow-photo", json={"source": "camera"})
                self.assertEqual(r_cam.status_code, 200)
                borrow_img = r_cam.get_json()["image_path"]

                # Create loan without borrow image -> 400 on compare & capture
                book = db.create_book({"title": "Vat Li 10", "total_copies": 3, "available_copies": 3})
                loan_no_img = db.create_loan({"book_id": book["id"], "borrower_name": "B"})
                self.assertEqual(client.post("/api/loans/999999/compare-return", json={}).status_code, 404)
                self.assertEqual(client.post(f"/api/loans/{loan_no_img['id']}/compare-return", json={}).status_code, 400)
                self.assertEqual(client.post("/api/loans/999999/capture-conveyor-camera", json={}).status_code, 404)
                self.assertEqual(client.post(f"/api/loans/{loan_no_img['id']}/capture-conveyor-camera", json={}).status_code, 400)

                # Loan with borrow image
                loan = db.create_loan({"book_id": book["id"], "borrower_name": "C", "borrow_image": borrow_img})
                # Bad ext / bad bytes / missing scan_id
                self.assertEqual(
                    client.post(
                        f"/api/loans/{loan['id']}/compare-return",
                        data={"image": (io.BytesIO(b"x"), "bad.txt")},
                        content_type="multipart/form-data",
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    client.post(
                        f"/api/loans/{loan['id']}/compare-return",
                        data={"image": (io.BytesIO(b"bad"), "bad.jpg")},
                        content_type="multipart/form-data",
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    client.post(f"/api/loans/{loan['id']}/compare-return", json={"scan_id": 999999}).status_code,
                    404,
                )

                # Compare using scan_id and latest_scan fallback, plus compare failure -> 500
                fake_cmp = {"ok": True, "compare_saved": True, "damage_score": 0.12, "regions": [], "fog_warning": False}
                with patch.object(sa.bcc, "compare_book_condition", return_value=fake_cmp):
                    r_cmp_id = client.post(f"/api/loans/{loan['id']}/compare-return", json={"scan_id": sc["id"]})
                    self.assertEqual(r_cmp_id.status_code, 200)
                    r_cmp_latest = client.post(f"/api/loans/{loan['id']}/compare-return", json={})
                    self.assertEqual(r_cmp_latest.status_code, 200)
                with patch.object(sa.bcc, "compare_book_condition", return_value={"ok": False, "error": "cmp fail"}):
                    self.assertEqual(client.post(f"/api/loans/{loan['id']}/compare-return", json={"scan_id": sc["id"]}).status_code, 500)

                # capture-conveyor-camera: busy, no frame, compare fail, success, and cv2 error -> 500
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=False)):
                    self.assertEqual(client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera").status_code, 409)
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=True, frame=None)):
                    self.assertEqual(client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera").status_code, 409)
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=True, frame=good_frame)), \
                        patch.object(sa.bcc, "compare_book_condition", return_value={"ok": False, "error": "err"}):
                    self.assertEqual(client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera").status_code, 500)
                with patch("cv2.VideoCapture", return_value=_FakeVideoCapture(opened=True, frame=good_frame, release_exc=OSError("rel"))), \
                        patch.object(sa.bcc, "compare_book_condition", return_value=dict(fake_cmp)):
                    r_cap_ok = client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera")
                self.assertEqual(r_cap_ok.status_code, 200)
                with patch("cv2.VideoCapture", side_effect=RuntimeError("cam crash")):
                    self.assertEqual(client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera").status_code, 500)

                # Returned loan -> 409 on both compare & capture
                db.return_loan(loan["id"])
                self.assertEqual(client.post(f"/api/loans/{loan['id']}/compare-return", json={}).status_code, 409)
                self.assertEqual(client.post(f"/api/loans/{loan['id']}/capture-conveyor-camera").status_code, 409)
            finally:
                db.close()

    def test_quick_scan_lookup_and_disambiguation_paths(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                b = db.create_book({
                    "title": "Hoa Hoc 11",
                    "isbn": "9786040311111",
                    "total_copies": 3,
                    "available_copies": 3,
                })
                # Missing book -> 404
                self.assertEqual(client.post("/api/loans/quick_scan", json={"dkcb_or_isbn": "KHONGTONTAI"}).status_code, 404)

                # Borrow by ISBN, then by title
                r1 = client.post("/api/loans/quick_scan", json={
                    "action": "borrow", "dkcb_or_isbn": "9786040311111",
                    "borrower_name": "Tran B", "borrower_code": "HS01",
                })
                self.assertEqual(r1.status_code, 201)
                loan1_id = r1.get_json()["loan"]["id"]

                r2 = client.post("/api/loans/quick_scan", json={
                    "action": "borrow", "dkcb_or_isbn": "Hoa Hoc 11",
                    "borrower_name": "Le C", "borrower_code": "HS02",
                })
                self.assertEqual(r2.status_code, 201)

                # Return with 2 open loans & no disambiguator -> 409
                r_amb = client.post("/api/loans/quick_scan", json={"action": "return", "book_id": b["id"]})
                self.assertEqual(r_amb.status_code, 409)

                # Disambiguate by borrower_code, then by loan_id
                r_ret1 = client.post("/api/loans/quick_scan", json={"action": "return", "book_id": b["id"], "borrower_code": "HS02"})
                self.assertEqual(r_ret1.status_code, 200)
                r_ret2 = client.post("/api/loans/quick_scan", json={"action": "return", "book_id": b["id"], "loan_id": loan1_id})
                self.assertEqual(r_ret2.status_code, 200)

                # No open loans left -> 404
                self.assertEqual(client.post("/api/loans/quick_scan", json={"action": "return", "book_id": b["id"]}).status_code, 404)

                # Borrow error (missing borrower_name) -> 400
                self.assertEqual(client.post("/api/loans/quick_scan", json={"action": "borrow", "book_id": b["id"]}).status_code, 400)
            finally:
                db.close()


class TestSlimsBlueprintCoverage(unittest.TestCase):
    def _make_app(self, td: str):
        db = ldb.LibraryDB(db_path=os.path.join(td, "lib.db"), base_dir=td)
        app = sa.create_app(db)
        return db, app, app.test_client()

    def test_invoice_voucher_dktq_price_and_exports(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                # parse_invoice: empty -> 400, ok -> 200, RuntimeError -> 400
                self.assertEqual(client.post("/api/slims/parse_invoice", data=b"").status_code, 400)
                fake_parsed = {"header": {"so_hd": "HD01"}, "items": [{"title": "Toan 10", "qty": 2}]}
                with patch("booksort.library.slims_exporter.parse_invoice_pdf_bytes", return_value=fake_parsed), \
                        patch("booksort.library.slims_exporter.build_slims_from_invoice", return_value=([{"Nhan đề (Tên sách)": "Toan 10"}], [{"Số ĐKCB": "GK00001"}])):
                    r_ok = client.post(
                        "/api/slims/parse_invoice",
                        data={"file": (io.BytesIO(b"%PDF-1.4"), "inv.pdf")},
                        content_type="multipart/form-data",
                    )
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.get_json()["titles_count"], 1)

                with patch("booksort.library.slims_exporter.parse_invoice_pdf_bytes", side_effect=RuntimeError("corrupt pdf")):
                    self.assertEqual(client.post("/api/slims/parse_invoice", data=b"bad").status_code, 400)

                # batch & settings (including DB error tolerance + operation_mode config write)
                self.assertEqual(client.get("/api/digitize/batch").status_code, 200)
                cfg_p = os.path.join(td, "config.json")
                with open(cfg_p, "w", encoding="utf-8") as fh:
                    json.dump({"active_mode": "mode1"}, fh)
                with patch.object(db, "set_dkcb_sequence", side_effect=sqlite3.OperationalError("locked")):
                    r_set = client.post(
                        "/api/digitize/batch/settings",
                        json={"dkcb_prefix": "GK", "next_dkcb_seq": 10, "operation_mode": "desk_scan"},
                    )
                self.assertEqual(r_set.status_code, 200)

                # upload_voucher: empty -> 400, bad -> 400, ok -> 200
                self.assertEqual(client.post("/api/digitize/batch/upload_voucher", data=b"").status_code, 400)
                with patch("booksort.library.digitization.InvoiceBatchManager.load_voucher_file", side_effect=ValueError("bad format")):
                    self.assertEqual(client.post("/api/digitize/batch/upload_voucher", data=b"abc").status_code, 400)
                with patch("booksort.library.digitization.InvoiceBatchManager.load_voucher_file", return_value={}):
                    r_uv = client.post(
                        "/api/digitize/batch/upload_voucher",
                        data={"file": (io.BytesIO(b"xlsx"), "v.xlsx"), "so_so_dktq": "01/26"},
                        content_type="multipart/form-data",
                    )
                self.assertEqual(r_uv.status_code, 200)

                # lookup_dktq & lookup_price
                self.assertEqual(client.get("/api/slims/lookup_dktq").status_code, 400)
                self.assertEqual(client.get("/api/slims/lookup_dktq?so_so_dktq=01/26").status_code, 200)
                self.assertEqual(client.get("/api/slims/lookup_price").status_code, 400)
                with patch("booksort.data.book_lookup.lookup_official_vn_price", return_value={"found": True, "price_vnd": 18000}):
                    r_pr = client.get("/api/slims/lookup_price?title=Toan+10")
                self.assertEqual(r_pr.status_code, 200)
                self.assertEqual(r_pr.get_json()["price_vnd"], 18000)

                # standard_13_bins DB error fallback
                with patch.object(db, "transaction", side_effect=sqlite3.OperationalError("err")):
                    r_13 = client.get("/api/slims/standard_13_bins")
                self.assertEqual(r_13.status_code, 200)

                # standard_19_rows (invoice + db + year filter), marc21.mrk, slims_report_19_rows.xlsx, spine_labels.pdf
                sample_bib = [{"Nhan đề (Tên sách)": "Toan 10", "Năm XB": "2024", "Ngày Chứng từ": "2024-09-01", "Số sổ ĐKTQ": "01/NH24-25", "Số bản": 1}]
                with patch("booksort.library.slims_exporter.build_slims_from_invoice", return_value=(sample_bib, [])), \
                        patch("booksort.library.slims_exporter.build_slims_from_db", return_value=(sample_bib, [])):
                    self.assertEqual(client.get("/api/slims/standard_19_rows?source=invoice&year=2024").status_code, 200)
                    self.assertEqual(client.get("/api/slims/standard_19_rows?source=db").status_code, 200)
                    self.assertEqual(client.get("/api/export/marc21.mrk?source=invoice").status_code, 200)
                    self.assertEqual(client.get("/api/export/marc21.mrk?source=db").status_code, 200)
                    self.assertEqual(client.get("/api/export/slims_report_19_rows.xlsx?source=invoice").status_code, 200)
                    self.assertEqual(client.get("/api/export/slims_report_19_rows.xlsx?source=db").status_code, 200)
                with patch("booksort.library.digitization.generate_spine_labels_pdf", return_value=b"%PDF-1.4\n%%EOF\n"):
                    self.assertEqual(client.get("/api/export/spine_labels.pdf?source=invoice&limit=0").status_code, 200)
            finally:
                db.close()

    def test_scan_image_wrappers_and_save_record_edges(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                # Exercise _lookup_wrap, _vision_wrap, _local_ocr_wrap, _web_enrich_wrap via mocked digitize_book_image
                def fake_digitize(**kwargs):
                    # Invoke every wrapper callback with both error and normal paths
                    if kwargs.get("lookup_fn"):
                        kwargs["lookup_fn"]("Toan 10", title="Toan 10")
                    if kwargs.get("vision_fn"):
                        kwargs["vision_fn"](kwargs["img_bgr"])
                    if kwargs.get("local_ocr_fn"):
                        kwargs["local_ocr_fn"](kwargs["img_bgr"])
                    if kwargs.get("web_enrich_fn"):
                        kwargs["web_enrich_fn"](kwargs["img_bgr"], {"title": "Toan 10"})
                    return {
                        "title": "Toan 10",
                        "author": "Ha Huy Khoai",
                        "publisher": "NXB GDVN",
                        "publish_year": "2024",
                        "price_vnd": "18000",
                        "page_count": "120",
                        "slims_record": {"Nhan đề (Tên sách)": "Toan 10", "Số bản": 2, "Mã ĐKCB": "PREVIEW"},
                    }

                with patch("booksort.library.digitization.digitize_book_image", side_effect=fake_digitize), \
                        patch("booksort.vision.gemini_vision.load_app_config", return_value={"gemini_api_key": "k"}), \
                        patch("booksort.vision.gemini_vision.extract_slims_metadata", side_effect=RuntimeError("v fail")), \
                        patch("booksort.vision.gemini_vision.enrich_slims_with_web_search", side_effect=RuntimeError("w fail")), \
                        patch("booksort.data.book_lookup.lookup_slims_web_match", return_value={"found": False}), \
                        patch("booksort.data.book_lookup.lookup_offline_catalog", return_value={"found": True, "authors": ["A"]}), \
                        patch("booksort.ocr.core.rapidocr_fallback_read", side_effect=RuntimeError("ocr fail")):
                    r = client.post(
                        "/api/digitize/scan_image",
                        data={
                            "file": (io.BytesIO(_tiny_jpeg_bytes()), "book.jpg"),
                            "save_to_db": "1",
                            "copy_count": "2",
                        },
                        content_type="multipart/form-data",
                    )
                self.assertEqual(r.status_code, 200)
                self.assertIsNotNone(r.get_json()["saved_book"])

                # save_record: missing title -> 400, bad copy_count defaults cleanly, replay flag works
                self.assertEqual(client.post("/api/slims/save_record", json={"title": ""}).status_code, 400)
                r_sv1 = client.post(
                    "/api/slims/save_record",
                    json={"save_uid": "op-r2-1", "slims_record": {"Nhan đề (Tên sách)": "Ngu Van 10", "Số bản": "bad"}},
                )
                self.assertEqual(r_sv1.status_code, 200)
                r_sv2 = client.post(
                    "/api/slims/save_record",
                    json={"save_uid": "op-r2-1", "slims_record": {"Nhan đề (Tên sách)": "Ngu Van 10"}},
                )
                self.assertEqual(r_sv2.status_code, 200)
                self.assertTrue(r_sv2.get_json().get("replayed"))

                with patch.object(db, "upsert_slims_book", side_effect=ValueError("invalid")):
                    self.assertEqual(
                        client.post("/api/slims/save_record", json={"slims_record": {"Nhan đề (Tên sách)": "X"}}).status_code,
                        400,
                    )
            finally:
                db.close()

    def test_corrupt_pdf_xlsx_docx_uploads_return_400_not_500(self):
        with tempfile.TemporaryDirectory() as td:
            db, _app, client = self._make_app(td)
            try:
                for fname in ("broken.pdf", "broken.xlsx", "broken.docx"):
                    r_parse = client.post(
                        "/api/slims/parse_invoice",
                        data={"file": (io.BytesIO(b"garbage-not-a-valid-document"), fname)},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(r_parse.status_code, 400, f"parse_invoice {fname}")
                    self.assertFalse(r_parse.get_json()["ok"])

                    r_voucher = client.post(
                        "/api/digitize/batch/upload_voucher",
                        data={"file": (io.BytesIO(b"garbage-not-a-valid-document"), fname)},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(r_voucher.status_code, 400, f"upload_voucher {fname}")
                    self.assertFalse(r_voucher.get_json()["ok"])
            finally:
                db.close()


class TestRound3EdgeCases(unittest.TestCase):
    def test_server_app_helper_error_and_validation_paths(self):
        # _client_error exposes ValueError (truncated to 240) and hides internal RuntimeError
        self.assertEqual(len(sa._client_error(ValueError("x" * 400))), 240)
        self.assertEqual(sa._client_error(RuntimeError("SECRET_INTERNAL_TRACE"), "safe msg"), "safe msg")

        # _is_loopback_host
        for ok_h in ("127.0.0.1", "localhost", "::1", " LOCALHOST "):
            self.assertTrue(sa._is_loopback_host(ok_h), ok_h)
        for bad_h in ("0.0.0.0", "192.168.1.10", "evil.example", ""):
            self.assertFalse(sa._is_loopback_host(bad_h), bad_h)

        # _read_json / _read_csv_rows on missing & corrupt files
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "missing.json")
            self.assertEqual(sa._read_json(missing, {"d": 1}), {"d": 1})
            bad_json = os.path.join(td, "bad.json")
            with open(bad_json, "w", encoding="utf-8") as fh:
                fh.write("{not-json")
            self.assertEqual(sa._read_json(bad_json, {"fallback": True}), {"fallback": True})
            self.assertEqual(sa._read_csv_rows(os.path.join(td, "missing.csv")), [])

        self.assertEqual(sa._safe_int("bad", 7), 7)
        self.assertEqual(sa._safe_int("12.9", 0), 12)
        self.assertEqual(sa._safe_float("bad", 1.5), 1.5)

    def test_firebase_sync_validation_pii_masking_and_include_guards(self):
        from booksort.data import firebase_sync as fbs

        # deploy_hosting rejects invalid project_id / site_target without spawning subprocess
        with patch("subprocess.run") as mock_run:
            r1 = fbs.deploy_hosting(project_id="BAD PROJECT!!")
            r2 = fbs.deploy_hosting(project_id="valid-proj", site_target="../evil")
        self.assertFalse(r1["ok"])
        self.assertFalse(r2["ok"])
        mock_run.assert_not_called()

        # _inline_template_includes blocks traversal and leaves missing includes intact
        for bad_inc in ('{% include "../secrets.local.json" %}', '{% include "sub/file.html" %}', '{% include "missing_xyz.html" %}'):
            self.assertEqual(fbs._inline_template_includes(bad_inc), bad_inc)

        # _to_firestore_value type mapping
        self.assertEqual(fbs._to_firestore_value(None), {"nullValue": None})
        self.assertEqual(fbs._to_firestore_value(True), {"booleanValue": True})
        self.assertEqual(fbs._to_firestore_value(42), {"integerValue": "42"})
        self.assertEqual(fbs._to_firestore_value(3.5), {"doubleValue": 3.5})
        self.assertEqual(fbs._to_firestore_value(["a"]), {"arrayValue": {"values": [{"stringValue": "a"}]}})
        self.assertEqual(fbs._to_firestore_value({"k": 1}), {"mapValue": {"fields": {"k": {"integerValue": "1"}}}})

        # _mask_event_pii masks details_json & handles corrupt JSON
        ev = fbs._mask_event_pii({
            "code": "RFID_TAP",
            "message": "Quet the UID: A1B2C3D4 cua Nguyen Van An",
            "details_json": json.dumps({"uid": "A1B2C3D4", "borrower_name": "Nguyen Van An", "note": "ok"}),
        })
        self.assertNotIn("A1B2C3D4", ev["message"])
        self.assertNotIn("A1B2C3D4", ev["details_json"])
        self.assertNotIn("Nguyen Van An", ev["details_json"])
        ev_bad = fbs._mask_event_pii({"code": "INFO", "message": "ok", "details_json": "{corrupt"})
        self.assertEqual(ev_bad["details_json"], "{}")

    def test_phone_cam_server_jpeg_and_adb_edge_cases(self):
        from booksort.hardware import phone_cam_server as pcs

        self.assertEqual(pcs._parse_jpeg_dimensions(b""), (0, 0))
        self.assertEqual(pcs._parse_jpeg_dimensions(b"NOTJPEG"), (0, 0))
        self.assertEqual(pcs._parse_jpeg_dimensions(b"\xff\xd8\xff\xc0\x00"), (0, 0))
        self.assertEqual(pcs._parse_jpeg_dimensions(_tiny_jpeg_bytes(48, 32)), (48, 32))

        parsed = pcs.parse_adb_devices("List of devices attached\n\nSER1\tdevice\nSER2\tunauthorized\n")
        self.assertEqual(parsed, [("SER1", "device"), ("SER2", "unauthorized")])

        # Missing adb with auto_download=False
        with patch.object(pcs, "find_adb_executable", return_value=None):
            res_missing = pcs.setup_adb_usb_tunnel(auto_download=False)
        self.assertFalse(res_missing["ok"])

        # Empty device list
        res_empty = pcs.setup_adb_usb_tunnel(
            adb_path="adb.exe",
            run_fn=lambda _cmd: SimpleNamespace(returncode=0, stdout="List of devices attached\n", stderr=""),
        )
        self.assertFalse(res_empty["ok"])

        # Unauthorized device
        res_unauth = pcs.setup_adb_usb_tunnel(
            adb_path="adb.exe",
            run_fn=lambda _cmd: SimpleNamespace(returncode=0, stdout="List of devices attached\nABC\tunauthorized\n", stderr=""),
        )
        self.assertFalse(res_unauth["ok"])
        self.assertEqual(res_unauth.get("serial"), "ABC")


if __name__ == "__main__":
    unittest.main()
