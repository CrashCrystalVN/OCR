# -*- coding: utf-8 -*-
"""Kiểm thử hồi quy cho các thuật toán phân loại/đối soát/hợp nhất."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from booksort.ocr import core as core
from booksort.library import slims_exporter as sx


class TestAlgorithmCore(unittest.TestCase):
    def test_invoice_curriculum_guard_is_symmetric(self):
        old_item = {"raw_title": "Đại số 10", "code": "OLD10", "price": 9000, "qty": 1}
        new_item = {"raw_title": "Toán 10 Kết nối tri thức", "code": "NEW10", "price": 15000, "qty": 1}
        # Truy vấn mới (CT2018) không được khớp mục CT2006
        self.assertIsNone(sx.match_scanned_book_to_invoice("Toán 10 Kết nối tri thức", [old_item]))
        self.assertEqual(sx.match_scanned_book_to_invoice("Đại số 10", [old_item])["code"], "OLD10")
        # Truy vấn CT2006 không được khớp mục mới
        self.assertIsNone(sx.match_scanned_book_to_invoice("Đại số 10", [new_item]))
        self.assertEqual(sx.match_scanned_book_to_invoice("Toán 10 Kết nối tri thức", [new_item])["code"], "NEW10")

    def test_mode1_rejects_atlas_story_even_with_grade_subject(self):
        self.assertEqual(core.fast_rule("Toán 10", "mode1")[0], "1R")
        for title in ("Atlat Địa lí 10", "Atlas Địa lí 12", "Truyện tranh Vật lí 12"):
            res = core.fast_rule(title, "mode1")
            self.assertIsNotNone(res, title)
            self.assertEqual(res[0], "REJECT", f"{title} -> {res}")

    def test_visual_fusion_does_not_override_conflicting_grade(self):
        # OCR đã đọc lớp 9 (REJECT) thì bìa visual lớp 10 không được phép ghi đè
        txt, cf, used = core.fuse_ocr_and_visual_cover(
            "Toán 9", 0.90, {"title": "Toán 10", "conf": 0.95}, mode_key="mode1"
        )
        self.assertFalse(used)
        self.assertEqual(txt, "Toán 9")
        # Trường hợp OCR mơ hồ vẫn được bổ sung từ visual
        txt2, _, used2 = core.fuse_ocr_and_visual_cover(
            "ourarhhh va 11", 0.25, {"title": "Giáo dục quốc phòng và an ninh", "conf": 0.90}, mode_key="mode1"
        )
        self.assertTrue(used2)
        self.assertEqual(txt2, "Giáo dục quốc phòng và an ninh 11")

    def test_mode3_rule_description_quantity_not_treated_as_grade(self):
        rules = {
            "bin1_name": "Ngăn Toán", "bin1_desc": "Sách Toán, bộ 10 cuốn",
            "bin2_name": "Ngăn Toán 2", "bin2_desc": "Sách Toán",
            "bin3_name": "Khác", "bin3_desc": "Sách khác",
            "extra_prompt": "",
        }
        # "bộ 10 cuốn" trong mô tả không được biến thành điều kiện chỉ nhận lớp 10
        res = core.fast_rule_2servo("Toán 11", "mode3", custom_rules=rules)
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "1R")

    def test_mode1_price_not_grade_and_atlas_rejected(self):
        # "10.000 đ" không được hiểu là lớp 10
        res_price = core.fast_rule_2servo("Toán 10.000 đ", "mode1")
        self.assertTrue(res_price is None or res_price[0] != "1R")
        res_atlas = core.fast_rule_2servo("Atlat Địa lí 10", "mode1")
        self.assertIsNotNone(res_atlas)
        self.assertEqual(res_atlas[0], "REJECT")

    def test_mode6_strict_grade_requires_detected_grade(self):
        rules = {
            "active_class": "10/1",
            "classes": {"10/1": {"grade": "10", "bin1_subject": "Toán", "bin1_target": 2, "bin2_subject": "Vật Lí", "bin2_target": 2, "bin3_subject": "Hóa Học", "bin3_target": 2}},
            "done": {"10/1": {}},
            "strict_grade": True,
        }
        res = core.fast_rule_2servo("Toán", "mode6", class_rules=rules)
        self.assertTrue(res is None or res[0] not in ("1R", "2R", "PASS"))

    def test_mode6_done_preserves_custom_subject_key(self):
        rules = {
            "active_class": "10/1",
            "classes": {"10/1": {"grade": "10", "bin1_subject": "Vật Lí", "bin1_target": 2, "bin2_subject": "Hóa Học", "bin2_target": 2, "bin3_subject": "Toán", "bin3_target": 2}},
            "done": {"10/1": {"Chủ Đề Đặc Biệt": 3, "Vật Lý": 1}},
        }
        norm = core.normalize_class_quota_rules(rules)
        done = norm["done"]["10/1"]
        self.assertEqual(done.get("Chủ Đề Đặc Biệt"), 3)
        self.assertEqual(done.get("Vật Lí"), 1)


if __name__ == "__main__":
    unittest.main()
