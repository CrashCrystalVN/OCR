import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from booksort.data import book_lookup as bl


def _mk_resp(status=200, json_data=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.json.return_value = json_data if json_data is not None else {}
    return r


SAMPLE_PPDVN_HTML = """
<html><body>
<table>
  <tr><th>STT</th><th>ISBN</th><th>Tên</th><th>Tác giả</th><th>Dịch</th><th>SL</th><th>Tự XB</th><th>Đối tác</th><th>Số ĐKXB</th></tr>
  <tr>
    <td>1</td>
    <td>978-604-0-47990-7</td>
    <td>Chuyên đề học tập Ngữ văn 10</td>
    <td>Bộ Giáo dục và Đào tạo</td>
    <td></td>
    <td>1000000</td>
    <td>x</td>
    <td></td>
    <td>4413-2026/CXBTV/17-1940/GD</td>
  </tr>
</table>
</body></html>
"""


class TestBookLookup(unittest.TestCase):
    def test_decode_ppdvn_publisher(self):
        self.assertEqual(bl.decode_ppdvn_publisher("4413-2026/CXBTV/17-1940/GD"), "NXB Giáo Dục Việt Nam")
        self.assertEqual(bl.decode_ppdvn_publisher("1234-2026/CXBIPH/1-2/KĐ"), "NXB Kim Đồng")
        self.assertEqual(bl.decode_ppdvn_publisher("3652-2026/CXBIPH/1-275/ĐHQGHN"), "NXB Đại học Quốc gia Hà Nội")
        self.assertEqual(bl.decode_ppdvn_publisher("4556-2026/CXBTV/2-144/TrT"), "NXB Tri Thức")

    def test_merged_google_books_primary_and_ppdvn_vn_verify_with_cache(self):
        with tempfile.TemporaryDirectory() as td:
            cache = bl.BookMetadataCache(os.path.join(td, "cache.json"))

            def fake_gb(url, params=None, timeout=None):
                return _mk_resp(200, {
                    "items": [{
                        "volumeInfo": {
                            "title": "Chuyên đề học tập Ngữ văn 10",
                            "authors": ["Bùi Mạnh Hùng"],
                            "publisher": "Giáo Dục",
                            "categories": ["Education", "Literature"],
                            "description": "Sách giáo khoa Ngữ văn lớp 10 chương trình mới.",
                            "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9786040479907"}],
                        },
                        "saleInfo": {"listPrice": {"amount": 25000, "currencyCode": "VND"}},
                    }]
                })

            def fake_pp(url, params=None, headers=None, timeout=None, verify=False):
                return _mk_resp(200, text=SAMPLE_PPDVN_HTML)

            meta = bl.lookup_book_metadata(
                "Chuyên đề học tập Ngữ văn 10", google_books_api_key="AIzaTestGB", cache=cache,
                gb_get_fn=fake_gb, ppdvn_get_fn=fake_pp,
            )
            self.assertTrue(meta["found"])
            self.assertTrue(meta["ppdvn_verified"])
            self.assertEqual(meta["sources"], ["google_books", "ppdvn"])
            self.assertEqual(meta["publisher"], "NXB Giáo Dục Việt Nam")
            self.assertEqual(meta["isbn"], "978-604-0-47990-7")
            self.assertEqual(meta["categories"], ["Education", "Literature"])
            self.assertEqual(meta["price"], 25000)

            # Second call hits local cache immediately without calling network
            meta2 = bl.lookup_book_metadata(
                "Chuyên đề học tập Ngữ văn 10", cache=cache,
                gb_get_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("Should use cache")),
                ppdvn_get_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("Should use cache")),
            )
            self.assertTrue(meta2["from_cache"])
            self.assertEqual(meta2["publisher"], "NXB Giáo Dục Việt Nam")

    def test_mode3_price_publisher_genre_and_content_rules(self):
        # 1. Price range rules
        price_rules = {
            "bin1_name": "Sách giá rẻ", "bin1_desc": "Giá dưới 50.000đ (< 50k)",
            "bin2_name": "Sách tầm trung", "bin2_desc": "Từ 50.000đ đến 100.000đ",
            "bin3_name": "Sách cao cấp", "bin3_desc": "Trên 100.000đ",
        }
        self.assertEqual(bl.evaluate_mode3_with_metadata("Giá bìa: 35.000đ", None, price_rules)[0], "1R")
        self.assertEqual(bl.evaluate_mode3_with_metadata("Đắc Nhân Tâm 86.000 VNĐ", None, price_rules)[0], "2R")
        self.assertEqual(
            bl.evaluate_mode3_with_metadata("Clean Code", {"found": True, "price": 150000, "currency": "VND"}, price_rules)[0],
            "PASS",
        )

        # 2. Publisher (PPDVN verified) & Genre/Content (Google Books)
        pub_rules = {
            "bin1_name": "NXB Giáo Dục", "bin1_desc": "NXB Giáo Dục Việt Nam",
            "bin2_name": "Sách Lập Trình & Kinh Tế", "bin2_desc": "Programming, Business, Self-Help",
            "bin3_name": "Khác", "bin3_desc": "Các thể loại khác",
        }
        meta_gd = {"found": True, "ppdvn_verified": True, "publisher": "NXB Giáo Dục Việt Nam", "title": "Toán 10"}
        self.assertEqual(bl.evaluate_mode3_with_metadata("Toán 10", meta_gd, pub_rules)[0], "1R")

        meta_prog = {"found": True, "ppdvn_verified": False, "categories": ["Computers", "Programming"], "title": "Python Crash Course"}
        self.assertEqual(bl.evaluate_mode3_with_metadata("Python Crash Course", meta_prog, pub_rules)[0], "2R")

    def test_mode3_edge_cases_negation_word_boundary_bin_position_and_language(self):
        import types
        from booksort.ocr import core as core
        from booksort.ui import desktop_app as uim

        # 1. NXB Giáo dục đặt ở Ngăn 2 (2R) thay vì Ngăn 1 -> fast_rule_2servo vẫn phải bắt đúng 2R
        orig_bins = dict(core.MODES["mode3"]["bins"])
        try:
            core.MODES["mode3"]["bins"] = {
                "1R": ("NXB Kim Đồng", "Truyện tranh, NXB Kim Đồng"),
                "2R": ("NXB Giáo Dục", "Sách của Nhà xuất bản Giáo dục Việt Nam"),
                "PASS": ("Khác", "Các sách khác"),
            }
            res_sgk = core.fast_rule_2servo("Toán 10", "mode3")
            self.assertIsNotNone(res_sgk)
            self.assertEqual(res_sgk[0], "2R")

            # 2. Câu phủ định ('không phải sách giáo khoa') không được bắt nhầm từ khóa sau 'không phải'
            core.MODES["mode3"]["bins"] = {
                "1R": ("Tham khảo", "Sách tham khảo, không phải sách giáo khoa"),
                "2R": ("SGK", "Sách giáo khoa"),
                "PASS": ("Khác", "Các loại khác"),
            }
            res_neg = core.fast_rule_2servo("Sách giáo khoa Toán 10", "mode3")
            self.assertIsNotNone(res_neg)
            self.assertEqual(res_neg[0], "2R")
        finally:
            core.MODES["mode3"]["bins"] = orig_bins

        # 3. Ranh giới từ cho từ ngắn ('NXB Trẻ' không được khớp chữ 'Trên' trong 'Trên Đường Băng')
        tre_rules = {
            "bin1_name": "NXB Trẻ", "bin1_desc": "Sách của NXB Trẻ",
            "bin2_name": "Kỹ năng", "bin2_desc": "Kỹ năng sống, không phải NXB Trẻ",
            "bin3_name": "Khác", "bin3_desc": "Các loại khác",
        }
        self.assertIsNone(bl.evaluate_mode3_with_metadata("Trên Đường Băng", None, tre_rules))

        # 4. Khoảng giá 'trở lên' / 'trở xuống' và phân loại Ngoại văn theo ISBN 978-0/1 / language='en'
        edge_rules = {
            "bin1_name": "Giá cao", "bin1_desc": "Từ 100k trở lên",
            "bin2_name": "Ngoại văn", "bin2_desc": "Sách tiếng Anh, ngoại văn",
            "bin3_name": "Giá rẻ", "bin3_desc": "30k trở xuống",
        }
        self.assertEqual(bl.evaluate_mode3_with_metadata("Sách mới 100.000đ", None, edge_rules)[0], "1R")
        self.assertEqual(bl.evaluate_mode3_with_metadata("Vở bài tập 25.000đ", None, edge_rules)[0], "PASS")
        self.assertEqual(
            bl.evaluate_mode3_with_metadata("Clean Architecture", {"found": True, "language": "en", "isbn": "978-0-13-449416-6"}, edge_rules)[0],
            "2R",
        )

        # 5. _refine_mode3_cloud_result vẫn đối chiếu Danh mục SGK ngay cả khi Cloud tự tin (conf=0.92)
        #    và _should_mode3_stop_other hoạt động cả ở nhánh Offline
        fake_app = types.SimpleNamespace(
            active_mode="mode3",
            default_bin="PASS",
            custom_rules={
                "bin1_name": "NXB Kim Đồng", "bin1_desc": "Truyện tranh Kim Đồng",
                "bin2_name": "NXB Giáo Dục", "bin2_desc": "Sách Giáo Khoa NXB GDVN",
                "bin3_name": "NXB Trẻ", "bin3_desc": "Ấn phẩm NXB Trẻ",
                "extra_prompt": "Nếu là cuốn khác ngoài 3 ngăn thì cho dừng băng tải",
            },
            config={"web_lookup": False},
            book_cache=None,
            google_books_api_key="",
            log_ai=lambda msg: None,
        )
        # Cloud tự tin 0.92 đoán nhầm Toán 10 vào 1R -> Danh mục SGK phải sửa thành 2R
        r_ref, _, _ = uim.ModernBookSortApp._refine_mode3_cloud_result(
            fake_app, "1R", "Toán 10", "Truyện", 0.92, "OpenRouter"
        )
        self.assertEqual(r_ref, "2R")
        # Nhánh Offline rơi vào PASS nhưng Ngăn 3 là NXB Trẻ (không phải 'Khác') + có lệnh STOP -> trả True
        self.assertTrue(
            uim.ModernBookSortApp._should_mode3_stop_other(fake_app, "PASS", "Nhà Giả Kim", "Nhà Giả Kim")
        )


if __name__ == "__main__":
    unittest.main()
