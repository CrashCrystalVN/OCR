# -*- coding: utf-8 -*-
"""Kiểm thử kiến trúc Giai đoạn 2 (P1): Telemetry AI, Schema v6, sync_state incremental, /api/telemetry & ProcessManager."""

import os
import socket
import tempfile
import time
import unittest

from booksort.web import server_app as dash
from booksort.library import db as ldb
from booksort.core.telemetry import build_scan_telemetry, infer_tier_hit, summarize_telemetry
from booksort.runtime.process_manager import DashboardProcessManager


def _dummy_sleep_worker(host, port, data_dir, templates_dir=""):
    time.sleep(10)


class TestArchitectureP1(unittest.TestCase):
    def test_telemetry_inference_and_summary(self):
        self.assertEqual(infer_tier_hit("Cache pHash phiên"), "T0_PHASH")
        self.assertEqual(infer_tier_hit("Fast-Rule"), "T1_LOCAL")
        self.assertEqual(infer_tier_hit("Hybrid→OpenRouter"), "T2_CLOUD")
        self.assertEqual(infer_tier_hit("Mode 1 Strict"), "RULE")
        self.assertEqual(infer_tier_hit(""), "UNKNOWN")

        t0 = build_scan_telemetry({"via": "Cache pHash", "latency_ms": 6})
        self.assertEqual(t0, {"tier_hit": "T0_PHASH", "t0_ms": 6, "t1_ms": 0, "t2_ms": 0})

        summary = summarize_telemetry([
            {"via": "Cache pHash", "latency_ms": 5},
            {"via": "Fast-Rule", "latency_ms": 120},
            {"via": "Hybrid→OpenRouter", "latency_ms": 650},
            {"via": "Cache pHash", "latency_ms": 7},
        ])
        self.assertEqual(summary["total_scans"], 4)
        self.assertEqual(summary["tier_counts"]["T0_PHASH"], 2)
        self.assertEqual(summary["tier_counts"]["T1_LOCAL"], 1)
        self.assertEqual(summary["tier_counts"]["T2_CLOUD"], 1)
        self.assertEqual(summary["tier_rates_pct"]["T0_PHASH"], 50.0)
        self.assertGreater(summary["avg_latency_ms"], 0)
        self.assertGreaterEqual(summary["p95_latency_ms"], summary["p50_latency_ms"])
        self.assertGreater(summary["estimated_books_per_min"], 0)

    def test_library_db_schema_v6_telemetry_and_incremental_sync(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "p1.db"), base_dir=td)
            try:
                self.assertEqual(db.health_check()["schema_version"], 6)
                with db.transaction() as conn:
                    cols = {r["name"] for r in conn.execute("PRAGMA table_info(scans)").fetchall()}
                for c in ("tier_hit", "t0_ms", "t1_ms", "t2_ms"):
                    self.assertIn(c, cols)

                rec = db.record_scan({
                    "ocr_text": "Toán 10",
                    "bin": "1R",
                    "via": "Cache pHash",
                    "latency_ms": 8,
                })
                self.assertEqual(rec["tier_hit"], "T0_PHASH")
                self.assertEqual(rec["t0_ms"], 8)

                db.record_scan({
                    "ocr_text": "Vật Lí 11",
                    "bin": "2R",
                    "via": "OpenRouter (Decision-1)",
                    "latency_ms": 520,
                })
                summary = db.get_telemetry_summary(limit=100)
                self.assertEqual(summary["total_scans"], 2)
                self.assertEqual(summary["tier_counts"]["T0_PHASH"], 1)
                self.assertEqual(summary["tier_counts"]["T2_CLOUD"], 1)

                # Kiểm tra sync_legacy_files incremental với sync_state
                learn_path = os.path.join(td, "learned_books.json")
                with open(learn_path, "w", encoding="utf-8") as f:
                    f.write('{"known": {"mode1::toan10": {"text": "Toán 10", "bin": "1R", "mode": "mode1"}}}')

                res1 = db.sync_legacy_files()
                self.assertEqual(res1["learned"], 1)

                # Lần 2 không đổi file -> bỏ qua (0 imported)
                res2 = db.sync_legacy_files()
                self.assertEqual(res2["learned"], 0)

                # Cập nhật file -> sync lại
                time.sleep(0.02)
                with open(learn_path, "w", encoding="utf-8") as f:
                    f.write(
                        '{"known": {"mode1::toan10": {"text": "Toán 10", "bin": "1R", "mode": "mode1"}, '
                        '"mode1::ly11": {"text": "Vật Lí 11", "bin": "2R", "mode": "mode1"}}}'
                    )
                res3 = db.sync_legacy_files()
                self.assertEqual(res3["learned"], 1)
            finally:
                db.close()

    def test_dashboard_api_telemetry_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            db = ldb.LibraryDB(db_path=os.path.join(td, "web_p1.db"), base_dir=td)
            try:
                db.record_scan({"ocr_text": "Ngữ Văn 12", "bin": "PASS", "via": "Fast-Rule", "latency_ms": 95})
                app = dash.create_app(db=db)
                client = app.test_client()
                resp = client.get("/api/telemetry?limit=50")
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(data["total_scans"], 1)
                self.assertEqual(data["tier_counts"]["T1_LOCAL"], 1)
                self.assertEqual(data["sample_limit"], 50)
            finally:
                db.close()

    def test_dashboard_process_manager_lifecycle(self):
        # Tìm cổng trống để đảm bảo không đụng cổng 8080
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            free_port = s.getsockname()[1]

        mgr = DashboardProcessManager(worker_fn=_dummy_sleep_worker)
        try:
            url = mgr.start(host="127.0.0.1", port=free_port, data_dir="")
            self.assertEqual(url, f"http://127.0.0.1:{free_port}")
            self.assertTrue(mgr.is_running())
        finally:
            mgr.stop(timeout=2.0)
        self.assertFalse(mgr.is_running())


if __name__ == "__main__":
    unittest.main()
