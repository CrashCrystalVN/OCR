# -*- coding: utf-8 -*-
"""Offline unit tests for Single-Wave Hybrid SLiMS speed architecture."""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.vision import gemini_vision as gv
from booksort.vision.cover_index import LocalCoverIndex
from booksort.vision.slims_fast_extract import (
    extract_structured_fields_from_snippets,
    needs_llm_fallback,
)


class TestSlimsSpeedArchitecture(unittest.TestCase):
    def test_deterministic_extractor_parses_structured_fields_and_blocks_combo(self):
        snippets = [
            {
                "source": "Nhà Sách Tiki",
                "title": "Vật lí 10 - Kết nối tri thức với cuộc sống",
                "snippet": "ISBN: 978-604-0-31092-7 | Tác giả: Vũ Văn Hùng | Năm xuất bản: 2022 | Số trang: 136 trang | Kích thước: 19 x 26.5 cm | Giá bìa: 19.000đ",
                "link": "https://tiki.vn/vat-li-10-kntt-p12345.html",
            },
            {
                "source": "Nhà Sách Tiki",
                "title": "Combo 5 cuốn SGK lớp 10",
                "snippet": "Giá: 105.000đ | ISBN: 9786044532332",
                "link": "https://www.google.com/search?q=vat+li+10",
            },
        ]
        init = {
            "title": "Vật lí 10",
            "publisher": "Nhà xuất bản Giáo dục Việt Nam",
            "chuong_trinh": "ct2018",
            "la_sgk": True,
        }
        ext = extract_structured_fields_from_snippets(snippets, init)
        self.assertEqual(ext["isbn"], "9786040310927")
        self.assertEqual(ext["tac_gia_chinh"], "Vũ Văn Hùng")
        self.assertEqual(ext["nam_xb"], "2022")
        self.assertEqual(ext["so_trang"], "136")
        self.assertEqual(ext["kho_co_cm"], "19 x 26.5")
        self.assertEqual(ext["gia_bia"], "19000")
        self.assertEqual(ext["nguon_tra_cuu"], "https://tiki.vn/vat-li-10-kntt-p12345.html")
        self.assertFalse(needs_llm_fallback(ext, init, snippets))

    def test_deterministic_extractor_rejects_wrong_publisher_prefix_and_high_sgk_price(self):
        snippets = [
            {
                "source": "Web",
                "title": "Giải tích 12",
                "snippet": "ISBN: 9786044532332 | Giá: 118.000đ | Năm XB: 2012",
                "link": "https://www.google.com/search?q=giai+tich+12",
            }
        ]
        init = {
            "title": "Giải tích 12",
            "publisher": "Nhà xuất bản Giáo dục Việt Nam",
            "chuong_trinh": "ct2006",
            "la_sgk": True,
        }
        ext = extract_structured_fields_from_snippets(snippets, init)
        self.assertEqual(ext["isbn"], "")
        self.assertEqual(ext["gia_bia"], "")
        self.assertEqual(ext["nguon_tra_cuu"], "")
        self.assertEqual(ext["nam_xb"], "2012")

    def test_enrich_skips_second_llm_when_deterministic_complete(self):
        post_calls = []

        def fake_post(*args, **kwargs):
            post_calls.append(1)
            raise AssertionError("Không được gọi LLM thứ 2 khi snippet đã đủ trường cấu trúc")

        snippets = [
            {
                "source": "Tiki",
                "title": "Vật lí 10 - Kết nối tri thức với cuộc sống",
                "snippet": "ISBN: 978-604-0-31092-7 | Tác giả: Vũ Văn Hùng | Năm xuất bản: 2022 | Số trang: 136 trang | Kích thước: 19 x 26.5 cm | Giá bìa: 19.000đ",
                "link": "https://tiki.vn/vat-li-10-kntt-p12345.html",
            }
        ]
        res = gv.enrich_slims_with_web_search(
            None,
            initial_fields={
                "title": "Vật lí 10",
                "publisher": "Nhà xuất bản Giáo dục Việt Nam",
                "chuong_trinh": "ct2018",
                "la_sgk": True,
            },
            cfg={"cloud_provider": "gemini", "gemini_api_key": "fake-g", "openrouter_api_key": "fake-o"},
            post_fn=fake_post,
            search_backend="auto",
            bypass_cache=True,
            snippets=snippets,
        )
        self.assertTrue(res.get("ok"))
        self.assertTrue(str(res.get("via", "")).startswith("Deterministic"))
        self.assertEqual(len(post_calls), 0)
        self.assertEqual(res["fields"]["isbn"], "9786040310927")
        self.assertEqual(res["fields"]["gia_bia"], "19000")

    def test_hedged_vision_skips_openrouter_when_gemini_fast(self):
        called = []

        def fast_gm(*a, **kw):
            called.append("gemini")
            return {"ok": True, "fields": {"nhan_de": "Toán 10"}, "via": "Gemini (fast)", "t_api_ms": 10}

        def slow_or(*a, **kw):
            called.append("openrouter")
            return {"ok": True, "fields": {"nhan_de": "Toán 10 OR"}, "via": "OpenRouter", "t_api_ms": 10}

        cfg = {
            "cloud_provider": "gemini",
            "gemini_api_key": "fake-g",
            "openrouter_api_key": "fake-o",
            "slims_hedged_delay_s": 0.4,
        }
        with (
            patch.object(gv, "extract_slims_metadata_with_gemini", side_effect=fast_gm),
            patch.object(gv, "extract_slims_metadata_with_openrouter", side_effect=slow_or),
        ):
            res = gv.extract_slims_metadata(None, cfg=cfg, timeout=3.0)
        self.assertTrue(res["ok"])
        self.assertEqual(called, ["gemini"])

    def test_hedged_vision_fires_openrouter_when_gemini_slow(self):
        def slow_gm(*a, **kw):
            time.sleep(0.6)
            return {"ok": True, "fields": {"nhan_de": "Slow Gemini"}, "via": "Gemini (slow)", "t_api_ms": 600}

        def fast_or(*a, **kw):
            time.sleep(0.05)
            return {"ok": True, "fields": {"nhan_de": "Fast OR"}, "via": "OpenRouter (fast)", "t_api_ms": 50}

        cfg = {
            "cloud_provider": "gemini",
            "gemini_api_key": "fake-g",
            "openrouter_api_key": "fake-o",
            "slims_hedged_delay_s": 0.12,
        }
        with (
            patch.object(gv, "extract_slims_metadata_with_gemini", side_effect=slow_gm),
            patch.object(gv, "extract_slims_metadata_with_openrouter", side_effect=fast_or),
        ):
            t0 = time.perf_counter()
            res = gv.extract_slims_metadata(None, cfg=cfg, timeout=3.0)
            elapsed = time.perf_counter() - t0
        self.assertTrue(res["ok"])
        self.assertEqual(res["fields"]["nhan_de"], "Fast OR")
        self.assertLess(elapsed, 0.55)

    def test_local_cover_index_matches_brightened_cover_and_distinguishes_grades(self):
        p10 = Path(ROOT) / "seed_covers" / "hts_043.png"
        p11 = Path(ROOT) / "seed_covers" / "hts_051.png"
        if not (p10.is_file() and p11.is_file()):
            self.skipTest("Thiếu ảnh seed_covers")
        im10 = cv2.imdecode(np.fromfile(str(p10), dtype=np.uint8), cv2.IMREAD_COLOR)
        im11 = cv2.imdecode(np.fromfile(str(p11), dtype=np.uint8), cv2.IMREAD_COLOR)
        idx = LocalCoverIndex()
        self.assertTrue(idx.add_entry(im10, {"title": "Vật lí 10"}))
        self.assertTrue(idx.add_entry(im11, {"title": "Vật lí 11"}))

        # Brighten + mild JPEG compression simulating webcam shot
        noisy10 = np.clip(im10.astype(np.float32) * 1.08 + 8, 0, 255).astype(np.uint8)
        hit = idx.match(noisy10)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["title"], "Vật lí 10")
        self.assertGreaterEqual(hit["inliers"], 18)

    def test_audit1_sgk_shipping_discount_price_blocked_and_unlabeled_cap_32k(self):
        # Miễn phí ship 50.000đ / Giảm 35.000đ không được lọt thành giá bìa; nếu có Giá bìa thật sau đó vẫn lấy đúng
        snippets_ship_then_real = [
            {
                "source": "Web",
                "title": "Ngữ văn 10 - Kết nối tri thức",
                "snippet": "Miễn phí ship đơn từ 50.000đ | Giảm ngay 35.000đ | Giá bìa: 18.000đ",
                "link": "https://nhasach.vn/ngu-van-10",
            }
        ]
        init = {
            "title": "Ngữ văn 10",
            "publisher": "Nhà xuất bản Giáo dục Việt Nam",
            "chuong_trinh": "ct2018",
            "bo_sach": "Kết nối tri thức",
            "la_sgk": True,
        }
        ext = extract_structured_fields_from_snippets(snippets_ship_then_real, init)
        self.assertEqual(ext["gia_bia"], "18000")

        # Snippet chỉ có giá không nhãn 49.000đ (trên ngưỡng 32k cho SGK không nhãn) -> chặn
        snippets_unlabeled_49k = [
            {
                "source": "Web",
                "title": "Địa lí 10 - Kết nối tri thức",
                "snippet": "Sách mới 49.000đ giao nhanh",
                "link": "https://nhasach.vn/dia-li-10",
            }
        ]
        ext2 = extract_structured_fields_from_snippets(snippets_unlabeled_49k, init)
        self.assertEqual(ext2["gia_bia"], "")

        # _sanitize_web_enrich_fields cũng chặn shipping 50k & unlabeled 49k
        san = gv._sanitize_web_enrich_fields(
            {"gia_bia": "50000"},
            [{"title": "Ngữ văn 10", "snippet": "Miễn phí ship đơn từ 50.000đ"}],
            init,
            used_live_search=False,
        )
        self.assertEqual(san["gia_bia"], "")

    def test_audit2_ct2018_series_isbn_requires_series_or_author_confirmation(self):
        # Snippet không ghi tên bộ sách hay tác giả -> KHÔNG được gán ISBN cho Toán 10 CTST
        ambiguous_snippets = [
            {
                "source": "Serper",
                "title": "Toán 10",
                "snippet": "Sách giáo khoa Toán 10 | ISBN: 978-604-0-32014-8 | Năm XB: 2022",
                "link": "https://example.vn/toan-10",
            }
        ]
        init_ctst = {
            "title": "Toán 10",
            "publisher": "Nhà xuất bản Giáo dục Việt Nam",
            "chuong_trinh": "ct2018",
            "bo_sach": "Chân trời sáng tạo",
            "author": "Trần Nam Dũng",
            "la_sgk": True,
        }
        ext_amb = extract_structured_fields_from_snippets(ambiguous_snippets, init_ctst)
        self.assertEqual(ext_amb["isbn"], "")

        # _sanitize_web_enrich_fields cũng từ chối ISBN không xác nhận bộ sách
        san_amb = gv._sanitize_web_enrich_fields(
            {"isbn": "9786040320148"},
            ambiguous_snippets,
            init_ctst,
            used_live_search=False,
        )
        self.assertEqual(san_amb["isbn"], "")

        # Snippet có nhắc tên bộ sách (hoặc tác giả chủ biên) -> chấp nhận
        confirmed_snippets = [
            {
                "source": "Serper",
                "title": "Toán 10 - Chân trời sáng tạo",
                "snippet": "ISBN: 978-604-0-32014-8 | Tác giả: Trần Nam Dũng",
                "link": "https://example.vn/toan-10-ctst",
            }
        ]
        ext_ok = extract_structured_fields_from_snippets(confirmed_snippets, init_ctst)
        self.assertEqual(ext_ok["isbn"], "9786040320148")

    def test_audit3_homography_validation_and_alignment_failed_no_false_damage(self):
        import tempfile
        from booksort.library import condition_compare as bcc

        # 1. Ma trận phóng đại 4x hoặc lật ngược bị _is_valid_homography từ chối
        H_bad_scale = np.array([[3.0, 0.0, 0.0], [0.0, 3.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
        H_bad_flip = np.array([[-1.0, 0.0, 200.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
        H_good = np.eye(3, dtype=np.float32)
        self.assertFalse(bcc._is_valid_homography(H_bad_scale, 200, 300))
        self.assertFalse(bcc._is_valid_homography(H_bad_flip, 200, 300))
        self.assertTrue(bcc._is_valid_homography(H_good, 200, 300))

        # 2. Khi homography_ok=False trên ảnh lệch góc -> alignment_failed=True và KHÔNG gắn "Rách / Hư hại"
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "b1.jpg")
            p2 = os.path.join(td, "b2.jpg")
            im1 = np.full((320, 240, 3), (220, 210, 200), dtype=np.uint8)
            im2 = np.full((320, 240, 3), (40, 50, 180), dtype=np.uint8)
            cv2.imwrite(p1, im1)
            cv2.imwrite(p2, im2)
            with patch.object(bcc, "_align_images", return_value=(cv2.resize(im2, (520, 693)), False, None)):
                res = bcc.compare_book_condition(p1, p2)
        self.assertTrue(res["ok"])
        self.assertTrue(res["alignment_failed"])
        self.assertFalse(res["homography_aligned"])
        self.assertNotIn("Rách", res["suggested_condition"])
        self.assertIn("kiểm tra thủ công", res["suggested_condition"].lower())

    def test_audit4_tiki_inflight_dedup_coalesces_concurrent_calls(self):
        import concurrent.futures
        from booksort.data import book_lookup as bl

        bl._TIKI_SEARCH_MEM.clear()
        calls = []

        class _FakeResp:
            status_code = 200

            def json(self):
                return {"data": [{"id": 1, "name": "Toán 10 Kết nối tri thức", "price": 19000}]}

        def slow_get(url, headers=None, timeout=1.3):
            calls.append(url)
            time.sleep(0.08)
            return _FakeResp()

        with patch.object(bl._HTTP_SESSION, "get", side_effect=slow_get):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(bl._tiki_api_search_raw, "Toán 10", 6, 1.3, None, None)
                f2 = pool.submit(bl._tiki_api_search_raw, "Toán 10", 4, 1.3, None, None)
                r1 = f1.result()
                r2 = f2.result()

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(r1), 1)
        self.assertEqual(len(r2), 1)


if __name__ == "__main__":
    unittest.main()
