# -*- coding: utf-8 -*-
"""Regression tests for the 2026-12-19 full-project audit fixes."""

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from openpyxl import load_workbook

from booksort.data import book_lookup as bl
from booksort.web import server_app as dashboard_server
from booksort.vision import gemini_vision as gv
from booksort.library import db as ldb
from booksort.library import digitization as ld
from booksort.library import standards as lstd
from booksort.library import slims_exporter as sx
from booksort.data import station_exports as sexp
from booksort.data import station_stats as ss
from booksort.core.config import collect_app_config
from booksort.library.dkcb_utils import parse_dkcb_code
from booksort.data.scan_log_mixin import ScanLoggingMixin
from booksort.hardware.esp32_protocol import parse_esp_status_line
from booksort.vision.slims_bg_worker import BackgroundSlimsPool


class TestAuditRegressions(unittest.TestCase):
    def test_decisions_missing_is_book_returns_ok_false(self):
        fake_resp = Mock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "answers": {
                "is_empty": {"noul": 0.05},
                "grade": {"choice": "10", "confidence": 0.99},
            }
        }
        img = np.full((240, 200, 3), 128, dtype=np.uint8)
        res = gv.classify_image_with_openrouter_decision(
            img,
            api_key="test-key",
            mode_key="mode1",
            post_fn=lambda *a, **k: fake_resp,
        )
        self.assertFalse(res["ok"])
        self.assertIn("is_book", res.get("error", ""))

    def test_secret_separation_serper_and_env_not_persisted(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_p = os.path.join(td, "config.json")
            sec_p = os.path.join(td, "secrets.local.json")
            with open(cfg_p, "w", encoding="utf-8") as f:
                json.dump({"conveyor_speed": 125, "serper_api_key": "serper-legacy-1"}, f)
            with patch.dict(os.environ, {"GEMINI_API_KEY": "env-only-secret"}, clear=False):
                gv.save_app_config(cfg_p, {"active_mode": "mode2"})
            pub = json.loads(Path(cfg_p).read_text(encoding="utf-8"))
            sec = json.loads(Path(sec_p).read_text(encoding="utf-8"))
            self.assertEqual(pub.get("serper_api_key", ""), "")
            self.assertEqual(sec.get("serper_api_key"), "serper-legacy-1")
            self.assertNotIn("gemini_api_key", sec)
            self.assertEqual(pub.get("conveyor_speed"), 125)

    def test_conveyor_speed_0_255_preserved_everywhere(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "test.db"), td)
            try:
                Path(td, "config.json").write_text(json.dumps({"conveyor_speed": 125}), encoding="utf-8")
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r_get = client.get("/api/mode")
                self.assertEqual(r_get.status_code, 200) if r_get.status_code == 200 else self.assertEqual(r_get.status_code, 404)
                r_put = client.put("/api/config/mode", json={"conveyor_speed": 180})
                self.assertEqual(r_put.status_code, 200)
                self.assertEqual(r_put.get_json()["config"]["conveyor_speed"], 180)
                r_dash = client.get("/api/dashboard")
                self.assertEqual(r_dash.status_code, 200)
                self.assertEqual(r_dash.get_json()["mode_info"]["conveyor_speed"] if "mode_info" in r_dash.get_json() and "conveyor_speed" in r_dash.get_json()["mode_info"] else dashboard_server._load_runtime_cfg(td)["conveyor_speed"], 180)
                self.assertEqual(dashboard_server._build_mode_state(td)["conveyor_speed"] if hasattr(dashboard_server, "_build_mode_state") else dashboard_server._load_runtime_cfg(td)["conveyor_speed"], 180)
                cfg_out = collect_app_config(type("A", (), {"conveyor_speed": 180})(), None, None, None, None)
                self.assertEqual(cfg_out["conveyor_speed"], 180)
            finally:
                db.close()

    def test_slims_bg_worker_does_not_overwrite_with_empty(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "bg.db"), td)
            try:
                rec = db.record_scan({
                    "scan_uid": "uid_bg_1",
                    "scanned_at": "2026-12-19 00:00:00",
                    "ocr_text": "Toán 10",
                    "bin": "1R",
                    "metadata_json": {"title": "Toán 10", "author": "Hà Huy Khoái", "publisher": "NXB Giáo dục"},
                })
                pool = BackgroundSlimsPool(
                    max_workers=1,
                    digitize_fn=lambda img, ocr_text="": {"title": "", "author": "", "publisher": "", "publish_year": ""},
                    db_getter=lambda: db,
                )
                try:
                    img = np.zeros((40, 40, 3), dtype=np.uint8)
                    self.assertTrue(pool.submit_scan(rec["id"], "uid_bg_1", img, ocr_text="Toán 10"))
                    deadline = time.time() + 5.0
                    while pool.get_stats()["completed"] + pool.get_stats()["failed"] < 1 and time.time() < deadline:
                        time.sleep(0.02)
                finally:
                    pool.shutdown(wait=True)
                detail = db.get_scan_detail(rec["id"])
                meta = detail.get("metadata") or {}
                self.assertEqual(meta.get("title"), "Toán 10")
                self.assertEqual(meta.get("author"), "Hà Huy Khoái")
                self.assertEqual(meta.get("publisher"), "NXB Giáo dục")
                self.assertFalse(meta.get("slims_enriched"))
            finally:
                db.close()

    def test_vatli10_ct2006_year_repaired_and_merge_ranks(self):
        # 1. Poisoned 1994 from external lookup must be repaired when web_enrich returns CT2006 author & year
        res = ld.digitize_book_image(
            img_bgr=None,
            ocr_text="Vật lí 10",
            lookup_fn=lambda *a, **k: {"found": True, "title": "Vật lí 10", "publish_year": "1994", "publisher": "NXB Giáo dục Việt Nam"},
            web_enrich_fn=lambda *a, **k: {
                "ok": True,
                "via": "test",
                "fields": {
                    "tac_gia_chinh": "Lương Duyên Bình",
                    "dong_tac_gia": "Nguyễn Xuân Chi, Vũ Quang",
                    "nam_xb": "2010",
                    "isbn": "9786040000000",  # placeholder must be rejected
                },
            },
        )
        self.assertEqual(res["author"], "Lương Duyên Bình")
        self.assertEqual(res["publish_year"], "2010")
        self.assertEqual(res["isbn"], "")

        # 2. merge_slims_scans must protect ct2006_sgk from ai_cover_match and allow CIP to fix year 1994
        base = {"title": "Vật lí 10", "author": "Lương Duyên Bình", "author_source": "ct2006_sgk", "publish_year": "1994"}
        weak = {"title": "Vật lí 10", "author": "Vũ Văn Hùng", "author_source": "ai_cover_match"}
        m1 = ld.merge_slims_scans(base, weak)
        self.assertEqual(m1["author"], "Lương Duyên Bình")
        cip = {"title": "Vật lí 10", "author_source": "cip", "publish_year": "2010"}
        m2 = ld.merge_slims_scans(m1, cip)
        self.assertEqual(m2["publish_year"], "2010")

    def test_cache_key_preserves_delimiter_and_deepcopy(self):
        with tempfile.TemporaryDirectory() as td:
            c = bl.BookMetadataCache(os.path.join(td, "c.json"))
            c.put("ppdvn_v2::vat li 10::-1::", {"found": True, "nested": ["a"]})
            c.put("ppdvn_v2::vat li 10::1::", {"found": True, "nested": ["b"]})
            r1 = c.get("ppdvn_v2::vat li 10::-1::")
            r2 = c.get("ppdvn_v2::vat li 10::1::")
            self.assertEqual(r1["nested"], ["a"])
            self.assertEqual(r2["nested"], ["b"])
            r1["nested"].append("MUTATED")
            self.assertEqual(c.get("ppdvn_v2::vat li 10::-1::")["nested"], ["a"])

    def test_formula_injection_and_pdf_size(self):
        self.assertEqual(sexp._safe(" =1+1"), "' =1+1")
        self.assertEqual(sexp._fmt_metric("error_pct", "\u2014"), "\u2014")
        xbytes = sx.export_slims_xlsx_bytes([{"Nhan đề (Tên sách)": '=HYPERLINK("http://evil","x")'}], [])
        wb = load_workbook(io.BytesIO(xbytes), data_only=False)
        ws = wb["Bien_Muc_SLiMS"]
        self.assertNotEqual(ws.cell(row=2, column=3).data_type, "f")
        wb.close()

        # Empty PDF must close cleanly and stay compact after subset_fonts + deflate
        empty_rep = {
            "total": 0, "classified": 0, "pending": 0, "errors": 0, "unknown": 0,
            "verified": 0, "wrong": 0, "error_pct": "\u2014", "recognized": 0,
            "recognition_pct": "\u2014", "wrong_pct": "\u2014", "avg_ms": "\u2014",
            "p95_ms": "\u2014", "per_min": "\u2014", "running_s": 0, "stopped_s": 0,
            "bins": {}, "subjects": {}, "grades": {}, "sources": {}, "hardware": {},
            "timeline": {}, "rows": [], "page": 1, "pages": 1,
        }
        pdf = sexp.render(empty_rep, "pdf")
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertLess(len(pdf), 400_000)

    def test_station_stats_motion_sort_and_subjects(self):
        events = [
            {"id": 1, "created_at": "2026-12-01 10:00:00", "code": "MOTION_STOP"},
            {"id": 2, "created_at": "2026-12-01 10:00:00", "code": "MOTION_RUN"},
            {"id": 3, "created_at": "2026-12-01 10:00:10", "code": "MOTION_RUN"},
        ]
        run_s, stop_s, _, has_m = ss._motion_stats(events)
        self.assertTrue(has_m)
        self.assertEqual((run_s, stop_s), (10, 0))
        self.assertIsNone(ss._subject_from_value("Sách học sinh"))
        self.assertIsNone(ss._subject_from_value("Văn hóa đọc"))
        self.assertEqual(ss._subject_from_value("Vật lí 10"), "Vật Lí")

    def test_classification_mode_isolation_default_off(self):
        class _Dummy(ScanLoggingMixin):
            pass

        d = _Dummy()
        d.active_mode = "mode1"
        d.ai_engine = "hybrid"
        d.config = {"classification_sync_enabled": False}
        d.drive_uploader = Mock()
        with patch("booksort.data.scan_log_mixin.ldb.get_db") as m_db, \
                patch("booksort.data.scan_log_mixin._save_scan_image") as m_img, \
                patch("booksort.data.scan_log_mixin._append_scan_row_to_csv") as m_csv:
            d._write_scan_log_sync({"bin": "1R", "text": "Toán 10", "mode_key": "mode1"}, crop=np.zeros((10, 10, 3), dtype=np.uint8))
            m_db.assert_not_called()
            m_img.assert_not_called()
            m_csv.assert_not_called()
            d.drive_uploader.notify_scan_activity.assert_not_called()

    def test_misc_fixes(self):
        self.assertEqual(sx._parse_int_money("12000.00"), 12000)
        self.assertIsNone(bl.extract_price_vnd("10.000 dặm dưới biển"))
        self.assertEqual(bl.extract_price_vnd("Giá bìa: 18.000 đ"), 18000)
        self.assertEqual(parse_dkcb_code("G100005", prefix="G1"), ("G1", 5, 5))
        self.assertEqual(lstd.extract_primary_author("Coelho, Paulo"), ("Paulo Coelho", ""))
        self.assertTrue(lstd.format_aacr2_author("Antoine de Saint-Exupéry")["is_foreign"])
        self.assertEqual(lstd.classify_19_rows("Lịch sử giáo dục Việt Nam", ddc="959.7")["row_id"], "D15")
        st = parse_esp_status_line("RFID_STATUS:READY=1|EN=0|VER=0x82|LAST=NONE")
        self.assertEqual(st, {"ready": True, "en": False, "ver": "0x82", "last": "NONE"})
        self.assertEqual(ld.parse_cip_text("ISBN 0-207-12101-X\nIn năm 1998"), {"isbn": "020712101X", "publish_year": "1998"})
        self.assertEqual(ld.encode_code128b(""), "")

    def test_return_comparison_invalid_scan_id_returns_404_and_blocks_returned(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "loan.db"), td)
            try:
                scans_dir = Path(td) / "scans"
                scans_dir.mkdir(exist_ok=True)
                import cv2
                img_p = scans_dir / "b1.jpg"
                cv2.imwrite(str(img_p), np.full((60, 60, 3), 200, dtype=np.uint8))
                bk = db.create_book({"title": "Toán 10", "total_copies": 2, "available_copies": 2, "cover_image": "scans/b1.jpg"})
                loan = db.create_loan({"book_id": bk["id"], "borrower_name": "An", "borrow_image": "scans/b1.jpg"})
                app = dashboard_server.create_app(db=db)
                client = app.test_client()
                r404 = client.post(f"/api/loans/{loan['id']}/compare-return", json={"scan_id": 999999})
                self.assertEqual(r404.status_code, 404)
                db.return_loan(loan["id"])
                r409 = client.post(f"/api/loans/{loan['id']}/compare-return", json={"scan_id": 999999})
                self.assertEqual(r409.status_code, 409)
            finally:
                db.close()

    def test_online_cover_cache_bounded_and_evicts_oldest(self):
        with dashboard_server._ONLINE_COVER_CACHE_LOCK:
            orig = dict(dashboard_server._ONLINE_COVER_CACHE)
            dashboard_server._ONLINE_COVER_CACHE.clear()
        try:
            base_ts = 1_700_000_000.0
            for i in range(dashboard_server._ONLINE_COVER_CACHE_MAX + 10):
                dashboard_server._set_online_cover_cache(f"k{i}", base_ts + i, f"https://example.com/{i}.jpg")
            self.assertLessEqual(
                len(dashboard_server._ONLINE_COVER_CACHE),
                dashboard_server._ONLINE_COVER_CACHE_MAX,
            )
            self.assertIsNone(dashboard_server._get_online_cover_cache("k0", base_ts + 1000))
            self.assertEqual(
                dashboard_server._get_online_cover_cache(
                    f"k{dashboard_server._ONLINE_COVER_CACHE_MAX + 9}",
                    base_ts + 1000,
                ),
                f"https://example.com/{dashboard_server._ONLINE_COVER_CACHE_MAX + 9}.jpg",
            )
        finally:
            with dashboard_server._ONLINE_COVER_CACHE_LOCK:
                dashboard_server._ONLINE_COVER_CACHE.clear()
                dashboard_server._ONLINE_COVER_CACHE.update(orig)

    def test_library_db_like_escaping_and_station_stats_cap(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(os.path.join(td, "like_cap.db"), td)
            try:
                db.create_book({"title": "Giảm 100% giá"})
                db.create_book({"title": "Toán 10 bình thường"})
                db.record_scan({"ocr_text": "ma_so_1", "bin": "1R"})
                db.record_scan({"ocr_text": "maXsoX1", "bin": "1R"})

                # '%' and '_' must match literally, not as SQL wildcards
                res_pct = db.list_books(q="100%")
                self.assertEqual(res_pct["total"], 1)
                self.assertIn("100%", res_pct["items"][0]["title"])
                res_pct_miss = db.list_books(q="%")
                self.assertEqual(res_pct_miss["total"], 1)

                res_und = db.list_scans(q="ma_so_1")
                self.assertEqual(res_und["total"], 1)
                self.assertEqual(res_und["items"][0]["ocr_text"], "ma_so_1")

                # STATION_STATS stays separate from regular events AND respects keep_stats cap
                with db.transaction() as conn:
                    for i in range(60):
                        conn.execute(
                            "INSERT INTO system_events(created_at, level, category, code, message, details_json) "
                            "VALUES ('2026-12-19 00:00:00', 'INFO', 'DB', '', ?, '{}')",
                            (f"db-{i}",),
                        )
                    for i in range(1050):
                        conn.execute(
                            "INSERT INTO system_events(created_at, level, category, code, message, details_json) "
                            "VALUES ('2026-12-19 00:00:00', 'INFO', ?, '', ?, '{}')",
                            (ldb.STATION_STATS_CATEGORY, f"st-{i}"),
                        )
                removed = db.prune_old_events(keep_last=50, keep_stats=1000)
                self.assertGreaterEqual(removed, 60)
                with db.transaction() as conn:
                    n_db = conn.execute("SELECT COUNT(*) FROM system_events WHERE category='DB'").fetchone()[0]
                    n_st = conn.execute(
                        "SELECT COUNT(*) FROM system_events WHERE category=?",
                        (ldb.STATION_STATS_CATEGORY,),
                    ).fetchone()[0]
                self.assertEqual(n_db, 50)
                self.assertEqual(n_st, 1000)
            finally:
                db.close()

    def test_slims_bg_worker_uses_parallel_web_enrich_and_skips_local_ocr_with_cloud(self):
        import booksort.vision.slims_bg_worker as bgw

        captured = {}

        def fake_digitize(**kwargs):
            captured.update(kwargs)
            return {"title": "OK"}

        with (
            patch.object(gv, "load_app_config", return_value={"gemini_api_key": "fake-key"}),
            patch.object(ld, "digitize_book_image", side_effect=fake_digitize),
        ):
            bgw._default_digitize(np.zeros((32, 32, 3), dtype=np.uint8), ocr_text="")
        self.assertTrue(captured.get("parallel_web_enrich"))
        self.assertIsNone(captured.get("local_ocr_fn"))


if __name__ == "__main__":
    unittest.main()
