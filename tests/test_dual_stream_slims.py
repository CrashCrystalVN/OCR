# -*- coding: utf-8 -*-
"""Kiểm thử luồng kép: Băng tải thời gian thực + Biên mục Full SLiMS chạy nền."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import tempfile
import threading
import time
import unittest

from flask import Flask
import numpy as np

from booksort.vision.classification_mixin import ClassificationPipelineMixin
from booksort.vision.slims_bg_worker import BackgroundSlimsPool
from booksort.web.telemetry_bp import create_telemetry_blueprint
from booksort.library import db as ldb


class TestDualStreamSlims(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="dual_slims_test_")
        self.db_path = os.path.join(self.tmp_dir, "test_library.db")
        self.db = ldb.LibraryDB(db_path=self.db_path, base_dir=self.tmp_dir)

    def tearDown(self):
        try:
            self.db.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_background_slims_pool_parallel_and_db_update(self):
        scan_ids = []
        for i in range(6):
            rec = self.db.record_scan({
                "scan_uid": f"20261209_000{i+1}",
                "scanned_at": "2026-12-09 06:30:00",
                "ocr_text": f"Sách thử nghiệm {i+1}",
                "bin": "1R",
                "via": "Tier 1",
                "ocr_conf": 0.92,
                "latency_ms": 180,
                "mode_key": "mode1",
                "engine": "hybrid",
            })
            scan_ids.append(rec["id"])

        def _fake_digitize(img_bgr, ocr_text=""):
            time.sleep(0.06)
            return {
                "title": f"{ocr_text} (Full)",
                "author": "Nguyễn Nhật Ánh",
                "co_authors": "",
                "publisher": "Nhà xuất bản Trẻ",
                "publish_year": "2024",
                "ddc": "895.922",
                "bbk_code": "8",
                "isbn": "9786041123456",
                "price_vnd": 85000,
                "shelf_location": "Kệ DDC 895.922",
                "shelf_location_detail": "Kệ B1 · Tầng 1 · Ô 1 (Khu B · Tham khảo)",
                "slims_record": {"title": ocr_text, "ddc": "895.922"},
                "isbd_card": "ISBD OK",
                "marc21_mrk": "=245 10$aTest",
            }

        pool = BackgroundSlimsPool(
            max_workers=4,
            max_pending=16,
            digitize_fn=_fake_digitize,
            db_getter=lambda: self.db,
        )
        done_ev = threading.Event()
        done_count = {"n": 0}
        lock = threading.Lock()

        def _on_done(_meta):
            with lock:
                done_count["n"] += 1
                if done_count["n"] >= 6:
                    done_ev.set()

        img = np.zeros((120, 120, 3), dtype=np.uint8)
        t0 = time.perf_counter()
        for i, sid in enumerate(scan_ids):
            ok = pool.submit_scan(sid, f"20261209_000{i+1}", img, ocr_text=f"Sách {i+1}", on_done=_on_done)
            self.assertTrue(ok)
        submit_ms = (time.perf_counter() - t0) * 1000
        self.assertLess(submit_ms, 80.0)

        self.assertTrue(done_ev.wait(timeout=4.0))
        st = pool.get_stats()
        self.assertEqual(st["completed"], 6)
        self.assertEqual(st["failed"], 0)
        self.assertEqual(st["dropped"], 0)

        for sid in scan_ids:
            detail = self.db.get_scan_detail(sid)
            self.assertIsNotNone(detail)
            meta = detail.get("metadata") or {}
            self.assertTrue(meta.get("slims_enriched"))
            self.assertEqual(meta.get("author"), "Nguyễn Nhật Ánh")
            self.assertEqual(meta.get("publisher"), "Nhà xuất bản Trẻ")
            self.assertEqual(meta.get("ddc"), "895.922")
            self.assertEqual(detail.get("shelf_location"), "Kệ B1 · Tầng 1 · Ô 1 (Khu B · Tham khảo)")

        pool.shutdown(wait=True)
        self.assertFalse(pool.submit_scan(scan_ids[0], "after_close", img))

    def test_background_slims_pool_backpressure_limit(self):
        gate = threading.Event()

        def _slow_digitize(img_bgr, ocr_text=""):
            gate.wait(timeout=1.5)
            return {"title": ocr_text}

        pool = BackgroundSlimsPool(
            max_workers=1,
            max_pending=4,
            digitize_fn=_slow_digitize,
            db_getter=lambda: self.db,
        )
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        accepted = [pool.submit_scan(0, f"u{i}", img, f"T{i}") for i in range(8)]
        self.assertEqual(sum(1 for x in accepted if x), 4)
        self.assertEqual(pool.get_stats()["dropped"], 4)
        gate.set()
        pool.shutdown(wait=True)

    def test_parallel_cloud_with_phash_cache_hit_and_miss(self):
        class _DummyPipeline(ClassificationPipelineMixin):
            def __init__(self, cache_hit):
                self._cloud_pool = ThreadPoolExecutor(max_workers=2)
                self.ai_engine = "gemini"
                self.enable_phash_cache = True
                self.cam_run = False
                self.active_mode = "mode1"
                self.custom_rules = {}
                self.default_bin = "PASS"
                self.gemini_timeout = 5.0
                self._cache_hit = cache_hit

            def _lookup_vision_cache(self, frame, custom_roi=None):
                return {"bin": "1R", "text": "Toán 10"} if self._cache_hit else None

            def _classify_cloud_vision(self, *a, **kw):
                return {"ok": True, "route": "1R", "text": "Vật lí 10"}

        img = np.zeros((100, 100, 3), dtype=np.uint8)
        p_hit = _DummyPipeline(cache_hit=True)
        self.assertIsNone(p_hit._maybe_submit_parallel_cloud(img, 0.0))
        p_hit._cloud_pool.shutdown(wait=True)

        p_miss = _DummyPipeline(cache_hit=False)
        bundle = p_miss._maybe_submit_parallel_cloud(img, 0.0)
        self.assertIsNotNone(bundle)
        fut = bundle[0]
        self.assertTrue(fut.result(timeout=2.0)["ok"])
        p_miss._cloud_pool.shutdown(wait=True)

    def test_telemetry_slims_bg_status_endpoint(self):
        app = Flask(__name__)
        app.register_blueprint(create_telemetry_blueprint(self.db))
        client = app.test_client()
        resp = client.get("/api/slims_bg_status")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data.decode("utf-8"))
        self.assertTrue(data.get("ok"))
        for k in ("queued", "in_flight", "completed", "failed", "avg_ms", "max_workers"):
            self.assertIn(k, data)


if __name__ == "__main__":
    unittest.main()
