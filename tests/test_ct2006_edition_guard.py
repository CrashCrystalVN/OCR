import unittest
import numpy as np

from booksort.library import digitization as ld
from booksort.library import slims_exporter as sx


class TestCt2006AndReprintEditionGuard(unittest.TestCase):
    def test_ct2006_vat_li_10_not_hijacked_by_kntt_invoice(self):
        fake_img = np.full((240, 180, 3), 200, dtype=np.uint8)

        def fake_vision(_im):
            return {
                "ok": True,
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "la_sgk": True,
                    "bo_sach": "",
                    "chuong_trinh": "ct2006",
                    "nha_xb": "Nhà xuất bản Giáo dục Việt Nam",
                },
                "via": "mock",
                "t_api_ms": 10,
            }

        info = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
        )
        self.assertFalse(info["matched_invoice"])
        self.assertTrue(info["edition_mismatch"])
        self.assertEqual(info["author"], "Lương Duyên Bình")
        self.assertEqual(info["author_source"], "ct2006_sgk")
        self.assertEqual(info["price_vnd"], "")

    def test_ct2006_dai_so_10_standard_and_advanced_authors(self):
        self.assertIsNone(sx.match_scanned_book_to_invoice("Đại số 10", sx.INVOICE_00013695_ITEMS))
        self.assertIsNone(sx.match_scanned_book_to_invoice("Hình học 11", sx.INVOICE_00013695_ITEMS))

        info_std = ld.digitize_book_image(
            ocr_text="Đại số 10",
            invoice_items=sx.INVOICE_00013695_ITEMS,
        )
        self.assertFalse(info_std["matched_invoice"])
        self.assertEqual(info_std["author"], "Trần Văn Hạo")

        info_nc = ld.digitize_book_image(
            ocr_text="Đại số 10 Nâng cao",
            invoice_items=sx.INVOICE_00013695_ITEMS,
        )
        self.assertFalse(info_nc["matched_invoice"])
        self.assertEqual(info_nc["author"], "Đoàn Quỳnh")

    def test_pre_reprint_low_cover_similarity_rejects_store_price(self):
        fake_img = np.full((240, 180, 3), 180, dtype=np.uint8)

        def fake_vision(_im):
            return {
                "ok": True,
                "fields": {
                    "nhan_de": "Dế Mèn phiêu lưu ký",
                    "tac_gia_chinh": "Tô Hoài",
                    "nha_xb": "Nhà xuất bản Kim Đồng",
                    "la_sgk": False,
                },
                "via": "mock",
                "t_api_ms": 10,
            }

        def fake_lookup_low_sim(_q, **_kw):
            return {
                "found": True,
                "title": "Dế Mèn phiêu lưu ký (Tái bản 2025)",
                "author": "Tô Hoài",
                "publisher": "Nhà xuất bản Kim Đồng",
                "price_vnd": 95000,
                "price_source": "Nhà Sách Tiki",
                "web_match_source": "Nhà Sách Tiki",
                "cover_similarity": 0.22,
            }

        info_low = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            lookup_fn=fake_lookup_low_sim,
            invoice_items=None,
        )
        self.assertEqual(info_low["price_vnd"], "")
        self.assertIn("giá bìa", info_low["edition_warning"].lower())

        def fake_lookup_high_sim(_q, **_kw):
            d = fake_lookup_low_sim(_q)
            d["cover_similarity"] = 0.68
            return d

        info_hi = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            lookup_fn=fake_lookup_high_sim,
            invoice_items=None,
        )
        self.assertEqual(info_hi["price_vnd"], 95000)

    def test_lookup_and_web_enrich_run_in_parallel_once(self):
        import time

        fake_img = np.full((120, 90, 3), 210, dtype=np.uint8)
        calls = {"lookup": 0, "web": 0}

        def fake_vision(_im):
            return {
                "ok": True,
                "fields": {"nhan_de": "Đắc Nhân Tâm", "la_sgk": False},
                "via": "mock",
                "t_api_ms": 5,
            }

        def slow_lookup(_q, **_kw):
            calls["lookup"] += 1
            time.sleep(0.25)
            return {"found": True, "publisher": "NXB Tổng hợp TP.HCM"}

        def slow_web(_im, _init):
            calls["web"] += 1
            time.sleep(0.25)
            return {
                "ok": True,
                "via": "mock_web",
                "fields": {"tac_gia_chinh": "Dale Carnegie", "nam_xb": "2020", "so_trang": "320"},
            }

        t0 = time.perf_counter()
        info = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            lookup_fn=slow_lookup,
            web_enrich_fn=slow_web,
            invoice_items=None,
            parallel_web_enrich=True,
        )
        elapsed = time.perf_counter() - t0
        self.assertEqual(calls["lookup"], 1)
        self.assertEqual(calls["web"], 1)
        self.assertLess(elapsed, 0.45)
        self.assertEqual(info["author"], "Dale Carnegie")
        self.assertEqual(info["publish_year"], "2020")
        self.assertEqual(info["page_count"], "320")

    def test_cover_dhash_cache_hits_on_repeat_scan(self):
        ld.clear_slims_cover_cache()
        rng = np.random.default_rng(42)
        textured = rng.integers(20, 235, size=(180, 140, 3), dtype=np.uint8)
        calls = {"vis": 0}

        def fake_vision(_im):
            calls["vis"] += 1
            return {
                "ok": True,
                "fields": {
                    "nhan_de": "Nhà Giả Kim",
                    "tac_gia_chinh": "Paulo Coelho",
                    "nha_xb": "NXB Văn Học",
                    "nam_xb": "2020",
                    "gia_bia": "79000",
                    "la_sgk": False,
                },
                "via": "mock",
                "t_api_ms": 12,
            }

        res1 = ld.digitize_book_image(
            img_bgr=textured,
            vision_fn=fake_vision,
            invoice_items=None,
            next_dkcb_seq=1,
            use_cover_cache=True,
        )
        res2 = ld.digitize_book_image(
            img_bgr=textured.copy(),
            vision_fn=fake_vision,
            invoice_items=None,
            next_dkcb_seq=2,
            use_cover_cache=True,
        )
        self.assertEqual(calls["vis"], 1)
        self.assertTrue(res2.get("cache_hit"))
        self.assertEqual(res2.get("dkcb_scanned"), "GK00002")
        self.assertEqual(res2.get("title"), res1.get("title"))

    def test_barcode_fast_path_skips_cloud_vision(self):
        from unittest.mock import patch

        fake_img = np.full((120, 90, 3), 200, dtype=np.uint8)
        calls = {"vis": 0}

        def fake_vision(_im):
            calls["vis"] += 1
            return {"ok": True, "fields": {}}

        def fake_lookup(q, **_kw):
            return {
                "found": True,
                "title": "Dế Mèn Phiêu Lưu Ký",
                "author": "Tô Hoài",
                "publisher": "NXB Kim Đồng",
                "isbn": "9786042123457",
            }

        with patch.object(ld, "decode_isbn_barcode", return_value={"raw": "9786042123457", "type": "isbn13", "isbn": "9786042123457", "dkcb": ""}):
            info = ld.digitize_book_image(
                img_bgr=fake_img,
                vision_fn=fake_vision,
                lookup_fn=fake_lookup,
                invoice_items=None,
            )
        self.assertEqual(calls["vis"], 0)
        self.assertEqual(info["vision_via"], "ISBN Barcode Fast-Path")
        self.assertEqual(info["title"], "Dế Mèn Phiêu Lưu Ký")

    def test_progressive_on_partial_fires_before_lookup_and_pool_has_6_workers(self):
        from booksort.vision.slims_bg_worker import get_slims_bg_pool

        pool = get_slims_bg_pool()
        self.assertEqual(pool.max_workers, 6)

        events = []

        def fake_vision(_im):
            return {"ok": True, "fields": {"nhan_de": "Sapiens", "la_sgk": False}, "via": "mock", "t_api_ms": 5}

        def slow_lookup(_q, **_kw):
            events.append("lookup")
            return {"found": True, "author": "Yuval Noah Harari"}

        ld.digitize_book_image(
            img_bgr=np.full((80, 80, 3), 180, dtype=np.uint8),
            vision_fn=fake_vision,
            lookup_fn=slow_lookup,
            invoice_items=None,
            on_partial=lambda p: events.append(("partial", p.get("title"))),
        )
        self.assertEqual(events[0], ("partial", "Sapiens"))
        self.assertIn("lookup", events)

    def test_canonicalize_ocr_title_and_bg_sub_roi(self):
        from booksort.ocr import core as core

        self.assertEqual(
            core.canonicalize_ocr_title("tiếng anh suces sachhocsinh 10"),
            "Tiếng Anh 10 - Global Success (Sách học sinh)",
        )
        self.assertEqual(
            core.canonicalize_ocr_title("vatly 11 ketnoitrithuc"),
            "Vật lí 11 (Kết nối tri thức)",
        )

        # Tạo nền băng tải xanh lá & đặt 1 cuốn sách màu tối ở giữa
        bg = np.full((360, 640, 3), (70, 145, 55), dtype=np.uint8)
        frame = bg.copy()
        frame[80:290, 210:420] = (35, 35, 45)
        box = core.find_book_roi_bg_sub(frame, bg)
        self.assertIsNotNone(box)
        bx, by, bw, bh = box
        self.assertAlmostEqual(bx, 210, delta=15)
        self.assertAlmostEqual(by, 80, delta=15)
        self.assertAlmostEqual(bw, 210, delta=25)
        self.assertAlmostEqual(bh, 210, delta=25)

    def test_ct2018_without_bo_sach_not_misclassified_as_ct2006(self):
        fake_img = np.full((240, 180, 3), 200, dtype=np.uint8)

        def fake_vision(_im):
            return {
                "ok": True,
                "fields": {
                    "nhan_de": "Hóa học 10",
                    "lop": "10",
                    "la_sgk": True,
                    "bo_sach": "",
                    "chuong_trinh": "",
                },
                "via": "mock",
                "t_api_ms": 10,
            }

        info = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
        )
        self.assertTrue(info["matched_invoice"])
        self.assertFalse(info["edition_mismatch"])
        self.assertEqual(info["price_vnd"], 14900)
        self.assertEqual(info["author"], "Lê Kim Long")

    def test_ct2018_vat_li_with_kntt_author_overrides_false_ct2006_prompt(self):
        fake_img = np.full((240, 180, 3), 200, dtype=np.uint8)

        def fake_vision(_im):
            return {
                "ok": True,
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "la_sgk": True,
                    "bo_sach": "",
                    "chuong_trinh": "ct2006",
                    "tac_gia_chinh": "Vũ Văn Hùng",
                },
                "via": "mock",
                "t_api_ms": 10,
            }

        info = ld.digitize_book_image(
            img_bgr=fake_img,
            vision_fn=fake_vision,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
        )
        self.assertTrue(info["matched_invoice"])
        self.assertFalse(info["edition_mismatch"])
        self.assertEqual(info["price_vnd"], 17100)
        self.assertEqual(info["author"], "Vũ Văn Hùng")


if __name__ == "__main__":
    unittest.main()
