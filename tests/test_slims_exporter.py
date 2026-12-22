import io
import os
import tempfile
import unittest

import openpyxl

from booksort.web import server_app as dashboard_server
from booksort.library import db as library_db
from booksort.library import slims_exporter as sx


class TestSlimsExporter(unittest.TestCase):
    def test_invoice_DEMO0001_totals_and_dkcb_sequence(self):
        # Mặc định không truyền hóa đơn -> trả về danh sách rỗng (không tự nạp hóa đơn mẫu)
        empty_b, empty_d = sx.build_slims_from_invoice()
        self.assertEqual(empty_b, [])
        self.assertEqual(empty_d, [])

        biblio, dkcb = sx.build_slims_from_invoice(
            items=sx.INVOICE_00013695_ITEMS,
            header=sx.INVOICE_00013695_HEADER,
        )
        self.assertEqual(len(biblio), 52)
        tot_qty = sum(int(r["Số bản"]) for r in biblio)
        tot_amt = sum(int(r["Số bản"]) * int(r["Giá Bìa"]) for r in biblio)
        self.assertEqual(tot_qty, 1153)
        self.assertEqual(len(dkcb), 1153)
        self.assertEqual(tot_amt, 17403000)

        self.assertEqual(dkcb[0]["Số ĐKCB"], "GK00001")
        self.assertEqual(dkcb[-1]["Số ĐKCB"], "GK01153")
        self.assertEqual(biblio[0]["Mã Đoạn"], "(GK00001-GK00002)")
        self.assertEqual(biblio[0]["Số Chứng từ"], "DEMO0001")
        self.assertEqual(biblio[0]["Ngày Chứng từ"], "24/10/2026")
        self.assertEqual(biblio[0]["Mã P.Loại"], "510")

    def test_match_scanned_book_to_invoice_disambiguation(self):
        self.assertIsNone(sx.match_scanned_book_to_invoice("Toán 10 tập 1"))
        m_t1 = sx.match_scanned_book_to_invoice("Toán 10 tập 1", sx.INVOICE_00013695_ITEMS)
        m_t2 = sx.match_scanned_book_to_invoice("Toán 10 tập 2", sx.INVOICE_00013695_ITEMS)
        m_cd = sx.match_scanned_book_to_invoice("Chuyên đề học tập Vật lí 10", sx.INVOICE_00013695_ITEMS)
        m_nv11_2 = sx.match_scanned_book_to_invoice("Ngữ văn 11 tập 2", sx.INVOICE_00013695_ITEMS)
        m_ta12 = sx.match_scanned_book_to_invoice("Tiếng Anh 12 Global Success", sx.INVOICE_00013695_ITEMS)

        self.assertIsNotNone(m_t1)
        self.assertEqual(m_t1["code"], "G1HHXT001h26")
        self.assertEqual(m_t1["price"], 12800)

        self.assertIsNotNone(m_t2)
        self.assertEqual(m_t2["code"], "G1HHXT002h26")
        self.assertEqual(m_t2["price"], 12400)

        self.assertIsNotNone(m_cd)
        self.assertEqual(m_cd["code"], "G1HHXL002h26")
        self.assertEqual(m_cd["price"], 9500)

        self.assertIsNotNone(m_nv11_2)
        self.assertEqual(m_nv11_2["code"], "G1HHYV002h26")

        self.assertIsNotNone(m_ta12)
        self.assertEqual(m_ta12["code"], "G3HHZA002a26")
        self.assertEqual(m_ta12["price"], 37900)

    def test_export_csv_and_xlsx_bytes(self):
        biblio, dkcb = sx.build_slims_from_invoice(
            items=sx.INVOICE_00013695_ITEMS,
            header=sx.INVOICE_00013695_HEADER,
        )
        csv_b = sx.export_slims_csv_bytes(biblio[:3])
        self.assertTrue(csv_b.startswith(b"\xef\xbb\xbf"))
        txt = csv_b.decode("utf-8-sig")
        self.assertIn("Mã ĐKCB", txt)
        self.assertIn("Toán 10", txt)

        xlsx_b = sx.export_slims_xlsx_bytes(biblio[:5], dkcb[:20])
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_b))
        self.assertEqual(wb.sheetnames, ["Bien_Muc_SLiMS", "Danh_Sach_DKCB"])
        self.assertEqual(wb["Bien_Muc_SLiMS"].max_row, 6)
        self.assertEqual(wb["Danh_Sach_DKCB"].max_row, 21)

    def test_dashboard_slims_export_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            db = library_db.LibraryDB(db_path=os.path.join(td, "test.db"), base_dir=td)
            try:
                db.create_book({"title": "Vật lí 10", "subject": "Vật Lí", "grade": "10", "total_copies": 2})
                db.record_scan({"ocr_text": "Toán 10 tập 1", "bin": "1R", "via": "Fast-Rule", "ocr_conf": 0.95})

                from booksort.library import digitization as ldig
                mgr = ldig.InvoiceBatchManager(td)
                with mgr._lock:
                    mgr._state["items"] = [dict(it) for it in sx.INVOICE_00013695_ITEMS]
                    mgr._state["header"] = dict(sx.INVOICE_00013695_HEADER)
                    mgr._save_state_unlocked()

                app = dashboard_server.create_app(db=db)
                client = app.test_client()

                r_csv = client.get("/api/export/slims.csv")
                self.assertEqual(r_csv.status_code, 200)
                self.assertIn("Vật lí 10", r_csv.data.decode("utf-8-sig"))
                self.assertIn("DEMO0001", r_csv.data.decode("utf-8-sig"))

                r_xlsx = client.get("/api/export/slims.xlsx")
                self.assertEqual(r_xlsx.status_code, 200)
                wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.data))
                self.assertEqual(wb.sheetnames, ["Bien_Muc_SLiMS", "Danh_Sach_DKCB"])

                r_inv = client.get("/api/export/slims_invoice.xlsx")
                self.assertEqual(r_inv.status_code, 200)
                wb_inv = openpyxl.load_workbook(io.BytesIO(r_inv.data))
                self.assertEqual(wb_inv["Bien_Muc_SLiMS"].max_row, 53)
                self.assertEqual(wb_inv["Danh_Sach_DKCB"].max_row, 1154)

                r_13 = client.get("/api/slims/standard_13_bins")
                self.assertEqual(r_13.status_code, 200)
                j_13 = r_13.get_json()
                self.assertTrue(j_13["ok"])
                self.assertEqual(len(j_13["bins"]), 13)
            finally:
                db.close()

    def test_standard_13_bins_and_single_slims_record(self):
        self.assertEqual(len(sx.STANDARD_13_BINS), 13)
        codes = [b["code"] for b in sx.STANDARD_13_BINS]
        self.assertEqual(len(set(codes)), 13)

        b_sgk = sx.classify_standard_13_bins("Đại số 10")
        self.assertEqual(b_sgk["code"], "N11")
        self.assertEqual(b_sgk["ddc"], "510")

        b_stk = sx.classify_standard_13_bins("Sách bài tập Toán 11")
        self.assertEqual(b_stk["code"], "N12")

        b_tn = sx.classify_standard_13_bins("Truyện tranh thiếu nhi Doraemon")
        self.assertEqual(b_tn["code"], "N13")

        b_it = sx.classify_standard_13_bins("Lập trình Python cơ bản")
        self.assertEqual(b_it["code"], "N01")
        self.assertEqual(b_it["ddc"], "005")

        rec = sx.build_single_slims_record(
            {"title": "Đại số 10", "author": "Trần Văn Hạo", "publisher": "Giáo Dục", "publish_year": "2006", "page_count": "176", "size_cm": "24", "ddc": "512", "price_vnd": 6500},
            dkcb_code="GK00001",
            so_so_dktq="01/NH05-06",
            copy_count=9,
        )
        self.assertEqual(list(rec.keys()), sx.SLIMS_BIBLIO_HEADERS)
        self.assertEqual(rec["Mã ĐKCB"], "GK00001")
        self.assertEqual(rec["Mã P.Loại"], "512")
        self.assertEqual(rec["Số bản"], 9)

    def test_export_maubmmoi_xlsx_31_cols_no_ref_errors(self):
        import io
        from openpyxl import load_workbook

        biblio, _ = sx.build_slims_from_invoice(items=sx.INVOICE_00013695_ITEMS[:3])
        xlsx_bytes = sx.export_maubmmoi_xlsx_bytes(biblio)
        wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["Sheet1"]
        headers = [ws.cell(row=4, column=c).value for c in range(1, 32)]
        self.assertEqual(headers, sx.MAUBMMOI_HEADERS)
        self.assertEqual(ws.cell(row=5, column=3).value, "Toán 10")
        self.assertEqual(ws.cell(row=5, column=6).value, "Tập 1")
        for r in range(5, 8):
            for c in range(1, 32):
                v = str(ws.cell(row=r, column=c).value or "")
                self.assertNotIn("#REF!", v)

    def test_sanitize_curriculum_year_bounds(self):
        from booksort.library import digitization as ld
        self.assertEqual(ld._sanitize_curriculum_year("1994", "ct2006"), "")
        self.assertEqual(ld._sanitize_curriculum_year("2018", "ct2006"), "2018")
        self.assertEqual(ld._sanitize_curriculum_year("2015", "ct2018"), "")
        self.assertEqual(ld._sanitize_curriculum_year("2026", "ct2018"), "2026")

    def test_occluded_kntt_front_cover_matches_invoice(self):
        import numpy as np
        from booksort.library import digitization as ld
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        res = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "bo_sach": "",
                    "chuong_trinh": "",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        self.assertTrue(res["matched_invoice"])
        self.assertEqual(res["invoice_code"], "G1HHXL001h26")
        self.assertEqual(res["author"], "Vũ Văn Hùng")
        self.assertEqual(res["price_vnd"], 17100)
        self.assertNotEqual(res["author"], "Lương Duyên Bình")

    def test_ct2006_rejects_1994_and_accepts_web_price(self):
        import numpy as np
        from booksort.library import digitization as ld
        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        res = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "chuong_trinh": "ct2006",
                    "la_sgk": True,
                },
            },
            web_enrich_fn=lambda _im, _init: {
                "ok": True,
                "via": "mock_web",
                "fields": {
                    "nam_xb": "1994",
                    "gia_bia": "14000",
                    "nha_xb": "Nhà xuất bản Giáo dục Việt Nam",
                },
            },
            use_cover_cache=False,
        )
        self.assertFalse(res["matched_invoice"])
        self.assertEqual(res["author"], "Lương Duyên Bình")
        self.assertEqual(res["publish_year"], "")
        self.assertEqual(res["price_vnd"], 14000)

    def test_merge_slims_scans_and_export_maubmmoi_no_ref(self):
        import io
        import numpy as np
        from openpyxl import load_workbook
        from booksort.library import digitization as ld

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        front = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "bo_sach": "Kết nối tri thức với cuộc sống",
                    "chuong_trinh": "ct2018",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        back = ld.digitize_book_image(
            img_bgr=dummy_img,
            invoice_items=sx.INVOICE_00013695_ITEMS,
            invoice_header=sx.INVOICE_00013695_HEADER,
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Vật lí 10",
                    "lop": "10",
                    "isbn": "9786040310927",
                    "nam_xb": "2026",
                    "gia_bia": "17100",
                    "la_sgk": True,
                },
            },
            use_cover_cache=False,
        )
        merged = ld.merge_slims_scans(front, back, so_so_dktq="01/NH26-27", copy_count=1)
        self.assertEqual(merged["isbn"], "9786040310927")
        self.assertEqual(merged["publish_year"], "2026")
        self.assertEqual(merged["price_vnd"], 17100)
        self.assertEqual(merged.get("edition_warning", ""), "")

        xlsx_bytes = sx.export_maubmmoi_xlsx_bytes([merged["slims_record"]])
        wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb["Sheet1"]
        headers = [ws.cell(row=4, column=c).value for c in range(1, 32)]
        self.assertEqual(headers, sx.MAUBMMOI_HEADERS)
        for c in range(1, 32):
            v = str(ws.cell(row=5, column=c).value or "")
            self.assertNotIn("#REF!", v)

    def test_garbled_local_ocr_with_slash_does_not_override_vision_title(self):
        import numpy as np
        from booksort.library import digitization as ld

        self.assertEqual(ld.parse_cip_text("pan navding / tig cho t&k"), {})

        dummy_img = np.zeros((10, 10, 3), dtype=np.uint8)
        info = ld.digitize_book_image(
            img_bgr=dummy_img,
            local_ocr_fn=lambda _im: "pan navding / tig cho t&k",
            vision_fn=lambda _im: {
                "ok": True,
                "via": "mock",
                "fields": {
                    "nhan_de": "Toán 10",
                    "bo_sach": "Chân trời sáng tạo",
                    "la_sgk": True,
                    "chuong_trinh": "ct2018",
                    "nha_xb": "Nhà xuất bản Giáo dục Việt Nam",
                },
            },
            use_cover_cache=False,
        )
        self.assertEqual(info["title"], "Toán 10")


if __name__ == "__main__":
    unittest.main()
